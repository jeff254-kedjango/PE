"""Integration of the M9 landslide terrain SCREENING products into the twin database (migration 0025).

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
    python -m PE.twin.ingest_landslide BUNDLE.json [--run-dir DIR]   # ingest (DIR: re-hash every product file first)
    python -m PE.twin.ingest_landslide BUNDLE.json --verify-only     # post-ingestion verification only
    python -m PE.twin.ingest_landslide --coverage-only               # only the states of layers without a product

BUNDLE.json is written by `cd dev && python3 -m landslide run …` (format pe-landslide-bundle/1; the SHA-256 it declares
over its own content shows that it was not altered — not who wrote it). Every product is checked against the landslide
contract (twin/landslide_contract.py) BEFORE anything is written — one product that breaks it refuses the whole bundle:

  * regional screening class, labelled REGIONAL / PROVISIONAL / UNVALIDATED; a 30 m grid labelled "regional";
  * derived from a Digital SURFACE Model (not bare earth); scenario and epoch; limitations; inputs; model and run;
  * validation NOT VERIFIED with no score and no evidence — a bundle that claims a validation status, an AUC, an
    evidence class, an approval, a validated coverage state, classes, thresholds or a probability is REFUSED. There is
    no path to a validated state in this version: no inventory, no approved protocol (NOT VERIFIED — DATA-BLOCKED);
  * the bundle records that nothing was trained and nothing was calibrated.

What is written, in ONE transaction, as the runtime role, after the readiness gate:
  dataset_generation + publication_event · per county a processing_run ('derivation') with every hashed input and
  product · per layer × county a provenance row · the landslide_product rows · coverage_record rows (ADR-0009) per
  layer × county × dimension: 'processed_awaiting_qc' for every product, and — for every landslide layer × county that
  has NO product and no coverage record yet — the layer's recorded state (not acquired / unavailable, with the reason
  and the external dependency). Missing data is recorded as missing, never as low susceptibility.

Nothing existing is changed: every table written is append-only. Re-ingesting a bundle is a no-op (keyed by its
SHA-256). Rasters are not copied into the database (ADR-0001). The counties' administrative units must exist (they
are created by the M3 ingestion): a landslide bundle never creates geography.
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

from PE.twin import landslide_contract as C

SOURCE_SYSTEM = C.SOURCE_SYSTEM


class Refused(RuntimeError):
    pass


def body_sha256(doc: dict) -> str:
    body = {k: v for k, v in doc.items() if k != "bundle_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_bundle(doc: dict, run_dir: Optional[Path] = None) -> dict:
    """The bundle as a whole: format, self-hash, no fitting and no validation claim, every product against the contract,
    every product file among the hashed files (and, with `run_dir`, on disk with that hash). Raises Refused."""
    if not isinstance(doc, dict) or doc.get("format") != C.BUNDLE_FORMAT:
        raise Refused(f"bundle format {doc.get('format') if isinstance(doc, dict) else None!r} is not {C.BUNDLE_FORMAT!r}")
    if doc.get("bundle_sha256") != body_sha256(doc):
        raise Refused("bundle content does not match its declared SHA-256 (edited after the run?)")
    for key in ("products", "files", "inputs", "run_id", "model", "parameters", "tool", "validation"):
        if not doc.get(key):
            raise Refused(f"bundle lacks {key!r}")
    for key in ("training", "calibration"):
        if not isinstance(doc.get(key), dict) or doc[key].get("performed") is not False:
            raise Refused(f"bundle does not record that no {key} was performed: a fitted product has no path into this "
                          f"version (no inventory exists to fit on)")
    v = doc["validation"]
    if not isinstance(v, dict) or v.get("status") != C.NOT_VERIFIED or v.get("auc") is not None or v.get("evidence_class") != "none":
        raise Refused(f"bundle claims a validation result: refused ({C.VALIDATION_GATE})")
    if list(doc.get("labels") or []) != list(C.LABELS):
        raise Refused(f"bundle is not labelled {list(C.LABELS)}")
    seen = set()
    known_inputs = {i["path"] for i in doc["inputs"]}
    for p in doc["products"]:
        if not isinstance(p, dict):
            raise Refused("a product is not an object")
        try:
            C.check_product(p)
        except C.ContractViolation as exc:
            raise Refused(f"contract: {exc}") from exc
        if p["run_id"] != doc["run_id"] or p["model"] != doc["model"]:
            raise Refused(f"{p['path']}: run id or model differs from the bundle's")
        if doc["files"].get(p["path"], {}).get("sha256") != p["sha256"]:
            raise Refused(f"{p['path']}: not among the bundle's hashed files")
        key = (p["layer"], p["county_iso"], p["scenario"]["id"])
        if key in seen:
            raise Refused(f"{key}: more than one product for a layer, county and scenario")
        seen.add(key)
        unknown = [i for i in p["inputs"] if i not in known_inputs]
        if unknown:
            raise Refused(f"{p['path']}: inputs {unknown} are not among the bundle's hashed inputs")
    for i in doc["inputs"]:
        if not C._SHA.match(str(i.get("sha256"))):
            raise Refused(f"input {i.get('path')!r} has no SHA-256")
    if run_dir is not None:
        for rel, f in sorted(doc["files"].items()):
            path = Path(run_dir) / rel
            if not path.is_file() or path.stat().st_size != f["bytes"] or _sha256(path) != f["sha256"]:
                raise Refused(f"{rel}: missing or not the file the bundle recorded")
    return doc


def load_bundle(path: Path, run_dir: Optional[Path] = None) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"bundle unreadable: {exc}") from exc
    return check_bundle(doc, run_dir)


def _x(conn, sql, **kw):
    return conn.execute(text(sql), kw)


def _rows(conn, sql, rows, **kw):
    if rows:
        conn.execute(text(sql), {"rows": json.dumps(rows), **kw})


def _arr(items) -> str:
    return "{" + ",".join('"' + str(x).replace("\\", "\\\\").replace('"', '\\"') + '"' for x in items) + "}"


def _units(conn) -> Dict[str, str]:
    return dict(_x(conn, "SELECT code, admin_unit_uid::text FROM admin_unit WHERE code = ANY(:c)", c=list(C.COUNTIES)).all())


_COVERAGE_SQL = """INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, fraction, origin_basis, generation_uid,
                       evaluated_at, evidence_ref, limitations)
                   SELECT x.l, CAST(x.u AS uuid), CAST(x.d AS coverage_dimension), CAST(x.s AS coverage_state), x.f,
                          CAST(x.o AS data_origin[]), CAST(x.g AS uuid), now(), x.e, CAST(x.lim AS text[])
                     FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                       AS x(l text, u text, d text, s text, f double precision, o text, g text, e text, lim text)"""


def record_layers_without_product(conn, units: Dict[str, str], *, evidence: str, skip=frozenset()) -> int:
    """For every landslide layer × county × dimension that has NO coverage record: the layer's recorded state (not
    acquired / unavailable / acquired-but-unprocessed) with its reason and external dependency. Never overwrites."""
    have = {(r[0], r[1], r[2]) for r in _x(conn, "SELECT layer, admin_unit_uid::text, dimension::text FROM v_coverage_current "
                                                 "WHERE layer LIKE 'landslide\\_%'")}
    rows = []
    for layer, spec in sorted(C.LAYERS.items()):
        for iso, unit in sorted(units.items()):
            if (layer, iso) in skip:
                continue
            d = C.default_state(layer, iso)
            lims = [d["reason"], f"acquisition status: {d.get('acquisition_status') or 'n/a'}",
                    f"external dependency: {d.get('external_dependency') or 'none recorded'}",
                    f"catalogue: {', '.join(spec['sources']) or 'no catalogue entry'}",
                    "no value exists for this layer here — this is NOT a statement of low or no landslide susceptibility"]
            for dim in C.DIMENSIONS:
                if (layer, unit, dim) not in have:
                    rows.append({"l": layer, "u": unit, "d": dim, "s": d["state"], "f": None, "o": "{unavailable}", "g": None,
                                 "e": evidence, "lim": _arr(lims)})
    _rows(conn, _COVERAGE_SQL, rows)
    return len(rows)


def ingest(engine, doc: dict, *, check_ready: bool = True) -> dict:
    from PE.twin import schema_check
    check_bundle(doc)
    sha = doc["bundle_sha256"]
    ext_id = f"landslide-{sha[:20]}"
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
        units = _units(conn)
        missing = sorted({p["county_iso"] for p in doc["products"]} - set(units))
        if missing:
            raise Refused(f"no administrative unit for {missing}: the M3 boundaries are not ingested in this database "
                          f"(a landslide bundle never creates geography)")
        slim = {"format": doc["format"], "run_id": doc["run_id"], "model": doc["model"], "tool": doc["tool"],
                "parameters": doc["parameters"], "software": doc.get("software"), "rule": doc.get("rule"),
                "labels": doc.get("labels"), "m3_derived_manifest_sha256": doc.get("m3_derived_manifest_sha256"),
                "counties": doc.get("counties"), "county_order": doc.get("county_order"),
                "input_decisions": doc.get("input_decisions"), "training": doc.get("training"),
                "calibration": doc.get("calibration"), "validation": doc.get("validation"),
                "product_count": len(doc["products"])}
        gen = _x(conn, """INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256,
                              manifest_schema_version, created_at, producer, origin_summary, manifest)
                          VALUES (:s, :g, :h, 1, now(), CAST(:p AS jsonb), '{derived,external_reference}', CAST(:m AS jsonb))
                          RETURNING generation_uid::text""",
                 s=SOURCE_SYSTEM, g=ext_id, h=sha, p=json.dumps({"tool": doc["tool"], "bundle_format": doc["format"],
                                                                 "model": doc["model"], "run_id": doc["run_id"]}),
                 m=json.dumps(slim)).scalar()
        _x(conn, "INSERT INTO publication_event (generation_uid, source_system, scope, action, reason) "
                 "VALUES (CAST(:g AS uuid), :s, 'generation', 'registered', :r)",
           g=gen, s=SOURCE_SYSTEM, r=f"bundle sha256 {sha}; run {doc['run_id']}; regional, provisional, unvalidated screening "
                                     f"products: {len(doc['products'])}")
        by_input = {i["path"]: i for i in doc["inputs"]}
        # hashed inputs of the run that NO product names (a real run: the county-boundary archive, used only to count
        # cells in / outside a county): recorded on every county's run as 'run_level:<role>' — they fed no raster, but
        # the run id and the manifest's county counts depend on them, so their checksum belongs to the lineage
        run_level = sorted(set(by_input) - {i for p in doc["products"] for i in p["inputs"]})
        inputs, products, coverage = [], [], []
        produced = set()
        for iso in sorted({p["county_iso"] for p in doc["products"]}):
            mine = [p for p in doc["products"] if p["county_iso"] == iso]
            run = _x(conn, """INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters)
                              VALUES (CAST(:g AS uuid), :s, 'derivation', 'dev/landslide', :tv, :c, CAST(:p AS jsonb))
                              RETURNING run_uid::text""",
                     g=gen, s=f"landslide:{iso}", tv=f"{doc['model']['id']} {doc['model']['version']}", c=f"run:{doc['run_id']}",
                     p=json.dumps(doc["parameters"])).scalar()
            for path in sorted({i for p in mine for i in p["inputs"]}):
                i = by_input[path]
                inputs.append({"r": run, "p": path, "h": i["sha256"], "b": i.get("bytes"), "role": i.get("role") or "input"})
            for path in run_level:
                i = by_input[path]
                inputs.append({"r": run, "p": path, "h": i["sha256"], "b": i.get("bytes"),
                               "role": f"run_level:{i.get('role') or 'input'}"})
            for p in mine:
                inputs.append({"r": run, "p": f"{C.STORAGE_AREA}:{p['path']}", "h": p["sha256"], "b": p["bytes"],
                               "role": "screening_product"})
                state = C.coverage_state_for(p)
                v = p["validation"]
                quality = {"product_class": p["product_class"], "labels": list(C.LABELS), "kind": p["kind"],
                           "resolution_label": p["resolution_label"], "units": p["units"], "nodata": p["nodata"],
                           "surface": p["surface"], "scenario": p["scenario"], "validation": v, "statements": p["statements"],
                           "method": p.get("method"), "stats": p.get("stats"), "coverage_state": state}
                prov = _x(conn, """
                    INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                                            source_ref, run_uid, run_kind, method, limitations, observed_range, spatial_resolution_m,
                                            crs, quality, review_state)
                    VALUES (CAST(:g AS uuid), :s, :l, 'derived', '{external_reference}', :src, :sc, :ref, CAST(:r AS uuid),
                            'derivation', :m, CAST(:lim AS text[]), daterange(CAST(:lo AS date), CAST(:hi AS date), '[)'), :res,
                            :crs, CAST(:q AS jsonb), 'auto_checked')
                    RETURNING provenance_uid::text""",
                    g=gen, s=f"landslide:{iso}:{p['scenario']['id']}", l=p["layer"], src=C.SOURCE_ID,
                    sc=f"regional screening; provisional; unvalidated; validation {C.VALIDATION_GATE}",
                    ref=f"run {doc['run_id']}", r=run, m=str(p.get("quantity") or p["layer"]), lim=_arr(p["limitations"]),
                    lo=p["scenario_date"][0], hi=p["scenario_date"][1], res=p["resolution_m"], crs=p["crs"],
                    q=json.dumps(quality)).scalar()
                b = p["bbox_wgs84"]
                products.append({
                    "u": units[iso], "l": p["layer"], "k": p["kind"], "pc": p["product_class"], "lab": _arr(C.LABELS),
                    "sm": C.SURFACE_MODEL, "sa": p["storage_area"], "run": doc["run_id"], "p": p["path"], "h": p["sha256"],
                    "b": p["bytes"], "crs": p["crs"], "res": p["resolution_m"], "rl": p["resolution_label"], "un": p["units"],
                    "nd": p["nodata"], "x0": b[0], "y0": b[1], "x1": b[2], "y1": b[3], "sid": p["scenario"]["id"],
                    "sc": json.dumps(p["scenario"]), "lo": p["scenario_date"][0], "hi": p["scenario_date"][1],
                    "vs": C.NOT_VERIFIED, "vec": "none", "vm": v["method"], "vr": v["reason"], "mid": p["model"]["id"],
                    "mv": p["model"]["version"], "lim": _arr(p["limitations"]),
                    "at": json.dumps({k: p.get(k) for k in ("title", "quantity", "grid", "data_type", "stats", "extent", "inputs",
                                                            "statements", "surface", "method")}),
                    "pv": prov})
                lims = [f"validation {C.VALIDATION_GATE}: {v['reason']}", "REGIONAL · PROVISIONAL · UNVALIDATED",
                        f"{p['resolution_label']} screening at {p['resolution_m']:g} m on a Digital SURFACE Model (not bare earth)"] \
                    + list(p["limitations"])
                frac = (p.get("stats") or {}).get("valid_fraction_of_domain")
                for dim in C.DIMENSIONS:
                    coverage.append({"l": p["layer"], "u": units[iso], "d": dim, "s": state,
                                     "f": None if dim != "geographic" or not isinstance(frac, (int, float)) else min(1.0, max(0.0, float(frac))),
                                     "o": "{external_reference}", "g": gen,
                                     "e": f"landslide bundle {sha[:16]}: run {doc['run_id']} {p['county']} {p['scenario']['id']}",
                                     "lim": _arr(lims)})
                produced.add((p["layer"], iso))
        _rows(conn, """INSERT INTO processing_input (run_uid, input_path, sha256, bytes, role)
                       SELECT CAST(x.r AS uuid), x.p, x.h, x.b, x.role FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                           AS x(r text, p text, h text, b bigint, role text)""", inputs)
        _rows(conn, """
            INSERT INTO landslide_product (generation_uid, admin_unit_uid, layer, kind, product_class, labels, surface_model,
                                           storage_area, run_id, rel_path, sha256, bytes, crs, resolution_m, resolution_label,
                                           units, nodata, footprint, scenario_id, scenario, scenario_date, validation_status,
                                           validation_evidence_class, validation_method, validation_reason, auc, model_id,
                                           model_version, limitations, attributes, provenance_uid)
            SELECT CAST(:g AS uuid), CAST(x.u AS uuid), x.l, x.k, x.pc, CAST(x.lab AS text[]), x.sm, x.sa, x.run, x.p, x.h, x.b,
                   x.crs, x.res, x.rl, x.un, x.nd, ST_MakeEnvelope(x.x0, x.y0, x.x1, x.y1, 4326), x.sid, CAST(x.sc AS jsonb),
                   daterange(x.lo, x.hi, '[)'), x.vs, x.vec, x.vm, x.vr, NULL, x.mid, x.mv, CAST(x.lim AS text[]),
                   CAST(x.at AS jsonb), CAST(x.pv AS uuid)
              FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                AS x(u text, l text, k text, pc text, lab text, sm text, sa text, run text, p text, h text, b bigint, crs text,
                     res double precision, rl text, un text, nd double precision, x0 double precision, y0 double precision,
                     x1 double precision, y1 double precision, sid text, sc text, lo date, hi date, vs text, vec text, vm text,
                     vr text, mid text, mv text, lim text, at text, pv text)""", products, g=gen)
        _rows(conn, _COVERAGE_SQL, coverage)
        n_default = record_layers_without_product(
            conn, units, evidence=f"landslide contract (twin/landslide_contract.py) at bundle {sha[:16]}", skip=frozenset(produced))
        return {"generation_uid": gen, "registered": True, "run_id": doc["run_id"], "products": len(products),
                "input_files": len(inputs), "coverage_records": len(coverage) + n_default,
                "coverage_records_of_layers_without_product": n_default}


def record_unavailable(engine, *, check_ready: bool = True) -> dict:
    """Only the states of the landslide layers that have no product and no coverage record (no bundle needed)."""
    from PE.twin import schema_check
    with engine.begin() as conn:
        if check_ready:
            found = schema_check.ready(conn)
            if found:
                raise Refused("twin database not ready: " + "; ".join(found[:8]))
        units = _units(conn)
        if not units:
            raise Refused("no administrative unit of the three counties: the M3 boundaries are not ingested in this database")
        return {"coverage_records": record_layers_without_product(conn, units, evidence="landslide contract (twin/landslide_contract.py)")}


VERIFY = {
    "landslide_products_without_hashed_file": """
        SELECT count(*) FROM landslide_product f JOIN provenance p USING (provenance_uid)
         WHERE NOT EXISTS (SELECT 1 FROM processing_input i WHERE i.run_uid = p.run_uid
                            AND i.input_path = f.storage_area || ':' || f.rel_path AND i.sha256 = f.sha256)""",
    "landslide_products_without_current_coverage": """
        SELECT count(*) FROM landslide_product f
         WHERE NOT EXISTS (SELECT 1 FROM v_coverage_current c WHERE c.layer = f.layer AND c.admin_unit_uid = f.admin_unit_uid)""",
    "landslide_coverage_claiming_a_validated_state": """
        SELECT count(*) FROM v_coverage_current c
         WHERE c.layer LIKE 'landslide\\_%' AND c.state IN ('validated', 'validated_with_limitations')""",
    "landslide_products_claiming_a_validation": """
        SELECT count(*) FROM landslide_product
         WHERE validation_status <> 'NOT VERIFIED' OR validation_evidence_class <> 'none' OR auc IS NOT NULL""",
    "landslide_products_at_30m_or_coarser_not_labelled_regional": """
        SELECT count(*) FROM landslide_product WHERE resolution_m >= 30 AND resolution_label <> 'regional'""",
    "landslide_products_without_scenario_or_date": """
        SELECT count(*) FROM landslide_product WHERE scenario_id = '' OR isempty(scenario_date)
            OR coalesce(scenario ->> 'description', '') = ''""",
}


def verify(engine) -> Dict[str, int]:
    with engine.connect() as conn:
        return {k: int(conn.execute(text(q)).scalar()) for k, q in VERIFY.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.ingest_landslide", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bundle", type=Path, nargs="?")
    ap.add_argument("--run-dir", type=Path, help="re-hash every file of the bundle in this run directory first")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--coverage-only", action="store_true", help="record only the states of layers without a product")
    a = ap.parse_args(argv)
    if a.bundle is None and not (a.coverage_only or a.verify_only):
        ap.error("a bundle is required unless --coverage-only or --verify-only is given")
    from PE.twin import db
    try:
        eng = db.runtime_engine(verify=True, application_name="twin-ingest-landslide")
    except (db.ConfigurationError, db.NotReady) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        out = {}
        if a.coverage_only:
            out["coverage"] = record_unavailable(eng, check_ready=False)
        elif not a.verify_only:
            out["ingest"] = ingest(eng, load_bundle(a.bundle, a.run_dir), check_ready=False)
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
