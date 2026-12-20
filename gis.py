"""Screen Los Altos parcels with the city's public ArcGIS service."""

import json
import re
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

import sheets
from parcel import normalize_apn

SERVICE = "https://map.losaltosca.gov/arcgis/rest/services/Public/PublicGISLayers/MapServer"
SOURCE = "Los Altos"
INPUTS = ("RadarID", "APN", "FIPS", "City")


class Parcel(BaseModel):
    APN: str = Field(pattern=r"^[0-9]{8}$")
    ZONING: str | None
    HISTORICRESOURCE: Literal["Y", "N"] | None
    OVERLAY: str | None


class Result(BaseModel):
    GISLookupAPN: str
    GISLookupStatus: Literal["Matched", "Incomplete", "Not found", "Ambiguous"]
    GISSource: str = SOURCE
    GISZoning: str | None = None
    GISIsR1: bool | None = None
    GISHistoricResource: bool | None = None
    GISHistoricDesignation: str | None = None
    GISZoningOverlay: str | None = None
    GISSingleStoryOverlay: bool | None = None
    GISCoastalZone: bool | None = Field(None, description="California Coastal Zone, inferred from county coverage")
    GISEligible: bool | None = Field(None, description="R1 prefix, no historic resource and outside the Coastal Zone")
    GISLastUpdated: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))


def apn_key(value):
    key = normalize_apn(str(value).strip())
    if not re.fullmatch("[0-9]{8}", key):
        raise ValueError("Expected an eight-digit Los Altos APN with optional dashes.")
    return key


def query(client, layer, **params):
    response = client.post(f"{SERVICE}/{layer}/query", data={"f": "json", **params})
    response.raise_for_status()
    payload = response.json()
    if (not isinstance(payload, dict) or "error" in payload or payload.get("exceededTransferLimit")
            or not isinstance(payload.get("features"), list)
            or any(not isinstance(f, dict) or not isinstance(f.get("attributes"), dict)
                   for f in payload["features"])):
        raise ValueError(f"Los Altos GIS layer {layer} returned an error or incomplete response.")
    return payload["features"]


def designation(client, apn):
    parcels = query(client, 58, where=f"APN='{apn}'", outFields="APN", returnGeometry="true", outSR="2227")
    if len(parcels) != 1 or parcels[0]["attributes"].get("APN") != apn:
        return None
    geometry = parcels[0].get("geometry")
    if not isinstance(geometry, dict) or not geometry.get("rings"):
        return None
    # Require overlapping interiors. A neighboring parcel sharing an edge is insufficient.
    features = query(client, 59, geometry=json.dumps(geometry), geometryType="esriGeometryPolygon",
                     inSR="2227", spatialRel="esriSpatialRelRelation", relationParam="T********",
                     outFields="Designation2", returnGeometry="false")
    names = set()
    for feature in features:
        name = gis_text(feature["attributes"].get("Designation2"))
        if name:
            names.add(name)
    return ", ".join(sorted(names)) or None


def gis_text(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Unexpected text field from Los Altos GIS.")
    value = value.strip()
    return None if value.upper() in ("", "<NULL>") else value


def classify(client, apn, matches):
    if len(matches) != 1:
        return Result(GISLookupAPN=apn, GISLookupStatus="Ambiguous" if matches else "Not found")
    parcel = matches[0]
    zoning = gis_text(parcel.ZONING)
    if zoning:
        zoning = zoning.upper()
    overlay = gis_text(parcel.OVERLAY)
    historic = {"Y": True, "N": False}.get(parcel.HISTORICRESOURCE)
    r1 = zoning.startswith("R1") if zoning else None
    complete = r1 is not None and historic is not None
    # Santa Clara County is outside the California Coastal Commission's mapped counties.
    return Result(
        GISLookupAPN=apn, GISLookupStatus="Matched" if complete else "Incomplete",
        GISZoning=zoning, GISIsR1=r1, GISHistoricResource=historic,
        GISHistoricDesignation=designation(client, apn) if historic else None,
        GISZoningOverlay=overlay, GISSingleStoryOverlay=overlay == "R1-S",
        GISCoastalZone=False, GISEligible=(r1 and not historic) if complete else None,
    )


def lookup(apns):
    keys = list(dict.fromkeys(apn_key(value) for value in apns))
    results = {}
    with httpx.Client(timeout=30) as client:
        for start in range(0, len(keys), 100):
            batch = keys[start:start + 100]
            literals = ",".join(f"'{key}'" for key in batch)
            features = query(client, 58, where=f"APN IN ({literals})",
                             outFields="APN,ZONING,HISTORICRESOURCE,OVERLAY", returnGeometry="false")
            matches = defaultdict(list)
            for feature in features:
                parcel = Parcel.model_validate(feature["attributes"])
                if parcel.APN not in batch:
                    raise ValueError("Unexpected APN returned by Los Altos GIS.")
                matches[parcel.APN].append(parcel)
            for key in batch:
                results[key] = classify(client, key, matches[key])
    return results


def read_rows(call, title):
    """Read only the key, location and cache columns. Reject ambiguous destinations."""
    tab = "'" + title.replace("'", "''") + "'!"
    headers = (call("GET", "/values/" + quote(tab + "1:1", safe=""), params={"valueRenderOption": "FORMULA"})
               .get("values") or [[]])[0]
    if (not headers or headers[0] != "RadarID" or not all(headers)
            or len(set(headers)) != len(headers) or not set(INPUTS).issubset(headers)):
        raise ValueError("Use a detailed tab with unique headers starting with RadarID and including APN, FIPS and City.")
    cache = ("GISLookupAPN", "GISLookupStatus", "GISSource", "GISEligible")
    keys = list(INPUTS) + [k for k in cache if k in headers]
    columns = [sheets.column(headers.index(k) + 1) for k in keys]
    ranges = call("GET", "/values:batchGet", params={
        "ranges": [f"{tab}{c}2:{c}" for c in columns], "valueRenderOption": "FORMULA",
    })["valueRanges"]
    data = {key: r.get("values", []) for key, r in zip(keys, ranges, strict=True)}
    rows = {}
    for i in range(max(map(len, data.values()))):
        row = {k: str(v[i][0]) if i < len(v) and v[i] else "" for k, v in data.items()}
        rid = row["RadarID"]
        if not rid.strip() or rid in rows:
            raise ValueError("Destination has missing or duplicate RadarIDs.")
        rows[rid] = row
    return headers, rows


def enrich(call, title, *, dry_run, refresh):
    headers, rows = read_rows(call, title)
    pending = {}
    skipped = Counter()
    stale = []
    for rid, row in rows.items():
        if row["FIPS"].strip() != "06085" or row["City"].strip().upper() != "LOS ALTOS":
            skipped["unsupportedLocation"] += 1
            apn = None
        else:
            try:
                apn = apn_key(row["APN"])
            except ValueError:
                skipped["invalidAPN"] += 1
                apn = None
        if apn is None:
            if row.get("GISLookupStatus") or row.get("GISEligible"):
                stale.append(rid)
            continue
        if (not refresh and row.get("GISLookupStatus") == "Matched" and row.get("GISLookupAPN") == apn
                and row.get("GISEligible") in ("True", "False")
                and row.get("GISSource") == SOURCE and set(Result.model_fields).issubset(headers)):
            skipped["alreadyMatched"] += 1
            continue
        pending[rid] = apn

    results = lookup(pending.values()) if pending else {}
    report = {"tab": title, "dryRun": dry_run, "rows": len(rows), "uniqueAPNs": len(results),
              "skipped": dict(skipped), "statuses": dict(Counter(results[a].GISLookupStatus for a in pending.values())),
              "eligible": sum(results[a].GISEligible is True for a in pending.values())}
    report["needsReview"] = [
        {"APN": a, "status": r.GISLookupStatus} for a, r in results.items() if r.GISEligible is None
    ]
    if stale:
        report["warning"] = "Skipped rows have potentially stale GIS results. Review staleRadarIDs."
        report["staleRadarIDs"] = stale
    if not pending:
        return report | {"wouldUpdate" if dry_run else "updated": 0}
    if not dry_run and read_rows(call, title) != (headers, rows):
        raise ValueError("Sheet inputs changed during GIS lookup. Retry on a stable tab.")
    # Explicit blanks clear obsolete GIS results on refresh. Other columns stay untouched.
    changes = {rid: [v if v is not None else "" for v in results[a].model_dump().values()]
               for rid, a in pending.items()}
    return report | sheets.sync(call, title, list(Result.model_fields), changes, check=dry_run, update_only=True)


def run(args):
    if not args.all:
        key = apn_key(args.apn)
        return lookup([key])[key].model_dump()
    with nullcontext() if args.dry_run else sheets.sync_lock():
        with sheets.existing_sheet(args.tab) as (call, title):
            return enrich(call, title, dry_run=args.dry_run, refresh=args.refresh)
