#!/usr/bin/env python3
"""Resumable second-stage M3 acquisition for PE InSAR City Twin (WSL/Linux).

Consumes the already verified, immutable county/HydroBASINS inputs and derives
three county-specific processing extents (county + all selected level-12
upstream HydroBASINS + 2 km buffer). Downloads only intersecting Copernicus
GLO-30 1-degree tiles and ESA WorldCover 2021 v200 3-degree tiles, SoilGrids
WCS subsets, and CHIRPS v3 monthly final rainfall (1981.01--2026.10) cropped to
the combined M3 processing extent.

CHIRPS v3 is retrieved from the BaobabTech data-geo mirror of the CHC global
monthly COGs (a third-party mirror, not a CHC service), by HTTP range reads of
the remote COG (GDAL /vsicurl/): only the source tiles that intersect the M3
extent are transferred, never the complete global files. See
dev/scripts/README-m3-environmental.md for retrieval, checksum semantics and
resume.

Original inputs are never changed. Downloads use .part files, HTTP Range resume,
retries/backoff, atomic rename, GDAL validation, SHA-256, atomic manifest updates,
and a process lock. No synthetic substitution and no fallback to GLO-90.
"""
from __future__ import annotations
import argparse
import datetime as dt
import email.utils
import hashlib
import json
import logging
import math
import os
import random
import shutil
import socket
import subprocess  # nosec B404  # runs only the GDAL tools gdalinfo / gdal_translate, as argument lists without a shell
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import fcntl
except ImportError:
    fcntl = None

USER_AGENT = "PE-M3-Environmental-Acquirer/1.0 (+WSL resumable download)"
# CHIRPS v3 retrieval: the CHC endpoint (data.chc.ucsb.edu) times out from the acquisition host, so the
# monthly global COGs are read from the BaobabTech data-geo mirror. The mirror is NOT a CHC service and
# not endorsed by CHC; its manifest names the original CHC URL of every file, recorded per month.
CHIRPS_MIRROR_BASE = "https://data-geo.baobabtech.app/chirps/v3.0/monthly/"
CHIRPS_MIRROR_MANIFEST_URL = CHIRPS_MIRROR_BASE + "manifest.json"
CHIRPS_RETRIEVAL_PROVIDER = ("BaobabTech data-geo mirror (third-party mirror of the CHC CHIRPS v3 monthly COGs; "
                             "not a Climate Hazards Center service and not endorsed by CHC)")
CHIRPS_UPSTREAM_DATASET = "CHIRPS v3.0 monthly final product (global, 0.05 degree, mm per month)"
CHIRPS_UPSTREAM_PROVIDER = "Climate Hazards Center (CHC), University of California, Santa Barbara"
CHIRPS_DATASET_ID = "chirps_v3_monthly_m3_extent"
CHIRPS_OUTPUT_DIR = Path("rainfall") / "chirps_v3" / "monthly_m3_extent"
CHIRPS_NODATA = -9999.0
CHIRPS_SOURCE_HASH_STATUS = ("MIRROR_PUBLISHED_NOT_LOCALLY_VERIFIED: only the COG windows covering the M3 extent "
                             "were read by HTTP range requests; the complete source file was not downloaded and "
                             "its SHA-256 was not recomputed locally")
COPERNICUS_BASE = "https://copernicus-dem-30m.s3.amazonaws.com"
WORLDCOVER_BASE = "https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map"
SOIL_WCS_BASE = "https://maps.isric.org/mapserv"
CHIRPS_START = (1981, 1)
CHIRPS_END = (2026, 10)  # latest final monthly file listed by CHC on 2026-11-24
COUNTIES = ("Nairobi", "Mombasa", "Nakuru")
PROPERTIES = ("clay", "sand", "silt", "soc", "phh2o", "bdod", "cec")
DEPTHS = ("0-5cm", "5-15cm", "15-30cm", "30-60cm", "60-100cm", "100-200cm")
STATISTICS = ("mean", "uncertainty")

class AcquisitionError(RuntimeError):
    pass


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def human(n: Optional[int]) -> str:
    if n is None:
        return "unknown"
    x = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if x < 1024 or unit == "TiB":
            return f"{x:.1f} {unit}"
        x /= 1024
    return str(n)


def req(url: str, method: str = "GET", headers: Optional[dict] = None):
    h = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if headers:
        h.update(headers)
    return urllib.request.Request(url, headers=h, method=method)


def backoff(attempt: int, retry_after: Optional[str] = None) -> float:
    if retry_after:
        try:
            return min(max(float(retry_after), 1.0), 120.0)
        except ValueError:
            try:
                when = email.utils.parsedate_to_datetime(retry_after)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=dt.timezone.utc)
                return min(max((when - dt.datetime.now(dt.timezone.utc)).total_seconds(), 1.0), 120.0)
            except Exception:
                pass  # nosec B110  # a Retry-After header that is neither a number nor a date is ignored; the computed backoff of the next line applies
    return min(2 ** attempt + random.random() * 2, 90.0)  # nosec B311  # jitter of a retry delay, not a secret or an identifier


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_manifest(path: Path, root: Path) -> dict:
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("schema_version") != 1:
            raise AcquisitionError(f"Unsupported manifest schema: {path}")
        data.setdefault("datasets", {})
        data.setdefault("files", {})
        return data
    return {
        "schema_version": 1,
        "project": "PE InSAR City Digital Twin — M3 source inputs",
        "data_root": str(root),
        "created_utc": utc_now(),
        "policy": {
            "original_inputs_are_immutable": True,
            "shared_by_both_on_frontier_trajectories": True,
            "no_synthetic_substitution": True,
            "sha256_is_local_integrity_record_not_provider_signature": True,
        },
        "datasets": {},
        "files": {},
    }


def save_manifest(path: Path, manifest: dict) -> None:
    manifest["updated_utc"] = utc_now()
    atomic_json(path, manifest)


def add_record(manifest: dict, root: Path, path: Path, url: str,
               dataset_id: str, version: str, validation: str) -> None:
    rel = path.relative_to(root).as_posix()
    manifest.setdefault("files", {})[rel] = {
        "dataset_id": dataset_id,
        "source_url": url,
        "source_version": version,
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
        "verified_utc": utc_now(),
        "validation": validation,
        "immutable_original": True,
    }
    entry = manifest.setdefault("datasets", {}).setdefault(dataset_id, {})
    if not isinstance(entry, dict):
        raise AcquisitionError(f"Manifest dataset record is not an object: {dataset_id}")
    items = entry.setdefault("items", [])
    if not isinstance(items, list):
        raise AcquisitionError(f"Manifest items is not a list: {dataset_id}")
    if rel not in items:
        items.append(rel)


_TOOLS: Dict[str, str] = {}


def tool_path(name: str) -> str:
    """Absolute path of a GDAL command-line tool, resolved once through PATH; AcquisitionError when it is missing."""
    if name not in _TOOLS:
        found = shutil.which(name)
        if not found:
            raise AcquisitionError(f"{name} was not found on PATH (the GDAL command-line tools are required)")
        _TOOLS[name] = found
    return _TOOLS[name]


def gdal_validate(path: Path) -> str:
    result = subprocess.run(  # nosec B603  # gdalinfo by its absolute path (tool_path), argument list without a shell; the argument is a local file path of this script
        [tool_path("gdalinfo"), "-json", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        timeout=90,
    )
    if result.returncode != 0:
        raise AcquisitionError(
            f"GDAL rejected {path.name}: {result.stderr[-1200:]}"
        )
    try:
        info = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise AcquisitionError(f"Invalid gdalinfo JSON for {path.name}") from exc
    size = info.get("size")
    if not size or len(size) != 2 or min(size) <= 0:
        raise AcquisitionError(f"Invalid raster dimensions: {path.name}")
    if not info.get("coordinateSystem"):
        raise AcquisitionError(f"Raster CRS is missing: {path.name}")
    return f"GDAL open passed; size={size}; CRS present"


def probe_head(url: str, timeout: int = 15) -> Optional[bool]:
    """True exists, False 404/403, None when provider/network cannot confirm."""
    try:
        with urllib.request.urlopen(req(url, "HEAD"), timeout=timeout) as r:  # nosec B310  # callers (main) pass only https URLs built from the constants COPERNICUS_BASE / WORLDCOVER_BASE and computed tile names
            return 200 <= r.status < 300
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404, 410):
            return False
        return None
    except Exception:
        return None


def download(url: str, target: Path, root: Path, manifest: dict,
             manifest_path: Path, dataset_id: str, version: str,
             timeout: int = 60, retries: int = 6, min_bytes: int = 1024,
             rate_delay: float = 0.0) -> bool:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")

    if target.exists():
        try:
            validation = gdal_validate(target)
            expected = manifest.get("files", {}).get(target.relative_to(root).as_posix(), {}).get("sha256")
            digest = sha256(target)
            if expected and digest != expected:
                raise AcquisitionError(f"Existing file checksum differs from manifest: {target}")
            add_record(manifest, root, target, url, dataset_id, version, validation)
            save_manifest(manifest_path, manifest)
            logging.info("Verified existing raster; skipping: %s (%s)", target.name, human(target.stat().st_size))
            return True
        except Exception as exc:
            logging.error("Existing raster failed validation; preserving as .invalid: %s", exc)
            invalid = target.with_name(target.name + f".invalid-{int(time.time())}")
            os.replace(target, invalid)

    last_error = None
    for attempt in range(1, retries + 1):
        offset = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        try:
            with urllib.request.urlopen(req(url, headers=headers), timeout=timeout) as response:  # nosec B310  # callers (main) pass only https URLs built from the constants COPERNICUS_BASE / WORLDCOVER_BASE / SOIL_WCS_BASE and computed tile names or WCS parameters
                status = getattr(response, "status", response.getcode())
                if offset and status == 206:
                    content_range = response.headers.get("Content-Range", "")
                    if not content_range.startswith(f"bytes {offset}-"):
                        logging.warning("Inconsistent Content-Range; discarding partial and restarting %s", target.name)
                        response.close()
                        try:
                            part.unlink()
                        except FileNotFoundError:
                            pass
                        raise AcquisitionError(
                            f"Server returned an inconsistent Content-Range for {target.name}: {content_range!r}"
                        )
                    mode = "ab"
                else:
                    if offset:
                        logging.info("Server did not honour Range; restarting %s", target.name)
                    offset = 0
                    mode = "wb"
                response_length = response.headers.get("Content-Length")
                expected_total = None
                if response_length and response_length.isdigit():
                    expected_total = (offset if status == 206 else 0) + int(response_length)
                with part.open(mode) as out:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())

            if expected_total is not None and part.stat().st_size != expected_total:
                raise AcquisitionError(
                    f"Length mismatch for {target.name}: expected {expected_total}, got {part.stat().st_size}; partial retained"
                )
            if not part.exists() or part.stat().st_size < min_bytes:
                raise AcquisitionError(f"Response too small for {target.name}: {human(part.stat().st_size if part.exists() else 0)}")
            validation = gdal_validate(part)
            os.replace(part, target)
            os.chmod(target, 0o444)
            add_record(manifest, root, target, url, dataset_id, version, validation)
            save_manifest(manifest_path, manifest)
            logging.info("VERIFIED %s (%s) SHA-256=%s", target.name, human(target.stat().st_size), manifest["files"][target.relative_to(root).as_posix()]["sha256"])
            if rate_delay:
                time.sleep(rate_delay)
            return True
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code in (404, 403, 410):
                logging.warning("Not publicly available (HTTP %s): %s", exc.code, url)
                return False
            wait = backoff(attempt, exc.headers.get("Retry-After"))
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, OSError, subprocess.TimeoutExpired, AcquisitionError) as exc:
            last_error = exc
            wait = backoff(attempt)
        except Exception as exc:
            last_error = exc
            wait = backoff(attempt)
        if attempt < retries:
            logging.warning("Download/validation failed (%d/%d): %s; retry in %.1fs; partial retained", attempt, retries, target.name, wait)
            time.sleep(wait)
    logging.error("FAILED %s after %d attempts: %s", target.name, retries, last_error)
    return False


def load_gis_inputs(root: Path, work: Path):
    from osgeo import ogr, osr
    import zipfile
    gb = root / "boundaries/geoboundaries/geoBoundaries-KEN-ADM1-all.zip"
    hb = root / "hydrology/hydrobasins/hybas_af_lev01-12_v1c.zip"
    report_paths = [
        work / "hydrobasins-fullscan-validation.json",
        work / "hydrobasins-level-assessment.json",
    ]
    if not gb.exists() or not hb.exists():
        raise AcquisitionError("Required Stage-1 geoBoundaries/HydroBASINS archives are missing")
    report_path = next((p for p in report_paths if p.exists()), None)
    if report_path is None:
        raise AcquisitionError("Missing hydrobasins-fullscan-validation.json; rerun the prior Level-12 full-scan analysis")
    assessment = json.loads(report_path.read_text(encoding="utf-8"))
    level = assessment.get("levels", {}).get("12", {})
    selected = level.get("selected_ids") or level.get("county_upstream_ids")
    if not isinstance(selected, dict):
        # Older assessment schema has levels keyed to level and county_upstream_ids.
        selected = level.get("county_upstream_ids")
    if not isinstance(selected, dict):
        raise AcquisitionError("Level-12 selected upstream basin IDs are absent from assessment report")
    selected = {k: set(map(int, v)) for k, v in selected.items() if k in COUNTIES}
    if set(selected) != set(COUNTIES):
        raise AcquisitionError(f"Level-12 assessment must contain {COUNTIES}; found {tuple(selected)}")

    gb_ds = ogr.Open(f"/vsizip/{gb}", 0)
    if gb_ds is None:
        raise AcquisitionError("Cannot read geoBoundaries ZIP")
    county_layer = gb_ds.GetLayerByName("geoBoundaries-KEN-ADM1")
    county_layer.SetAttributeFilter("shapeName IN ('Nairobi','Mombasa','Nakuru')")
    county_source = {}
    for feat in county_layer:
        name = feat.GetField("shapeName")
        geom = feat.GetGeometryRef()
        if geom is None or not geom.IsValid():
            raise AcquisitionError(f"Missing/invalid county geometry: {name}")
        county_source[name] = (geom.Clone(), feat.GetField("shapeISO"), feat.GetField("shapeID"))
    if set(county_source) != set(COUNTIES):
        raise AcquisitionError("Expected exactly Nairobi, Mombasa and Nakuru in geoBoundaries ADM1")

    basin_union = {name: [] for name in COUNTIES}
    needed = set().union(*selected.values())
    hb_ds = ogr.Open(f"/vsizip/{hb}/hybas_af_lev12_v1c.shp", 0)
    if hb_ds is None:
        raise AcquisitionError("Cannot read HydroBASINS Level 12")
    layer = hb_ds.GetLayer(0)
    layer.ResetReading()  # intentionally avoid questionable .sbn/.sbx index
    found = set()
    invalid = []
    for feat in layer:
        raw = feat.GetField("HYBAS_ID")
        if raw is None:
            continue
        hid = int(raw)
        if hid not in needed:
            continue
        geom = feat.GetGeometryRef()
        if geom is None or not geom.IsValid():
            invalid.append(hid)
            continue
        found.add(hid)
        for name in COUNTIES:
            if hid in selected[name]:
                basin_union[name].append(geom.Clone())
    missing = sorted(needed - found)
    if missing or invalid:
        raise AcquisitionError(f"HydroBASINS geometry validation failed: missing={len(missing)}, invalid={len(invalid)}; see IDs in log")

    wgs84 = osr.SpatialReference(); wgs84.ImportFromEPSG(4326)
    wgs84.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    # EPSG:6933 is global equal-area; at Kenyan latitudes it is suitable for the specified 2 km buffer.
    equal_area = osr.SpatialReference(); equal_area.ImportFromEPSG(6933)
    equal_area.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    to_ea = osr.CoordinateTransformation(wgs84, equal_area)
    to_wgs = osr.CoordinateTransformation(equal_area, wgs84)

    def polygon_union(geoms):
        multi = ogr.Geometry(ogr.wkbMultiPolygon)
        for g in geoms:
            gt = ogr.GT_Flatten(g.GetGeometryType())
            if gt == ogr.wkbPolygon:
                multi.AddGeometry(g)
            elif gt == ogr.wkbMultiPolygon:
                for j in range(g.GetGeometryCount()):
                    multi.AddGeometry(g.GetGeometryRef(j))
            else:
                raise AcquisitionError(f"Unexpected geometry type in polygon union: {gt}")
        result = multi.UnionCascaded()
        if result is None or result.IsEmpty() or not result.IsValid():
            raise AcquisitionError("County/catchment union is empty or invalid")
        return result

    extents = {}
    geojson_driver = ogr.GetDriverByName("GeoJSON")
    out_path = root / "geography" / "m3_processing_extents_level12_buffer2km.geojson"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        geojson_driver.DeleteDataSource(str(out_path))
    out_ds = geojson_driver.CreateDataSource(str(out_path))
    out_layer = out_ds.CreateLayer("m3_processing_extents", srs=wgs84, geom_type=ogr.wkbMultiPolygon)
    for field, width in (("county", 24), ("iso", 8), ("basins", 12), ("buffer_m", 12), ("level", 8)):
        out_layer.CreateField(ogr.FieldDefn(field, ogr.OFTString if field != "basins" and field != "buffer_m" else ogr.OFTInteger))

    combined_parts = []
    for name in COUNTIES:
        county_geom, iso, shape_id = county_source[name]
        geom = polygon_union([county_geom] + basin_union[name])
        ea = geom.Clone()
        if ea.Transform(to_ea) != 0:
            raise AcquisitionError(f"Cannot transform {name} geometry to EPSG:6933")
        buffered = ea.Buffer(2000)
        if buffered is None or buffered.IsEmpty() or not buffered.IsValid():
            raise AcquisitionError(f"2 km buffer failed for {name}")
        if buffered.Transform(to_wgs) != 0:
            raise AcquisitionError(f"Cannot transform {name} buffer back to WGS84")
        extents[name] = buffered
        combined_parts.append(buffered)
        f = ogr.Feature(out_layer.GetLayerDefn())
        f.SetField("county", name); f.SetField("iso", iso)
        f.SetField("basins", len(selected[name])); f.SetField("buffer_m", 2000); f.SetField("level", "12")
        f.SetGeometry(buffered); out_layer.CreateFeature(f); f = None
    out_ds = None
    gb_ds = None; hb_ds = None
    return extents, out_path, selected


def tile_candidates(extents, step: int):
    from osgeo import ogr
    result = set()
    for county, geom in extents.items():
        minx, maxx, miny, maxy = geom.GetEnvelope()
        x0 = math.floor(minx / step) * step
        x1 = math.floor(maxx / step) * step
        y0 = math.floor(miny / step) * step
        y1 = math.floor(maxy / step) * step
        for y in range(y0, y1 + 1, step):
            for x in range(x0, x1 + 1, step):
                tile = ogr.Geometry(ogr.wkbPolygon)
                ring = ogr.Geometry(ogr.wkbLinearRing)
                ring.AddPoint(x, y); ring.AddPoint(x + step, y)
                ring.AddPoint(x + step, y + step); ring.AddPoint(x, y + step)
                ring.AddPoint(x, y)
                tile.AddGeometry(ring)
                if tile.Intersects(geom):
                    result.add((y, x))
    return sorted(result)


def signed_coord(value: int, axis: str) -> str:
    if axis == "lat":
        return ("N" if value >= 0 else "S") + f"{abs(value):02d}_00"
    return ("E" if value >= 0 else "W") + f"{abs(value):03d}_00"


def worldcover_coord(value: int, axis: str) -> str:
    if axis == "lat":
        return ("N" if value >= 0 else "S") + f"{abs(value):02d}"
    return ("E" if value >= 0 else "W") + f"{abs(value):03d}"


def chirps_months(start=CHIRPS_START, end=CHIRPS_END):
    y, m = start
    ey, em = end
    while (y, m) <= (ey, em):
        yield y, m
        m += 1
        if m == 13:
            y += 1; m = 1


_MONTH = re.compile(r"^(\d{4})\.(0[1-9]|1[0-2])$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def parse_month(text: str, option: str) -> Tuple[int, int]:
    """'YYYY.MM' → (year, month); AcquisitionError for anything else."""
    m = _MONTH.match(str(text).strip())
    if not m:
        raise AcquisitionError(f"{option} must be YYYY.MM (got {text!r})")
    return int(m.group(1)), int(m.group(2))


def month_key(year: int, month: int) -> str:
    return f"{year:04d}.{month:02d}"


# ---- CHIRPS v3: mirror manifest -------------------------------------------------------------

class MirrorManifestError(AcquisitionError):
    """The mirror manifest is malformed, inconsistent or lacks a requested month (nothing extracted)."""


def fetch_mirror_manifest(url: str, timeout: int = 60, retries: int = 4) -> bytes:
    """The mirror manifest's bytes (retries with the shared backoff); raises AcquisitionError."""
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):     # the URL can come from --chirps-manifest-url
        raise AcquisitionError(f"CHIRPS mirror manifest URL is not an http(s) URL: {url}")
    last = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req(url), timeout=timeout) as r:  # nosec B310  # scheme checked above (http/https only); the URL is the constant CHIRPS_MIRROR_MANIFEST_URL or --chirps-manifest-url
                data = r.read()
            if not data:
                raise AcquisitionError("empty mirror manifest response")
            return data
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (403, 404, 410):
                break
            wait = backoff(attempt, exc.headers.get("Retry-After"))
        except Exception as exc:  # noqa: BLE001 — network / decoding: retried, then reported
            last = exc
            wait = backoff(attempt)
        if attempt < retries:
            logging.warning("CHIRPS mirror manifest fetch failed (%d/%d): %s; retry in %.1fs", attempt, retries, last, wait)
            time.sleep(wait)
    raise AcquisitionError(f"Cannot fetch CHIRPS mirror manifest {url}: {last}")


def parse_mirror_manifest(raw: bytes, months: List[Tuple[int, int]], retrieval_base: str) -> Tuple[Dict[str, dict], dict]:
    """Validate the WHOLE mirror manifest, then index the requested months.

    Returns ({'YYYY.MM': entry}, metadata). Every problem found is collected and raised together as
    MirrorManifestError — before any output is touched. Checked: the document describes CHIRPS
    v3.0/monthly at `retrieval_base`; every item has a valid month, the expected filename for that
    month, a positive integer size and a 64-hex SHA-256; no month is listed twice; the declared file
    count matches; the optional upstream `source` is an https URL; every requested month is present."""
    try:
        doc = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MirrorManifestError(f"mirror manifest is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise MirrorManifestError("mirror manifest is not a JSON object")
    problems: List[str] = []
    if doc.get("dataset") != "chirps":
        problems.append(f"dataset is {doc.get('dataset')!r}, expected 'chirps'")
    if doc.get("release") != "v3.0/monthly":
        problems.append(f"release is {doc.get('release')!r}, expected 'v3.0/monthly'")
    base = str(doc.get("base") or "")
    if base.rstrip("/") != retrieval_base.rstrip("/"):
        problems.append(f"manifest base {base!r} differs from the configured retrieval base {retrieval_base!r}")
    items = doc.get("items")
    if not isinstance(items, list) or not items:
        raise MirrorManifestError("; ".join(problems + ["manifest has no 'items' list"]))
    if isinstance(doc.get("files"), int) and doc["files"] != len(items):
        problems.append(f"manifest declares {doc['files']} files but lists {len(items)} items")
    index: Dict[str, dict] = {}
    for n, item in enumerate(items):
        where = f"item {n}"
        if not isinstance(item, dict):
            problems.append(f"{where}: not an object"); continue
        month = item.get("month")
        if not isinstance(month, str) or not _MONTH.match(month):
            problems.append(f"{where}: invalid month {month!r}"); continue
        where = f"month {month}"
        if month in index:
            problems.append(f"{where}: listed more than once"); continue
        path = item.get("path")
        if path != f"chirps-v3.0.{month}.tif":
            problems.append(f"{where}: filename {path!r}, expected 'chirps-v3.0.{month}.tif'")
        size = item.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            problems.append(f"{where}: invalid size {size!r}")
        digest = item.get("sha256")
        if not isinstance(digest, str) or not _SHA256.match(digest):
            problems.append(f"{where}: invalid sha256 {digest!r}")
        source = item.get("source")
        if source is not None and (not isinstance(source, str) or not source.startswith("https://")):
            problems.append(f"{where}: upstream source {source!r} is not an https URL")
        index[month] = item
    missing = [month_key(y, m) for y, m in months if month_key(y, m) not in index]
    if missing:
        problems.append(f"{len(missing)} requested month(s) absent from the mirror manifest: "
                        + ", ".join(missing[:12]) + (" …" if len(missing) > 12 else ""))
    if problems:
        raise MirrorManifestError("CHIRPS mirror manifest rejected: " + "; ".join(problems[:40])
                                  + (f" (+{len(problems) - 40} more)" if len(problems) > 40 else ""))
    meta = {"url": None, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "generated": doc.get("generated"), "base": base, "items": len(items),
            "first_month": min(index), "last_month": max(index),
            "licence": doc.get("licence"), "licence_statement": doc.get("licence_statement"),
            "citation": doc.get("citation"), "notices": doc.get("notices")}
    return {month_key(y, m): index[month_key(y, m)] for y, m in months}, meta


# ---- CHIRPS v3: source grid and the extraction window ----------------------------------------

@dataclass(frozen=True)
class SourceGrid:
    """The grid every CHIRPS v3 monthly global COG is stored on (verified on 1981.01 with GDAL;
    mirror notice: float32 cell size 0.05000000074505806 degrees)."""
    width: int
    height: int
    origin_x: float
    origin_y: float
    pixel_x: float
    pixel_y: float          # negative (north-up)
    epsg: int


CHIRPS_GRID = SourceGrid(7200, 2400, -180.0, 60.0, 0.05000000074505806, -0.05000000074505806, 4326)


def combined_bounds(extents) -> Tuple[float, float, float, float]:
    """(west, south, east, north) of the union of the M3 processing geometries (OGR, EPSG:4326)."""
    envs = [geom.GetEnvelope() for geom in extents.values()]          # (minx, maxx, miny, maxy)
    if not envs:
        raise AcquisitionError("no processing geometries to derive the CHIRPS extent from")
    return (min(e[0] for e in envs), min(e[2] for e in envs), max(e[1] for e in envs), max(e[3] for e in envs))


def source_window(grid: SourceGrid, bounds: Tuple[float, float, float, float]) -> dict:
    """The smallest whole-pixel window of the SOURCE grid that covers `bounds` (outward rounding), so
    the crop keeps the source grid exactly: no resampling, no reprojection, no partial pixels."""
    west, south, east, north = bounds
    if not (west < east and south < north):
        raise AcquisitionError(f"invalid processing bounds {bounds}")
    eps = 1e-9
    px, py = grid.pixel_x, -grid.pixel_y
    x0 = math.floor((west - grid.origin_x) / px + eps)
    x1 = math.ceil((east - grid.origin_x) / px - eps)
    y0 = math.floor((grid.origin_y - north) / py + eps)
    y1 = math.ceil((grid.origin_y - south) / py - eps)
    if x0 < 0 or y0 < 0 or x1 > grid.width or y1 > grid.height:
        raise AcquisitionError(f"processing bounds {bounds} extend beyond the CHIRPS grid")
    win = {"xoff": x0, "yoff": y0, "xsize": x1 - x0, "ysize": y1 - y0}
    win["geotransform"] = [grid.origin_x + x0 * grid.pixel_x, grid.pixel_x, 0.0,
                           grid.origin_y + y0 * grid.pixel_y, 0.0, grid.pixel_y]
    gt = win["geotransform"]
    win["bounds"] = [gt[0], gt[3] + win["ysize"] * gt[5], gt[0] + win["xsize"] * gt[1], gt[3]]
    ow, os_, oe, on = win["bounds"]
    if not (ow <= west + eps and os_ <= south + eps and oe >= east - eps and on >= north - eps):
        raise AcquisitionError(f"window {win['bounds']} does not cover the requested bounds {bounds}")
    return win


# ---- CHIRPS v3: remote access and extraction --------------------------------------------------

def probe_range(url: str, published_size: int, timeout: int = 30) -> int:
    """Prove the server honours byte ranges for `url` and serves the published size, reading ONE byte.
    A server that ignores Range would make GDAL fetch whole files: that is refused, never tolerated."""
    with urllib.request.urlopen(req(url, headers={"Range": "bytes=0-0"}), timeout=timeout) as r:  # nosec B310  # run_chirps_stage passes retrieval_base (main: the https constant CHIRPS_MIRROR_BASE) + a file name parse_mirror_manifest accepted only as chirps-v3.0.YYYY.MM.tif
        status = getattr(r, "status", r.getcode())
        content_range = r.headers.get("Content-Range", "")
        r.read(1)
    if status != 206:
        raise AcquisitionError(f"server did not honour an HTTP Range request (status {status}) for {url}; "
                               "refusing a whole-file transfer")
    m = re.match(r"^bytes 0-0/(\d+)$", content_range.strip())
    if not m:
        raise AcquisitionError(f"unexpected Content-Range {content_range!r} for {url}")
    total = int(m.group(1))
    if total != published_size:
        raise AcquisitionError(f"remote size {total} differs from the mirror-published size {published_size} for {url}")
    return total


def gdal_remote_env(timeout: int) -> dict:
    env = dict(os.environ)
    env.update({
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",      # no directory listing / sidecar probing
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
        "GDAL_HTTP_TIMEOUT": str(timeout),
        "GDAL_HTTP_CONNECTTIMEOUT": "30",
        "GDAL_HTTP_MAX_RETRY": "2",
        "GDAL_HTTP_RETRY_DELAY": "3",
        "GDAL_HTTP_USERAGENT": USER_AGENT,
        "CPL_VSIL_SHOW_NETWORK_STATS": "YES",              # bytes actually transferred, printed at exit
    })
    return env


def parse_network_stats(stderr: str) -> Optional[dict]:
    """GDAL's network statistics (CPL_VSIL_SHOW_NETWORK_STATS) → {'head_requests', 'get_requests', 'downloaded_bytes'}."""
    i = stderr.find("Network statistics:")
    if i < 0:
        return None
    text = stderr[i + len("Network statistics:"):]
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    for j, ch in enumerate(text[start:], start):
        depth += ch == "{"
        depth -= ch == "}"
        if depth == 0:
            try:
                stats = json.loads(text[start:j + 1])
            except ValueError:
                return None
            methods = stats.get("methods", {})
            return {"head_requests": methods.get("HEAD", {}).get("count", 0),
                    "get_requests": methods.get("GET", {}).get("count", 0),
                    "downloaded_bytes": methods.get("GET", {}).get("downloaded_bytes", 0)}
    return None


def extract_remote_window(url: str, out_path: Path, window: dict, timeout: int = 180) -> dict:
    """gdal_translate the source-pixel window of the remote COG (/vsicurl/: HTTP range reads) into
    `out_path`, declaring NoData -9999 (metadata only: values are copied unchanged; Float32 kept)."""
    cmd = [tool_path("gdal_translate"), "-q", "-of", "GTiff", "-ot", "Float32",
           "-srcwin", str(window["xoff"]), str(window["yoff"]), str(window["xsize"]), str(window["ysize"]),
           "-a_nodata", "-9999", f"/vsicurl/{url}", str(out_path)]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,  # nosec B603  # gdal_translate by its absolute path (tool_path), argument list without a shell; integer window, the mirror URL and a local output path
                         timeout=timeout + 60, env=gdal_remote_env(timeout))
    if res.returncode != 0:
        tail = "\n".join(l for l in res.stderr.splitlines() if "Network statistics" not in l)[-1200:]
        raise AcquisitionError(f"gdal_translate failed for {url}: {tail}")
    stats = parse_network_stats(res.stdout + "\n" + res.stderr)   # GDAL 3.4 prints them on stdout
    return {"command": "gdal_translate -of GTiff -ot Float32 -srcwin {xoff} {yoff} {xsize} {ysize} -a_nodata -9999 "
                       "/vsicurl/<retrieval_url>".format(**window),
            "network": stats}


def validate_chirps_crop(path: Path, window: dict) -> dict:
    """Open the crop with GDAL and check it is exactly the requested window of the source grid:
    GTiff, 1 band Float32, EPSG:4326, size, geotransform (origin and native pixel size), NoData
    -9999, and every value either -9999 or a finite rainfall total >= 0 (at least one valid cell)."""
    from osgeo import gdal, osr
    import struct
    gdal.UseExceptions()
    try:
        ds = gdal.Open(str(path))
    except RuntimeError as exc:
        raise AcquisitionError(f"GDAL cannot open {path.name}: {exc}") from exc
    try:
        if ds.GetDriver().ShortName != "GTiff" or ds.RasterCount != 1:
            raise AcquisitionError(f"{path.name}: expected a single-band GeoTIFF")
        if (ds.RasterXSize, ds.RasterYSize) != (window["xsize"], window["ysize"]):
            raise AcquisitionError(f"{path.name}: size {ds.RasterXSize}x{ds.RasterYSize}, expected "
                                   f"{window['xsize']}x{window['ysize']}")
        gt = ds.GetGeoTransform()
        want = window["geotransform"]
        if any(abs(a - b) > 1e-9 for a, b in zip(gt, want)) or gt[1] != want[1] or gt[5] != want[5]:
            raise AcquisitionError(f"{path.name}: geotransform {gt} differs from the source-grid window {want}")
        srs = osr.SpatialReference(wkt=ds.GetProjection())
        srs.AutoIdentifyEPSG()
        if srs.GetAuthorityName(None) != "EPSG" or srs.GetAuthorityCode(None) != "4326":
            raise AcquisitionError(f"{path.name}: CRS is not EPSG:4326")
        band = ds.GetRasterBand(1)
        if gdal.GetDataTypeName(band.DataType) != "Float32":
            raise AcquisitionError(f"{path.name}: data type {gdal.GetDataTypeName(band.DataType)}, expected Float32")
        if band.GetNoDataValue() != CHIRPS_NODATA:
            raise AcquisitionError(f"{path.name}: NoData is {band.GetNoDataValue()!r}, expected -9999")
        n = ds.RasterXSize * ds.RasterYSize
        values = struct.unpack(f"<{n}f", band.ReadRaster(buf_type=gdal.GDT_Float32))
    finally:
        ds = None
    nodata = sum(1 for v in values if v == CHIRPS_NODATA)
    bad = sum(1 for v in values if v != CHIRPS_NODATA and not (math.isfinite(v) and v >= 0.0))
    if bad:
        raise AcquisitionError(f"{path.name}: {bad} cell(s) are neither -9999 nor a finite value >= 0")
    if nodata == n:
        raise AcquisitionError(f"{path.name}: every cell is NoData")
    valid = [v for v in values if v != CHIRPS_NODATA]
    return {"size": [window["xsize"], window["ysize"]], "geotransform": list(gt), "crs": "EPSG:4326",
            "data_type": "Float32", "nodata": CHIRPS_NODATA, "cells": n, "cells_nodata": nodata,
            "cells_valid": n - nodata, "min_mm": min(valid), "max_mm": max(valid)}


# ---- CHIRPS v3: manifest records, resume and the stage -------------------------------------------

_REQUIRED_PROVENANCE = ("upstream_dataset", "upstream_provider", "upstream_url", "retrieval_provider", "retrieval_url",
                        "mirror_published_source_bytes", "mirror_published_source_sha256",
                        "source_sha256_verification", "extraction", "crs", "pixel_size_deg", "nodata", "acquired_utc")


def chirps_record(path: Path, root: Path, entry: dict, retrieval_url: str, window: dict, bounds, mirror: dict,
                  validation: dict, extraction: dict, remote_size: int) -> dict:
    gdal_version = subprocess.run([tool_path("gdalinfo"), "--version"], stdout=subprocess.PIPE, text=True).stdout.strip()  # nosec B603  # gdalinfo by its absolute path (tool_path) with one literal argument, no shell
    return {
        "dataset_id": CHIRPS_DATASET_ID,
        "source_url": retrieval_url,
        "source_version": f"CHIRPS v3.0 monthly final {entry['month']}; cropped to the M3 processing extent",
        "bytes": path.stat().st_size,
        "sha256": sha256(path),                     # of THIS local cropped file
        "verified_utc": utc_now(),
        "validation": (f"GDAL: GTiff Float32 {validation['size'][0]}x{validation['size'][1]}, EPSG:4326, source-grid "
                       f"geotransform, NoData -9999, {validation['cells_valid']} valid / {validation['cells_nodata']} "
                       "NoData cells, all valid values finite and >= 0"),
        "immutable_original": False,
        "derived_subset": True,
        "chirps": {
            "month": entry["month"],
            "upstream_dataset": CHIRPS_UPSTREAM_DATASET,
            "upstream_provider": CHIRPS_UPSTREAM_PROVIDER,
            "upstream_url": entry.get("source"),
            "upstream_url_status": "supplied by the mirror manifest" if entry.get("source") else "NOT SUPPLIED by the mirror manifest",
            "retrieval_provider": CHIRPS_RETRIEVAL_PROVIDER,
            "retrieval_url": retrieval_url,
            "mirror_manifest_url": mirror["url"],
            "mirror_manifest_sha256": mirror["sha256"],
            "mirror_manifest_generated": mirror["generated"],
            "mirror_fetched_from_upstream_utc": entry.get("fetched"),
            "mirror_published_source_bytes": entry["size"],
            "mirror_published_source_sha256": entry["sha256"],
            "source_sha256_verification": CHIRPS_SOURCE_HASH_STATUS,
            "remote_size_check": {"http_range_supported": True, "content_range_total_bytes": remote_size,
                                  "matches_mirror_published_size": remote_size == entry["size"]},
            "extraction": {
                "method": ("HTTP range reads of the remote Cloud-Optimized GeoTIFF via GDAL /vsicurl/, gdal_translate "
                           "-srcwin over whole source pixels (no reprojection, no resampling)"),
                "gdal_version": gdal_version,
                "command": extraction["command"],
                "processing_bounds_wgs84": list(bounds),
                "processing_bounds_source": "union envelope of the M3 county + Level-12 catchment + 2 km processing extents",
                "source_window_px": [window["xoff"], window["yoff"], window["xsize"], window["ysize"]],
                "output_bounds_wgs84": window["bounds"],
                "network": extraction.get("network"),
                "bytes_transferred_status": ("measured by GDAL network statistics (GET bytes)" if extraction.get("network")
                                             else "NOT MEASURED (GDAL printed no network statistics)"),
            },
            "crs": "EPSG:4326",
            "pixel_size_deg": [window["geotransform"][1], window["geotransform"][5]],
            "nodata": CHIRPS_NODATA,
            "nodata_declared_by_source": False,
            "units": "mm per month",
            "cell_statistics": {k: validation[k] for k in ("cells", "cells_valid", "cells_nodata", "min_mm", "max_mm")},
            "acquired_utc": utc_now(),
        },
    }


def existing_chirps_ok(target: Path, rec: Optional[dict], entry: dict, retrieval_url: str, window: dict) -> Tuple[bool, str]:
    """May an existing crop be kept? Only if GDAL validates it, its local SHA-256 and size match its
    manifest record, the record's provenance is complete, and it was made from the same mirror file
    (published SHA-256) over the same source window. Anything else is rebuilt."""
    if not rec:
        return False, "no manifest record"
    if rec.get("dataset_id") != CHIRPS_DATASET_ID:
        return False, "manifest record belongs to another dataset"
    prov = rec.get("chirps")
    if not isinstance(prov, dict) or any(k not in prov for k in _REQUIRED_PROVENANCE):
        return False, "source provenance incomplete"
    if prov.get("mirror_published_source_sha256") != entry["sha256"] or prov.get("retrieval_url") != retrieval_url:
        return False, "made from a different mirror file than the current manifest names"
    if prov.get("extraction", {}).get("source_window_px") != [window["xoff"], window["yoff"], window["xsize"], window["ysize"]]:
        return False, "made over a different processing extent"
    if rec.get("bytes") != target.stat().st_size:
        return False, "size differs from the manifest record"
    if sha256(target) != rec.get("sha256"):
        return False, "SHA-256 differs from the manifest record"
    try:
        validate_chirps_crop(target, window)
    except AcquisitionError as exc:
        return False, f"GDAL validation failed: {exc}"
    return True, "verified"


def _drop_record(manifest: dict, rel: str) -> None:
    manifest.get("files", {}).pop(rel, None)
    items = manifest.get("datasets", {}).get(CHIRPS_DATASET_ID, {}).get("items")
    if isinstance(items, list) and rel in items:
        items.remove(rel)


def run_chirps_stage(root: Path, manifest: dict, manifest_path: Path, months: List[Tuple[int, int]],
                     bounds: Tuple[float, float, float, float], *, manifest_url: str = CHIRPS_MIRROR_MANIFEST_URL,
                     retrieval_base: str = CHIRPS_MIRROR_BASE, grid: SourceGrid = CHIRPS_GRID,
                     retries: int = 3, max_consecutive_failures: int = 3, rate_delay: float = 1.0,
                     timeout: int = 180, fetch=fetch_mirror_manifest) -> dict:
    """CHIRPS v3 monthly crops of the M3 extent from the mirror. Returns totals and the months that
    were verified, rebuilt, failed or deferred. The mirror manifest is fetched and validated in full
    BEFORE any output or manifest record is touched."""
    totals = {"success": 0, "skipped_verified": 0, "rebuilt": 0, "failed": 0, "failed_months": [],
              "deferred_months": []}
    raw = fetch(manifest_url)
    entries, mirror = parse_mirror_manifest(raw, months, retrieval_base)
    mirror["url"] = manifest_url
    window = source_window(grid, bounds)
    logging.info("CHIRPS mirror manifest %s: %d items (%s..%s), generated %s, sha256 %s",
                 manifest_url, mirror["items"], mirror["first_month"], mirror["last_month"], mirror["generated"],
                 mirror["sha256"])
    logging.info("CHIRPS window: source pixels x=%d y=%d %dx%d covering %s (requested %s)",
                 window["xoff"], window["yoff"], window["xsize"], window["ysize"], window["bounds"], list(bounds))

    out_dir = root / CHIRPS_OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.tif.tmp-*"):          # temporaries of an interrupted run: never outputs
        stale.unlink()
    prov_dir = out_dir / "_provenance"
    prov_dir.mkdir(exist_ok=True)
    copy = prov_dir / f"mirror-manifest-{mirror['sha256'][:16]}.json"
    if not copy.exists():
        tmp = copy.with_name(copy.name + f".{os.getpid()}.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, copy)
    entry_ds = manifest.setdefault("datasets", {}).setdefault(CHIRPS_DATASET_ID, {})
    entry_ds.setdefault("items", [])
    entry_ds.update({
        "description": "CHIRPS v3.0 monthly final rainfall, cropped to the combined M3 processing extent (not Africa- or global-wide)",
        "upstream_dataset": CHIRPS_UPSTREAM_DATASET, "upstream_provider": CHIRPS_UPSTREAM_PROVIDER,
        "retrieval_provider": CHIRPS_RETRIEVAL_PROVIDER,
        "source_sha256_semantics": CHIRPS_SOURCE_HASH_STATUS,
        "mirror_manifest": {**{k: mirror[k] for k in ("url", "sha256", "bytes", "generated", "base", "items",
                                                      "first_month", "last_month")},
                            "saved_copy": copy.relative_to(root).as_posix()},
        "licence": mirror.get("licence"), "licence_statement": mirror.get("licence_statement"),
        "citation": mirror.get("citation"),
        "processing_bounds_wgs84": list(bounds),
        "source_window_px": [window["xoff"], window["yoff"], window["xsize"], window["ysize"]],
        "output_bounds_wgs84": window["bounds"], "crs": "EPSG:4326",
        "pixel_size_deg": [grid.pixel_x, grid.pixel_y], "nodata": CHIRPS_NODATA,
        "requested_months": [month_key(*months[0]), month_key(*months[-1])] if months else [],
        "status": "PARTIAL_UNTIL_EVERY_REQUESTED_MONTH_IS_VERIFIED",
    })
    save_manifest(manifest_path, manifest)

    consecutive = 0
    for i, (year, month) in enumerate(months, 1):
        key = month_key(year, month)
        entry = entries[key]
        name = entry["path"]
        retrieval_url = retrieval_base.rstrip("/") + "/" + name
        target = out_dir / name
        rel = target.relative_to(root).as_posix()
        if target.exists():
            ok, why = existing_chirps_ok(target, manifest.get("files", {}).get(rel), entry, retrieval_url, window)
            if ok:
                totals["skipped_verified"] += 1
                totals["success"] += 1
                consecutive = 0
                logging.info("CHIRPS %d/%d %s: verified existing crop; skipping", i, len(months), key)
                continue
            invalid = target.with_name(target.name + f".invalid-{int(time.time())}")
            os.replace(target, invalid)
            _drop_record(manifest, rel)
            save_manifest(manifest_path, manifest)
            logging.error("CHIRPS %s: existing crop rejected (%s); preserved as %s and rebuilt", key, why, invalid.name)
            totals["rebuilt"] += 1
        elif rel in manifest.get("files", {}):
            _drop_record(manifest, rel)          # a record without its file is not evidence of anything
            save_manifest(manifest_path, manifest)
            logging.error("CHIRPS %s: manifest record had no file; record removed and the month rebuilt", key)

        logging.info("CHIRPS %d/%d %s: remote window extraction from %s", i, len(months), key, retrieval_url)
        last_error = None
        done = False
        for attempt in range(1, retries + 1):
            tmp = target.with_name(target.name + f".tmp-{os.getpid()}")
            try:
                remote_size = probe_range(retrieval_url, entry["size"], timeout=min(timeout, 60))
                extraction = extract_remote_window(retrieval_url, tmp, window, timeout=timeout)
                validation = validate_chirps_crop(tmp, window)
                os.replace(tmp, target)
                os.chmod(target, 0o444)
                manifest.setdefault("files", {})[rel] = chirps_record(target, root, entry, retrieval_url, window, bounds,
                                                                      mirror, validation, extraction, remote_size)
                if rel not in entry_ds["items"]:
                    entry_ds["items"].append(rel)
                save_manifest(manifest_path, manifest)
                net = extraction.get("network") or {}
                logging.info("VERIFIED CHIRPS %s (%s local, SHA-256 %s); transferred %s of a %s source file",
                             key, human(target.stat().st_size), manifest["files"][rel]["sha256"],
                             human(net.get("downloaded_bytes")) if net else "NOT MEASURED", human(entry["size"]))
                done = True
                break
            except urllib.error.HTTPError as exc:
                last_error = exc
                wait = backoff(attempt, exc.headers.get("Retry-After") if exc.headers else None)
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, OSError,
                    subprocess.TimeoutExpired, AcquisitionError) as exc:
                last_error = exc
                wait = backoff(attempt)
            finally:
                if tmp.exists():
                    tmp.unlink()
            if attempt < retries:
                logging.warning("CHIRPS %s failed (%d/%d): %s; retry in %.1fs", key, attempt, retries, last_error, wait)
                time.sleep(wait)
        if done:
            totals["success"] += 1
            consecutive = 0
            if rate_delay:
                time.sleep(rate_delay)
            continue
        logging.error("FAILED CHIRPS %s after %d attempts: %s", key, retries, last_error)
        totals["failed"] += 1
        totals["failed_months"].append(key)
        consecutive += 1
        if consecutive >= max_consecutive_failures:
            totals["deferred_months"] = [month_key(y, m) for y, m in months[i:]]
            logging.error("CHIRPS circuit breaker opened after %d consecutive failed months; %d later month(s) deferred. "
                          "Rerun when the mirror recovers.", consecutive, len(totals["deferred_months"]))
            break

    complete = not totals["failed_months"] and not totals["deferred_months"]
    entry_ds["status"] = ("COMPLETE_FOR_REQUESTED_MONTHS" if complete
                          else "PARTIAL_UNTIL_EVERY_REQUESTED_MONTH_IS_VERIFIED")
    entry_ds["verified_months"] = sum(1 for k in entries
                                      if (CHIRPS_OUTPUT_DIR / entries[k]["path"]).as_posix() in manifest.get("files", {}))
    save_manifest(manifest_path, manifest)
    return totals


def soil_bbox(geom):
    from osgeo import osr
    # ISRIC's published SoilGrids SRS: Homolosine/Interrupted Goode.
    hom = osr.SpatialReference()
    rc = hom.ImportFromProj4("+proj=igh +datum=WGS84 +units=m +no_defs +towgs84=0,0,0")
    if rc != 0:
        raise AcquisitionError("GDAL/PROJ cannot construct SoilGrids Homolosine CRS")
    hom.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    wgs = osr.SpatialReference(); wgs.ImportFromEPSG(4326)
    wgs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    tx = osr.CoordinateTransformation(wgs, hom)
    g = geom.Clone()
    if g.Transform(tx) != 0:
        raise AcquisitionError("Cannot transform processing geometry to SoilGrids Homolosine")
    return g.GetEnvelope()  # minx,maxx,miny,maxy


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path(os.environ.get("PE_M3_DATA_ROOT", Path.home() / ".local/share/pe-m3-inputs")))
    parser.add_argument("--work-root", type=Path, default=Path.home() / ".local/share/pe-m3-work")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--yes", action="store_true", help="do not ask before downloading")
    parser.add_argument("--skip-dem", action="store_true")
    parser.add_argument("--skip-worldcover", action="store_true")
    parser.add_argument("--skip-soil", action="store_true")
    parser.add_argument("--skip-chirps", action="store_true")
    parser.add_argument("--chirps-start", default="1981.01", help="first CHIRPS month, YYYY.MM (default 1981.01)")
    parser.add_argument("--chirps-end", default="2026.10", help="latest final month, YYYY.MM (default 2026.10)")
    parser.add_argument("--chirps-manifest-url", default=CHIRPS_MIRROR_MANIFEST_URL,
                        help="CHIRPS v3 mirror manifest (default: the BaobabTech data-geo mirror)")
    args = parser.parse_args()

    root = args.data_root.expanduser().resolve(); work = args.work_root.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True); work.mkdir(parents=True, exist_ok=True)
    logdir = root / "logs"; logdir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[logging.StreamHandler(), logging.FileHandler(logdir / "download_m3_environmental.log")])

    lock_path = root / ".environmental-acquisition.lock"
    lock = lock_path.open("w")
    if fcntl:
        try: fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logging.error("Another environmental acquisition process is running."); return 2

    manifest_path = root / "manifest.json"
    try:
        manifest = load_manifest(manifest_path, root)
        logging.info("Building M3 Level-12 processing geometries from real source inputs...")
        extents, extent_path, selected = load_gis_inputs(root, work)
        logging.info("Processing extents saved: %s", extent_path)
        for name in COUNTIES:
            env = extents[name].GetEnvelope()
            logging.info("%s: %d selected level-12 basins; buffered bounds WGS84=(%.6f, %.6f, %.6f, %.6f)", name, len(selected[name]), env[0], env[1], env[2], env[3])

        dem_tiles = tile_candidates(extents, 1)
        wc_tiles = tile_candidates(extents, 3)
        logging.info("Candidate Copernicus 1-degree tiles: %d", len(dem_tiles))
        logging.info("Candidate WorldCover 3-degree tiles: %d", len(wc_tiles))
        chirps_start = parse_month(args.chirps_start, "--chirps-start")
        chirps_end = parse_month(args.chirps_end, "--chirps-end")
        if chirps_start < CHIRPS_START or chirps_start > chirps_end:
            raise AcquisitionError(f"CHIRPS range {args.chirps_start}..{args.chirps_end} is invalid (CHIRPS v3 starts 1981.01)")
        months = list(chirps_months(start=chirps_start, end=chirps_end))
        chirps_bounds = combined_bounds(extents)
        logging.info("CHIRPS v3 monthly crops planned: %d (%s through %s) over the combined M3 extent "
                     "W=%.6f S=%.6f E=%.6f N=%.6f (derived from the processing geometries)",
                     len(months), month_key(*chirps_start), month_key(*chirps_end), *chirps_bounds)
        soil_jobs = []
        if not args.skip_soil:
            for county in COUNTIES:
                west, east, south, north = soil_bbox(extents[county])
                for prop in PROPERTIES:
                    for depth in DEPTHS:
                        for stat in STATISTICS:
                            coverage = f"{prop}_{depth}_{stat}"
                            query = urllib.parse.urlencode([
                                ("SERVICE", "WCS"), ("VERSION", "2.0.1"), ("REQUEST", "GetCoverage"),
                                ("COVERAGEID", coverage), ("FORMAT", "GEOTIFF_INT16"),
                                ("SUBSET", f"X({west:.2f},{east:.2f})"), ("SUBSET", f"Y({south:.2f},{north:.2f})"),
                                ("SUBSETTINGCRS", "http://www.opengis.net/def/crs/EPSG/0/152160"),
                                ("OUTPUTCRS", "http://www.opengis.net/def/crs/EPSG/0/152160"),
                            ])
                            url = f"{SOIL_WCS_BASE}?map=/map/{prop}.map&{query}"
                            target = root / "soil" / "soilgrids_2" / county.lower() / f"{coverage}.tif"
                            soil_jobs.append((county, prop, depth, stat, url, target))
        logging.info("SoilGrids WCS GeoTIFF subsets planned: %d (7 properties x 6 depths x mean+uncertainty x 3 county extents)", len(soil_jobs))

        planned_downloads = 0
        if not args.skip_dem: planned_downloads += len(dem_tiles)
        if not args.skip_worldcover: planned_downloads += len(wc_tiles)
        if not args.skip_soil: planned_downloads += len(soil_jobs)
        if not args.skip_chirps: planned_downloads += len(months)
        free = shutil.disk_usage(root).free
        logging.info("Available disk: %s; keep 2 GiB reserve", human(free))
        logging.info("Total planned raster/data requests: %d", planned_downloads)
        logging.info("Original Stage-1 archives will not be modified.")

        if args.dry_run:
            if not args.skip_dem:
                for lat, lon in dem_tiles:
                    ns = signed_coord(lat, "lat"); ew = signed_coord(lon, "lon")
                    key = f"Copernicus_DSM_COG_10_{ns}_{ew}_DEM"
                    logging.info("PLAN DEM %s", f"{COPERNICUS_BASE}/{key}/{key}.tif")
            if not args.skip_worldcover:
                for lat, lon in wc_tiles:
                    tile = f"{worldcover_coord(lat,'lat')}{worldcover_coord(lon,'lon')}"
                    name = f"ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
                    logging.info("PLAN WorldCover %s", f"{WORLDCOVER_BASE}/{name}")
            if not args.skip_soil:
                logging.info("PLAN SoilGrids: %d WCS GeoTIFFs; per-county extents are embedded in URLs", len(soil_jobs))
            if not args.skip_chirps:
                # Read-only: fetch and validate the mirror manifest; nothing is written.
                try:
                    entries, mirror = parse_mirror_manifest(fetch_mirror_manifest(args.chirps_manifest_url), months,
                                                            CHIRPS_MIRROR_BASE)
                    window = source_window(CHIRPS_GRID, chirps_bounds)
                except AcquisitionError as exc:
                    logging.error("PLAN CHIRPS: %s", exc)
                    return 1
                logging.info("PLAN CHIRPS mirror manifest valid: %d items, %d requested months present, sha256 %s",
                             mirror["items"], len(entries), mirror["sha256"])
                logging.info("PLAN CHIRPS remote COG window %dx%d px at (%d, %d) -> %s/chirps-v3.0.YYYY.MM.tif",
                             window["xsize"], window["ysize"], window["xoff"], window["yoff"], root / CHIRPS_OUTPUT_DIR)
            return 0

        if not args.yes:
            answer = input(f"Download/process {planned_downloads} requests into {root}? [y/N]: ").strip().lower()
            if answer not in ("y", "yes"):
                logging.info("Cancelled; no data files changed."); return 0

        totals = {"success": 0, "missing": 0, "failed": 0}
        # 1. Copernicus DEM GLO-30 public tiles. Missing public tiles are NOT replaced by GLO-90.
        if not args.skip_dem:
            for i, (lat, lon) in enumerate(dem_tiles, 1):
                ns = signed_coord(lat, "lat"); ew = signed_coord(lon, "lon")
                key = f"Copernicus_DSM_COG_10_{ns}_{ew}_DEM"
                url = f"{COPERNICUS_BASE}/{key}/{key}.tif"
                target = root / "elevation" / "copernicus_glo30" / f"{key}.tif"
                logging.info("DEM %d/%d %s", i, len(dem_tiles), key)
                exists = probe_head(url)
                if exists is False:
                    logging.warning("GLO-30 Public tile absent/restricted; no GLO-90 fallback: %s", key)
                    totals["missing"] += 1; continue
                ok = download(url, target, root, manifest, manifest_path, "copernicus_dem_glo30_public", "GLO-30 Public; 10 arc-second; DSM; EGM2008", 90, 5, 100_000)
                totals["success" if ok else "failed"] += 1

        # 2. ESA WorldCover 2021 v200 Map layer only (the InputQuality layer is not required for this M3 raster layer).
        if not args.skip_worldcover:
            for i, (lat, lon) in enumerate(wc_tiles, 1):
                tile = f"{worldcover_coord(lat,'lat')}{worldcover_coord(lon,'lon')}"
                name = f"ESA_WorldCover_10m_2021_v200_{tile}_Map.tif"
                url = f"{WORLDCOVER_BASE}/{name}"
                target = root / "landcover" / "worldcover_2021_v200" / name
                logging.info("WorldCover %d/%d %s", i, len(wc_tiles), name)
                exists = probe_head(url)
                if exists is False:
                    logging.warning("WorldCover tile absent: %s", tile)
                    totals["missing"] += 1; continue
                ok = download(url, target, root, manifest, manifest_path, "esa_worldcover_2021_v200", "WorldCover 2021 v200; 10 m; categorical Map layer", 90, 5, 100_000)
                totals["success" if ok else "failed"] += 1

        # 3. SoilGrids WCS. Abort this service after repeated consecutive failures; all .part files remain resumable.
        if not args.skip_soil:
            consecutive = 0
            for i, (county, prop, depth, stat, url, target) in enumerate(soil_jobs, 1):
                logging.info("SoilGrids %d/%d %s %s %s %s", i, len(soil_jobs), county, prop, depth, stat)
                ok = download(url, target, root, manifest, manifest_path, "soilgrids_2", f"SoilGrids 2.0; 250 m; {prop}; {depth}; {stat}; EPSG:152160", 180, 4, 512)
                totals["success" if ok else "failed"] += 1
                consecutive = 0 if ok else consecutive + 1
                if consecutive >= 4:
                    logging.error("SoilGrids circuit breaker opened after four consecutive failures; remaining WCS jobs deferred. Rerun to resume.")
                    break
                time.sleep(1.0)

        # 4. CHIRPS v3 monthly crops of the M3 extent: mirror manifest validated first, then remote COG
        #    window reads (never whole global files). Failed months are reported, never treated as success.
        if not args.skip_chirps:
            try:
                ch = run_chirps_stage(root, manifest, manifest_path, months, chirps_bounds,
                                      manifest_url=args.chirps_manifest_url)
                totals["success"] += ch["success"]
                totals["failed"] += ch["failed"] + len(ch["deferred_months"])
                logging.info("CHIRPS: %d verified (%d already verified, %d rebuilt), %d failed, %d deferred",
                             ch["success"], ch["skipped_verified"], ch["rebuilt"], ch["failed"], len(ch["deferred_months"]))
                if ch["failed_months"]:
                    logging.error("CHIRPS failed months: %s", ", ".join(ch["failed_months"]))
                if ch["deferred_months"]:
                    logging.error("CHIRPS deferred months: %s .. %s", ch["deferred_months"][0], ch["deferred_months"][-1])
            except AcquisitionError as exc:
                logging.error("CHIRPS stage not run: %s (no CHIRPS output or record was changed)", exc)
                totals["failed"] += len(months)

        add_record(
            manifest, root, extent_path,
            "derived: geoBoundaries ADM1 + HydroBASINS Africa v1c Level 12",
            "m3_processing_extents_level12_buffer2km",
            "Level 12; 2 km buffer; provisional",
            "OGR GeoJSON; valid county/catchment unions; provisional pending OCHA cross-check",
        )
        extent_rel = extent_path.relative_to(root).as_posix()
        manifest["files"][extent_rel]["immutable_original"] = False
        manifest["files"][extent_rel]["generated_artifact"] = True
        manifest.setdefault("datasets", {}).setdefault("m3_processing_extents_level12_buffer2km", {}).update({
            "source": "geoBoundaries ADM1 + HydroBASINS Africa v1c Level 12",
            "buffer_m": 2000,
            "status": "PROVISIONAL_PENDING_OCHA_BOUNDARY_CROSSCHECK_AND_LICENCE_REVIEW",
        })
        # Processing extent lives outside data_root; record it separately in manifest metadata.
        manifest["processing_extent_report"] = {
            "path": str(extent_path),
            "source_report": str(work / "hydrobasins-fullscan-validation.json"),
            "hydrobasins_level": 12,
            "county_basin_counts": {k: len(v) for k, v in selected.items()},
            "buffer_m": 2000,
            "status": "PROVISIONAL_PENDING_OCHA_BOUNDARY_CROSSCHECK_AND_LICENCE_REVIEW",
        }
        save_manifest(manifest_path, manifest)
        logging.info("========== ENVIRONMENTAL ACQUISITION SUMMARY ==========")
        logging.info("Successful/already verified: %d", totals["success"])
        logging.info("Unavailable source tiles: %d", totals["missing"])
        logging.info("Failed/deferred items: %d", totals["failed"])
        logging.info("Processing extents: %s", extent_path)
        logging.info("Manifest: %s", manifest_path)
        logging.info("Log: %s", logdir / "download_m3_environmental.log")
        logging.info("Rerun the same command to resume; verified originals and verified CHIRPS crops are skipped.")
        return 0 if totals["failed"] == 0 else 1
    except KeyboardInterrupt:
        logging.error("Interrupted by user. Partial .part files retained; rerun to resume.")
        return 130
    except Exception as exc:
        logging.exception("Environmental acquisition stopped safely: %s", exc)
        return 1
    finally:
        try:
            lock.close()
        except Exception:
            pass  # nosec B110  # closing the lock file while the process exits; the lock ends with the process and the exit status must not change

if __name__ == "__main__":
    sys.exit(main())
