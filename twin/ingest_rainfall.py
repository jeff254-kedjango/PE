"""Integration of the rainfall layers (TAMSAT 3.1, NASA GPM IMERG V07B) into the twin database.

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
    python -m PE.twin.ingest_rainfall BUNDLE.json [--data-root DIR]   # ingest (DIR: re-hash every file first)
    python -m PE.twin.ingest_rainfall BUNDLE.json --verify-only       # post-ingestion verification only

BUNDLE.json is written by `cd dev && python3 -m rainfall bundle --provider tamsat --provider imerg …`
(format pe-rainfall-bundle/1, authenticated by the SHA-256 it declares over its own content). Each provider is its
OWN layer with its own data source (migration 0011) — two satellite-derived estimates, never merged:

  gate PASS  → provenance review_state 'auto_checked', every monthly crop registered in raster_asset
               (storage_area PE_RAINFALL_DATA_ROOT; footprint, period, unit, quantity, monthly-total factor, source file);
  otherwise  → provenance and the hashed inputs only (the gap stays traceable), no raster asset.

One transaction, as the runtime role, after the readiness gate. Re-ingesting a bundle is a no-op (keyed by its
SHA-256). Rasters are not copied into the database (ADR-0001). With --data-root every file of the bundle is
re-hashed before anything is written; a mismatch refuses the bundle.
Exit status: 0 done / verified, 1 refused or verification findings, 2 usage / configuration / connection.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Dict, Optional

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

SOURCE_SYSTEM = "rainfall"
BUNDLE_FORMAT = "pe-rainfall-bundle/1"
STORAGE_AREA = "PE_RAINFALL_DATA_ROOT"
# layer -> data source; a bundle naming any other layer or source is refused
LAYERS = {"rainfall_tamsat_v3_1_monthly": "rain.tamsat_v3_1", "rainfall_imerg_v07b_monthly": "rain.gpm_imerg_v07b"}
UNITS = {"rainfall_tamsat_v3_1_monthly": "mm", "rainfall_imerg_v07b_monthly": "mm/hr"}


class Refused(RuntimeError):
    pass


def body_sha256(doc: dict) -> str:
    body = {k: v for k, v in doc.items() if k != "bundle_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def load_bundle(path: Path, data_root: Optional[Path] = None) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"bundle unreadable: {exc}") from exc
    if doc.get("format") != BUNDLE_FORMAT:
        raise Refused(f"bundle format {doc.get('format')!r} is not {BUNDLE_FORMAT!r}")
    if doc.get("bundle_sha256") != body_sha256(doc):
        raise Refused("bundle content does not match its declared SHA-256 (edited after validation?)")
    for key in ("layers", "files", "raster_assets"):
        if key not in doc:
            raise Refused(f"bundle lacks {key!r}")
    for name, lay in doc["layers"].items():
        if LAYERS.get(name) != lay.get("source_id"):
            raise Refused(f"layer {name!r} / source {lay.get('source_id')!r} is not a supported rainfall layer")
        if lay.get("units") != UNITS[name]:
            raise Refused(f"layer {name!r} declares unit {lay.get('units')!r}, expected {UNITS[name]!r}")
    for a in doc["raster_assets"]:
        lay = doc["layers"].get(a["layer"])
        if lay is None or lay.get("gate") != "PASS":
            raise Refused(f"raster asset {a['path']!r} belongs to a layer that did not pass validation")
        if a["area"] != STORAGE_AREA or a["attributes"].get("units") != UNITS[a["layer"]]:
            raise Refused(f"raster asset {a['path']!r}: storage area or unit is wrong")
        if doc["files"].get(a["path"], {}).get("sha256") != a["sha256"]:
            raise Refused(f"raster asset {a['path']!r} is not among the bundle's hashed files")
    if data_root is not None:
        for rel, f in sorted(doc["files"].items()):
            p = Path(data_root) / rel
            if not p.is_file() or p.stat().st_size != f["bytes"] or _sha256(p) != f["sha256"]:
                raise Refused(f"{rel}: missing or not the file the bundle recorded")
    return doc


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _x(conn, sql, **kw):
    return conn.execute(text(sql), kw)


def _rows(conn, sql, rows, **kw):
    if rows:
        conn.execute(text(sql), {"rows": json.dumps(rows), **kw})


def ingest(engine, doc: dict, *, check_ready: bool = True) -> dict:
    from PE.twin import schema_check
    sha = doc["bundle_sha256"]
    ext_id = f"rainfall-{sha[:20]}"
    with engine.begin() as conn:
        if check_ready:
            found = schema_check.ready(conn)
            if found:
                raise Refused("twin database not ready: " + "; ".join(found[:8]))
        row = _x(conn, "SELECT generation_uid::text, manifest_sha256 FROM dataset_generation WHERE source_system = :s "
                       "AND external_generation_id = :g", s=SOURCE_SYSTEM, g=ext_id).first()
        if row:
            if row[1] != sha:
                raise Refused(f"generation {ext_id} is registered with another bundle hash")
            return {"generation_uid": row[0], "registered": False, "status": "already ingested"}
        slim = {"format": doc["format"], "rule": doc.get("rule"), "file_count": len(doc["files"]),
                "layers": {k: {kk: v.get(kk) for kk in ("provider", "version", "units", "quantity", "range", "gate")}
                           for k, v in doc["layers"].items()}}
        gen = _x(conn, """INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256,
                              manifest_schema_version, created_at, producer, origin_summary, manifest)
                          VALUES (:s, :g, :h, 1, now(), CAST(:p AS jsonb), '{external_reference}', CAST(:m AS jsonb))
                          RETURNING generation_uid::text""",
                 s=SOURCE_SYSTEM, g=ext_id, h=sha, p=json.dumps({"tool": doc.get("tool"), "bundle_format": doc["format"]}),
                 m=json.dumps(slim)).scalar()
        _x(conn, "INSERT INTO publication_event (generation_uid, source_system, scope, action, reason) "
                 "VALUES (CAST(:g AS uuid), :s, 'generation', 'registered', :r)",
           g=gen, s=SOURCE_SYSTEM, r=f"bundle sha256 {sha}; layers {sorted(doc['layers'])}")
        prov: Dict[str, str] = {}
        inputs = []
        for name, lay in sorted(doc["layers"].items()):
            ok = lay["gate"] == "PASS"
            run = _x(conn, """INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters)
                              VALUES (CAST(:g AS uuid), :s, 'ingest', 'dev/rainfall', :tv, :c, CAST(:p AS jsonb))
                              RETURNING run_uid::text""",
                     g=gen, s=f"rainfall:{name}", tv=doc.get("tool"), c=f"sha256:{sha}",
                     p=json.dumps({"range": lay.get("range"), "method": "native-cell window of the corrected M3 extents"})).scalar()
            inputs += [{"r": run, "p": p, "h": doc["files"][p]["sha256"], "b": doc["files"][p]["bytes"], "role": "provider_original"}
                       for p in lay.get("inputs") or []]
            inputs += [{"r": run, "p": a["path"], "h": a["sha256"], "b": a["bytes"], "role": "processed_crop"}
                       for a in doc["raster_assets"] if a["layer"] == name]
            lims = list(lay.get("limitations") or ["none recorded"])
            if not ok:
                failing = [c["id"] for c in (lay.get("validation") or {}).get("checks", []) if c.get("status") != "PASS"]
                lims.append(f"validation {lay['gate']}: not registered for use (failing checks: {', '.join(failing) or '—'})")
            quality = {"gate": lay["gate"], "validation": lay.get("validation"), "units": lay["units"],
                       "quantity": lay.get("quantity"), "nodata": lay.get("nodata"), "evidence_class": lay.get("evidence_class"),
                       "estimation_method": lay.get("estimation_method"), "gauge_use": lay.get("gauge_use"),
                       "citation": lay.get("citation"), "doi": lay.get("doi"), "licence": lay.get("licence")}
            prov[name] = _x(conn, """
                INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                                        source_ref, run_uid, run_kind, method, limitations, observed_range, spatial_resolution_m,
                                        crs, quality, review_state)
                VALUES (CAST(:g AS uuid), :s, :l, 'external_reference', '{external_reference}', :src, :sc, :ref,
                        CAST(:r AS uuid), 'ingest', :m, CAST(:lim AS text[]), daterange(CAST(:lo AS date), CAST(:hi AS date), '[)'),
                        :res, 'EPSG:4326', CAST(:q AS jsonb), :rs)
                RETURNING provenance_uid::text""",
                g=gen, s=f"rainfall:{name}", l=name, src=lay["source_id"],
                sc=f"satellite-derived estimate; validation {lay['gate']}", ref=f"{lay['product']} {lay['version']}",
                r=run, m="provider file → native-cell window (no resampling / reprojection / unit conversion) + dev/rainfall validation",
                lim="{" + ",".join('"' + x.replace("\\", "\\\\").replace('"', '\\"') + '"' for x in lims) + "}",
                lo=f"{lay['range'][0]}-01", hi=_month_after(lay["range"][1]), res=lay.get("resolution_m"),
                q=json.dumps(quality), rs="auto_checked" if ok else "unreviewed").scalar()
        _rows(conn, """INSERT INTO processing_input (run_uid, input_path, sha256, bytes, role)
                       SELECT CAST(x.r AS uuid), x.p, x.h, x.b, x.role FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                           AS x(r text, p text, h text, b bigint, role text)""", inputs)
        assets = [{"l": a["layer"], "ds": a["dataset"], "p": a["path"], "h": a["sha256"], "b": a["bytes"],
                   "x0": a["bbox_wgs84"][0], "y0": a["bbox_wgs84"][1], "x1": a["bbox_wgs84"][2], "y1": a["bbox_wgs84"][3],
                   "lo": a["period"][0], "hi": a["period"][1], "at": json.dumps(a["attributes"]), "pv": prov[a["layer"]]}
                  for a in doc["raster_assets"]]
        _rows(conn, """INSERT INTO raster_asset (generation_uid, layer, dataset, storage_area, rel_path, sha256, bytes, crs, footprint,
                           period, attributes, provenance_uid)
                       SELECT CAST(:g AS uuid), x.l, x.ds, :area, x.p, x.h, x.b, 'EPSG:4326',
                              ST_MakeEnvelope(x.x0, x.y0, x.x1, x.y1, 4326), daterange(x.lo, x.hi, '[)'), CAST(x.at AS jsonb),
                              CAST(x.pv AS uuid)
                         FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                           AS x(l text, ds text, p text, h text, b bigint, x0 double precision, y0 double precision,
                                x1 double precision, y1 double precision, lo date, hi date, at text, pv text)""",
              assets, g=gen, area=STORAGE_AREA)
        return {"generation_uid": gen, "registered": True, "layers": {k: v["gate"] for k, v in doc["layers"].items()},
                "raster_assets": len(assets), "input_files": len(inputs)}


def _month_after(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    return f"{y + 1}-01-01" if m == 12 else f"{y}-{m + 1:02d}-01"


VERIFY = {
    "rainfall_assets_without_passing_layer": """
        SELECT count(*) FROM raster_asset a JOIN provenance p USING (provenance_uid)
         WHERE p.scope LIKE 'rainfall:%' AND (p.review_state <> 'auto_checked' OR (p.quality ->> 'gate') <> 'PASS')""",
    "rainfall_assets_not_in_hashed_inputs": """
        SELECT count(*) FROM raster_asset a JOIN provenance p USING (provenance_uid)
         WHERE p.scope LIKE 'rainfall:%' AND NOT EXISTS (SELECT 1 FROM processing_input i WHERE i.run_uid = p.run_uid
                 AND i.input_path = a.rel_path AND i.sha256 = a.sha256)""",
    "rainfall_assets_with_wrong_unit": """
        SELECT count(*) FROM raster_asset a WHERE a.storage_area = 'PE_RAINFALL_DATA_ROOT'
           AND NOT ((a.layer = 'rainfall_tamsat_v3_1_monthly' AND a.attributes ->> 'units' = 'mm')
                 OR (a.layer = 'rainfall_imerg_v07b_monthly' AND a.attributes ->> 'units' = 'mm/hr'))""",
    "rainfall_assets_under_another_source": """
        SELECT count(*) FROM raster_asset a JOIN provenance p USING (provenance_uid)
         WHERE a.storage_area = 'PE_RAINFALL_DATA_ROOT'
           AND NOT ((a.layer = 'rainfall_tamsat_v3_1_monthly' AND p.source_id = 'rain.tamsat_v3_1')
                 OR (a.layer = 'rainfall_imerg_v07b_monthly' AND p.source_id = 'rain.gpm_imerg_v07b'))""",
    "rainfall_duplicate_months_in_a_generation": """
        SELECT count(*) FROM (SELECT generation_uid, layer, period FROM raster_asset WHERE storage_area = 'PE_RAINFALL_DATA_ROOT'
                               GROUP BY 1, 2, 3 HAVING count(*) > 1) d""",
}


def verify(engine) -> Dict[str, int]:
    with engine.connect() as conn:
        return {k: int(conn.execute(text(q)).scalar()) for k, q in VERIFY.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.ingest_rainfall", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bundle", type=Path)
    ap.add_argument("--data-root", type=Path, help="re-hash every file of the bundle in this rainfall data root first")
    ap.add_argument("--verify-only", action="store_true")
    a = ap.parse_args(argv)
    from PE.twin import db
    try:
        eng = db.runtime_engine(verify=True, application_name="twin-ingest-rainfall")
    except (db.ConfigurationError, db.NotReady) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        out = {}
        if not a.verify_only:
            out["ingest"] = ingest(eng, load_bundle(a.bundle, a.data_root), check_ready=False)
        out["verification"] = verify(eng)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        detail = getattr(exc, "orig", None) or exc
        print(f"error: {type(detail).__name__}: {str(detail).strip()}", file=sys.stderr)
        return 2
    finally:
        eng.dispose()
    print(json.dumps(out, indent=2, default=str))
    return 1 if any(out["verification"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
