import json
from unittest.mock import Mock

import pytest

import pipeline
import sheets


def test_dry_run(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "data.csv"
    path.write_text("RadarID,APN\nR1,001\n")
    assert pipeline.main(["sheets", "upload", str(path), "--create", "Test", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["dryRun"]
    path.write_text("RadarID,APN\nR1,001\nR1,002\n")
    assert pipeline.main(["sheets", "upload", str(path)]) == 1


def test_create_and_write_raw():
    call = Mock(side_effect=[{"sheets": []}, {}, {}])
    headers = ["RadarID", "APN", "Notes"] + [str(i) for i in range(154)]
    row = ["R1", "0001", "=example"] + [""] * 154
    result = sheets.sync(call, "Owner's list", headers, {"R1": row})
    assert result["inserted"] == 1 and result["columnsAdded"] == 157
    assert call.call_args_list[1].kwargs["json"]["requests"][0]["addSheet"]["properties"]["gridProperties"]["columnCount"] == 157
    payload = call.call_args.kwargs["json"]
    assert payload["valueInputOption"] == "RAW"
    assert payload["data"][1]["range"] == "'Owner''s list'!A2"
    assert payload["data"][1]["values"][0][:3] == row[:3]


def existing(headers, ids):
    return Mock(side_effect=[
        {"sheets": [{"properties": {"title": "Properties", "sheetId": 7,
          "gridProperties": {"rowCount": 2, "columnCount": 3}}}]},
        {"valueRanges": [{"values": [headers]}, {"values": [[x] for x in ids]}]},
        {"valueRanges": [{}]}, {},
    ])


def test_update_preserve_and_append():
    call = existing(["RadarID", "Notes", "APN"], ["RadarID", "A"])
    result = sheets.sync(call, "Properties", ["RadarID", "APN", "City"],
                         {"A": ["A", "", "New"], "B": ["B", "002", "Town"]})
    assert result == {"updated": 1, "inserted": 1, "columnsAdded": 1, "tab": "Properties"}
    assert len(call.call_args_list[2].kwargs["json"]["requests"]) == 2
    data = call.call_args.kwargs["json"]["data"]
    assert data[0] == {"range": "'Properties'!D1", "values": [["City"]]}
    assert data[1]["values"] == [["A", None, None, "New"]]
    assert data[2]["range"] == "'Properties'!A3"


@pytest.mark.parametrize("ids", [["Other"], ["RadarID", "A", "A"]])
def test_reject_unexpected_destination(ids):
    call = existing([ids[0]], ids)
    with pytest.raises(ValueError):
        sheets.sync(call, "Properties", ["RadarID"], {"A": ["A"]})
    assert call.call_count == 2


def test_config_uses_url():
    config = sheets.SheetSettings(google_application_credentials="key.json",
                                  google_spreadsheet_id="https://docs.google.com/spreadsheets/d/sheet-1/edit#gid=0")
    assert config.google_spreadsheet_id == "sheet-1"


def test_login_local_only(tmp_path, monkeypatch, capsys):
    client = tmp_path / "client.json"
    client.write_text(json.dumps({"installed": {
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "test", "client_secret": "test"
    }}))
    token = tmp_path / "private" / "token.json"
    monkeypatch.setattr(sheets, "TOKEN_PATH", token)
    creds = Mock(refresh_token="fake", granted_scopes=[sheets.SCOPE])
    creds.to_json.return_value = '{"token":"private-test-token"}'
    callback = Mock(return_value=creds)
    monkeypatch.setattr(sheets.InstalledAppFlow, "run_local_server", callback)
    assert pipeline.main(["sheets", "login", str(client)]) == 0
    assert callback.call_args.kwargs["host"] == "127.0.0.1"
    assert token.stat().st_mode & 0o777 == 0o600
    assert json.loads(capsys.readouterr().out) == {"authorized": True, "uploaded": False}


def test_login_invalid_file(tmp_path, capsys):
    path = tmp_path / "wrong.json"
    path.write_text('{"private_key":"testsecret"}')
    assert pipeline.main(["sheets", "login", str(path)]) == 1
    assert "testsecret" not in capsys.readouterr().err


def test_no_login_does_not_upload(monkeypatch, tmp_path):
    monkeypatch.setattr(sheets, "TOKEN_PATH", tmp_path / "missing.json")
    monkeypatch.setenv("GOOGLE_SPREADSHEET_ID", "abc")
    monkeypatch.setenv("GOOGLE_SHEETS_AUTH", "oauth")
    path = tmp_path / "out.csv"
    path.write_text("RadarID\nR1\n")
    with pytest.raises(ValueError, match="sheets login"):
        sheets.export_sheet(path, True)


def test_create_then_reuse(monkeypatch, tmp_path):
    monkeypatch.setitem(sheets.SheetSettings.model_config, "env_file", ".env")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GOOGLE_SPREADSHEET_ID", raising=False)
    env = tmp_path / ".env"
    env.write_text("KEEP_THIS=123\nGOOGLE_SPREADSHEET_ID=\n")
    path = tmp_path / "data.csv"
    path.write_text("RadarID,APN\nR1,001\n")
    monkeypatch.setattr(sheets, "sheet_credentials", Mock(return_value=Mock()))
    session = Mock()
    session.request.return_value.is_redirect = False
    session.request.return_value.json.return_value = {"spreadsheetId": "abc-123"}
    monkeypatch.setattr(sheets, "AuthorizedSession", lambda _: __import__("contextlib").nullcontext(session))
    monkeypatch.setattr(sheets, "sync", Mock(side_effect=[ValueError("timeout"), {"updated": 1}]))
    assert sheets.export_sheet(path, False, "Test")["dryRun"]
    session.request.assert_not_called()
    with pytest.raises(ValueError, match="Retry without"):
        sheets.export_sheet(path, True, "Test")
    assert env.read_text() == "KEEP_THIS=123\nGOOGLE_SPREADSHEET_ID=abc-123\n"
    assert env.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="already configured"):
        sheets.export_sheet(path, True, "Test")
    assert sheets.export_sheet(path, True)["url"].endswith("/abc-123/edit")
    session.request.assert_called_once()
    assert session.request.call_args.kwargs["json"]["sheets"][0]["properties"]["title"] == "Properties"


def test_check_existing_reads_only():
    call = existing(["RadarID", "APN"], ["RadarID", "A"])
    result = sheets.sync(call, "Properties", ["RadarID", "City"],
                         {"A": ["A", "X"], "B": ["B", "Y"]}, check=True)
    assert result == {"tab": "Properties", "wouldCreateTab": False, "wouldInsert": 1,
                      "wouldUpdate": 1, "wouldAddColumns": 1}
    assert [req.args[0] for req in call.call_args_list] == ["GET", "GET", "GET"]


def test_check_missing_reads_only():
    call = Mock(return_value={"sheets": []})
    result = sheets.sync(call, "Pipeline Test", ["RadarID"], {"A": ["A"]}, check=True)
    assert result["wouldCreateTab"] and result["wouldInsert"] == 1
    assert call.call_count == 1 and call.call_args.args[0] == "GET"


def test_csv_import_removes_only_apn_dashes(tmp_path):
    path = tmp_path / "legacy.csv"
    path.write_text("RadarID,Address,APN\nR1,10-A,001-02–B\nR2,11-B,\n")
    _, rows = sheets.read_export(path)
    assert rows == {"R1": ["R1", "10-A", "00102B"], "R2": ["R2", "11-B", ""]}


def test_local_sync_lock_released_on_error():
    with pytest.raises(ValueError, match="in progress"):
        with sheets.sync_lock(), sheets.sync_lock():
            pytest.fail("Second writer entered")
    with sheets.sync_lock():
        pass


@pytest.mark.parametrize("check", [True, False])
def test_unlabeled_rows_block_sync(check):
    call = Mock(side_effect=[
        {"sheets": [{"properties": {"title": "Properties", "sheetId": 1,
          "gridProperties": {"rowCount": 100, "columnCount": 3}}}]},
        {"valueRanges": [{"values": [["RadarID", "Address"]]}, {"values": [["RadarID"]]}]},
        {"valueRanges": [{"values": [["", "existing note"]]}]},
    ])
    with pytest.raises(ValueError, match="Unlabeled"):
        sheets.sync(call, "Properties", ["RadarID", "Address"], {"R1": ["R1", "Town"]}, check=check)
    assert all(req.args[0] == "GET" for req in call.call_args_list)
    assert call.call_args.kwargs["params"]["ranges"] == ["'Properties'!A2:B2"]


def test_service_account_endpoint_checked(tmp_path, monkeypatch):
    key = tmp_path / "test.json"
    key.write_text(json.dumps({"type": "service_account", "token_uri": "https://example.invalid"}))
    credentials = Mock()
    monkeypatch.setattr(sheets, "Credentials", credentials)
    with pytest.raises(ValueError, match="GOOGLE_APPLICATION_CREDENTIALS"):
        sheets.sheet_credentials(sheets.SheetSettings(google_application_credentials=key,
                                                       google_sheets_auth="service_account"))
    credentials.from_service_account_info.assert_not_called()


def test_atomic_save_failure_removes_temp(tmp_path, monkeypatch):
    target = tmp_path / ".env"
    target.write_text("original")
    monkeypatch.setattr(sheets.os, "fsync", Mock(side_effect=OSError("write failed")))
    with pytest.raises(OSError):
        sheets.save_private(target, "new")
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_text() == "original"


@pytest.mark.parametrize("setting,value", [
    ("GOOGLE_SHEET_TAB", "bad/tab"),
    ("GOOGLE_SPREADSHEET_ID", "already-configured"),
    ("GOOGLE_SHEETS_AUTH", "invalid"),
])
def test_create_dry_run_checks_local_settings(tmp_path, monkeypatch, setting, value):
    monkeypatch.setenv(setting, value)
    credentials = Mock()
    monkeypatch.setattr(sheets, "sheet_credentials", credentials)
    path = tmp_path / "data.csv"
    path.write_text("RadarID\nA\n")
    assert pipeline.main(["sheets", "upload", str(path), "--create", "Test", "--dry-run"]) == 1
    credentials.assert_not_called()


def test_numeric_destination_ids_match_csv_text():
    call = existing(["RadarID"], ["RadarID", 123])
    report = sheets.sync(call, "Properties", ["RadarID"], {"123": ["123"]}, check=True)
    assert report["wouldUpdate"] == 1 and report["wouldInsert"] == 0


@pytest.mark.parametrize("ids", [[123, "123"], ["   "], [True]])
def test_invalid_destination_ids_block_writes(ids):
    call = existing(["RadarID"], ["RadarID", *ids])
    with pytest.raises(ValueError, match="RadarIDs"):
        sheets.sync(call, "Properties", ["RadarID"], {"123": ["123"]})
    assert all(req.args[0] == "GET" for req in call.call_args_list)


def test_missing_lock_support(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "fcntl", None)
    with pytest.raises(ValueError, match="WSL"), sheets.sync_lock():
        pytest.fail("Writer ran without locking")
