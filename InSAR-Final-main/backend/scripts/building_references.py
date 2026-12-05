"""Exchange InSAR building → permanent building identity references with the twin (M5.2 Workstream 2).

The twin issues the permanent building identity (`wsp_id`, `wsp:building:<ULID>`). This service never
writes to the twin; the boundary is two files (formats and outcome names: twin/identity/references.py):

    cd backend
    python -m scripts.building_references export --out BUNDLE.json     # the ACTIVE generation
    #   … the twin's worker:  python -m PE.twin.identity link-references BUNDLE.json --out RESULT.json
    python -m scripts.building_references apply RESULT.json            # → data/identity/<generation>.json

What a reference is — and is not
  * `building_id` is a row index scoped to ONE AOI of ONE dataset generation. It is a reference to a
    building, never an identity, and an InSAR record is not a building identity either. Every link is
    therefore valid for one generation only: the bundle names its generation (`source_version`), a
    result of another generation is refused, and the API ignores a map of another generation.
  * export: one `link` per building of the active generation — `insar:<aoi_code>:building:<building_id>`
    and a point INSIDE its footprint (ST_PointOnSurface; the centroid where the function is missing),
    rounded to 7 decimals and re-checked against the footprint AFTER rounding. A building without such a
    point is left out and counted — never exported with a point outside its footprint.
  * apply: only what the twin LINKED (linked · already_linked · refreshed · relinked, with a canonical
    `wsp_id`) enters the map. Unresolved, ambiguous, conflicting and invalid references are counted and
    stay without an identity: nothing is guessed, no nearest building, no invented `wsp_id`.

Sealed generations are immutable: nothing here writes inside `data/generations/`. The map is a side-file,
`data/identity/<generation_id>.json` (`pe-insar-identity-map/1`), written atomically; applying the same
result again produces the same bytes. The API loads it at startup (app/main.py) — restart to serve a
newly applied map.

Exit status: 0 done, 1 refused / failed (nothing written), 2 usage error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Optional

from scripts import datasets

BUNDLE_FORMAT = "pe-identity-reference-bundle/1"
RESULT_FORMAT = "pe-identity-reference-result/1"
MAP_FORMAT = "pe-insar-identity-map/1"
SOURCE_ID = "insar.building_id"
PRODUCER = "insar"
EXPORT_ACTOR = "insar building_references export"
MAX_REFERENCES = 200_000            # the twin refuses a larger bundle
IDENTITY_DIR = "identity"
COORD_DECIMALS = 7                  # ~1 cm

CANONICAL_WSP_ID = re.compile(r"wsp:[a-z_]+:[0-7][0-9A-HJKMNP-TV-Z]{25}")
_AOI = re.compile(r"[a-z0-9_]+")
_EXTERNAL_ID = re.compile(r"insar:([a-z0-9_]+):building:(0|[1-9][0-9]*)")
_MAP_KEY = re.compile(r"([a-z0-9_]+):(0|[1-9][0-9]*)")
_LINKED = ("linked", "already_linked", "refreshed", "relinked")
_OUTCOMES = _LINKED + ("unlinked", "not_linked", "conflict", "unresolved", "ambiguous", "invalid")


class Refused(RuntimeError):
    """The document or the request as a whole is not accepted — nothing was written."""


def is_canonical_wsp_id(value) -> bool:
    return isinstance(value, str) and CANONICAL_WSP_ID.fullmatch(value) is not None


def body_sha256(doc: dict, key: str) -> str:
    """SHA-256 of the document without `key`, in the twin's canonical JSON."""
    body = {k: v for k, v in doc.items() if k != key}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def external_id(aoi_code: str, building_id: int) -> str:
    return f"insar:{aoi_code}:building:{building_id}"


def identity_path(data_dir: Path, generation_id: str) -> Path:
    datasets.generation_dir(data_dir, generation_id)        # refuses an id that is not a generation id
    return data_dir / IDENTITY_DIR / f"{generation_id}.json"


def _active(data_dir: Path) -> tuple[str, Path]:
    try:
        ptr = datasets.read_pointer(data_dir)
    except datasets.DatasetError as e:
        raise Refused(f"active dataset pointer unusable: {e}") from None
    if ptr is None:
        raise Refused(f"no active dataset generation in {data_dir}: building references belong to a generation")
    gen_dir = datasets.generation_dir(data_dir, ptr["generation_id"])
    if not (gen_dir / datasets.DB_FILE).exists():
        raise Refused(f"active dataset generation {ptr['generation_id']} has no database")
    return ptr["generation_id"], gen_dir


def _connect(gen_dir: Path):
    con = datasets.connect_generation_db(gen_dir / datasets.DB_FILE, read_only=True)
    try:
        datasets.load_spatial(con)
    except Exception:
        con.close()
        raise
    return con


def write_private(path: Path, doc: dict) -> None:
    """A bundle holds ids and points: an owner-only (0600) file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    os.chmod(path, 0o600)           # an existing file keeps its old mode through O_CREAT


# ---- export ------------------------------------------------------------------------------------

# The interior point of every footprint, rounded, with whether the footprint still contains the rounded point.
# Two complete statements — no SQL is assembled from variables; the number of decimals is a bound parameter.
_POINTS_ON_SURFACE = """
    SELECT aoi_code, building_id, lon, lat,
           coalesce(ST_Contains(geom, ST_Point(lon, lat)), false) AS inside
      FROM (SELECT aoi_code, building_id, geom,
                   round(ST_X(ST_PointOnSurface(geom)), CAST(? AS INTEGER)) AS lon,
                   round(ST_Y(ST_PointOnSurface(geom)), CAST(? AS INTEGER)) AS lat
              FROM buildings)
     ORDER BY aoi_code, building_id"""
_POINTS_CENTROID = """
    SELECT aoi_code, building_id, lon, lat,
           coalesce(ST_Contains(geom, ST_Point(lon, lat)), false) AS inside
      FROM (SELECT aoi_code, building_id, geom,
                   round(ST_X(ST_Centroid(geom)), CAST(? AS INTEGER)) AS lon,
                   round(ST_Y(ST_Centroid(geom)), CAST(? AS INTEGER)) AS lat
              FROM buildings)
     ORDER BY aoi_code, building_id"""


def _interior_points_sql(con) -> str:
    """ST_PointOnSurface where the installed DuckDB spatial has it; else the centroid. Either way a
    point is exported only when the footprint contains it after rounding (the statements above)."""
    try:
        con.execute("SELECT ST_PointOnSurface(ST_GeomFromText('POLYGON((0 0,1 0,1 1,0 1,0 0))'))").fetchall()
        return _POINTS_ON_SURFACE
    except Exception:
        return _POINTS_CENTROID


def export_bundle(data_dir: Optional[Path] = None, *, actor: str = EXPORT_ACTOR) -> tuple[dict, dict]:
    """(bundle, stats) for the ACTIVE generation — read-only. Ordered by (aoi_code, building_id)."""
    data_dir = Path(data_dir) if data_dir is not None else datasets.default_data_dir()
    generation_id, gen_dir = _active(data_dir)
    con = _connect(gen_dir)
    try:
        sql = _interior_points_sql(con)
        fn = "ST_PointOnSurface" if sql is _POINTS_ON_SURFACE else "ST_Centroid"       # reported in the summary
        rows = con.execute(sql, [COORD_DECIMALS, COORD_DECIMALS]).fetchall()
    finally:
        con.close()
    references, no_point, bad_id = [], 0, 0
    for aoi_code, building_id, lon, lat, inside in rows:
        if not isinstance(aoi_code, str) or not _AOI.fullmatch(aoi_code) or building_id is None or int(building_id) < 0:
            bad_id += 1
            continue
        if not inside or lon is None or lat is None:
            no_point += 1
            continue
        references.append({"external_id": external_id(aoi_code, int(building_id)), "action": "link",
                           "lon": float(lon), "lat": float(lat)})
    if len(references) > MAX_REFERENCES:
        raise Refused(f"{len(references)} buildings exceed the twin's limit of {MAX_REFERENCES} references per bundle")
    doc = {"format": BUNDLE_FORMAT, "source_id": SOURCE_ID, "producer": PRODUCER, "source_version": generation_id,
           "actor": actor, "references": references}
    doc["bundle_sha256"] = body_sha256(doc, "bundle_sha256")
    return doc, {"generation_id": generation_id, "references": len(references), "point_method": fn,
                 "skipped_no_interior_point": no_point, "skipped_unexportable_id": bad_id}


# ---- apply -------------------------------------------------------------------------------------

def load_result(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"result unreadable: {e}") from e
    return check_result(doc)


def check_result(doc) -> dict:
    """The result document, or Refused — everything that does not depend on the active generation."""
    if not isinstance(doc, dict) or doc.get("format") != RESULT_FORMAT:
        raise Refused(f"not a {RESULT_FORMAT} document")
    declared = doc.get("result_sha256")
    if not isinstance(declared, str) or declared != body_sha256(doc, "result_sha256"):
        raise Refused("result content does not match its declared SHA-256 (edited after the twin wrote it?)")
    if doc.get("source_id") != SOURCE_ID:
        raise Refused(f"source {doc.get('source_id')!r}: this service applies results for {SOURCE_ID!r} only")
    if doc.get("dry_run") is not False:
        raise Refused("a dry-run result registered nothing in the twin and is not applied")
    results = doc.get("results")
    if not isinstance(results, list):
        raise Refused("results is not a list")
    seen = set()
    for r in results:
        if not isinstance(r, dict) or not isinstance(r.get("external_id"), str):
            raise Refused("every result entry has an external_id")
        if r.get("status") not in _OUTCOMES:
            raise Refused(f"unknown outcome {str(r.get('status'))[:40]!r} in the result")
        if r["external_id"] in seen:
            raise Refused(f"external_id {r['external_id'][:60]!r} appears twice in the result")
        seen.add(r["external_id"])
    return doc


def _map_bytes(doc: dict) -> bytes:
    return (json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode()


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)        # ids ↔ wsp_ids, no points; the API process reads it
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def apply_result(doc: dict, data_dir: Optional[Path] = None) -> dict:
    """Write the identity map of the ACTIVE generation from a twin result. Returns the summary."""
    data_dir = Path(data_dir) if data_dir is not None else datasets.default_data_dir()
    check_result(doc)
    generation_id, gen_dir = _active(data_dir)
    if doc.get("source_version") != generation_id:
        raise Refused(f"the result is for generation {str(doc.get('source_version'))[:80]!r}; the active generation "
                      f"is {generation_id}: links of another generation are not applied")
    con = _connect(gen_dir)
    try:
        known = {(a, int(b)) for a, b in con.execute("SELECT aoi_code, building_id FROM buildings").fetchall()}
    finally:
        con.close()
    links, counts, unknown, non_canonical = {}, {}, 0, 0
    for r in doc["results"]:
        m = _EXTERNAL_ID.fullmatch(r["external_id"])
        key = (m.group(1), int(m.group(2))) if m else None
        if key is None or key not in known:         # not a building of this generation: never created
            unknown += 1
            continue
        status = r["status"]
        if status in _LINKED:
            # A link to an identity the twin reports as not active (retired / withdrawn) is not a current identity:
            # it never enters the map. The twin's result does not carry the asset status yet (twin/identity/
            # references.py) — when it does (`asset_status`), it is honoured here; until then the map is only as
            # current as the result it was applied from, and the API says so (`lifecycle_checked: false`).
            if "asset_status" in r and r["asset_status"] != "active":
                status = "not_active"
            elif is_canonical_wsp_id(r.get("wsp_id")):
                links[f"{key[0]}:{key[1]}"] = r["wsp_id"]
            else:
                status, non_canonical = "invalid", non_canonical + 1
        counts[status] = counts.get(status, 0) + 1
    out = identity_path(data_dir, generation_id)
    data = _map_bytes({"format": MAP_FORMAT, "generation_id": generation_id, "result_sha256": doc["result_sha256"],
                       "links": links, "counts": counts})
    try:
        changed = out.read_bytes() != data
    except OSError:
        changed = True
    if changed:
        _write_atomic(out, data)
    return {"applied": True, "generation_id": generation_id, "result_sha256": doc["result_sha256"], "out": str(out),
            "entries": len(doc["results"]), "links": len(links), "counts": counts, "file_changed": changed,
            "rejected_non_canonical_wsp_id": non_canonical, "skipped_unknown_buildings": unknown}


# ---- the map, as the API reads it ----------------------------------------------------------------

def load_identity_map(data_dir: Path, generation_id: str) -> tuple[dict, Optional[str]]:
    """({(aoi_code, building_id): wsp_id}, why-not) for ONE generation. Never raises: an absent,
    unreadable, corrupt or other-generation map is no identities at all (never a partial one)."""
    try:
        path = identity_path(Path(data_dir), generation_id)
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, "no identity map"
    except (OSError, datasets.DatasetError) as e:
        return {}, f"identity map unreadable ({type(e).__name__})"
    try:
        doc = json.loads(raw)
    except ValueError:
        return {}, "identity map is not valid JSON"
    if not isinstance(doc, dict) or doc.get("format") != MAP_FORMAT or not isinstance(doc.get("links"), dict):
        return {}, f"identity map is not a {MAP_FORMAT} document"
    if doc.get("generation_id") != generation_id:
        return {}, "identity map belongs to another generation"
    links = {}
    for k, v in doc["links"].items():
        m = _MAP_KEY.fullmatch(k)
        if m is None or not is_canonical_wsp_id(v):
            return {}, "identity map has a malformed entry"
        links[(m.group(1), int(m.group(2)))] = v
    return links, None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scripts.building_references", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export", help="write the reference bundle of the active generation")
    e.add_argument("--out", required=True, type=Path, help="bundle file to write (mode 0600)")
    a = sub.add_parser("apply", help="write the identity map from a twin result")
    a.add_argument("result", type=Path, help="the twin's pe-identity-reference-result/1 file")
    args = ap.parse_args(argv)
    d = args.data_dir or datasets.default_data_dir()
    try:
        if args.cmd == "export":
            bundle, stats = export_bundle(d)
            write_private(args.out, bundle)
            summary = {"exported": True, "out": str(args.out), "source_id": SOURCE_ID,
                       "source_version": bundle["source_version"], "bundle_sha256": bundle["bundle_sha256"], **stats}
        else:
            summary = apply_result(load_result(args.result), d)
    except (Refused, datasets.DatasetError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 — any failure is a nonzero exit with the reason
        print(f"ERROR: {args.cmd} failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
