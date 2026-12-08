"""Integration of the M8 flood SCREENING products into the twin database (migrations 0023, 0024).

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
    python -m PE.twin.ingest_flood BUNDLE.json [--run-dir DIR]   # ingest (DIR: re-hash every product file first)
    python -m PE.twin.ingest_flood BUNDLE.json --verify-only     # post-ingestion verification only
    python -m PE.twin.ingest_flood --coverage-only               # only the states of layers without a product
    python -m PE.twin.ingest_flood --validation-record RECORD.json                 # an EXPLORATORY comparison
    python -m PE.twin.ingest_flood --validation-record RECORD.json --owner-path    # a FORMAL result (operator step:
                                                                 # TWIN_MIGRATION_DATABASE_URL, the migration credential)

BUNDLE.json is written by `cd dev && python3 -m flood run …` (format pe-flood-bundle/1, authenticated by the SHA-256
it declares over its own content). Every product is checked against the flood contract (twin/flood_contract.py) BEFORE
anything is written — one product that breaks it refuses the whole bundle:

  * regional screening class; a grid of 30 m or coarser labelled "regional";
  * scenario and scenario date; return period "not established" unless established with its basis;
  * validation NOT VERIFIED — always. A bundle cannot declare its own validation: one that says MEASURED is refused;
  * the statements that it is not a hydraulic model, not a site-level depth, not a warning; its limitations;
  * a rainfall-forced product names exactly its own provider's source (providers are never substituted).

What is written, in ONE transaction, as the runtime role, after the readiness gate:
  dataset_generation + publication_event · per county a processing_run ('derivation') with every hashed input and
  product · per layer × county a provenance row · the flood_product rows · coverage_record rows (ADR-0009) per
  layer × county × dimension: a product's state is 'processed_awaiting_qc' (it is NOT VERIFIED when it is registered), and —
  for every flood layer × county that has NO product and no coverage record yet — the layer's recorded state
  (not acquired / unavailable, with the reason and the external dependency). Missing data is recorded as missing.

Validation (M8 closure; migration 0024). RECORD.json is a pe-flood-validation/2 record of `python3 -m flood csi` for ONE
registered product. `register_validation` checks it (complete, integrity hash, internally consistent), finds the exact
product it names (generation = the run's bundle, checksum, run, model, layer, county, scenario), refuses an observation
that is a file of the run, and writes a flood_validation_evidence row — which the DATABASE verifies again. An
EXPLORATORY record is stored as such and changes no state. A FORMAL record is accepted only when the Project Owner's
approvals of exactly its threshold and exactly its rule are in force in flood_validation_approval (EMPTY: none is), and
only through the owner path; a verified formal PASS then appends the 'validated_with_limitations' coverage records of
that layer × county for that generation, a formal FAIL never does. Nothing a record, a bundle or an operator DECLARES —
a CSI, a threshold, a decision id, an approver — is believed.

Nothing existing is changed: every table written is append-only. Re-ingesting a bundle is a no-op (keyed by its
SHA-256). Rasters are not copied into the database (ADR-0001). The counties' administrative units must exist (they
are created by the M3 ingestion): a flood bundle never creates geography.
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
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from PE.twin import flood_contract as C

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
    """The bundle as a whole: format, self-hash, every product against the contract, every product file among the
    hashed files (and, with `run_dir`, on disk with that hash). Raises Refused."""
    if doc.get("format") != C.BUNDLE_FORMAT:
        raise Refused(f"bundle format {doc.get('format')!r} is not {C.BUNDLE_FORMAT!r}")
    if doc.get("bundle_sha256") != body_sha256(doc):
        raise Refused("bundle content does not match its declared SHA-256 (edited after the run?)")
    for key in ("products", "files", "inputs", "run_id", "model", "parameters", "tool"):
        if not doc.get(key):
            raise Refused(f"bundle lacks {key!r}")
    seen = set()
    known_inputs = {i["path"] for i in doc["inputs"]}
    for p in doc["products"]:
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
    """For every flood layer × county × dimension that has NO coverage record: the layer's recorded state (not
    acquired / unavailable / acquired-but-unprocessed) with its reason and external dependency. Never overwrites: a
    layer × county that already has a record (a product, or an earlier evaluation) is left as it is."""
    have = {(r[0], r[1], r[2]) for r in _x(conn, "SELECT layer, admin_unit_uid::text, dimension::text FROM v_coverage_current "
                                                 "WHERE layer LIKE 'flood\\_%'")}
    rows = []
    for layer, spec in sorted(C.LAYERS.items()):
        for iso, unit in sorted(units.items()):
            if (layer, iso) in skip:
                continue
            d = C.default_state(layer, iso)
            lims = [d["reason"], f"acquisition status: {d.get('acquisition_status') or 'n/a'}",
                    f"external dependency: {d.get('external_dependency') or 'none recorded'}",
                    f"catalogue: {', '.join(spec['sources']) or 'no catalogue entry'}",
                    "no value exists for this layer here — this is NOT a statement of low or no flood hazard"]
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
    ext_id = f"flood-{sha[:20]}"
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
                          f"(a flood bundle never creates geography)")
        slim = {"format": doc["format"], "run_id": doc["run_id"], "model": doc["model"], "tool": doc["tool"],
                "parameters": doc["parameters"], "software": doc.get("software"), "rule": doc.get("rule"),
                "m3_derived_manifest_sha256": doc.get("m3_derived_manifest_sha256"), "rainfall_bundle": doc.get("rainfall_bundle"),
                "counties": doc.get("counties"), "not_produced": doc.get("not_produced"), "product_count": len(doc["products"])}
        gen = _x(conn, """INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256,
                              manifest_schema_version, created_at, producer, origin_summary, manifest)
                          VALUES (:s, :g, :h, 1, now(), CAST(:p AS jsonb), '{derived,external_reference}', CAST(:m AS jsonb))
                          RETURNING generation_uid::text""",
                 s=SOURCE_SYSTEM, g=ext_id, h=sha, p=json.dumps({"tool": doc["tool"], "bundle_format": doc["format"],
                                                                 "model": doc["model"], "run_id": doc["run_id"]}),
                 m=json.dumps(slim)).scalar()
        _x(conn, "INSERT INTO publication_event (generation_uid, source_system, scope, action, reason) "
                 "VALUES (CAST(:g AS uuid), :s, 'generation', 'registered', :r)",
           g=gen, s=SOURCE_SYSTEM, r=f"bundle sha256 {sha}; run {doc['run_id']}; regional screening products: {len(doc['products'])}")
        by_input = {i["path"]: i for i in doc["inputs"]}
        inputs, products, coverage = [], [], []
        produced = set()
        for iso in sorted({p["county_iso"] for p in doc["products"]}):
            mine = [p for p in doc["products"] if p["county_iso"] == iso]
            run = _x(conn, """INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters)
                              VALUES (CAST(:g AS uuid), :s, 'derivation', 'dev/flood', :tv, :c, CAST(:p AS jsonb))
                              RETURNING run_uid::text""",
                     g=gen, s=f"flood:{iso}", tv=f"{doc['model']['id']} {doc['model']['version']}", c=f"run:{doc['run_id']}",
                     p=json.dumps(doc["parameters"])).scalar()
            for path in sorted({i for p in mine for i in p["inputs"]}):
                i = by_input[path]
                inputs.append({"r": run, "p": path, "h": i["sha256"], "b": i.get("bytes"), "role": i.get("role") or "input"})
            for p in mine:
                inputs.append({"r": run, "p": f"{C.STORAGE_AREA}:{p['path']}", "h": p["sha256"], "b": p["bytes"],
                               "role": "screening_product"})
                state = C.coverage_state_for(p)           # 'processed_awaiting_qc': a bundle validates nothing
                v = p["validation"]
                quality = {"product_class": p["product_class"], "resolution_label": p["resolution_label"], "units": p["units"],
                           "nodata": p["nodata"], "scenario": p["scenario"], "return_period": p["return_period"],
                           "validation": v, "statements": p["statements"], "stats": p.get("stats"), "coverage_state": state}
                prov = _x(conn, """
                    INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                                            source_ref, run_uid, run_kind, method, limitations, observed_range, spatial_resolution_m,
                                            crs, quality, review_state)
                    VALUES (CAST(:g AS uuid), :s, :l, 'derived', '{external_reference}', :src, :sc, :ref, CAST(:r AS uuid),
                            'derivation', :m, CAST(:lim AS text[]), daterange(CAST(:lo AS date), CAST(:hi AS date), '[)'), :res,
                            :crs, CAST(:q AS jsonb), 'auto_checked')
                    RETURNING provenance_uid::text""",
                    g=gen, s=f"flood:{iso}:{p['scenario']['id']}", l=p["layer"], src=C.SOURCE_ID,
                    sc=f"regional screening; validation {v['status']}; return period {p['return_period']}",
                    ref=f"run {doc['run_id']}", r=run, m=str(p.get("quantity") or p["layer"]), lim=_arr(p["limitations"]),
                    lo=p["scenario_date"][0], hi=p["scenario_date"][1], res=p["resolution_m"], crs=p["crs"],
                    q=json.dumps(quality)).scalar()
                b = p["bbox_wgs84"]
                products.append({
                    "u": units[iso], "l": p["layer"], "pc": p["product_class"], "sa": p["storage_area"], "run": doc["run_id"],
                    "p": p["path"], "h": p["sha256"], "b": p["bytes"], "crs": p["crs"], "res": p["resolution_m"],
                    "rl": p["resolution_label"], "un": p["units"], "nd": p["nodata"], "x0": b[0], "y0": b[1], "x1": b[2], "y1": b[3],
                    "sid": p["scenario"]["id"], "sc": json.dumps(p["scenario"]), "lo": p["scenario_date"][0], "hi": p["scenario_date"][1],
                    "rp": p["return_period"], "rpb": p.get("return_period_basis"), "vs": v["status"], "vec": v["evidence_class"],
                    "vm": v["method"], "ver": v.get("evidence_ref"), "csi": v.get("csi"), "mid": p["model"]["id"],
                    "mv": p["model"]["version"], "lim": _arr(p["limitations"]),
                    "at": json.dumps({k: p.get(k) for k in ("title", "quantity", "grid", "data_type", "stats", "extent", "inputs",
                                                            "statements", "validation", "coverage_state")}),
                    "pv": prov})
                lims = [f"validation {v['status']}: {v.get('reason') or v.get('evidence_ref')}",
                        f"return period: {p['return_period']}", f"{p['resolution_label']} screening at {p['resolution_m']:g} m"] \
                    + list(p["limitations"])
                frac = (p.get("stats") or {}).get("valid_fraction_of_domain")
                for dim in C.DIMENSIONS:
                    coverage.append({"l": p["layer"], "u": units[iso], "d": dim, "s": state,
                                     "f": None if dim != "geographic" or frac is None else min(1.0, max(0.0, float(frac))),
                                     "o": "{external_reference}", "g": gen,
                                     "e": f"flood bundle {sha[:16]}: run {doc['run_id']} {p['county']} {p['scenario']['id']}",
                                     "lim": _arr(lims)})
                produced.add((p["layer"], iso))
        _rows(conn, """INSERT INTO processing_input (run_uid, input_path, sha256, bytes, role)
                       SELECT CAST(x.r AS uuid), x.p, x.h, x.b, x.role FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                           AS x(r text, p text, h text, b bigint, role text)""", inputs)
        _rows(conn, """
            INSERT INTO flood_product (generation_uid, admin_unit_uid, layer, product_class, storage_area, run_id, rel_path, sha256,
                                       bytes, crs, resolution_m, resolution_label, units, nodata, footprint, scenario_id, scenario,
                                       scenario_date, return_period, return_period_basis, validation_status,
                                       validation_evidence_class, validation_method, validation_evidence_ref, csi, model_id,
                                       model_version, limitations, attributes, provenance_uid)
            SELECT CAST(:g AS uuid), CAST(x.u AS uuid), x.l, x.pc, x.sa, x.run, x.p, x.h, x.b, x.crs, x.res, x.rl, x.un, x.nd,
                   ST_MakeEnvelope(x.x0, x.y0, x.x1, x.y1, 4326), x.sid, CAST(x.sc AS jsonb), daterange(x.lo, x.hi, '[)'), x.rp, x.rpb,
                   x.vs, x.vec, x.vm, x.ver, x.csi, x.mid, x.mv, CAST(x.lim AS text[]), CAST(x.at AS jsonb), CAST(x.pv AS uuid)
              FROM jsonb_to_recordset(CAST(:rows AS jsonb))
                AS x(u text, l text, pc text, sa text, run text, p text, h text, b bigint, crs text, res double precision, rl text,
                     un text, nd double precision, x0 double precision, y0 double precision, x1 double precision,
                     y1 double precision, sid text, sc text, lo date, hi date, rp text, rpb text, vs text, vec text, vm text,
                     ver text, csi double precision, mid text, mv text, lim text, at text, pv text)""", products, g=gen)
        _rows(conn, _COVERAGE_SQL, coverage)
        n_default = record_layers_without_product(conn, units, evidence=f"flood contract (twin/flood_contract.py) at bundle {sha[:16]}",
                                                  skip=frozenset(produced))
        return {"generation_uid": gen, "registered": True, "run_id": doc["run_id"], "products": len(products),
                "input_files": len(inputs), "coverage_records": len(coverage) + n_default,
                "coverage_records_of_layers_without_product": n_default}


def record_unavailable(engine, *, check_ready: bool = True) -> dict:
    """Only the states of the flood layers that have no product and no coverage record (no bundle needed)."""
    from PE.twin import schema_check
    with engine.begin() as conn:
        if check_ready:
            found = schema_check.ready(conn)
            if found:
                raise Refused("twin database not ready: " + "; ".join(found[:8]))
        units = _units(conn)
        if not units:
            raise Refused("no administrative unit of the three counties: the M3 boundaries are not ingested in this database")
        return {"coverage_records": record_layers_without_product(conn, units, evidence="flood contract (twin/flood_contract.py)")}


def approvals_in_force(conn) -> list:
    """The Project Owner's approvals for formal flood validation that are in force — read from the registry the
    database holds (flood_validation_approval: migration-only, append-only, EMPTY until the Owner decides)."""
    return [dict(r._mapping) for r in _x(conn, """
        SELECT a.approval_uid::text AS approval_uid, a.kind, a.metric, a.threshold, a.rule_layer, a.rule_op, a.rule_value
          FROM flood_validation_approval a
         WHERE a.action = 'approve' AND twin_flood_approval_in_force(a.approval_uid, a.kind)""")]


def register_validation(engine, record: dict, *, check_ready: bool = True) -> dict:
    """Registers ONE validation record (pe-flood-validation/2) as evidence of the exact product it names. Raises Refused.

    Exploratory → a flood_validation_evidence row; no state changes. Formal → only with the Owner's approvals of
    exactly its threshold and rule in force in the registry, and only when `engine` is the owner path; a verified
    formal PASS appends 'validated_with_limitations' coverage records for the product's layer × county × generation
    (unless a verified formal FAIL of the same product exists); a formal FAIL withdraws such a state if it is current.
    The database verifies the row again (twin_flood_evidence_refusal) and refuses the coverage records itself when
    the proof is not there."""
    from PE.twin import schema_check
    try:
        f = C.check_validation_record(record)
    except C.ContractViolation as exc:
        raise Refused(f"contract: {exc}") from exc
    try:
        with engine.begin() as conn:
            if check_ready:
                # the schema first; then, for a runtime session, that it holds no more than runtime privileges (the owner
                # path — the migration credential — is not a runtime session and is not measured as one)
                found = schema_check.findings(conn)
                if not found and not _x(conn, "SELECT twin_flood_trusted_writer(session_user)").scalar():
                    found = schema_check.ready(conn)
                if found:
                    raise Refused("twin database not ready: " + "; ".join(found[:8]))
            have = _x(conn, "SELECT evidence_uid::text, result_class, acceptance FROM flood_validation_evidence "
                            "WHERE record_sha256 = :h", h=f["record_sha256"]).first()
            if have:
                return {"evidence_uid": have[0], "registered": False, "status": "already registered",
                        "result_class": have[1], "acceptance": have[2]}
            rows = _x(conn, """
                SELECT p.product_uid::text, p.generation_uid::text, p.admin_unit_uid::text, p.limitations,
                       p.attributes #>> '{stats,valid_fraction_of_domain}', u.name
                  FROM flood_product p JOIN admin_unit u USING (admin_unit_uid) JOIN dataset_generation g USING (generation_uid)
                 WHERE g.source_system = :s AND g.manifest_sha256 = :b AND p.sha256 = :h AND p.run_id = :r AND p.layer = :l
                   AND u.code = :c AND p.scenario_id = :sc AND p.model_id = :mi AND p.model_version = :mv""",
                      s=SOURCE_SYSTEM, b=f["run"]["bundle_sha256"], h=f["product"]["sha256"], r=f["run"]["run_id"],
                      l=f["product"]["layer"], c=f["product"]["county_iso"], sc=f["product"]["scenario_id"],
                      mi=f["run"]["model_id"], mv=f["run"]["model_version"]).all()
            if len(rows) != 1:
                raise Refused("the record is not evidence for any registered product: no flood product of this database has "
                              "exactly its checksum, run, generation (the run's bundle), model, layer, county and scenario")
            product, gen, unit, limitations, frac, county = rows[0]
            if _x(conn, """SELECT EXISTS (SELECT 1 FROM processing_run pr JOIN processing_input i USING (run_uid)
                                           WHERE pr.generation_uid = CAST(:g AS uuid) AND i.sha256 = :o)
                               OR EXISTS (SELECT 1 FROM flood_product p WHERE p.generation_uid = CAST(:g AS uuid) AND p.sha256 = :o)""",
                  g=gen, o=f["observation_sha256"]).scalar():
                raise Refused("the observation is an input or a product of the run being validated: a model is not validated "
                              "against itself or against the data it was built from")
            try:
                fv = C.assess_validation(f, approvals_in_force(conn))
            except C.ContractViolation as exc:
                raise Refused(f"contract: {exc}") from exc
            if f["result_class"] == "formal" and not _x(conn, "SELECT twin_flood_trusted_writer(session_user)").scalar():
                raise Refused("a FORMAL validation result is registered only through the owner path (an operator step with "
                              "the migration credential: --owner-path) — a runtime credential records exploratory "
                              "comparisons only")
            uid = _x(conn, """
                INSERT INTO flood_validation_evidence (product_uid, generation_uid, bundle_sha256, run_id, product_sha256, model_id,
                        model_version, record_format, record_sha256, record_text, evidence_class, result_class, acceptance,
                        metric, rule_layer, rule_op, rule_value, threshold, hits, misses, false_alarms, compared_cells, csi,
                        observation_sha256, observation_source, threshold_approval_uid, rule_approval_uid)
                VALUES (CAST(:p AS uuid), CAST(:g AS uuid), :b, :r, :h, :mi, :mv, :fmt, :rh, :rt, :ec, :rc, :acc, :m, :rl, :ro,
                        :rv, :thr, :hits, :misses, :fa, :cells, :csi, :oh, CAST(:os AS jsonb), CAST(:ta AS uuid), CAST(:ra AS uuid))
                RETURNING evidence_uid::text""",
                     p=product, g=gen, b=f["run"]["bundle_sha256"], r=f["run"]["run_id"], h=f["product"]["sha256"],
                     mi=f["run"]["model_id"], mv=f["run"]["model_version"], fmt=C.VALIDATION_RECORD_FORMAT,
                     rh=f["record_sha256"], rt=f["record_text"], ec=f["evidence_class"], rc=f["result_class"],
                     acc=f["acceptance"], m=f["metric"], rl=f["rule"]["layer"], ro=f["rule"]["op"], rv=f["rule"]["value"],
                     thr=f["threshold"], hits=f["hits"], misses=f["misses"], fa=f["false_alarms"], cells=f["compared_cells"],
                     csi=f["csi"], oh=f["observation_sha256"], os=json.dumps(f["observation_source"]),
                     ta=fv["threshold_approval_uid"], ra=fv["rule_approval_uid"]).scalar()
            out = {"evidence_uid": uid, "registered": True, "product_uid": product, "result_class": f["result_class"],
                   "acceptance": f["acceptance"], "csi": f["csi"], "coverage_records": 0,
                   "coverage_state": "unchanged (an exploratory comparison is not a validation result)"
                   if f["result_class"] != "formal" else "unchanged"}
            if f["result_class"] != "formal":
                return out
            elevates = bool(_x(conn, "SELECT elevates FROM v_flood_formal_validation WHERE product_uid = CAST(:p AS uuid)",
                               p=product).scalar())
            current = [r[0] for r in _x(conn, "SELECT state::text FROM v_coverage_current WHERE layer = :l "
                                              "AND admin_unit_uid = CAST(:u AS uuid) AND generation_uid = CAST(:g AS uuid)",
                                        l=f["rule"]["layer"], u=unit, g=gen)]
            state = C.coverage_state_for({"sha256": f["product"]["sha256"], "run_id": f["run"]["run_id"]}, fv) if elevates \
                else "processed_awaiting_qc"
            if len(current) != len(C.DIMENSIONS):
                # the current coverage of the layer × county is another generation's (a later run): a validation of this
                # product says nothing about that one
                out["coverage_state"] = "unchanged (the product's generation is not the current coverage of its layer and county)"
                return out
            if state == "processed_awaiting_qc" and not set(current) & set(C.DISCLOSABLE_STATES):
                out["coverage_state"] = "unchanged (no verified formal PASS without a formal FAIL: the state is not lifted)"
                return out
            if state != "processed_awaiting_qc" and set(current) == {state}:
                out["coverage_state"] = f"unchanged (already {state})"
                return out
            r = f["rule"]
            lims = [f"FORMAL {f['acceptance']}: CSI {f['csi']:.4f} against threshold {f['threshold']:g} (approval "
                    f"{fv['threshold_approval_uid']}) under the binary-extent rule {r['layer']} {r['op']} {r['value']:g} "
                    f"(approval {fv['rule_approval_uid']}); observation {f['observation_source']['source_id']}: "
                    f"{f['observation_source']['event']} ({f['observation_source']['event_date']})",
                    "one event, one rule: a regional SCREENING product — not a validated hydraulic model, not a site-level "
                    "depth, not an authoritative warning"] + list(limitations or [])
            cov = [{"l": r["layer"], "u": unit, "d": dim, "s": state,
                    "f": None if dim != "geographic" or frac is None else min(1.0, max(0.0, float(frac))),
                    "o": "{external_reference}", "g": gen,
                    "e": f"flood validation evidence {uid}: record sha256 {f['record_sha256'][:16]}; {county}",
                    "lim": _arr(lims)} for dim in C.DIMENSIONS]
            _rows(conn, _COVERAGE_SQL, cov)
            out.update(coverage_records=len(cov), coverage_state=state)
            return out
    except DBAPIError as exc:
        detail = str(getattr(exc, "orig", None) or exc).strip().splitlines()[0]
        if "twin flood:" in detail:                 # the database's own refusal (migration 0024)
            raise Refused(f"database: {detail}") from exc
        raise


VERIFY = {
    "flood_products_without_hashed_file": """
        SELECT count(*) FROM flood_product f JOIN provenance p USING (provenance_uid)
         WHERE NOT EXISTS (SELECT 1 FROM processing_input i WHERE i.run_uid = p.run_uid
                            AND i.input_path = f.storage_area || ':' || f.rel_path AND i.sha256 = f.sha256)""",
    "flood_products_without_current_coverage": """
        SELECT count(*) FROM flood_product f
         WHERE NOT EXISTS (SELECT 1 FROM v_coverage_current c WHERE c.layer = f.layer AND c.admin_unit_uid = f.admin_unit_uid)""",
    # a flood coverage record that says validated without a verified FORMAL PASS of a product of that layer, county and
    # generation behind it (plain 'validated' is never supported: flood layers are regional screening)
    "flood_coverage_validated_without_formal_proof": """
        SELECT count(*) FROM v_coverage_current c
         WHERE c.layer LIKE 'flood\\_%' AND c.state IN ('validated', 'validated_with_limitations')
           AND (c.state = 'validated'
                OR NOT EXISTS (SELECT 1 FROM v_flood_formal_validation v WHERE v.layer = c.layer
                                AND v.admin_unit_uid = c.admin_unit_uid AND v.generation_uid = c.generation_uid AND v.elevates))""",
    # a product that DECLARES a measured validation (a 0023 column) with no verified formal evidence row: a claim
    "flood_products_declared_measured_without_formal_proof": """
        SELECT count(*) FROM flood_product f
         WHERE f.validation_status <> 'NOT VERIFIED'
           AND NOT EXISTS (SELECT 1 FROM v_flood_formal_validation v WHERE v.product_uid = f.product_uid)""",
    # an evidence row that does not verify (any more): altered, not of its product, an approval withdrawn, a formal row
    # not written by the owner path
    "flood_validation_evidence_not_verified": """
        SELECT count(*) FROM flood_validation_evidence e
         WHERE twin_flood_evidence_refusal(e) IS NOT NULL
            OR (e.result_class = 'formal' AND NOT twin_flood_trusted_writer(e.recorded_by))""",
    "flood_rainfall_products_under_another_provider": """
        SELECT count(*) FROM flood_product f
         WHERE (f.layer = 'flood_rainfall_upstream_volume_tamsat_v3_1') <> (coalesce(f.scenario ->> 'rainfall_source_id', '') = 'rain.tamsat_v3_1')
            OR (f.layer = 'flood_rainfall_upstream_volume_imerg_v07b') <> (coalesce(f.scenario ->> 'rainfall_source_id', '') = 'rain.gpm_imerg_v07b')""",
    "flood_products_at_30m_or_coarser_not_labelled_regional": """
        SELECT count(*) FROM flood_product WHERE resolution_m >= 30 AND resolution_label <> 'regional'""",
    "flood_products_without_scenario_or_date": """
        SELECT count(*) FROM flood_product WHERE scenario_id = '' OR isempty(scenario_date)
            OR coalesce(scenario ->> 'description', '') = ''""",
}


def verify(engine) -> Dict[str, int]:
    with engine.connect() as conn:
        return {k: int(conn.execute(text(q)).scalar()) for k, q in VERIFY.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.ingest_flood", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bundle", type=Path, nargs="?")
    ap.add_argument("--run-dir", type=Path, help="re-hash every file of the bundle in this run directory first")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--coverage-only", action="store_true", help="record only the states of layers without a product")
    ap.add_argument("--validation-record", type=Path, help="register a pe-flood-validation/2 record of ONE registered product "
                    "(exploratory: stored, no state changes; formal: only under the Project Owner's registered approvals)")
    ap.add_argument("--owner-path", action="store_true", help="with --validation-record: connect with the migration "
                    "credential (TWIN_MIGRATION_DATABASE_URL) — the only path that registers a FORMAL result. It supplies "
                    "no approval: approvals are rows of flood_validation_approval")
    a = ap.parse_args(argv)
    if a.bundle is None and not (a.coverage_only or a.verify_only or a.validation_record):
        ap.error("a bundle is required unless --coverage-only, --verify-only or --validation-record is given")
    if a.owner_path and not a.validation_record:
        ap.error("--owner-path is only for --validation-record")
    from PE.twin import db
    try:
        eng = db.migration_engine() if a.owner_path else db.runtime_engine(verify=True, application_name="twin-ingest-flood")
    except (db.ConfigurationError, db.NotReady) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        out = {}
        if a.validation_record:
            try:
                rec = json.loads(a.validation_record.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise Refused(f"validation record unreadable: {exc}") from exc
            out["validation"] = register_validation(eng, rec, check_ready=a.owner_path)
        elif a.coverage_only:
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
