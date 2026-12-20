"""Sync property rows or a saved CSV to a dedicated Google Sheets tab."""

import csv
import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials as UserCredentials
from google.oauth2.service_account import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from oauthlib.oauth2 import OAuth2Error
from pydantic import Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from requests import RequestException

from parcel import normalize_apn, unescape_csv

SCOPE = "https://www.googleapis.com/auth/spreadsheets"
GOOGLE_OAUTH_ENDPOINT = "https://oauth2.googleapis.com/token"


TOKEN_PATH = Path.home() / ".config" / "real-estate-pipeline" / "sheets-token.json"


def save_private(path: Path, text: str):
    """Replace a secret atomically, removing the temporary file on error."""
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as temp:
        pending = Path(temp.name)
        try:
            temp.write(text)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


@contextmanager
def sync_lock():
    """Prevent concurrent local CLI runs from planning overlapping writes."""
    try:
        import fcntl
    except ImportError:
        raise ValueError("Sheets writes require file locking. On Windows, run the pipeline in WSL.") from None

    TOKEN_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (TOKEN_PATH.parent / "sync.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another Sheets sync is in progress. Wait for it to finish.") from None
        yield


def login(client_file: Path):
    """Authorize Sheets in the local browser without transferring property data."""
    try:
        config = json.loads(client_file.expanduser().read_text(encoding="utf-8"))
        if set(config) != {"installed"}:
            raise ValueError
        installed = config["installed"]
        if (installed["auth_uri"] != "https://accounts.google.com/o/oauth2/auth"
                or installed["token_uri"] != GOOGLE_OAUTH_ENDPOINT):
            raise ValueError
        flow = InstalledAppFlow.from_client_config(config, [SCOPE], autogenerate_code_verifier=True)
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError("Select the Desktop app OAuth client JSON downloaded from Google Auth Platform.") from None
    try:
        creds = flow.run_local_server(
            host="127.0.0.1", port=0, timeout_seconds=180, prompt="consent",
            authorization_prompt_message=None,
            success_message="Google sign-in returned. Check the terminal for the result.",
        )
    except (GoogleAuthError, OAuth2Error, RequestException, OSError, AttributeError, ValueError):
        raise ValueError("Google sign-in failed or timed out. Check the app audience and account permissions.") from None
    if not creds.refresh_token or not creds.has_scopes([SCOPE]) or (creds.granted_scopes is not None and SCOPE not in creds.granted_scopes):
        raise ValueError("Google did not grant renewable Sheets access. Please sign in again.")
    TOKEN_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    save_private(TOKEN_PATH, creds.to_json())
    return {"authorized": True, "uploaded": False}


class SheetSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    google_sheets_auth: Literal["oauth", "service_account"] = "oauth"
    google_application_credentials: Path | None = None
    google_spreadsheet_id: str = Field(default="", description="Google Sheets URL or spreadsheet ID")
    google_sheet_tab: str = Field(default="Properties", min_length=1, max_length=100)

    @field_validator("google_spreadsheet_id")
    @classmethod
    def spreadsheet_id(cls, value):
        if not value.strip():
            return ""
        match = re.fullmatch(r"(?:https://docs\.google\.com/spreadsheets/d/)?([\w-]+)(?:/.*)?", value.strip())
        if not match:
            raise ValueError("Expected a spreadsheet ID or URL")
        return match[1]


def read_export(path, export_headers=()):
    csv.field_size_limit(10_000_000)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        headers = next(reader, [])
        # Only decode the pipeline's own column layouts. Other CSVs are literal.
        if any(tuple(headers[:len(prefix)]) == prefix for prefix in export_headers):
            headers = [unescape_csv(key) for key in headers]
            rows = ([unescape_csv(cell) for cell in row] for row in reader)
            return validate_rows(headers, rows)
        return validate_rows(headers, reader)


def validate_rows(headers, records):
    if not headers or headers[0] != "RadarID" or not all(headers) or len(set(headers)) != len(headers):
        raise ValueError("Expected unique headers starting with RadarID.")
    rows = {}
    apn = headers.index("APN") if "APN" in headers else None
    for number, row in enumerate(records, 2):
        if len(row) != len(headers) or not row[0].strip() or row[0] in rows:
            raise ValueError(f"Invalid row or duplicate RadarID at row {number}.")
        if any(len(cell.encode("utf-16-le")) > 100000 for cell in row):
            raise ValueError(f"Cell exceeds the Sheets limit at row {number}.")
        if apn is not None:
            row[apn] = normalize_apn(row[apn])
        rows[row[0]] = row
    if not rows:
        raise ValueError("No property rows to sync.")
    return headers, rows


def column(number):
    result = ""
    while number:
        number, digit = divmod(number - 1, 26)
        result = chr(65 + digit) + result
    return result


def sync(call, title, headers, rows, *, check=False, update_only=False):
    """Use stable cell ranges so a repeated run updates existing IDs in place."""
    sheets = call("GET", "", params={"fields": "sheets(properties(sheetId,title,gridProperties))"})
    props = next((s["properties"] for s in sheets["sheets"] if s["properties"]["title"] == title), None)
    tab = "'" + title.replace("'", "''") + "'!"
    old, index = [], {}
    last = 1
    if props is not None:
        if "gridProperties" not in props:
            raise ValueError("Select a regular grid tab.")
        ranges = call("GET", "/values:batchGet", params={
            "ranges": [tab + "1:1", tab + "A:A"], "valueRenderOption": "FORMULA"
        })["valueRanges"]
        old = (ranges[0].get("values") or [[]])[0]
        ids = ranges[1].get("values", [])
        if (old or ids) and (not old or old[0] != "RadarID" or len(set(old)) != len(old) or not all(old)):
            raise ValueError("Choose an empty tab or one with unique headers starting with RadarID.")
        for n, cell in enumerate(ids[1:], 2):
            # FORMULA reads can return numbers for manually imported IDs.
            # Match the text keys used by CSV imports and GIS enrichment.
            rid = str(cell[0]) if cell and type(cell[0]) in (str, int) else ""
            if not rid.strip() or rid in index:
                raise ValueError("Destination has missing or duplicate RadarIDs.")
            index[rid] = n
        last = max(1, len(ids))

    added = [key for key in headers if key not in old]
    columns = old + added
    positions = [columns.index(key) for key in headers]
    inserts = len(rows.keys() - index.keys())
    if update_only and (props is None or inserts):
        raise ValueError("Sheet rows changed during enrichment. Retry on a stable tab.")
    # The header and ID reads do not see notes underneath empty headers or
    # data beyond the last ID. Check only the rectangles about to be claimed.
    if props is not None:
        grid = props["gridProperties"]
        occupied = []
        width = min(len(columns), grid["columnCount"])
        height = min(last + inserts, grid["rowCount"])
        if len(old) < width:
            occupied.append(f"{tab}{column(len(old) + 1)}1:{column(width)}{grid['rowCount']}")
        if last < height and old:
            occupied.append(f"{tab}A{last + 1}:{column(len(old))}{height}")
        if occupied:
            ranges = call("GET", "/values:batchGet", params={
                "ranges": occupied, "valueRenderOption": "FORMULA"
            })["valueRanges"]
            if len(ranges) != len(occupied) or any(r.get("values") for r in ranges):
                raise ValueError("Unlabeled data overlaps the planned sheet expansion. Choose a dedicated tab.")
    if check:
        return {"tab": title, "wouldCreateTab": props is None, "wouldInsert": inserts,
                "wouldUpdate": len(rows) - inserts, "wouldAddColumns": len(added)}
    height, width = last + inserts, len(columns)
    if props is None:
        changes = [{"addSheet": {"properties": {"title": title, "gridProperties": {
            "rowCount": height, "columnCount": width, "frozenRowCount": 1
        }}}}]
    else:
        grid = props["gridProperties"]
        changes = [{"appendDimension": {"sheetId": props["sheetId"], "dimension": axis, "length": size - current}}
                   for axis, size, current in [("ROWS", height, grid["rowCount"]), ("COLUMNS", width, grid["columnCount"])]
                   if size > current]
    if changes:
        call("POST", ":batchUpdate", json={"requests": changes})

    def updates():
        if added:
            yield {"range": tab + column(len(old) + 1) + "1", "values": [added]}
        next_row = last
        for rid, row in rows.items():
            number = index.get(rid)
            if number is None:
                next_row += 1
                number = next_row
            # Sheets skips JSON nulls. Keep user columns and previously known values.
            values = [None] * width
            for pos, value in zip(positions, row, strict=True):
                if value or update_only:
                    values[pos] = value
            yield {"range": f"{tab}A{number}", "values": [values]}

    def write(batch):
        call("POST", "/values:batchUpdate", json={"valueInputOption": "RAW", "data": batch})

    batch, size = [], 0
    for entry in updates():
        length = len(json.dumps(entry)) + 2
        if batch and size + length > 1_800_000:
            write(batch)
            batch, size = [], 0
        batch.append(entry)
        size += length
    if batch:
        write(batch)
    return {"tab": title, "inserted": inserts, "updated": len(rows) - inserts, "columnsAdded": len(added)}


def sheet_credentials(settings):
    try:
        if settings.google_sheets_auth == "oauth":
            return UserCredentials.from_authorized_user_file(str(TOKEN_PATH), scopes=[SCOPE])
        if not settings.google_application_credentials:
            raise ValueError
        info = json.loads(settings.google_application_credentials.expanduser().read_text(encoding="utf-8"))
        if (not isinstance(info, dict) or info.get("type") != "service_account"
                or info.get("token_uri") != GOOGLE_OAUTH_ENDPOINT
                or info.get("universe_domain", "googleapis.com") != "googleapis.com"):
            raise ValueError
        return Credentials.from_service_account_info(info, scopes=[SCOPE])
    except (GoogleAuthError, ValueError, OSError, TypeError, KeyError):
        if settings.google_sheets_auth == "oauth":
            raise ValueError("Sign in first with ./pipeline sheets login CLIENT_JSON.") from None
        raise ValueError("Check GOOGLE_APPLICATION_CREDENTIALS for service account access.") from None


def save_destination(sheet_id):
    path = Path(".env")
    original = path.read_text() if path.exists() else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", sheet_id):
        raise ValueError("Invalid Google spreadsheet ID. Destination settings unchanged.")
    line = "GOOGLE_SPREADSHEET_ID=" + sheet_id
    updated, count = re.subn(r"(?m)^[ \t]*(?:export[ \t]+)?GOOGLE_SPREADSHEET_ID[ \t]*=.*$", line, original)
    if not count:
        updated = original + ("" if not original or original.endswith("\n") else "\n") + line + "\n"
    save_private(path, updated)


def export_sheet(path: Path, apply: bool, create: str | None = None, *, tab=None, check=False, export_headers=()):
    return send_rows(*read_export(path, export_headers), source=str(path), apply=apply, create=create, tab=tab, check=check)


def send_rows(headers, rows, *, source, apply, create=None, tab=None, check=False, preflight=False):
    result = {"input": source, "rows": len(rows), "columns": len(headers), "dryRun": not apply}
    if create is not None:
        create = create.strip()
        if not create:
            raise ValueError("Provide a non-empty spreadsheet title.")
        result["create"] = create
    if tab is not None:
        if not tab.strip() or len(tab) > 100:
            raise ValueError("Provide a tab name between 1 and 100 characters.")
        result["tab"] = tab
    if check and (create or apply):
        raise ValueError("A read-only check cannot create or update a spreadsheet.")
    settings, title = destination(tab, create)
    sheet_id = settings.google_spreadsheet_id
    if not apply and not check and not preflight:
        return result
    credentials = sheet_credentials(settings)
    if preflight and create:
        # A cached token can be expired or revoked even when its file parses.
        if not credentials.valid:
            try:
                credentials.refresh(Request())
            except (GoogleAuthError, RequestException):
                raise ValueError("Google authorization failed before purchase. Check your login.") from None
        return result
    with sheet_session(credentials) as request:
        if create:
            created = request("POST", "", json={
                "properties": {"title": create},
                "sheets": [{"properties": {"title": title, "gridProperties": {
                    "rowCount": max(100, len(rows) + 1), "columnCount": len(headers) or 26, "frozenRowCount": 1
                }}}],
            })
            sheet_id = created.get("spreadsheetId")
            if not isinstance(sheet_id, str):
                raise ValueError("Missing spreadsheet ID in response. Check Drive before retrying.")
            try:
                save_destination(sheet_id)
            except OSError:
                raise ValueError(f"Created https://docs.google.com/spreadsheets/d/{sheet_id}/edit but could not save its ID. Set GOOGLE_SPREADSHEET_ID before syncing.") from None
        def call(method, suffix, **kwargs):
            return request(method, "/" + sheet_id + suffix, **kwargs)

        result["url"] = f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"
        if create and not headers:
            return result | {"tab": title}
        try:
            return result | sync(call, title, headers, rows, check=check)
        except (KeyError, TypeError, IndexError):
            raise ValueError("Unexpected Sheets response. Inspect the destination before retrying.") from None
        except ValueError as exc:
            if create:
                raise ValueError(f"Created {result['url']} and saved its ID. Retry without --create. {exc}") from None
            raise


def destination(tab, create=None):
    try:
        settings = SheetSettings()
    except ValidationError:
        raise ValueError("Check GOOGLE_SPREADSHEET_ID, GOOGLE_SHEET_TAB and GOOGLE_SHEETS_AUTH in .env.") from None
    title = tab or settings.google_sheet_tab
    if tab is not None and not tab.strip():
        raise ValueError("Provide a tab name.")
    if len(title) > 100 or not title.strip() or any(ch in title for ch in "[]:*?/\\"):
        raise ValueError("Invalid Google Sheets tab name.")
    sheet_id = settings.google_spreadsheet_id
    if create and (sheet_id or "GOOGLE_SPREADSHEET_ID" in os.environ):
        raise ValueError("Destination already configured or overridden in the shell. Retry without --create.")
    if not create and not sheet_id:
        raise ValueError("Set GOOGLE_SPREADSHEET_ID or run ./pipeline sheets create TITLE.")
    return settings, title


@contextmanager
def sheet_session(credentials):
    base = "https://sheets.googleapis.com/v4/spreadsheets"
    with AuthorizedSession(credentials) as session:
        def call(method, suffix, **kwargs):
            try:
                response = session.request(method, base + suffix, timeout=60, allow_redirects=False, **kwargs)
            except GoogleAuthError:
                raise ValueError("Google authorization expired or failed. For OAuth, run ./pipeline sheets login CLIENT_JSON again.") from None
            except RequestException:
                raise ValueError("Google authentication or connection failed. Check the tab before retrying.") from None
            if not response.ok or response.is_redirect:
                raise ValueError(f"Sheets HTTP {response.status_code}. Check API access, sharing and the destination tab.")
            try:
                payload = response.json()
            except ValueError:
                raise ValueError("Invalid response from Google Sheets. Check the tab before retrying.") from None
            if not isinstance(payload, dict):
                raise ValueError("Unexpected response from Google Sheets.")
            return payload

        yield call


@contextmanager
def existing_sheet(tab):
    settings, title = destination(tab)
    with sheet_session(sheet_credentials(settings)) as request:
        def call(method, suffix, **kwargs):
            return request(method, "/" + settings.google_spreadsheet_id + suffix, **kwargs)
        try:
            yield call, title
        except (KeyError, TypeError, IndexError):
            raise ValueError("Unexpected response while reading or updating the sheet.") from None
