"""Search PropertyRadar and export a property, search page or saved list."""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
from contextlib import nullcontext
from itertools import islice
from pathlib import Path
from typing import Literal

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from parcel import escape_csv, normalize_apn

URL = "https://api.propertyradar.com/v1/properties"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    propertyradar_api_token: SecretStr = Field(min_length=1, description="Raw bearer token")


class Criterion(BaseModel):
    """One PropertyRadar filter. The API validates field-specific syntax."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^\S+$", description="Case-sensitive criterion name")
    value: list[str | int | float | list[int | float | None] | Criterion] = Field(
        min_length=1, description="Choices, numeric ranges, or nested criteria"
    )

    @model_validator(mode="after")
    def check_list_ids(self):
        if self.name == "InList" and any(type(v) is not int or v <= 0 for v in self.value):
            raise ValueError("Use positive numeric ListIDs from the lists command")
        return self


class SavedList(BaseModel):
    ListID: int
    ListName: str
    ListType: str | None = None
    TotalCount: int | None = None
    GroupName: str | None = None


class SavedLists(BaseModel):
    results: list[SavedList]


class Search(BaseModel):
    """One page of properties matching all criteria."""

    model_config = ConfigDict(extra="forbid", strict=True)
    Criteria: list[Criterion] = Field(min_length=1, description="Filters combined with AND")
    limit: int = Field(default=5, ge=1, le=100, description="Local cap of 100 per call")
    start: int = Field(default=0, ge=0, description="Zero-based offset")


class Property(BaseModel):
    """Detailed CSV fields in request order. Preserve formatted values and parcel IDs."""

    model_config = ConfigDict(coerce_numbers_to_str=True, extra="allow")
    RadarID: str = Field(pattern=r"^[a-zA-Z0-9]+$", description="PropertyRadar property identifier")
    APN: str | None = Field(default=None, description="Assessor’s parcel number, including any leading zeros and separators")
    FIPS: str | None = Field(default=None, description="County FIPS code for interpreting APN")
    Address: str | None = None
    City: str | None = None
    State: str | None = None
    ZipFive: str | None = None
    County: str | None = None
    Latitude: float | None = None
    Longitude: float | None = None
    Subdivision: str | None = None
    Zoning: str | None = None
    PType: str | None = None
    AdvancedPropertyType: str | None = None
    Beds: int | str | None = None
    Baths: str | None = None
    SqFt: int | str | None = None
    LotSize: int | str | None = None
    LotSizeAcres: float | str | None = None
    YearBuilt: str | None = None
    Units: int | str | None = None
    Stories: int | str | None = None
    Pool: int | str | None = None
    Owner: str | None = None
    Owner2: str | None = None
    OwnerAddress: str | None = None
    OwnerCity: str | None = None
    OwnerState: str | None = None
    OwnerZipFive: str | None = None
    AVM: str | None = Field(default=None, description="Estimated property value")
    ValuePerSF: str | None = None
    EstimatedRent: str | None = None
    AssessedValue: str | None = None
    AssessedYear: str | None = None
    AnnualTaxes: str | None = None
    LandValue: str | None = None
    ImpValue: str | None = None
    AvailableEquity: str | None = None
    EquityPercent: str | None = None
    EquityBand: str | None = None
    TotalLoanBalance: str | None = None
    NumberLoans: int | str | None = None
    LastTransferValue: str | None = None
    LastTransferType: str | None = None
    isListedForSale: int | str | None = None
    ListingPrice: str | None = None
    DaysOnMarket: int | str | None = None
    inForeclosure: int | str | None = None
    inTaxDelinquency: int | str | None = None
    DistressBand: str | None = None


# Keep the original columns first. Fieldsets expand on the server and can overlap.
CORE_COLUMNS = tuple(Property.model_fields)
# Properties from Criteria v5.4.0.0: fieldsets plus fields outside their union.
# https://developers.propertyradar.com/api/properties/post/properties
DETAILS = tuple(dict.fromkeys((
    "All", "Grid", "GridOptional", "Overview",
    "PropertyTab", "TransactionsTab", "ListingsTab", "ValueTab",
    "Owner2", "Persons", "AVMReliability", "FirstAmountLTV",
    "FirstConcurrent", "FirstLoanType", "FirstRateType", "FirstTermInYears",
    "HVAC", "OwnershipType", "PropertyKey", "FIPS",
    "FullAddress", "isStreetNumberOdd", "SiteStreetName", "OwnerSpouseFirstName",
    "OwnerCityStateZip", "isSameCounty", "isSameState", "AssessedValueDividedByAVM",
    "EquityBand", "CapRate", "EstCashReturn", "FirstCashOut",
    "FirstLenderCurrent", "SecondPurpose", "SecondLoanType", "SecondDate",
    "SecondConcurrent", "SecondAmount", "SecondCashOut", "SecondAmountLTV",
    "SecondTermInYears", "SecondLenderOriginal", "SecondLenderCurrent", "SecondRateType",
    "SecondRate", "YearsDelinquent", "TaxYearBegin", "TaxYearEnd",
    "FirstPaymentInstallment", "SecondPaymentInstallment", "ThirdPaymentInstallment", "FourthPaymentInstallment",
    "Comparables", "PhotoURL1", "PrimaryName", "PrimaryFirstName",
    "PrimaryLastName", "PrimaryPhone1Status", "PrimaryMobilePhone1Status", "SecondaryPhone1Status",
    "SecondaryMobilePhone1Status", "PrimaryPhone1Hashed", "PrimaryEmail1Hashed", "PrimaryEmail1Status",
    "SecondaryEmail1Status", "SecondaryName", "SecondaryFirstName", "SecondaryLastName",
    "SecondaryPhone1Hashed", "SecondaryEmail1Hashed", "PropertyURL", "DistressBand",
    "ForeclosureDocType", "OpeningBidDividedByAVM", "SaleDateRelative", "PropertyType",
    *CORE_COLUMNS,
)))


class Summary(BaseModel):
    totalResultCount: int = Field(ge=0, description="Matches across all pages")
    resultCount: int | None = None
    totalCost: str | float | None = None
    quantityFreeRemaining: int | None = None


class Page(Summary):
    results: list[Property]


def fetch(client: httpx.Client, search: Search, mode: Literal["summary", "ids", "purchase"], *, archive=None):
    """Perform one request. Never retry a potentially billable operation."""
    params = {
        "Purchase": int(mode == "purchase"),
        "Fields": "RadarID" if mode == "ids" else ",".join(DETAILS),
        "Limit": search.limit,
        "Start": search.start,
    }
    response = client.post(URL, params=params, json=search.model_dump(include={"Criteria"}))
    response.raise_for_status()
    if archive is not None:
        # Save the full response before model validation or CSV transformations.
        archive.write(json.dumps(response.json(), ensure_ascii=False, separators=(",", ":")) + "\n")
        archive.flush()
        if not isinstance(archive, io.StringIO):
            os.fsync(archive.fileno())
    model = Summary if mode == "summary" else Page
    page = model.model_validate_json(response.content)
    if isinstance(page, Page):
        ids = [row.RadarID for row in page.results]
        if len(ids) > search.limit or len(set(ids)) != len(ids):
            raise ValueError("PropertyRadar returned duplicate IDs or too many records.")
        if len(search.Criteria) == 1 and search.Criteria[0].name == "RadarID":
            if any(rid not in search.Criteria[0].value for rid in ids):
                raise ValueError("PropertyRadar returned an unexpected RadarID.")
    return page


class PropertyPreview(BaseModel):
    """Non-billable fields available for a single property."""

    RadarID: str = Field(pattern=r"^[a-zA-Z0-9]+$")
    City: str | None = None
    State: str | None = None
    County: str | None = None
    PType: str | None = None
    Beds: float | None = None
    Baths: float | None = None
    SqFt: int | None = None
    AVM: float | None = None
    isListedForSale: bool | None = None
    ListingPrice: float | None = None
    DaysOnMarket: int | None = None
    EquityBand: str | None = None
    DistressBand: str | None = None


class Preview(BaseModel):
    totalResultCount: int
    resultCount: int
    results: list[PropertyPreview]


def property_preview(client: httpx.Client, radar_id: str) -> PropertyPreview:
    """Read only the non-billable fields shared by preview and CSV exports."""
    response = client.get(
        f"{URL}/{radar_id}",
        params={"Purchase": 0, "Fields": ",".join(PropertyPreview.model_fields)},
    )
    response.raise_for_status()
    payload = response.json()
    records = payload.get("results") if isinstance(payload, dict) else None
    if (not isinstance(records, list) or len(records) != 1
            or not isinstance(records[0], dict) or records[0].get("RadarID") != radar_id):
        raise ValueError("PropertyRadar did not return the expected preview.")
    return PropertyPreview.model_validate(records[0])


def preview(client: httpx.Client, search: Search) -> Preview:
    """Use the same search as the CSV, then look up at most five free previews."""
    limit = min(search.limit, 5)
    page = fetch(client, search.model_copy(update={"limit": limit}), "ids")
    rows = [property_preview(client, item.RadarID) for item in page.results[:limit]]
    return Preview(totalResultCount=page.totalResultCount, resultCount=len(rows), results=rows)


def format_cell(value, key=None):
    if key == "APN" and isinstance(value, str):
        value = normalize_apn(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return value


def csv_cell(value, key=None):
    value = format_cell(value, key)
    return escape_csv(value) if isinstance(value, str) else value


def export_search(source: str, all_records: bool) -> Search:
    if all_records:
        if not source.isdecimal() or int(source) <= 0:
            raise ValueError("--all requires a positive numeric ListID from ./radar lists.")
        return Search(Criteria=[Criterion(name="InList", value=[int(source)])], limit=100)
    if source.isdecimal():
        raise ValueError("For a full list use --all with the ListID. For one property use its RadarID from preview.")
    if source.isascii() and source.isalnum():
        return Search(Criteria=[Criterion(name="RadarID", value=[source])], limit=1)
    return Search.model_validate_json(Path(source).read_bytes())


def list_ids(client: httpx.Client, search: Search) -> list[str]:
    """Resolve all pages for free before any detailed requests."""
    ids = []
    seen = set()
    total = None
    while total is None or len(ids) < total:
        page = fetch(client, search.model_copy(update={"start": len(ids)}), "ids")
        if total is None:
            total = page.totalResultCount
        if page.totalResultCount != total or (not page.results and total):
            raise ValueError("List changed or pagination stopped. No detailed records requested.")
        for row in page.results:
            if row.RadarID in seen or len(ids) >= total:
                raise ValueError("Inconsistent list pages. No detailed records requested.")
            seen.add(row.RadarID)
            ids.append(row.RadarID)
    return ids


def archive_batches(client, ids, archive):
    """Yield only after the archived response matches the full requested batch."""
    for start in range(0, len(ids), 100):
        batch = ids[start:start + 100]
        search = Search(Criteria=[Criterion(name="RadarID", value=batch)], limit=len(batch))
        page = fetch(client, search, "purchase", archive=archive)
        if sorted(row.RadarID for row in page.results) != sorted(batch):
            raise ValueError("Detailed records did not match the requested IDs. Export stopped.")
        yield page


def private_output(path):
    return open(path, "x+", newline="", encoding="utf-8",
                opener=lambda name, flags: os.open(name, flags, 0o600))


def archived_rows(archive, batches=None):
    archive.seek(0)
    for number, line in enumerate(islice(archive, batches), 1):
        batch = json.loads(line)
        if not isinstance(batch, dict) or not isinstance(batch.get("results"), list):
            raise ValueError(f"Missing results array on archive line {number}")
        for record in batch["results"]:
            if not isinstance(record, dict) or not record.get("RadarID"):
                raise ValueError(f"Invalid property on archive line {number}")
            yield record


def archive_columns(archive, batches=None):
    """Use a union of all response fields, even ones seen only in the last batch."""
    keys = set()
    for record in archived_rows(archive, batches):
        keys.update(record)
    return [*CORE_COLUMNS, *sorted(keys.difference(CORE_COLUMNS))]


def render_archive(archive, stream, batches=None):
    columns = archive_columns(archive, batches)
    writer = csv.writer(stream)
    safe_headers = [csv_cell(name) for name in columns]
    if len(set(safe_headers)) != len(columns):
        raise ValueError("Cannot safely write colliding CSV headers.")
    writer.writerow(safe_headers)
    written = 0
    for record in archived_rows(archive, batches):
        writer.writerow(csv_cell(record.get(key), key) for key in columns)
        written += 1
    stream.flush()
    return {"rows": written, "columns": len(columns)}


def detailed_export(client, args, search, ids, stream):
    path = args.output.with_suffix(".raw.jsonl")
    metadata = {}
    with private_output(path) as archive:
        args.archive = str(path)
        validated = 0
        try:
            args.details_requested = True
            if ids is None:
                page = fetch(client, search, "purchase", archive=archive)
                metadata = page.model_dump(exclude={"results", "resultCount"}, exclude_none=True)
            else:
                metadata["totalResultCount"] = len(ids)
                for _ in archive_batches(client, ids, archive):
                    validated += 1
        except Exception:
            if validated:
                render_archive(archive, stream, batches=validated)
                args.partial = str(args.output)
            if not archive.tell():
                path.unlink(missing_ok=True)
                del args.archive
            raise
        result = render_archive(archive, stream)
    return dict(metadata, **result, mode="purchase", output=str(args.output), rawOutput=str(path))


def confirm_details(client: httpx.Client, search: Search, full_count: int | None = None) -> Search:
    """Quote the current page and cap the request at the confirmed count."""
    if not sys.stdin.isatty():
        raise ValueError("Detailed exports require a terminal or explicit --details --auto.")
    summary = fetch(client, search, "summary")
    count = min(search.limit, max(0, summary.totalResultCount - search.start))
    if full_count is not None:
        count = full_count
    if not count:
        raise ValueError("No matching properties on this page. No credits used.")
    print(f"Exporting up to {count:,} detailed property records.", file=sys.stderr)
    credits = summary.quantityFreeRemaining
    if credits is None:
        print("Credit balance unavailable. Charges may apply.", file=sys.stderr)
    else:
        print(f"Available credits: {credits:,}", file=sys.stderr)
        print(f"Estimated remaining: {max(0, credits - count):,}", file=sys.stderr)
        if count > credits:
            print("This export exceeds your credits. Additional charges may apply.", file=sys.stderr)
    print("Continue? [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        answer = sys.stdin.readline().strip().lower()
    except KeyboardInterrupt:
        answer = ""
    if answer not in {"y", "yes"}:
        raise ValueError("Export cancelled. No credits used.")
    return search if full_count is not None else search.model_copy(update={"limit": count})


def preview_ids(client, args, search, ids):
    if ids is None and args.search.isascii() and args.search.isalnum():
        ids = [args.search]
    if ids is not None:
        return ids, len(ids)
    page = fetch(client, search, "ids")
    return [row.RadarID for row in page.results], page.totalResultCount


def plan_sheet(client, args, search, ids):
    """Estimate matches with non-billable requests only, without creating files."""
    from sheets import send_rows

    if ids is None:
        page = fetch(client, search, "ids")
        ids = [row.RadarID for row in page.results]
    columns = list(CORE_COLUMNS if args.details else PropertyPreview.model_fields)
    result = send_rows(columns, dict.fromkeys(ids), source=args.search, apply=False,
                       create=args.create, tab=args.tab, check=args.create is None)
    if args.details:
        summary = fetch(client, search, "summary")
        result["estimatedCredits"] = len(ids)
        result["columnsAreMinimum"] = True
        if summary.quantityFreeRemaining is not None:
            result["availableCredits"] = summary.quantityFreeRemaining
            result["estimatedRemaining"] = max(0, summary.quantityFreeRemaining - len(ids))
            result["potentialOverageRecords"] = max(0, len(ids) - summary.quantityFreeRemaining)
    else:
        result["estimatedCredits"] = 0
    return result


def direct_sheet(client, args, search, ids):
    from sheets import send_rows, validate_rows

    def cells(records):
        for record in records:
            yield ["" if record.get(key) is None else str(format_cell(record[key], key)) for key in columns]

    if args.details:
        # Paid Sheets preflight has already resolved the exact IDs.
        with io.StringIO() as archive:
            args.details_requested = True
            for _ in archive_batches(client, ids, archive):
                pass
            columns = archive_columns(archive)
            headers, rows = validate_rows(columns, cells(archived_rows(archive)))
    else:
        ids, _ = preview_ids(client, args, search, ids)
        columns = list(PropertyPreview.model_fields)
        records = (property_preview(client, rid).model_dump() for rid in ids)
        headers, rows = validate_rows(columns, cells(records))
    return send_rows(headers, rows, source=args.search, apply=True, create=args.create, tab=args.tab)


def run(args):
    if args.command != "sheets":
        return run_command(args)
    from sheets import sync_lock

    with nullcontext() if args.dry_run else sync_lock():
        return run_sheets(args)


def run_sheets(args):
    from sheets import export_sheet

    layouts = (CORE_COLUMNS, tuple(PropertyPreview.model_fields))

    if args.search.lower().endswith(".csv"):
        if args.details or args.all or args.output:
            raise ValueError("An existing CSV is ready to sync. Remove --details, --all and --output-file.")
        return export_sheet(Path(args.search), not args.dry_run, args.create, tab=args.tab,
                            check=args.dry_run and args.create is None,
                            export_headers=layouts)
    if args.output and args.output.suffix.lower() != ".csv":
        raise ValueError("--output-file must be a new .csv path.")
    result = run_command(args)
    if args.output and not args.dry_run:
        args.saved_csv = str(args.output)
        synced = export_sheet(args.output, True, args.create, tab=args.tab, check=False,
                              export_headers=layouts)
        return {**synced, "export": result}
    return result


def run_command(args):
    if args.command == "sheets-login":
        from sheets import login
        return login(args.client_file)
    if args.command == "rebuild":
        with args.archive_file.open(encoding="utf-8") as archive:
            with private_output(args.output) as stream:
                try:
                    return dict(render_archive(archive, stream), output=str(args.output))
                except Exception:
                    args.output.unlink(missing_ok=True)
                    raise
    if args.command == "schema":
        return {model.__name__: model.model_json_schema() for model in (Search, Summary, Preview, Page, SavedLists)}
    if args.command in ("export", "sheets"):
        search = export_search(args.search, args.all)
    elif args.command in ("summary", "preview") and args.search.isdecimal():
        search = Search(Criteria=[Criterion(name="InList", value=[int(args.search)])])
    elif args.command != "lists":
        search = Search.model_validate_json(Path(args.search).read_bytes())
    if args.command == "validate":
        return search.model_dump()
    try:
        token = Settings().propertyradar_api_token.get_secret_value().strip()
    except ValidationError:
        raise ValueError("Set PROPERTYRADAR_API_TOKEN in .env or the environment.") from None
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("Expected the raw token without a Bearer prefix.")
    with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=30) as client:
        if args.command == "lists":
            response = client.get("https://api.propertyradar.com/v1/lists")
            response.raise_for_status()
            return SavedLists.model_validate_json(response.content).model_dump(exclude_none=True)
        if args.command == "preview":
            return preview(client, search).model_dump(exclude_none=True)
        if args.command == "summary":
            return fetch(client, search, "summary").model_dump(exclude_none=True)

        if args.output and args.output.exists():
            raise FileExistsError(f"File already exists: {args.output}")
        if args.details and args.output and args.output.with_suffix(".raw.jsonl").exists():
            raise FileExistsError("Raw archive already exists. Use rebuild or choose a different output name.")
        ids = list_ids(client, search) if args.all else None
        if args.command == "sheets" and args.dry_run:
            return plan_sheet(client, args, search, ids)
        if args.command == "sheets" and args.details:
            from sheets import send_rows
            # Resolve the target IDs for a realistic read-only preflight.
            if ids is None:
                page = fetch(client, search, "ids")
                ids = [row.RadarID for row in page.results]
            if not ids:
                raise ValueError("No matching properties. No credits used.")
            send_rows(list(CORE_COLUMNS), dict.fromkeys(ids), source=args.search,
                      apply=False, check=not args.create, tab=args.tab, create=args.create, preflight=True)
        if args.details and not args.auto:
            search = confirm_details(client, search, len(ids) if ids is not None else None)

        if args.output is None:
            return direct_sheet(client, args, search, ids)
        written = 0
        with private_output(args.output) as stream:
            try:
                if args.details:
                    return detailed_export(client, args, search, ids, stream)
                ids, total = preview_ids(client, args, search, ids)
                columns = tuple(PropertyPreview.model_fields)
                writer = csv.writer(stream)
                writer.writerow(columns)
                for rid in ids:
                    row = property_preview(client, rid)
                    writer.writerow(csv_cell(getattr(row, key), key) for key in columns)
                    written += 1
            except Exception:
                if written:
                    args.partial = str(args.output)
                elif not hasattr(args, "partial"):
                    args.output.unlink(missing_ok=True)
                raise
        return dict(totalResultCount=total, totalCost=0, mode="preview",
                    rows=written, output=str(args.output))


def print_json(payload, stream):
    print(json.dumps(payload, indent=2 if stream.isatty() else None), file=stream)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    login = commands.add_parser("sheets-login", help="Authorize Google Sheets in your browser without uploading data")
    login.add_argument("client_file", type=Path, help="Downloaded Google Desktop OAuth client JSON")
    sheets = commands.add_parser("sheets", allow_abbrev=False, help="Sync PropertyRadar or an existing CSV to Sheets")
    sheets.add_argument("search", metavar="SOURCE", help="RadarID, ListID with --all, search JSON or existing CSV")
    sheets.add_argument("--output-file", dest="output", type=Path, help="Optionally save a CSV and, with --details, a raw JSONL archive")
    sheets.add_argument("--all", action="store_true", help="Use the entire saved list")
    sheets.add_argument("--details", action="store_true", help="Request billable details after confirmation")
    sheets.add_argument("--auto", action="store_true", help="Skip the --details credit confirmation")
    sheets.add_argument("--create", metavar="TITLE", help="Create a spreadsheet and save its ID in .env")
    sheets.add_argument("--tab", help="Override the destination tab for this run only")
    sheets.add_argument("--dry-run", action="store_true",
                        help="Estimate changes without spending credits, writing files or updating Sheets")
    rebuild = commands.add_parser("rebuild", help="Rebuild CSV offline from a detailed .raw.jsonl archive")
    rebuild.add_argument("archive_file", type=Path)
    rebuild.add_argument("--output", type=Path, required=True)
    commands.add_parser("lists", help="Look up saved lists by name and numeric ListID")
    commands.add_parser("schema", help="Print JSON schemas offline")
    for command, help_text in [
        ("validate", "Validate a search file offline"),
        ("summary", "Show free match counts and cost metadata"),
        ("preview", "Show up to five properties for free"),
        ("export", "Write free property previews to CSV by default"),
    ]:
        sub = commands.add_parser(command, help=help_text, allow_abbrev=False)
        if command == "export":
            sub.add_argument("search", metavar="RADAR_ID_OR_SOURCE",
                             help="One RadarID, a JSON page, or a numeric ListID with --all")
            sub.add_argument("--all", action="store_true", help="Export every property in the saved list")
        elif command != "validate":
            sub.add_argument("search", metavar="LIST_ID_OR_FILE",
                             help="Numeric ListID from ./radar lists or JSON search file")
        else:
            sub.add_argument("search", help="JSON search file")
        if command == "export":
            sub.add_argument("--output", type=Path, required=True, help="New CSV path")
            sub.add_argument("--details", action="store_true",
                             help="Confirm an export using credits or account balance")
            sub.add_argument("--auto", action="store_true",
                             help="Skip confirmation for a billable --details export")
    args = parser.parse_args(argv)
    if args.command in ("export", "sheets") and args.auto and not args.details:
        parser.error("--auto requires --details")
    try:
        print_json(run(args), sys.stdout)
        return 0
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False, include_context=False)
    except httpx.HTTPStatusError as exc:
        error = f"PropertyRadar HTTP {exc.response.status_code}"
    except httpx.HTTPError:
        error = "PropertyRadar connection failed or timed out."
    except KeyboardInterrupt:
        error = "Interrupted. Check any partial output and account usage before retrying."
    except (ValueError, OSError, csv.Error) as exc:
        error = str(exc)
    failure = {"error": error}
    if hasattr(args, "archive"):
        failure["rawOutput"] = args.archive
    if hasattr(args, "partial"):
        failure["partialOutput"] = args.partial
    if hasattr(args, "saved_csv"):
        failure["savedCsv"] = args.saved_csv
        failure["warning"] = "Retry sheets with the saved CSV and the same tab to avoid another PropertyRadar request."
    elif getattr(args, "details_requested", False):
        failure["warning"] = "Check account usage before retrying a purchase."
        if args.command == "sheets" and not args.output:
            failure["warning"] = "No local copy was saved. Retrying may spend credits again."
        elif hasattr(args, "archive"):
            failure["warning"] += " The raw archive may include a rejected batch. Inspect it before rebuilding."
    print_json(failure, sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
