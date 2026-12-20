import json
from contextlib import nullcontext
from unittest.mock import Mock
from urllib.parse import parse_qs

import httpx
import pytest

import gis
import pipeline
import sheets


def parcel(apn="01234567", **overrides):
    return {"attributes": {"APN": apn, "HISTORICRESOURCE": "N", "ZONING": "R1-10",
                           "OVERLAY": None} | overrides}


def service(monkeypatch, *responses):
    seen = []
    queue = iter(responses)

    def send(client, request, **kwargs):
        assert request.url.host == "map.losaltosca.gov"
        assert "authorization" not in request.headers
        seen.append((request.url.path, parse_qs(request.content.decode())))
        return httpx.Response(200, request=request, json=next(queue))

    monkeypatch.setattr(httpx.Client, "send", send)
    return seen


def test_lookup(monkeypatch, capsys):
    seen = service(monkeypatch, {"features": [parcel(OVERLAY="R1-S")]})
    assert pipeline.main(["gis", "012-34-567"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["GISLookupAPN"] == "01234567"
    assert data["GISSingleStoryOverlay"] and data["GISEligible"]
    assert data["GISCoastalZone"] is False
    assert seen[0][1]["where"] == ["APN IN ('01234567')"]


def test_historic(monkeypatch):
    seen = service(monkeypatch, {"features": [parcel(HISTORICRESOURCE="Y")]},
                   {"features": [parcel() | {"geometry": {"rings": [[[1, 2]]]}}]},
                   {"features": [{"attributes": {"Designation2": "Landmark"}}]})
    result = gis.lookup(["01234567"])["01234567"]
    assert result.GISHistoricDesignation == "Landmark"
    assert result.GISEligible is False
    assert seen[-1][0].endswith("/59/query")
    assert seen[-1][1]["relationParam"] == ["T********"]


@pytest.mark.parametrize("features,status", [
    ([], "Not found"), ([parcel(), parcel()], "Ambiguous"),
    ([parcel(HISTORICRESOURCE=None)], "Incomplete"), ([parcel(ZONING="")], "Incomplete"),
    ([parcel(ZONING=" <Null> ")], "Incomplete")
])
def test_unknown_not_eligible(monkeypatch, features, status):
    service(monkeypatch, {"features": features})
    result = gis.lookup(["01234567"])["01234567"]
    assert result.GISEligible is None and result.GISLookupStatus == status


@pytest.mark.parametrize("payload", [
    {"error": {"message": "private"}}, {"features": [], "exceededTransferLimit": True},
    {"features": [parcel("98765432")]}, {"features": [{}]},
])
def test_fail_closed(monkeypatch, payload):
    service(monkeypatch, payload)
    with pytest.raises(ValueError):
        gis.lookup(["01234567"])


def test_invalid_cli():
    assert pipeline.main(["gis", "1' OR 1=1"]) == 1
    for flags in ([], ["--refresh", "12345678"], ["--all", "12345678"], ["--al"]):
        with pytest.raises(SystemExit):
            pipeline.main(["gis", *flags])


def fake_sheet(headers, rows):
    def call(method, suffix, **kwargs):
        if method == "POST":
            return {}
        if not suffix:
            return {"sheets": [{"properties": {"title": "Properties", "sheetId": 7,
                    "gridProperties": {"rowCount": 100, "columnCount": len(headers)}}}]}
        if suffix.startswith("/values/"):
            return {"values": [headers]}
        assert suffix == "/values:batchGet"
        columns = {sheets.column(i): k for i, k in enumerate(headers, 1)}
        def values(a1):
            span = a1.split("!")[1]
            if span == "1:1":
                return [headers]
            if span == "A:A":
                return [["RadarID"]] + [[row["RadarID"]] for row in rows]
            return [[row.get(columns[span.split("2:")[0]], "")] for row in rows]
        return {"valueRanges": [{"values": values(r)} for r in kwargs["params"]["ranges"]]}
    return Mock(side_effect=call)


ROW = {"RadarID": "P1", "APN": "012-34-567", "FIPS": "06085", "City": "Los Altos"}


@pytest.mark.parametrize("dry_run", [False, True])
def test_enrich_only_gis(monkeypatch, capsys, dry_run):
    headers = [*gis.INPUTS, "Notes"]
    call = fake_sheet(headers, [ROW, ROW | {"RadarID": "P2"}, ROW | {"RadarID": "P3", "City": "Elsewhere"},
                                ROW | {"RadarID": "P4", "FIPS": "01001"}, ROW | {"RadarID": "P5", "APN": ""}])
    monkeypatch.setattr(sheets, "existing_sheet", lambda tab: nullcontext((call, tab)))
    seen = service(monkeypatch, {"features": [parcel(ZONING="R3")]})
    flags = ["--dry-run"] if dry_run else []
    assert pipeline.main(["gis", "--all", "--tab", "Properties", *flags]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["skipped"] == {"invalidAPN": 1, "unsupportedLocation": 2}
    assert report["statuses"] == {"Matched": 2} and report["eligible"] == 0
    assert len(seen) == 1 and seen[0][1]["where"] == ["APN IN ('01234567')"]
    if dry_run:
        assert report["wouldUpdate"] == 2
        assert all(r.args[0] == "GET" for r in call.call_args_list)
    else:
        assert report["updated"] == 2 and not report["inserted"]
        payload = call.call_args.kwargs["json"]
        assert payload["valueInputOption"] == "RAW"
        added, first, second = payload["data"]
        assert first["range"].endswith("A2") and second["range"].endswith("A3")
        values = first["values"][0]
        assert values[:5] == [None] * 5
        result = dict(zip(added["values"][0], values[5:], strict=True))
        assert result["GISIsR1"] is False and result["GISZoningOverlay"] == ""


@pytest.mark.parametrize("eligible", [True, False])
def test_cache_refresh_and_apn_change(monkeypatch, eligible):
    row = ROW | {"GISSource": "Los Altos", "GISLookupStatus": "Matched", "GISLookupAPN": "01234567",
                 "GISEligible": eligible}
    call = fake_sheet([*gis.INPUTS, *gis.Result.model_fields], [row])
    assert gis.enrich(call, "Properties", dry_run=False, refresh=False)["updated"] == 0
    service(monkeypatch, {"features": []}, {"features": []})
    report = gis.enrich(call, "Properties", dry_run=False, refresh=True)
    assert report["needsReview"] == [{"APN": "01234567", "status": "Not found"}]
    row["APN"] = "98765432"
    assert gis.enrich(call, "Properties", dry_run=True, refresh=False)["wouldUpdate"] == 1


def test_missing_eligibility_and_stale_skipped_rows(monkeypatch):
    row = ROW | {"GISSource": "Los Altos", "GISLookupStatus": "Matched", "GISLookupAPN": "01234567"}
    call = fake_sheet([*gis.INPUTS, *gis.Result.model_fields], [
        row, row | {"RadarID": "P2", "APN": "", "GISEligible": True},
        row | {"RadarID": "P3", "City": "Elsewhere", "GISEligible": False},
    ])
    service(monkeypatch, {"features": [parcel()]})
    report = gis.enrich(call, "Properties", dry_run=True, refresh=False)
    assert report["wouldUpdate"] == 1
    assert report["staleRadarIDs"] == ["P2", "P3"]
    assert all(req.args[0] == "GET" for req in call.call_args_list)


def test_sheet_changed(monkeypatch):
    call = Mock()
    monkeypatch.setattr(gis, "read_rows", Mock(side_effect=[([], {"P1": ROW}), ([], {})]))
    service(monkeypatch, {"features": []})
    with pytest.raises(ValueError, match="changed"):
        gis.enrich(call, "Properties", dry_run=False, refresh=False)
    call.assert_not_called()


def test_create_empty(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sheets, "sheet_credentials", lambda settings: Mock())
    request = Mock(return_value={"spreadsheetId": "sheet-id"})
    monkeypatch.setattr(sheets, "sheet_session", lambda creds: nullcontext(request))
    assert pipeline.main(["sheets", "create", "Test", "--dry-run"]) == 0
    request.assert_not_called()
    capsys.readouterr()
    assert pipeline.main(["sheets", "create", "Test"]) == 0
    assert json.loads(capsys.readouterr().out)["url"].endswith("/sheet-id/edit")
    assert (tmp_path / ".env").read_text() == "GOOGLE_SPREADSHEET_ID=sheet-id\n"
    request.assert_called_once()
