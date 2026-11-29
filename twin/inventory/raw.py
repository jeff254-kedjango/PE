"""The raw acquisition directory: read-only inventory, checksum verification and source metadata.

Nothing in this module (or anywhere in the package) opens a raw file for writing. `snapshot()` is
taken before and after a run; the two must be identical or the run fails.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import math
import struct
import zlib
from pathlib import Path

from .engine import InventoryError, sha256_file

MANIFEST_NAME = "m4-acquisition-manifest.json"
BOUNDARY_FILE = "boundaries/geoboundaries-kenya-adm1.geojson"
BOUNDARY_META = "boundaries/geoboundaries-kenya-adm1-metadata.json"
OSM_PBF = "openstreetmap/kenya-latest.osm.pbf"
OSM_MD5 = "openstreetmap/kenya-latest.osm.pbf.md5"
GOOGLE_TILES = "google/tiles.geojson"
GOOGLE_THRESHOLDS = "google/score_thresholds_s2_level_4.csv"
MS_LICENSE = "microsoft/LICENSE"


def snapshot(raw_root: Path, with_hash: bool = True) -> dict:
    """{relpath: {bytes, mtime_ns, sha256}} of every file under the raw root."""
    if not raw_root.is_dir():
        raise InventoryError(f"raw acquisition directory not found: {raw_root}")
    out = {}
    for p in sorted(raw_root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(raw_root))] = {
                "bytes": st.st_size, "mtime_ns": st.st_mtime_ns,
                "sha256": sha256_file(p) if with_hash else None}
    return out


def diff_snapshots(before: dict, after: dict) -> list[str]:
    problems = []
    for rel in sorted(set(before) | set(after)):
        b, a = before.get(rel), after.get(rel)
        if b is None:
            problems.append(f"file appeared in the raw directory during the run: {rel}")
        elif a is None:
            problems.append(f"file disappeared from the raw directory during the run: {rel}")
        elif (b["bytes"], b["mtime_ns"], b["sha256"]) != (a["bytes"], a["mtime_ns"], a["sha256"]):
            problems.append(f"raw file changed during the run: {rel}")
    return problems


def gzip_ok(path: Path) -> bool:
    try:
        with gzip.open(path, "rb") as fh:
            while fh.read(1 << 22):
                pass
        return True
    except (OSError, EOFError, zlib.error):
        return False


def load_manifest(raw_root: Path) -> dict:
    path = raw_root / MANIFEST_NAME
    if not path.is_file():
        raise InventoryError(f"acquisition manifest not found: {path}")
    man = json.loads(path.read_text())
    files = man.get("files")
    if not isinstance(files, list) or not files:
        raise InventoryError(f"{path}: no 'files' list — cannot identify the acquired source tiles")
    for i, f in enumerate(files):
        missing = [k for k in ("source", "tile_id", "path", "sha256") if not f.get(k)]
        if missing:
            raise InventoryError(f"{path}: files[{i}] lacks {missing}")
    return man


def verify_sources(raw_root: Path, snap: dict, sources: tuple, check_gzip: bool = False) -> dict:
    """Checksums of the manifest files and the independent OSM / boundary evidence.

    Returns the integrity report; raises InventoryError when a file that would be processed does not
    match its recorded checksum (a corrupt or substituted input must never be ingested).
    """
    man = load_manifest(raw_root)
    report = {"manifest": {"path": MANIFEST_NAME, "sha256": snap[MANIFEST_NAME]["sha256"],
                           "manifest_version": man.get("manifest_version"), "generated_utc": man.get("generated_utc"),
                           "declared_sources": man.get("sources")},
              "files": [], "osm": None, "boundary": None, "problems": []}
    for f in man["files"]:
        rel = f["path"]
        actual = snap.get(rel)
        row = {"source": f["source"], "tile_id": str(f["tile_id"]), "path": rel, "source_url": f.get("source_url"),
               "manifest_sha256": f["sha256"], "manifest_bytes": f.get("bytes"),
               "actual_sha256": actual["sha256"] if actual else None, "actual_bytes": actual["bytes"] if actual else None,
               "manifest_gzip_integrity": f.get("gzip_integrity")}
        if actual is None:
            row["status"] = "FAIL"
            row["detail"] = "file listed in the manifest is missing"
        elif actual["sha256"] != f["sha256"] or (f.get("bytes") is not None and actual["bytes"] != f["bytes"]):
            row["status"] = "FAIL"
            row["detail"] = "SHA-256 / size differs from the acquisition manifest"
        else:
            row["status"] = "PASS"
        if check_gzip and actual is not None:
            row["gzip_recheck"] = "PASS" if gzip_ok(raw_root / rel) else "FAIL"
            if row["gzip_recheck"] == "FAIL":
                row["status"] = "FAIL"
                row["detail"] = "gzip stream does not decompress to its end"
        report["files"].append(row)
        if row["status"] != "PASS" and f["source"] in sources:
            report["problems"].append(f"{rel}: {row['detail']}")

    if "osm" in sources:
        report["osm"] = verify_osm(raw_root, snap)
        if report["osm"]["status"] == "FAIL":
            report["problems"].append(f"{OSM_PBF}: {report['osm']['detail']}")
    report["boundary"] = boundary_evidence(raw_root, snap)
    if report["boundary"]["status"] == "FAIL":
        report["problems"].append(f"{BOUNDARY_FILE}: {report['boundary']['detail']}")
    if report["problems"]:
        raise InventoryError("source integrity check failed:\n  " + "\n  ".join(report["problems"]))
    return report


def verify_osm(raw_root: Path, snap: dict) -> dict:
    """The OSM PBF is NOT in the acquisition manifest: it is verified independently, against its own
    .md5 sidecar and the header block inside the file (replication timestamp, origin URL)."""
    out = {"path": OSM_PBF, "in_acquisition_manifest": False, "status": "PASS", "limitations": []}
    if OSM_PBF not in snap:
        return {**out, "status": "FAIL", "detail": "OSM PBF not found"}
    pbf = raw_root / OSM_PBF
    out.update(bytes=snap[OSM_PBF]["bytes"], sha256=snap[OSM_PBF]["sha256"])
    md5 = hashlib.md5(usedforsecurity=False)   # the provider's own corruption check; integrity is the SHA-256 above
    with open(pbf, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            md5.update(chunk)
    out["md5"] = md5.hexdigest()
    if OSM_MD5 in snap:
        text = (raw_root / OSM_MD5).read_text().split()
        out["md5_sidecar"] = text[0] if text else None
        out["md5_sidecar_names_file"] = text[1] if len(text) > 1 else None
        if out["md5_sidecar"] != out["md5"]:
            return {**out, "status": "FAIL", "detail": "MD5 differs from the .md5 sidecar acquired with the file"}
        out["md5_check"] = "PASS (matches the provider-style .md5 sidecar; MD5 detects corruption, not tampering)"
    else:
        out["md5_check"] = "NOT_VERIFIED (no .md5 sidecar)"
        out["limitations"].append("no checksum from the provider is available for the PBF")
    try:
        out["header"] = read_pbf_header(pbf)
    except (ValueError, OSError, zlib.error, struct.error) as exc:
        return {**out, "status": "FAIL", "detail": f"PBF header block unreadable: {exc}"}
    out["limitations"].append(
        "the PBF has no entry in the acquisition manifest: its download URL and time were not recorded at "
        "acquisition; the origin stated here is what the file's own header declares")
    if not out["header"].get("osmosis_replication_timestamp"):
        out["limitations"].append("the PBF header carries no replication timestamp: the snapshot date is UNKNOWN")
    return out


def boundary_evidence(raw_root: Path, snap: dict) -> dict:
    out = {"path": BOUNDARY_FILE, "in_acquisition_manifest": False, "status": "PASS"}
    if BOUNDARY_FILE not in snap:
        return {**out, "status": "FAIL", "detail": "county boundary file not found"}
    out.update(bytes=snap[BOUNDARY_FILE]["bytes"], sha256=snap[BOUNDARY_FILE]["sha256"])
    meta = {}
    if BOUNDARY_META in snap:
        meta = json.loads((raw_root / BOUNDARY_META).read_text())
        out["metadata_sha256"] = snap[BOUNDARY_META]["sha256"]
    keep = ("boundaryID", "boundaryType", "boundaryCanonical", "boundaryYearRepresented", "boundarySource",
            "boundaryLicense", "licenseDetail", "licenseSource", "sourceDataUpdateDate", "buildDate",
            "admUnitCount", "gjDownloadURL")
    out["metadata"] = {k: meta.get(k) for k in keep}
    out["source_version"] = meta.get("boundaryID") or "UNKNOWN"
    out["limitations"] = [
        "geoBoundaries ADM1 is an aggregator product derived from RCMRD / Africa GeoPortal data: it is the "
        "operational baseline (ADR-0012 owner decision), NOT a legally authoritative surveyed county boundary",
        "the GeoJSON has no provider checksum and no manifest entry; its SHA-256 here is this run's own measurement",
        "licence 'Public Domain' is the aggregator's declaration; the licensor is not established (legal review pending)",
        "reporting denominators (county area, counts) will change when an authoritative boundary replaces it",
    ]
    if not meta:
        out["limitations"].append("no boundary metadata file: source version UNKNOWN")
    return out


# ---- OSM PBF header (fileformat.proto / osmformat.proto), decoded without a protobuf dependency ----
def _varint(buf: bytes, pos: int):
    result = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def _fields(buf: bytes):
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        num, wire = key >> 3, key & 7
        if wire == 0:
            val, pos = _varint(buf, pos)
        elif wire == 2:
            ln, pos = _varint(buf, pos)
            val = buf[pos:pos + ln]
            pos += ln
        elif wire == 1:
            val = buf[pos:pos + 8]
            pos += 8
        elif wire == 5:
            val = buf[pos:pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported protobuf wire type {wire}")
        yield num, wire, val


def _zigzag(n: int) -> int:
    return (n >> 1) ^ -(n & 1)


def read_pbf_header(path: Path) -> dict:
    with open(path, "rb") as fh:
        (hlen,) = struct.unpack(">I", fh.read(4))
        if not 0 < hlen < 65536:
            raise ValueError("not an OSM PBF (bad BlobHeader length)")
        bh = dict((n, v) for n, _, v in _fields(fh.read(hlen)))
        if bh.get(1) != b"OSMHeader":
            raise ValueError("first PBF block is not an OSMHeader")
        blob = dict((n, v) for n, _, v in _fields(fh.read(bh[3])))
    data = blob[1] if 1 in blob else zlib.decompress(blob[3])
    out = {"required_features": [], "optional_features": []}
    for num, _, val in _fields(data):
        if num == 1:      # HeaderBBox, nanodegrees, sint64
            bb = {n: _zigzag(v) / 1e9 for n, _, v in _fields(val)}
            out["bbox"] = {"left": bb.get(1), "right": bb.get(2), "top": bb.get(3), "bottom": bb.get(4)}
        elif num == 4:
            out["required_features"].append(val.decode())
        elif num == 5:
            out["optional_features"].append(val.decode())
        elif num == 16:
            out["writingprogram"] = val.decode()
        elif num == 17:
            out["source"] = val.decode()
        elif num == 32:
            import datetime as _dt
            out["osmosis_replication_timestamp"] = _dt.datetime.fromtimestamp(val, _dt.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        elif num == 33:
            out["osmosis_replication_sequence_number"] = val
        elif num == 34:
            out["osmosis_replication_base_url"] = val.decode()
    return out


# ---- Microsoft quadkey tiles (Bing Maps tile system) ----
def quadkey_bounds(qk: str) -> tuple[float, float, float, float]:
    """(west, south, east, north) in degrees of a Bing quadkey."""
    x = y = 0
    z = len(qk)
    for ch in qk:
        x, y = x << 1, y << 1
        d = int(ch)
        if d & 1:
            x |= 1
        if d & 2:
            y |= 1
    n = 1 << z

    def lat(ty):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * ty / n))))
    return (x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y))


def quadkeys_for_bbox(w: float, s: float, e: float, n: float, level: int) -> list[str]:
    def tile(lon, lat_):
        k = 1 << level
        tx = int((lon + 180) / 360 * k)
        r = math.radians(lat_)
        ty = int((1 - math.asinh(math.tan(r)) / math.pi) / 2 * k)
        return min(max(tx, 0), k - 1), min(max(ty, 0), k - 1)
    x0, y1 = tile(w, s)
    x1, y0 = tile(e, n)
    out = []
    for tx in range(x0, x1 + 1):
        for ty in range(y0, y1 + 1):
            qk = ""
            for i in range(level, 0, -1):
                m = 1 << (i - 1)
                qk += str((1 if tx & m else 0) + (2 if ty & m else 0))
            out.append(qk)
    return out


def microsoft_catalogue(raw_root: Path) -> tuple[str | None, list[dict]]:
    """(links file relpath, rows) of the acquired Microsoft dataset-links catalogue, if present."""
    links = sorted((raw_root / "microsoft").glob("dataset-links*.csv"))
    if not links:
        return None, []
    with open(links[-1], newline="") as fh:
        return str(links[-1].relative_to(raw_root)), list(csv.DictReader(fh))
