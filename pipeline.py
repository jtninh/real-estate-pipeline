"""Collect property records, enrich parcels and manage Google Sheets."""

import argparse
import csv
import json
import sys
from contextlib import nullcontext
from pathlib import Path

import httpx
from pydantic import ValidationError

import gis
import radar
import sheets


def manage_sheets(args):
    if args.command == "login":
        return sheets.login(args.client_file)
    with nullcontext() if args.dry_run else sheets.sync_lock():
        if args.command == "create":
            return sheets.send_rows([], {}, source=None, apply=not args.dry_run,
                                    create=args.title, tab=args.tab)
        return sheets.export_sheet(
            args.file, not args.dry_run, args.create, tab=args.tab,
            check=args.dry_run and args.create is None,
            export_headers=(radar.CORE_COLUMNS, tuple(radar.PropertyPreview.model_fields)),
        )


def print_json(payload, stream):
    print(json.dumps(payload, indent=2 if stream.isatty() else None), file=stream)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="./pipeline", description=__doc__, allow_abbrev=False)
    groups = parser.add_subparsers(dest="group", required=True)
    source = groups.add_parser("radar", help="Search and export from PropertyRadar")
    source.set_defaults(handler=radar.run)
    radar.add_commands(source)

    enrich = groups.add_parser("gis", help="Look up Los Altos parcels or enrich a Sheets tab",
                               allow_abbrev=False)
    enrich.set_defaults(handler=gis.run)
    target = enrich.add_mutually_exclusive_group(required=True)
    target.add_argument("apn", nargs="?", metavar="APN", help="Print one Los Altos lookup without Sheets")
    target.add_argument("--all", action="store_true", help="Enrich existing Google Sheets rows")
    enrich.add_argument("--tab", help="Override the configured tab for --all")
    enrich.add_argument("--refresh", action="store_true", help="Include previously matched rows")
    enrich.add_argument("--dry-run", action="store_true", help="Look up parcels without writing to Sheets")

    google = groups.add_parser("sheets", help="Manage Google Sheets independently of PropertyRadar")
    google.set_defaults(handler=manage_sheets)
    actions = google.add_subparsers(dest="command", required=True)
    login = actions.add_parser("login", help="Authorize Google Sheets in your browser")
    login.add_argument("client_file", type=Path, help="Downloaded Google Desktop OAuth client JSON")
    create = actions.add_parser("create", help="Create an empty spreadsheet and save its ID", allow_abbrev=False)
    create.add_argument("title")
    upload = actions.add_parser("upload", help="Sync a saved CSV by RadarID", allow_abbrev=False)
    upload.add_argument("file", type=Path)
    upload.add_argument("--create", metavar="TITLE", help="Create a spreadsheet and save its ID")
    for action in (create, upload):
        action.add_argument("--tab", help="Override the configured tab")
        action.add_argument("--dry-run", action="store_true", help="Validate without writing")
    provider = "PropertyRadar"
    args = parser.parse_args(argv)
    if args.group == "radar" and args.command in ("export", "sheets") and args.auto and not args.details:
        parser.error("--auto requires --details")
    if args.group == "gis":
        provider = "Los Altos GIS"
        if not args.all and (args.refresh or args.tab is not None):
            parser.error("--refresh and --tab require --all")
    try:
        print_json(args.handler(args), sys.stdout)
        return 0
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False, include_context=False)
    except httpx.HTTPStatusError as exc:
        error = f"{provider} HTTP {exc.response.status_code}"
    except httpx.HTTPError:
        error = f"{provider} connection failed or timed out."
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
        failure["warning"] = "Retry ./pipeline sheets upload with the saved CSV and the same tab to avoid another PropertyRadar request."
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
