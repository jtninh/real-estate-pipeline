import csv
import json

import httpx
import pytest

import pipeline
import radar


@pytest.fixture
def requests(monkeypatch):
    seen = []
    monkeypatch.setenv("PROPERTYRADAR_API_TOKEN", "fake-secret")

    def send(client, request, **kwargs):
        seen.append(request)
        assert request.headers["authorization"] == "Bearer fake-secret"
        if request.method == "GET":
            assert request.url.params["Purchase"] == "0"
            assert request.url.path == "/v1/properties/AB123"
            return httpx.Response(200, request=request, json={
                "resultCount": 0, "results": [{"RadarID": "AB123", "City": "Salem", "Beds": 3}]
            })
        assert request.method == "POST"
        assert str(request.url).split("?")[0] == radar.URL
        assert list(json.loads(request.content)) == ["Criteria"]
        return httpx.Response(200, request=request, json={
            "quantityFreeRemaining": 10000, "totalResultCount": 30, "resultCount": 1, "totalCost": "0.00",
            "results": [{"RadarID": "AB123", "City": "Portland",
                         "Address": "=example", "ZipFive": "01234", "APN": "001-025-09",
                         "FIPS": "06001", "Beds": 3, "Baths": "2.5", "AVM": 425000,
                         "AnnualTaxes": "3,500.00", "isListedForSale": 0,
                         "Transactions": [{"amount": 42}], "FutureField": {"key": "value"}}],
        })

    monkeypatch.setattr(httpx.Client, "send", send)
    return seen


def run_radar(args):
    return pipeline.main(["radar", *args])


def test_summary(requests, capsys):
    assert run_radar(["summary", "search.json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["totalResultCount"] == 30
    assert "results" not in summary
    assert requests[0].url.params["Purchase"] == "0"


@pytest.mark.parametrize("paid", [False, True])
def test_export(requests, tmp_path, paid):
    path = tmp_path / "output.csv"
    args = ["export", "search.json", "--output", str(path)]
    if paid:
        args.extend(["--details", "--auto"])
    assert run_radar(args) == 0
    params = requests[0].url.params
    assert params["Limit"] == "5" and params["Start"] == "0"
    assert params["Purchase"] == str(int(paid))
    assert params["Fields"] == (",".join(radar.DETAILS) if paid else "RadarID")
    with path.open() as stream:
        row, = csv.DictReader(stream)
    if paid:
        assert "All" in params["Fields"].split(",")
        assert set(radar.CORE_COLUMNS) <= set(row)
        assert json.loads(row["Transactions"]) == [{"amount": 42}]
        assert json.loads(row["FutureField"]) == {"key": "value"}
        raw = path.with_suffix(".raw.jsonl")
        assert json.loads(raw.read_text())["results"][0]["APN"] == "001-025-09"
        assert json.loads(raw.read_text())["results"][0]["Address"] == "=example"
        rebuilt = tmp_path / "rebuilt.csv"
        assert run_radar(["rebuild", str(raw), "--output", str(rebuilt)]) == 0
        assert path.read_bytes() == rebuilt.read_bytes()
        assert list(row)[:3] == ["RadarID", "APN", "FIPS"]
        assert row["APN"] == "00102509" and row["FIPS"] == "06001"
        assert row["AnnualTaxes"] == "3,500.00" and row["AVM"] == "425000"
        assert row["Beds"] == "3" and row["Baths"] == "2.5"
        assert row["isListedForSale"] == "0" and row["Owner2"] == ""
        assert row["ZipFive"] == "01234" and row["Address"] == "'=example"
    else:
        assert row["City"] == "Salem" and row["RadarID"] == "AB123"
        assert row["AVM"] == "" and row["Beds"] == "3.0"
        assert list(row) == list(radar.PropertyPreview.model_fields)
    assert run_radar(args) == 1
    assert len(requests) == (1 if paid else 2)


def test_invalid_limit(requests, tmp_path):
    path = tmp_path / "invalid.json"
    path.write_text('{"Criteria":[{"name":"Pool","value":[1]}],"limit":101}')
    assert run_radar(["summary", str(path)]) == 1
    assert not requests


def test_auth_failure(requests, tmp_path, monkeypatch, capsys):
    def denied(client, request, **kwargs):
        return httpx.Response(401, request=request, text="fake-secret")

    monkeypatch.setattr(httpx.Client, "send", denied)
    output = tmp_path / "failed.csv"
    assert run_radar(["export", "search.json", "--output", str(output)]) == 1
    message = capsys.readouterr().err
    assert "401" in message and "fake-secret" not in message
    assert not output.exists()


def test_lists(requests, monkeypatch, capsys):
    def lists(client, request, **kwargs):
        assert request.method == "GET"
        assert str(request.url) == "https://api.propertyradar.com/v1/lists"
        return httpx.Response(200, request=request, json={"results": [
            {"ListName": "Homes", "ListID": 123, "TotalCount": "42"}
        ]})

    monkeypatch.setattr(httpx.Client, "send", lists)
    assert run_radar(["lists"]) == 0
    assert json.loads(capsys.readouterr().out)["results"][0]["ListID"] == 123


def test_saved_list(requests, tmp_path):
    path = tmp_path / "list.json"
    criteria = [{"name": "InList", "value": [0]}]
    path.write_text(json.dumps({"Criteria": criteria}))
    assert run_radar(["summary", str(path)]) == 1
    assert not requests
    criteria[0]["value"] = [123]
    path.write_text(json.dumps({"Criteria": criteria}))
    assert run_radar(["summary", str(path)]) == 0
    assert json.loads(requests[0].content) == {"Criteria": criteria}
    assert requests[0].url.params["Purchase"] == "0"


@pytest.mark.parametrize("terminal", [True, False])
def test_json_format(terminal, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(radar.sys.stdout, "isatty", lambda: terminal)
    monkeypatch.setattr(radar.sys.stderr, "isatty", lambda: terminal)
    assert run_radar(["validate", "search.json"]) == 0
    assert run_radar(["validate", str(tmp_path / "missing.json")]) == 1
    captured = capsys.readouterr()
    for message in (captured.out, captured.err):
        assert message == json.dumps(json.loads(message), indent=2 if terminal else None) + "\n"


def test_summary_numeric_list_id(requests):
    assert run_radar(["summary", "123456"]) == 0
    request, = requests
    assert json.loads(request.content) == {"Criteria": [{"name": "InList", "value": [123456]}]}
    assert request.url.params["Purchase"] == "0"
    assert request.url.params["Limit"] == "5"


def test_preview_placeholder(requests):
    assert run_radar(["summary", "0"]) == 1
    assert not requests


@pytest.mark.parametrize("count", [0, 2, 5])
def test_preview_list_properties(monkeypatch, capsys, count):
    calls = []
    ids = [f"R{i}" for i in range(count)]

    def send(client, request, **kwargs):
        calls.append(request)
        assert request.url.params["Purchase"] == "0"
        if request.method == "POST":
            assert json.loads(request.content)["Criteria"] == [{"name": "InList", "value": [123]}]
            assert request.url.params["Fields"] == "RadarID"
            assert request.url.params["Limit"] == "5"
            data = {"totalResultCount": count, "results": [{"RadarID": i} for i in ids]}
        else:
            assert request.method == "GET"
            assert "Beds" in request.url.params["Fields"]
            rid = ids[len(calls) - 2]
            assert request.url.path == f"/v1/properties/{rid}"
            data = {"results": [{"RadarID": rid, "Beds": 3, "City": "Salem"}]}
        return httpx.Response(200, request=request, json=data)

    monkeypatch.setenv("PROPERTYRADAR_API_TOKEN", "fake-secret")
    monkeypatch.setattr(httpx.Client, "send", send)
    assert run_radar(["preview", "123"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["resultCount"] == count
    assert result["results"] == [{"RadarID": i, "Beds": 3, "City": "Salem"} for i in ids]
    assert len(calls) == 1 + count


@pytest.mark.parametrize("paid", [False, True])
def test_export_radar_id(requests, tmp_path, paid, capsys):
    args = ["export", "AB123", "--output", str(tmp_path / "out.csv")]
    assert run_radar(args + (["--details", "--auto"] if paid else [])) == 0
    request, = requests
    summary = json.loads(capsys.readouterr().out)
    assert summary["rows"] == 1 and "resultCount" not in summary
    if paid:
        assert request.url.params["Limit"] == "1"
        assert json.loads(request.content)["Criteria"] == [{"name": "RadarID", "value": ["AB123"]}]
    else:
        assert request.method == "GET" and summary["mode"] == "preview"
    assert request.url.params["Purchase"] == str(int(paid))


@pytest.mark.parametrize("answer", ["y\n", "YES\n", "n\n", "\n", ""])
def test_details_confirmation(requests, tmp_path, monkeypatch, capsys, answer):
    import io
    stdin = io.StringIO(answer)
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr(radar.sys, "stdin", stdin)
    path = tmp_path / "details.csv"
    code = run_radar(["export", "AB123", "--details", "--output", str(path)])
    confirmed = answer.strip().lower() in {"y", "yes"}
    assert code == (0 if confirmed else 1)
    assert path.exists() == confirmed
    assert [r.url.params["Purchase"] for r in requests] == (["0", "1"] if confirmed else ["0"])
    prompt = capsys.readouterr().err
    assert "Available credits: 10,000" in prompt
    assert "Estimated remaining: 9,999" in prompt
    assert "Continue? [y/N]" in prompt


def test_auto_requires_details(requests, tmp_path):
    with pytest.raises(SystemExit) as exc:
        run_radar(["export", "AB123", "--auto", "--output", str(tmp_path / "out.csv")])
    assert exc.value.code == 2
    assert not requests


def test_details_noninteractive(requests, tmp_path, monkeypatch):
    monkeypatch.setattr(radar.sys.stdin, "isatty", lambda: False)
    output = tmp_path / "out.csv"
    assert run_radar(["export", "AB123", "--details", "--output", str(output)]) == 1
    assert not requests and not output.exists()


@pytest.mark.parametrize("source,flags", [("123", []), ("AB123", ["--all"]), ("0", ["--all"])])
def test_require_explicit_list_scope(requests, tmp_path, source, flags):
    assert run_radar(["export", source, "--output", str(tmp_path / "out.csv"), *flags]) == 1
    assert not requests


@pytest.mark.parametrize("scenario", ["free", "paid", "cancel", "partial", "rejected", "duplicate", "empty"])
def test_all_pages(requests, monkeypatch, tmp_path, capsys, scenario):
    import io
    ids = [] if scenario == "empty" else [f"R{i}" for i in range(103)]
    paid_batches = []
    offsets = []

    def send(client, request, **kwargs):
        params = request.url.params
        if request.method == "GET":
            assert params["Purchase"] == "0"
            return httpx.Response(200, request=request, json={"results": [
                {"RadarID": request.url.path.split("/")[-1], "City": "Salem"}
            ]})
        criterion, = json.loads(request.content)["Criteria"]
        if params["Purchase"] == "1":
            assert params["Fields"].split(",") == list(radar.DETAILS)
            assert "APN" in params["Fields"].split(",")
            assert criterion["name"] == "RadarID"
            rows = criterion["value"]
            paid_batches.append(rows)
            assert int(params["Limit"]) == len(rows)
            assert params["Start"] == "0"
            if scenario == "rejected" and len(paid_batches) == 2:
                rows = ["UNEXPECTED"]
            if scenario == "partial" and len(paid_batches) == 2:
                return httpx.Response(500, request=request)
        else:
            assert criterion == {"name": "InList", "value": [123]}
            rows = []
            if params["Fields"] == "RadarID":
                start = int(params["Start"])
                offsets.append(start)
                rows = ids[start:start + int(params["Limit"])]
                if scenario == "duplicate" and start:
                    rows = ids[:3]
        return httpx.Response(200, request=request, json={
            "totalResultCount": len(ids), "quantityFreeRemaining": 10000,
            "results": [{"RadarID": rid, **({"LateField": "last"} if rid == "R102" else {})}
                        for rid in rows],
        })

    monkeypatch.setattr(httpx.Client, "send", send)
    stdin = io.StringIO("n\n" if scenario == "cancel" else "y\n")
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr(radar.sys, "stdin", stdin)
    output = tmp_path / "all.csv"
    args = ["export", "123", "--all", "--output", str(output)]
    if scenario not in ("free", "empty"):
        args.append("--details")
    code = run_radar(args)
    assert offsets == ([0, 100] if ids else [0])
    assert code == int(scenario in ("partial", "rejected", "duplicate", "cancel"))
    assert paid_batches == ([ids[:100], ids[100:]] if scenario in ("paid", "partial", "rejected") else [])
    if scenario == "paid":
        assert "Estimated remaining: 9,897" in capsys.readouterr().err
    if scenario == "rejected":
        assert "UNEXPECTED" in output.with_suffix(".raw.jsonl").read_text()
    if scenario in ("duplicate", "cancel"):
        assert not output.exists()
    else:
        with output.open() as stream:
            records = list(csv.DictReader(stream))
            assert [r["RadarID"] for r in records] == (ids[:100] if scenario in ("partial", "rejected") else ids)
            if scenario == "paid":
                assert all(row["APN"] == "" for row in records)
                assert records[-1]["LateField"] == "last" and records[0]["LateField"] == ""
                assert len(output.with_suffix(".raw.jsonl").read_text().splitlines()) == 2
            if scenario == "free":
                assert all(row["City"] == "Salem" for row in records)


def test_reserved_archive_blocks_charge(requests, tmp_path):
    path = tmp_path / "out.csv"
    raw = path.with_suffix(".raw.jsonl")
    raw.write_text("existing")
    assert run_radar(["export", "AB123", "--details", "--auto", "--output", str(path)]) == 1
    assert not requests and not path.exists() and raw.read_text() == "existing"


def test_rebuild_without_credentials(requests, tmp_path, monkeypatch):
    monkeypatch.delenv("PROPERTYRADAR_API_TOKEN")
    monkeypatch.chdir(tmp_path)
    raw = tmp_path / "saved.raw.jsonl"
    raw.write_text(json.dumps({"results": [{"RadarID": "A", "APN": "001", "New": "=abc"}]}))
    assert run_radar(["rebuild", str(raw), "--output", "new.csv"]) == 0
    with open("new.csv") as stream:
        row, = csv.DictReader(stream)
    assert not requests and row["APN"] == "001" and row["New"] == "'=abc"


def test_invalid_archive(requests, tmp_path):
    archive = tmp_path / "bad.raw.jsonl"
    archive.write_text('{"results":[null]}')
    path = tmp_path / "bad.csv"
    assert run_radar(["rebuild", str(archive), "--output", str(path)]) == 1
    assert not path.exists() and not requests


@pytest.mark.parametrize("paid", [False, True])
def test_sheets_default(requests, monkeypatch, tmp_path, paid):
    import sheets
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    calls = []

    def send(headers, rows, **options):
        if not options.get("preflight"):
            calls.append((headers, rows, options))
        return {"tab": options["tab"]}

    monkeypatch.setattr(sheets, "send_rows", send)
    flags = ["--details", "--auto"] if paid else []
    assert run_radar(["sheets", "AB123", "--tab", "Test", *flags]) == 0
    (headers, rows, opts), = calls
    assert opts["apply"] and opts["tab"] == "Test"
    record = dict(zip(headers, rows["AB123"]))
    assert record["City"] == ("Portland" if paid else "Salem")
    if paid:
        assert record["APN"] == "00102509" and json.loads(record["FutureField"]) == {"key": "value"}
        assert record["Address"] == "=example"
    assert not list(work.iterdir())



@pytest.mark.parametrize("paid", [False, True])
def test_sheets_via_file(requests, monkeypatch, tmp_path, paid):
    import sheets
    from unittest.mock import Mock
    upload = Mock(return_value={"inserted": 1})
    monkeypatch.setattr(sheets, "export_sheet", upload)
    monkeypatch.setattr(sheets, "send_rows", Mock())
    path = tmp_path / "export.csv"
    flags = ["--details", "--auto"] if paid else []
    assert run_radar(["sheets", "AB123", "--output-file", str(path), *flags]) == 0
    upload.assert_called_once()
    assert upload.call_args.args == (path, True, None)
    assert path.exists() and path.with_suffix(".raw.jsonl").exists() == paid


@pytest.mark.parametrize("paid", [False, True])
def test_sheets_dry_run(requests, tmp_path, monkeypatch, capsys, paid):
    import sheets
    from unittest.mock import Mock
    send = Mock(return_value={"dryRun": True, "wouldInsert": 1})
    monkeypatch.setattr(sheets, "send_rows", send)
    flags = ["--details", "--auto"] if paid else []
    assert run_radar(["sheets", "AB123", "--dry-run", "--output-file",
                       str(tmp_path / "out.csv"), *flags]) == 0
    assert all(r.url.params["Purchase"] == "0" for r in requests)
    assert not list(tmp_path.iterdir())
    assert send.call_args.kwargs["check"] and not send.call_args.kwargs["apply"]
    result = json.loads(capsys.readouterr().out)
    assert result["estimatedCredits"] == int(paid)
    if paid:
        assert result["estimatedRemaining"] == 9999


@pytest.mark.parametrize("flag", ["--apply", "--check"])
def test_old_flags_rejected_before_sync(requests, flag):
    with pytest.raises(SystemExit):
        run_radar(["sheets", "AB123", flag])
    assert not requests


def test_sheets_preflight_failure(requests, monkeypatch):
    import sheets
    from unittest.mock import Mock
    monkeypatch.setattr(sheets, "send_rows", Mock(side_effect=ValueError("No permission")))
    assert run_radar(["sheets", "AB123", "--details", "--auto"]) == 1
    assert [req.url.params["Purchase"] for req in requests] == ["0"]


def test_failed_sync_keeps_csv_for_retry(requests, monkeypatch, tmp_path, capsys):
    import sheets
    from unittest.mock import Mock
    monkeypatch.setattr(sheets, "export_sheet", Mock(side_effect=ValueError("offline")))
    path = tmp_path / "retry.csv"
    assert run_radar(["sheets", "AB123", "--output-file", str(path)]) == 1
    assert json.loads(capsys.readouterr().err)["savedCsv"] == str(path)
    assert path.exists()


def test_csv_headers_and_values_are_safe(tmp_path):
    archive = tmp_path / "data.raw.jsonl"
    output = tmp_path / "data.csv"
    archive.write_text(json.dumps({"results": [
        {"RadarID": "P1", "=name": "\ufeff\t+foo", "Address": "＠name"}
    ]}))
    assert run_radar(["rebuild", str(archive), "--output", str(output)]) == 0
    with output.open() as stream:
        record, = csv.DictReader(stream)
    assert record["'=name"].startswith("'")
    assert record["Address"] == "'＠name"


def test_preview_rejects_malformed_reply(requests, monkeypatch, tmp_path, capsys):
    def malformed(client, request, **kwargs):
        return httpx.Response(200, request=request, json={"results": [None]})
    monkeypatch.setattr(httpx.Client, "send", malformed)
    path = tmp_path / "preview.csv"
    assert run_radar(["export", "P1", "--output", str(path)]) == 1
    assert not path.exists()
    assert "expected preview" in capsys.readouterr().err


def test_wrong_property_stops_before_purchase(requests):
    assert run_radar(["sheets", "DIFFERENT", "--details", "--auto"]) == 1
    assert [req.url.params["Purchase"] for req in requests] == ["0"]


def test_rejected_first_purchase_only_keeps_raw(requests, tmp_path, capsys):
    output = tmp_path / "wrong.csv"
    assert run_radar(["export", "OTHER", "--details", "--auto", "--output", str(output)]) == 1
    error = json.loads(capsys.readouterr().err)
    assert not output.exists() and "partialOutput" not in error
    assert error["rawOutput"] == str(output.with_suffix(".raw.jsonl"))
    assert output.with_suffix(".raw.jsonl").exists()


@pytest.mark.parametrize("save", [False, True])
def test_paid_upload_failure(requests, monkeypatch, tmp_path, capsys, save):
    import sheets
    monkeypatch.chdir(tmp_path)
    uploads = []

    def send(headers, rows, **options):
        if options.get("preflight"):
            return {}
        uploads.append(dict(zip(headers, rows["AB123"])))
        if len(uploads) == 1:
            raise ValueError("offline")
        return {"updated": 1}

    monkeypatch.setattr(sheets, "send_rows", send)
    flags = ["--output-file", "retry.csv"] if save else []
    assert run_radar(["sheets", "AB123", "--details", "--auto", *flags]) == 1
    error = json.loads(capsys.readouterr().err)
    assert error["error"] == "offline"
    assert uploads[0]["Address"] == "=example"
    if not save:
        assert "Retrying may spend credits" in error["warning"]
        assert "savedCsv" not in error and "rawOutput" not in error
        assert not list(tmp_path.glob("*.csv")) and not list(tmp_path.glob("*.jsonl"))
        assert [r.url.params["Purchase"] for r in requests] == ["0", "1"]
        return
    for key in ("savedCsv", "rawOutput"):
        assert (tmp_path / error[key]).stat().st_mode & 0o777 == 0o600
    assert "'=example" in (tmp_path / error["savedCsv"]).read_text()
    assert (tmp_path / error["rawOutput"]).exists()
    assert pipeline.main(["sheets", "upload", error["savedCsv"]]) == 0
    assert uploads[0] == uploads[1]
    assert [r.url.params["Purchase"] for r in requests] == ["0", "1"]


@pytest.mark.parametrize("value", ["-122.5", "+15551234567", "'+literal", "''", "  @name", "normal"])
def test_csv_roundtrip(value):
    from parcel import unescape_csv
    assert unescape_csv(radar.csv_cell(value)) == value


def test_interrupted_export_closes_files_before_cleanup(requests, tmp_path, monkeypatch, capsys):
    streams = {}
    create = radar.private_output
    unlink = radar.Path.unlink

    def track(path):
        streams[path] = create(path)
        return streams[path]

    def check_closed(path, **kwargs):
        if path in streams:
            assert streams[path].closed
        return unlink(path, **kwargs)

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(radar, "private_output", track)
    monkeypatch.setattr(radar.Path, "unlink", check_closed)
    monkeypatch.setattr(httpx.Client, "send", interrupt)
    path = tmp_path / "out.csv"
    assert run_radar(["export", "AB123", "--output", str(path), "--details", "--auto"]) == 1
    error = json.loads(capsys.readouterr().err)
    assert "Interrupted" in error["error"] and "rawOutput" not in error
    assert len(streams) == 2 and not any(p.exists() for p in streams)
