"""Validated, idempotent ingestion of an infrastructure dataset into the twin database (migration 0026).

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
    python -m PE.twin.ingest_infrastructure BUNDLE.json           # check against the contract, then ingest
    python -m PE.twin.ingest_infrastructure BUNDLE.json --check   # contract check only: nothing is written
    python -m PE.twin.ingest_infrastructure --verify-only         # post-ingestion verification only

BUNDLE.json is a `pe-infrastructure-bundle/1` document: a dataset header (source identity, version, source date,
licence state, synthetic flag, CRS) and records (source record id, family, type, sensitivity class and its basis,
county, class / owner-operator / source date or their declared absence, geometry). The SHA-256 it declares over its
own content shows that it was not altered — not who wrote it.

Everything is checked BEFORE anything is written — one record that breaks the contract refuses the whole bundle
(twin/infrastructure_contract.py):

  * a record without source lineage, sensitivity class (06 §2: C0 or C4 — no default), valid geometry or a known CRS
    is refused; a utility asset that is not C4 is refused;
  * a dataset whose licence / agreement state in the catalogue does not permit ingestion is refused. In this version
    that is EVERY real source (03 §G: not acquired, licence or agreement unresolved) — and the database refuses it too
    (no real source is registered in data_source; the dataset trigger of 0026 requires a verified licence and the
    Owner's authorisation);
  * a synthetic dataset is recorded as synthetic — simulated generation, simulation run, simulated assets, the synthetic
    source, the label SYNTHETIC — and writes NO coverage record: it never makes a family look acquired.

What is written, in ONE transaction, as the runtime role (twin_worker), after the readiness gate:
  dataset_generation + publication_event · one processing_run (and, for a synthetic dataset, its simulation_run) · a
  provenance row per county × family · infrastructure_dataset · per record: asset (a permanent identity minted by the
  database, ADR-0003), asset_geometry_version (EPSG:4326, transformed from the declared CRS by PostGIS),
  asset_xref (the source record id) and infrastructure_asset (the register row with the sensitivity class). The
  database derives the generalised public cell of a C4 asset where the dataset records that decision.

Nothing existing is changed. Re-ingesting a bundle is a no-op (keyed by its SHA-256). A second dataset that names a
source record that is already registered is REFUSED: matching a new version of a source to existing identities is
not built (it is identity matching, M5 — never a second identity for the same asset). The counties' administrative
units must exist: an infrastructure bundle never creates geography.
Exit status: 0 done / verified, 1 refused or verification findings, 2 usage / configuration / connection.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from pathlib import Path
from typing import Dict

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from PE.twin import infrastructure_contract as C

SOURCE_SYSTEM = C.SOURCE_SYSTEM
MAX_RECORDS = 200_000


class Refused(RuntimeError):
    pass


def body_sha256(doc: dict) -> str:
    body = {k: v for k, v in doc.items() if k != "bundle_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def check_bundle(doc) -> dict:
    """The bundle as a whole: format, self-hash, the dataset header, every record against the contract, no duplicate
    source record. Raises Refused."""
    if not isinstance(doc, dict) or doc.get("format") != C.BUNDLE_FORMAT:
        raise Refused(f"bundle format {doc.get('format') if isinstance(doc, dict) else None!r} is not {C.BUNDLE_FORMAT!r}")
    if doc.get("contract_version") != C.CONTRACT_VERSION:
        raise Refused(f"contract version {doc.get('contract_version')!r} is not {C.CONTRACT_VERSION!r}")
    if doc.get("bundle_sha256") != body_sha256(doc):
        raise Refused("bundle content does not match its declared SHA-256 (edited after it was written?)")
    try:
        C.check_dataset(doc.get("dataset"))
    except C.ContractViolation as exc:
        raise Refused(f"contract: {exc}") from exc
    records = doc.get("records")
    if not isinstance(records, list) or not records:
        raise Refused("bundle has no records")
    if len(records) > MAX_RECORDS:
        raise Refused(f"bundle has {len(records)} records; the limit of one bundle is {MAX_RECORDS}")
    seen = set()
    for r in records:
        try:
            C.check_record(r, doc["dataset"])
        except C.ContractViolation as exc:
            raise Refused(f"contract: {exc}") from exc
        if r["source_record_id"] in seen:
            raise Refused(f"source record {r['source_record_id']!r} appears more than once")
        seen.add(r["source_record_id"])
    return doc


def load_bundle(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"bundle unreadable: {exc}") from exc
    return check_bundle(doc)


def _x(conn, sql, **kw):
    return conn.execute(text(sql), kw)


def _arr(items) -> str:
    return "{" + ",".join('"' + str(x).replace("\\", "\\\\").replace('"', '\\"') + '"' for x in items) + "}"


_GEOM = "ST_Force2D(ST_Transform(ST_SetSRID(ST_GeomFromGeoJSON(x.g), :srid), 4326))"

# every geometry, as PostGIS reads it: valid, not empty, inside the lon/lat bounds after the transformation, and
# touching the county it is reported under when that county has a boundary — the first offender refuses the bundle
_GEOMETRY_CHECK = f"""
    WITH rec AS (
        SELECT x.id, x.u, {_GEOM} AS geom
          FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(id text, u text, g text))
    SELECT r.id,
           CASE WHEN ST_IsEmpty(r.geom) THEN 'empty geometry'
                WHEN NOT ST_IsValid(r.geom) THEN 'invalid geometry: ' || ST_IsValidReason(r.geom)
                WHEN ST_XMin(r.geom) < -180 OR ST_XMax(r.geom) > 180 OR ST_YMin(r.geom) < -90 OR ST_YMax(r.geom) > 90
                    THEN 'outside EPSG:4326 bounds after transformation'
                WHEN EXISTS (SELECT 1 FROM admin_boundary_version b WHERE b.admin_unit_uid = CAST(r.u AS uuid))
                     AND NOT EXISTS (SELECT 1 FROM admin_boundary_version b
                                      WHERE b.admin_unit_uid = CAST(r.u AS uuid) AND ST_Intersects(b.geom, r.geom))
                    THEN 'does not touch the county it is reported under (axis order or CRS?)'
           END AS problem
      FROM rec r ORDER BY r.id"""


def _units(conn) -> Dict[str, str]:
    return dict(_x(conn, "SELECT code, admin_unit_uid::text FROM admin_unit WHERE code = ANY(:c) AND level = 'county'",
                   c=list(C.COUNTIES)).all())


def ingest(engine, doc: dict, *, check_ready: bool = True) -> dict:
    from PE.twin import schema_check
    check_bundle(doc)
    d, records, sha = doc["dataset"], doc["records"], doc["bundle_sha256"]
    ext_id = f"infrastructure-{sha[:20]}"
    synthetic = d["synthetic"]
    origin = "simulated" if synthetic else "external_reference"
    srid = int(d["crs"].split(":")[1])
    try:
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
            # the source must be one the DATABASE knows (data_source is written by migrations only)
            src = _x(conn, "SELECT origin_class::text, licence_verified, internal_use FROM data_source WHERE source_id = :s",
                     s=d["source_id"]).first()
            if src is None:
                raise Refused(f"source {d['source_id']!r} is not a registered data source of this twin: a source is "
                              f"registered by a reviewed migration that records its licence state, never by a bundle")
            if (src[0] == "simulated") is not synthetic:
                raise Refused(f"source {d['source_id']!r} has origin {src[0]!r}: the synthetic flag of the dataset does not agree")
            if not synthetic and not (src[1] and src[2] == "authorized_internal_engineering"):
                raise Refused(f"source {d['source_id']!r} may not be ingested: licence verified {src[1]}, internal use {src[2]!r}")
            units = _units(conn)
            missing = sorted({r["county_iso"] for r in records} - set(units))
            if missing:
                raise Refused(f"no administrative unit for {missing}: the county boundaries are not ingested in this database "
                              f"(an infrastructure bundle never creates geography)")
            # identity: a source record is registered once — a new version of a source needs identity matching (M5)
            dup = _x(conn, "SELECT external_id FROM asset_xref WHERE source_id = :s AND valid_to IS NULL AND external_id = ANY(:ids) "
                           "ORDER BY 1 LIMIT 3", s=d["source_id"], ids=[r["source_record_id"] for r in records]).all()
            if dup:
                raise Refused(f"source record(s) {[x[0] for x in dup]} of {d['source_id']} are already registered: ingesting a new "
                              f"version of a source needs identity matching against the existing assets, which is not built — "
                              f"a second identity for the same asset is never created")
            rows = [{"id": r["source_record_id"], "u": units[r["county_iso"]], "g": json.dumps(r["geometry"])} for r in records]
            try:
                with conn.begin_nested():
                    problems = [(i, p) for i, p in _x(conn, _GEOMETRY_CHECK, rows=json.dumps(rows), srid=srid) if p]
            except DBAPIError as exc:
                detail = str(getattr(exc, "orig", exc)).strip().splitlines()[0]
                raise Refused(f"a geometry cannot be read or transformed from {d['crs']}: {detail}") from None
            if problems:
                raise Refused(f"geometry of record {problems[0][0]!r}: {problems[0][1]}"
                              + (f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""))

            gen = _x(conn, """INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256,
                                  manifest_schema_version, created_at, producer, origin_summary, manifest)
                              VALUES (:s, :g, :h, 1, now(), CAST(:p AS jsonb), CAST(:o AS data_origin[]), CAST(:m AS jsonb))
                              RETURNING generation_uid::text""",
                     s=SOURCE_SYSTEM, g=ext_id, h=sha, o=_arr([origin]),
                     p=json.dumps({"tool": "PE.twin.ingest_infrastructure", "bundle_format": doc["format"],
                                   "contract_version": doc["contract_version"]}),
                     m=json.dumps({"format": doc["format"], "contract_version": doc["contract_version"], "dataset": d,
                                   "record_count": len(records), "synthetic": synthetic})).scalar()
            _x(conn, "INSERT INTO publication_event (generation_uid, source_system, scope, action, reason) "
                     "VALUES (CAST(:g AS uuid), :s, 'generation', 'registered', :r)", g=gen, s=SOURCE_SYSTEM,
               r=f"bundle sha256 {sha}; {len(records)} infrastructure records of {d['source_id']} {d['source_version']}"
                 + ("; SYNTHETIC TEST FIXTURE — not real infrastructure" if synthetic else ""))
            run_kind = "simulation" if synthetic else "ingest"
            run = _x(conn, """INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters)
                              VALUES (CAST(:g AS uuid), 'infrastructure', :k, 'PE.twin.ingest_infrastructure', :tv, :c,
                                      CAST(:p AS jsonb)) RETURNING run_uid::text""",
                     g=gen, k=run_kind, tv=C.CONTRACT_VERSION, c=f"bundle:{sha[:16]}",
                     p=json.dumps({"source_crs": d["crs"], "storage_crs": C.STORAGE_CRS, "records": len(records)})).scalar()
            if synthetic:
                gdoc = d["generator"]
                _x(conn, """INSERT INTO simulation_run (run_uid, generator, generator_version, random_seed, seed_derivation,
                                scenario, parameters, crs, units, missing_metadata)
                            VALUES (CAST(:r AS uuid), :t, :v, :seed, 'fixed', :sc, CAST(:p AS jsonb), :crs, NULL, '{units}')""",
                   r=run, t=str(gdoc["tool"]), v=str(gdoc.get("version") or "1"), seed=int(gdoc["seed"]),
                   sc=str(gdoc.get("scenario") or C.SYNTHETIC_NOTE), p=json.dumps(gdoc.get("parameters") or {}), crs=d["crs"])
            limitations = ([C.SYNTHETIC_NOTE] if synthetic else []) + [
                "positional accuracy NOT VERIFIED: no independent reference sample (05 §6.8)",
                "attributes are the source's statements; none is professionally verified"]
            prov = {}
            for iso, fam in sorted({(r["county_iso"], r["family"]) for r in records}):
                prov[(iso, fam)] = _x(conn, """
                    INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id,
                                            source_classification, source_ref, run_uid, run_kind, method, limitations, crs,
                                            quality, review_state, access_class)
                    VALUES (CAST(:g AS uuid), :s, :l, CAST(:o AS data_origin), CAST(:b AS data_origin[]), :src, :sc, :ref,
                            CAST(:r AS uuid), :k, :m, CAST(:lim AS text[]), :crs, CAST(:q AS jsonb), 'unreviewed', :ac)
                    RETURNING provenance_uid::text""",
                    g=gen, s=f"infrastructure:{iso}", l=C.FAMILIES[fam]["layer"], o=origin, b=_arr([origin]), src=d["source_id"],
                    sc="synthetic" if synthetic else "external register", ref=f"{d['catalogue_ref']} {d['source_version']}",
                    r=run, k=run_kind, m=f"ingested under {C.CONTRACT_VERSION}; geometry transformed {d['crs']} → {C.STORAGE_CRS}",
                    lim=_arr(limitations), crs=C.STORAGE_CRS,
                    q=json.dumps({"synthetic": synthetic, "positional_accuracy": C.NOT_VERIFIED, "source_date": d["source_date"]}),
                    # the provenance row itself names no asset; its access class is the widest class of its records
                    ac="institutional" if any(r["sensitivity_class"] == "C4" and (r["county_iso"], r["family"]) == (iso, fam)
                                              for r in records) else "public").scalar()
            dataset = _x(conn, """
                INSERT INTO infrastructure_dataset (generation_uid, source_id, catalogue_ref, contract_version, source_version,
                    source_date, licence, licence_state, agreement_ref, is_synthetic, labels, crs_declared, bundle_sha256,
                    record_count, c4_public_disclosure, c4_disclosure_decision_ref)
                VALUES (CAST(:g AS uuid), :src, :cat, :cv, :sv, CAST(:sd AS date), :lic, :ls, :ag, :syn, CAST(:lab AS text[]),
                        :crs, :h, :n, :c4, :c4ref) RETURNING dataset_uid::text""",
                g=gen, src=d["source_id"], cat=d["catalogue_ref"], cv=doc["contract_version"], sv=d["source_version"],
                sd=d["source_date"], lic=d["licence"], ls=d["licence_state"], ag=d.get("agreement_ref"), syn=synthetic,
                lab=_arr(d["labels"]), crs=d["crs"], h=sha, n=len(records), c4=d["c4_public_disclosure"],
                c4ref=d.get("c4_disclosure_decision_ref")).scalar()

            full = [{"a": str(uuid.uuid4()), "id": r["source_record_id"], "u": units[r["county_iso"]], "f": r["family"],
                     "k": C.FAMILIES[r["family"]]["kind"], "t": r["asset_type"], "sc": r["sensitivity_class"],
                     "sb": r["sensitivity_basis"].strip(), "ac": r.get("asset_class"), "oo": r.get("owner_operator"),
                     "sd": r.get("source_date"), "mm": _arr(r["missing_metadata"]), "g": json.dumps(r["geometry"]),
                     "pv": prov[(r["county_iso"], r["family"])]} for r in records]
            payload = json.dumps(full)
            cols = ("x(a text, id text, u text, f text, k text, t text, sc text, sb text, ac text, oo text, sd date, mm text, "
                    "g text, pv text)")
            _x(conn, f"""INSERT INTO asset (asset_uid, wsp_id, kind, origin_class)
                         SELECT CAST(x.a AS uuid), twin_mint_wsp_id(x.k), x.k, CAST(:o AS data_origin)
                           FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS {cols}""", rows=payload, o=origin)
            _x(conn, f"""INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid)
                         SELECT CAST(x.a AS uuid), 1, {_GEOM}, CAST(x.pv AS uuid)
                           FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS {cols}""", rows=payload, srid=srid)
            _x(conn, f"""INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, review_state)
                         SELECT CAST(x.a AS uuid), :src, x.id, :sv, 'source_record_id', 'unreviewed'
                           FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS {cols}""", rows=payload, src=d["source_id"],
               sv=d["source_version"])
            _x(conn, f"""INSERT INTO infrastructure_asset (asset_uid, dataset_uid, admin_unit_uid, family, asset_kind, asset_type,
                             sensitivity_class, sensitivity_basis, asset_class, owner_operator, source_date, missing_metadata,
                             source_record_id, geometry_type, is_synthetic, provenance_uid)
                         SELECT CAST(x.a AS uuid), CAST(:d AS uuid), CAST(x.u AS uuid), x.f, x.k, x.t, x.sc, x.sb, x.ac, x.oo, x.sd,
                                CAST(x.mm AS text[]), x.id, 'stamped', :syn, CAST(x.pv AS uuid)
                           FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS {cols}""", rows=payload, d=dataset, syn=synthetic)
            n_cov = 0
            if not synthetic:
                # a real dataset is acquired and registered — never validated (no reference sample; 0026 refuses it too)
                cov = [{"l": C.FAMILIES[fam]["layer"], "u": units[iso], "d": dim, "g": gen,
                        "e": f"infrastructure bundle {sha[:16]}: {d['catalogue_ref']} {d['source_version']}",
                        "lim": _arr(["positional accuracy NOT VERIFIED: no independent reference sample (05 §6.8)",
                                     "a registered record is the source's statement, not a verified asset"])}
                       for iso, fam in sorted(prov) for dim in ("geographic", "inventory")]
                _x(conn, """INSERT INTO coverage_record (layer, admin_unit_uid, dimension, state, fraction, origin_basis,
                                generation_uid, evaluated_at, evidence_ref, limitations)
                            SELECT x.l, CAST(x.u AS uuid), CAST(x.d AS coverage_dimension), 'processed_awaiting_qc', NULL,
                                   '{external_reference}', CAST(x.g AS uuid), now(), x.e, CAST(x.lim AS text[])
                              FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(l text, u text, d text, g text, e text, lim text)""",
                   rows=json.dumps(cov))
                n_cov = len(cov)
            by_class = {c: sum(1 for r in records if r["sensitivity_class"] == c) for c in sorted(C.SENSITIVITY)}
            return {"generation_uid": gen, "dataset_uid": dataset, "registered": True, "synthetic": synthetic,
                    "assets": len(full), "by_sensitivity_class": by_class, "provenance_records": len(prov),
                    "coverage_records": n_cov,
                    "coverage_note": "a synthetic dataset writes no coverage record: the family stays not acquired"
                                     if synthetic else "registered, awaiting QC; positional accuracy NOT VERIFIED"}
    except DBAPIError as exc:
        # the database's own refusal (a guard of 0026, a constraint): nothing was written
        detail = str(getattr(exc, "orig", exc)).strip().splitlines()[0]
        raise Refused(f"the database refused the dataset: {detail}") from None


VERIFY = {
    "infrastructure_kind_assets_without_register_row": """
        SELECT count(*) FROM asset a WHERE a.kind = ANY(:kinds)
           AND NOT EXISTS (SELECT 1 FROM infrastructure_asset i WHERE i.asset_uid = a.asset_uid)""",
    "register_rows_without_sensitivity_class": """
        SELECT count(*) FROM infrastructure_asset WHERE sensitivity_class IS NULL OR sensitivity_class NOT IN ('C0', 'C4')""",
    "utility_assets_not_c4": "SELECT count(*) FROM infrastructure_asset WHERE family = 'utility' AND sensitivity_class <> 'C4'",
    "register_rows_without_current_geometry": """
        SELECT count(*) FROM infrastructure_asset i
         WHERE NOT EXISTS (SELECT 1 FROM asset_geometry_version v WHERE v.asset_uid = i.asset_uid AND v.superseded_at IS NULL
                              AND ST_SRID(v.geom) = 4326 AND ST_IsValid(v.geom))""",
    "register_rows_without_source_reference": """
        SELECT count(*) FROM infrastructure_asset i JOIN infrastructure_dataset d USING (dataset_uid)
         WHERE NOT EXISTS (SELECT 1 FROM asset_xref x WHERE x.asset_uid = i.asset_uid AND x.source_id = d.source_id
                              AND x.external_id = i.source_record_id)""",
    "synthetic_flag_disagreements": """
        SELECT count(*) FROM infrastructure_asset i JOIN infrastructure_dataset d USING (dataset_uid)
          JOIN asset a USING (asset_uid) JOIN provenance p ON p.provenance_uid = i.provenance_uid
         WHERE i.is_synthetic <> d.is_synthetic OR i.is_synthetic <> (a.origin_class = 'simulated')
            OR i.is_synthetic <> p.rests_on_simulation OR d.is_synthetic <> (d.source_id = 'm10.synthetic_fixture')""",
    "infrastructure_coverage_validated_or_synthetic": """
        SELECT count(*) FROM coverage_record c
         WHERE c.layer LIKE 'infrastructure\\_%' AND (c.state IN ('validated', 'validated_with_limitations')
                                                     OR 'simulated' = ANY (c.origin_basis))""",
    "generalised_cells_finer_than_the_grid": """
        SELECT count(*) FROM infrastructure_public_generalised
         WHERE cell_size_m < 500 OR ST_AsBinary(cell) <> ST_AsBinary(twin_infrastructure_generalise(cell))""",
}


def verify(engine) -> Dict[str, int]:
    """Run as the registrar (twin_worker): a credential under row security would not see the rows it has to count."""
    with engine.connect() as conn:
        return {k: int(conn.execute(text(q), {"kinds": list(C.KINDS)} if ":kinds" in q else {}).scalar())
                for k, q in VERIFY.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.ingest_infrastructure", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("bundle", type=Path, nargs="?")
    ap.add_argument("--check", action="store_true", help="check the bundle against the contract; write nothing")
    ap.add_argument("--verify-only", action="store_true")
    a = ap.parse_args(argv)
    if a.bundle is None and not a.verify_only:
        ap.error("a bundle is required unless --verify-only is given")
    if a.check:
        try:
            doc = load_bundle(a.bundle)
        except Refused as exc:
            print(f"REFUSED: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"contract": C.CONTRACT_VERSION, "records": len(doc["records"]), "synthetic": doc["dataset"]["synthetic"],
                          "status": "meets the contract (nothing was written)"}, indent=2))
        return 0
    from PE.twin import db
    try:
        eng = db.runtime_engine(verify=True, application_name="twin-ingest-infrastructure")
    except (db.ConfigurationError, db.NotReady) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        out = {}
        if not a.verify_only:
            out["ingest"] = ingest(eng, load_bundle(a.bundle), check_ready=False)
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
