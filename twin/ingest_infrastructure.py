"""Validated, idempotent, multi-source ingestion of an infrastructure dataset into the twin (migrations 0026 + 0027).

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin
    python -m PE.twin.ingest_infrastructure BUNDLE.json           # check against the contract, then ingest
    python -m PE.twin.ingest_infrastructure BUNDLE.json --check   # contract check only: nothing is written
    python -m PE.twin.ingest_infrastructure --verify-only         # post-ingestion verification only

BUNDLE.json is a `pe-infrastructure-bundle/2` document: a dataset header (source identity, version, source date,
licence state, evidence kind, synthetic flag, CRS, C4 disclosure) and records (source record id, family, type,
sensitivity class and its basis, county, class / owner-operator / source date or their declared absence, geometry —
and optionally the physical dam of a dam-internal component, cross-references the record itself declares to records of
OTHER sources, a source-stated positional uncertainty and verbatim source attributes). The SHA-256 it declares over its
own content shows that it was not altered — not who wrote it.

Everything is checked BEFORE anything is written — one record that breaks the contract refuses the whole bundle
(twin/infrastructure_contract.py); a real source is refused (03 §G: not acquired) by the contract AND the database; a
generalised disclosure of C4 needs a VERIFIED Owner decision that is in force and names this source version.

RECONCILIATION (contract rule 6; migration 0027 infrastructure_observation). Every record becomes an observation that
keeps its identifier, version, observation date, checksums, attributes and geometry. Then, per record:
  * same source, same source record id as a registered asset       → `same_source_record` (a new version: no new wsp_id)
  * a cross-reference the record declares names exactly ONE asset  → `declared_cross_reference` (+1 asset_xref)
  * … names more than one asset, or conflicts in family / class    → `unmerged_review` (no identity touched)
  * no identifier match, a record of ANOTHER source within
    REVIEW_PROXIMITY_M of the same family                          → `unmerged_review` (proximity never merges)
  * otherwise                                                       → `new_identity` (a wsp_id is minted); a record whose
    geometry duplicates another record of the SAME source is kept as its own identity and flagged pending review
Conflicting values (type, class, operator, date, geometry offset) are recorded on the observation; the register row is
never overwritten. Re-ingesting a bundle is a no-op (keyed by its SHA-256); a source version is ingested once.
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
from PE.twin import infrastructure_owner_decisions as OD

SOURCE_SYSTEM = C.SOURCE_SYSTEM
MAX_RECORDS = 200_000


class Refused(RuntimeError):
    pass


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def body_sha256(doc: dict) -> str:
    return _sha({k: v for k, v in doc.items() if k != "bundle_sha256"})


def check_bundle(doc) -> dict:
    """The bundle as a whole: format, self-hash, the dataset header, every record against the contract, no duplicate
    source record, components bound to a physical dam. Raises Refused."""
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
    try:
        C.check_components(records)
    except C.ContractViolation as exc:
        raise Refused(f"contract: {exc}") from exc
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

_INTERNAL = "(" + ", ".join(f"'{t}'" for t in C.DAM_INTERNAL_TYPES) + ")"
# registered assets of the same family (physical vs dam-internal kept apart) within REVIEW_PROXIMITY_M of a record that
# no identifier matched (the index ix_asset_geometry_geom serves the && pre-filter)
_NEAR_REGISTERED = f"""
    WITH s AS (SELECT x.id, x.f AS family, x.t IN {_INTERNAL} AS internal, {_GEOM} AS geom
                 FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(id text, f text, t text, g text))
    SELECT s.id, i.asset_uid::text, d.source_id, i.source_record_id,
           round(ST_Distance(s.geom::geography, v.geom::geography)::numeric, 3)::float8 AS distance_m,
           round(ST_HausdorffDistance(ST_Transform(s.geom, 32737), ST_Transform(v.geom, 32737))::numeric, 3)::float8 AS hausdorff_m
      FROM s
      JOIN asset_geometry_version v ON v.superseded_at IS NULL AND v.geom && ST_Expand(s.geom, :deg)
      JOIN infrastructure_asset i ON i.asset_uid = v.asset_uid AND i.family = s.family
                                 AND (i.asset_type IN {_INTERNAL}) = s.internal
      JOIN infrastructure_dataset d ON d.dataset_uid = i.dataset_uid
     WHERE ST_DWithin(s.geom::geography, v.geom::geography, :near)"""
# the Hausdorff distance (metres, EPSG:32737) of candidate pairs of records of THIS bundle (one source)
_PAIR_HAUSDORFF = """
    SELECT x.a, x.b, ST_HausdorffDistance(ST_Transform(ST_SetSRID(ST_GeomFromGeoJSON(x.ga), :srid), 32737),
                                          ST_Transform(ST_SetSRID(ST_GeomFromGeoJSON(x.gb), :srid), 32737))
      FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(a text, b text, ga text, gb text)"""


def _bundle_duplicate_pairs(records: list, srid: int) -> list:
    """Candidate pairs of records of one bundle whose geometries could be within DUPLICATE_LOOKING_M (Hausdorff): a
    Hausdorff distance of at most d moves every bounding-box coordinate by at most d, so pairs are sought among
    neighbouring cells of the lower-left corner (the database then measures each pair)."""
    cell = 2e-5 if srid in (4326, 4210) else 2.0 * C.DUPLICATE_LOOKING_M
    buckets: dict = {}
    for r in records:
        pts = C._positions(r["geometry"])
        key = (r["family"], C.is_dam_internal(r["asset_type"]), int(min(p[0] for p in pts) // cell), int(min(p[1] for p in pts) // cell))
        buckets.setdefault(key, []).append(r)
    pairs = set()
    for (fam, internal, bx, by), members in buckets.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other in buckets.get((fam, internal, bx + dx, by + dy), ()):
                    for r in members:
                        if r["source_record_id"] < other["source_record_id"]:
                            pairs.add((r["source_record_id"], other["source_record_id"]))
    return sorted(pairs)


def _units(conn) -> Dict[str, str]:
    return dict(_x(conn, "SELECT code, admin_unit_uid::text FROM admin_unit WHERE code = ANY(:c) AND level = 'county'",
                   c=list(C.COUNTIES)).all())


def _conflicts(r: dict, reg: dict) -> dict:
    """What this observation states differently from the register row (both are kept; nothing is overwritten)."""
    out = {}
    for key in ("asset_type", "asset_class", "owner_operator", "source_date"):
        ours, theirs = r.get(key), reg.get(key)
        theirs = theirs.isoformat() if hasattr(theirs, "isoformat") else theirs
        if ours != theirs:
            out[key] = {"register": theirs, "observation": ours}
    return out


def _check_generalisation(conn, d: dict) -> None:
    """Application-level mirror of trg_infrastructure_dataset_decision (0027): the referenced decision exists, is a
    generalisation decision, its key is in force, and it names this source version."""
    if d["c4_public_disclosure"] != "generalised":
        return
    row = conn.execute(text(OD.IN_FORCE_SQL), {"u": d["c4_disclosure_decision_uid"]}).first()
    if row is None or row[1] != "infrastructure_c4_public_generalisation":
        raise Refused("generalised disclosure of C4: the referenced Owner decision does not exist or is not a "
                      "generalisation decision (a text reference is not proof)")
    if not row[4]:
        raise Refused(f"generalised disclosure of C4: the Owner decision is not in force (key {row[3]} revoked, expired or "
                      f"not registered)")
    if (row[2].get("source_id"), row[2].get("source_version")) != (d["source_id"], d["source_version"]):
        raise Refused("generalised disclosure of C4: the Owner decision names another source version")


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
            src = _x(conn, "SELECT origin_class::text, licence_verified, internal_use FROM data_source WHERE source_id = :s",
                     s=d["source_id"]).first()
            if src is None:
                raise Refused(f"source {d['source_id']!r} is not a registered data source of this twin: a source is "
                              f"registered by a reviewed migration that records its licence state, never by a bundle")
            if (src[0] == "simulated") is not synthetic:
                raise Refused(f"source {d['source_id']!r} has origin {src[0]!r}: the synthetic flag of the dataset does not agree")
            if not synthetic and not (src[1] and src[2] == "authorized_internal_engineering"):
                raise Refused(f"source {d['source_id']!r} may not be ingested: licence verified {src[1]}, internal use {src[2]!r}")
            if _x(conn, "SELECT 1 FROM infrastructure_dataset WHERE source_id = :s AND source_version = :v",
                  s=d["source_id"], v=d["source_version"]).first():
                raise Refused(f"version {d['source_version']!r} of {d['source_id']} is already ingested from another bundle: "
                              f"a source version is ingested once (a correction is a new version)")
            _check_generalisation(conn, d)
            units = _units(conn)
            missing = sorted({r["county_iso"] for r in records} - set(units))
            if missing:
                raise Refused(f"no administrative unit for {missing}: the county boundaries are not ingested in this database "
                              f"(an infrastructure bundle never creates geography)")
            rows = [{"id": r["source_record_id"], "u": units[r["county_iso"]], "g": json.dumps(r["geometry"]),
                     "f": r["family"], "t": r["asset_type"]} for r in records]
            try:
                with conn.begin_nested():
                    problems = [(i, p) for i, p in _x(conn, _GEOMETRY_CHECK, rows=json.dumps(rows), srid=srid) if p]
            except DBAPIError as exc:
                detail = str(getattr(exc, "orig", exc)).strip().splitlines()[0]
                raise Refused(f"a geometry cannot be read or transformed from {d['crs']}: {detail}") from None
            if problems:
                raise Refused(f"geometry of record {problems[0][0]!r}: {problems[0][1]}"
                              + (f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""))

            plan = _reconcile(conn, d, records, rows, units, srid)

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
                     p=json.dumps({"source_crs": d["crs"], "storage_crs": C.STORAGE_CRS, "records": len(records),
                                   "review_proximity_m": C.REVIEW_PROXIMITY_M, "duplicate_looking_m": C.DUPLICATE_LOOKING_M})).scalar()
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
                    sc="synthetic" if synthetic else f"external source ({d['evidence_kind']})",
                    ref=f"{d['catalogue_ref']} {d['source_version']}",
                    r=run, k=run_kind, m=f"ingested under {C.CONTRACT_VERSION}; geometry transformed {d['crs']} → {C.STORAGE_CRS}",
                    lim=_arr(limitations), crs=C.STORAGE_CRS,
                    q=json.dumps({"synthetic": synthetic, "positional_accuracy": C.NOT_VERIFIED, "source_date": d["source_date"],
                                  "evidence_kind": d["evidence_kind"]}),
                    ac="institutional" if any(r["sensitivity_class"] == "C4" and (r["county_iso"], r["family"]) == (iso, fam)
                                              for r in records) else "public").scalar()
            dataset = _x(conn, """
                INSERT INTO infrastructure_dataset (generation_uid, source_id, catalogue_ref, contract_version, source_version,
                    source_date, licence, licence_state, agreement_ref, is_synthetic, labels, crs_declared, bundle_sha256,
                    record_count, c4_public_disclosure, c4_disclosure_decision_ref, c4_disclosure_decision_uid, evidence_kind)
                VALUES (CAST(:g AS uuid), :src, :cat, :cv, :sv, CAST(:sd AS date), :lic, :ls, :ag, :syn, CAST(:lab AS text[]),
                        :crs, :h, :n, :c4, NULL, CAST(:c4uid AS uuid), :ek) RETURNING dataset_uid::text""",
                g=gen, src=d["source_id"], cat=d["catalogue_ref"], cv=doc["contract_version"], sv=d["source_version"],
                sd=d["source_date"], lic=d["licence"], ls=d["licence_state"], ag=d.get("agreement_ref"), syn=synthetic,
                lab=_arr(d["labels"]), crs=d["crs"], h=sha, n=len(records), c4=d["c4_public_disclosure"],
                c4uid=d.get("c4_disclosure_decision_uid"), ek=d["evidence_kind"]).scalar()

            by_id = {r["source_record_id"]: r for r in records}
            new = [rid for rid, p in plan.items() if p["reconciliation"] == "new_identity"]
            full = [{"a": plan[rid]["asset_uid"], "id": rid, "u": units[by_id[rid]["county_iso"]], "f": by_id[rid]["family"],
                     "k": C.FAMILIES[by_id[rid]["family"]]["kind"], "t": by_id[rid]["asset_type"],
                     "sc": by_id[rid]["sensitivity_class"], "sb": by_id[rid]["sensitivity_basis"].strip(),
                     "ac": by_id[rid].get("asset_class"), "oo": by_id[rid].get("owner_operator"), "sd": by_id[rid].get("source_date"),
                     "mm": _arr(by_id[rid]["missing_metadata"]), "g": json.dumps(by_id[rid]["geometry"]),
                     "pv": prov[(by_id[rid]["county_iso"], by_id[rid]["family"])]} for rid in new]
            if full:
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
            # a second source's identifier on an existing identity (one asset, many cross-references)
            xrefs = [{"a": p["asset_uid"], "id": rid} for rid, p in plan.items() if p["reconciliation"] == "declared_cross_reference"]
            if xrefs:
                _x(conn, """INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, review_state)
                            SELECT CAST(x.a AS uuid), :src, x.id, :sv, 'declared_cross_reference', 'unreviewed'
                              FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(a text, id text)""",
                   rows=json.dumps(xrefs), src=d["source_id"], sv=d["source_version"])
            obs = [{"id": r["source_record_id"], "a": plan[r["source_record_id"]]["asset_uid"], "u": units[r["county_iso"]],
                    "f": r["family"], "t": r["asset_type"], "sc": r["sensitivity_class"], "od": r.get("source_date"),
                    "rs": _sha(r), "gs": _sha({"crs": d["crs"], "geometry": r["geometry"]}), "g": json.dumps(r["geometry"]),
                    "at": json.dumps({"asset_class": r.get("asset_class"), "owner_operator": r.get("owner_operator"),
                                      "source_date": r.get("source_date"), "missing_metadata": r["missing_metadata"],
                                      "sensitivity_basis": r["sensitivity_basis"], "component_of": r.get("component_of"),
                                      "source_attributes": r.get("source_attributes") or {}}),
                    "un": r.get("geometry_uncertainty_m"), "sa": json.dumps(r.get("same_as") or []),
                    "rc": plan[r["source_record_id"]]["reconciliation"], "rv": plan[r["source_record_id"]]["review_state"],
                    "rr": _arr(plan[r["source_record_id"]]["reasons"]), "ca": json.dumps(plan[r["source_record_id"]]["candidates"]),
                    "cf": json.dumps(plan[r["source_record_id"]]["conflicts"]), "pv": prov[(r["county_iso"], r["family"])]}
                   for r in records]
            _x(conn, f"""
                INSERT INTO infrastructure_observation (dataset_uid, source_id, source_record_id, source_version, observed_on,
                    record_sha256, geometry_sha256, family, asset_type, sensitivity_class, admin_unit_uid, attributes, geom,
                    geometry_uncertainty_m, same_as, asset_uid, reconciliation, review_state, review_reasons, candidates,
                    conflicts, geometry_offset_m, is_synthetic, provenance_uid)
                SELECT CAST(:d AS uuid), :src, x.id, :sv, x.od, x.rs, x.gs, x.f, x.t, x.sc, CAST(x.u AS uuid), CAST(x.at AS jsonb),
                       {_GEOM}, x.un, CAST(x.sa AS jsonb), CAST(x.a AS uuid), x.rc, x.rv, CAST(x.rr AS text[]), CAST(x.ca AS jsonb),
                       CAST(x.cf AS jsonb) || CASE WHEN off.m > 0 THEN jsonb_build_object('geometry', jsonb_build_object(
                           'hausdorff_m', round(off.m::numeric, 3), 'note', 'the register geometry is kept; this is the source''s'))
                           ELSE '{{}}'::jsonb END,
                       CASE WHEN x.rc = 'new_identity' THEN 0 ELSE off.m END, :syn, CAST(x.pv AS uuid)
                  FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(id text, a text, u text, f text, t text, sc text, od date, rs text,
                       gs text, g text, at text, un float8, sa text, rc text, rv text, rr text, ca text, cf text, pv text)
                  LEFT JOIN LATERAL (
                       SELECT ST_HausdorffDistance(ST_Transform(v.geom, 32737), ST_Transform({_GEOM}, 32737)) AS m
                         FROM asset_geometry_version v
                        WHERE x.rc IN ('same_source_record', 'declared_cross_reference') AND v.asset_uid = CAST(x.a AS uuid)
                          AND v.superseded_at IS NULL) off ON true""",
               rows=json.dumps(obs), d=dataset, src=d["source_id"], sv=d["source_version"], srid=srid, syn=synthetic)
            comps = [{"c": plan[rid]["asset_uid"], "p": plan[rid]["parent_asset_uid"]} for rid in new
                     if C.is_dam_internal(by_id[rid]["asset_type"])]
            if comps:
                _x(conn, """INSERT INTO infrastructure_component (component_asset_uid, parent_asset_uid, relation)
                            SELECT CAST(x.c AS uuid), CAST(x.p AS uuid), 'dam_internal_component'
                              FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(c text, p text)""", rows=json.dumps(comps))
            n_cov = 0
            if not synthetic:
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
            recon = {k: sum(1 for p in plan.values() if p["reconciliation"] == k) for k in C.RECONCILIATIONS}
            return {"generation_uid": gen, "dataset_uid": dataset, "registered": True, "synthetic": synthetic,
                    "assets": len(full), "observations": len(records), "reconciliation": recon,
                    "pending_review": sum(1 for p in plan.values() if p["review_state"] == "pending_review"),
                    "by_sensitivity_class": by_class, "provenance_records": len(prov), "coverage_records": n_cov,
                    "coverage_note": "a synthetic dataset writes no coverage record: the family stays not acquired"
                                     if synthetic else "registered, awaiting QC; positional accuracy NOT VERIFIED"}
    except DBAPIError as exc:
        detail = str(getattr(exc, "orig", exc)).strip().splitlines()[0]
        raise Refused(f"the database refused the dataset: {detail}") from None


def _reconcile(conn, d: dict, records: list, rows: list, units: dict, srid: int) -> dict:
    """{source_record_id: {reconciliation, asset_uid, review_state, reasons, candidates, conflicts, parent_asset_uid}}.
    Identifier first; proximity only ever HOLDS a record for review (or flags it), never merges it."""
    src = d["source_id"]
    ids = [r["source_record_id"] for r in records]
    reg_cols = ("asset_uid", "family", "asset_type", "sensitivity_class", "asset_class", "owner_operator", "source_date",
                "admin_unit_uid", "source_record_id")
    same = {r[8]: dict(zip(reg_cols, r)) for r in _x(conn, """
        SELECT i.asset_uid::text, i.family, i.asset_type, i.sensitivity_class, i.asset_class, i.owner_operator, i.source_date,
               i.admin_unit_uid::text, i.source_record_id
          FROM infrastructure_asset i JOIN infrastructure_dataset x ON x.dataset_uid = i.dataset_uid
         WHERE x.source_id = :s AND i.source_record_id = ANY(:ids)""", s=src, ids=ids)}
    # cross-references the records declare → the identities they resolve to (through any observation of that record)
    refs = sorted({(x["source_id"], x["source_record_id"]) for r in records for x in (r.get("same_as") or [])})
    resolved: dict = {}
    if refs:
        for s_id, rid, a in _x(conn, """
                SELECT DISTINCT o.source_id, o.source_record_id, o.asset_uid::text FROM infrastructure_observation o
                  JOIN jsonb_to_recordset(CAST(:refs AS jsonb)) AS x(s text, r text) ON o.source_id = x.s AND o.source_record_id = x.r
                 WHERE o.asset_uid IS NOT NULL""", refs=json.dumps([{"s": s, "r": r} for s, r in refs])):
            resolved.setdefault((s_id, rid), set()).add(a)
    targets = {a for v in resolved.values() for a in v}
    reg_of = {}
    if targets:
        reg_of = {r[0]: dict(zip(reg_cols, r)) for r in _x(conn, """
            SELECT i.asset_uid::text, i.family, i.asset_type, i.sensitivity_class, i.asset_class, i.owner_operator, i.source_date,
                   i.admin_unit_uid::text, i.source_record_id FROM infrastructure_asset i WHERE i.asset_uid = ANY(CAST(:a AS uuid[]))""",
            a=sorted(targets))}
    plan = {}
    for r in records:
        rid = r["source_record_id"]
        p = {"reconciliation": None, "asset_uid": None, "review_state": "not_required", "reasons": [], "candidates": [],
             "conflicts": {}, "parent_asset_uid": None}
        reg = same.get(rid)
        if reg is not None:
            if (reg["family"], reg["sensitivity_class"]) != (r["family"], r["sensitivity_class"]):
                p.update(reconciliation="unmerged_review", review_state="pending_review",
                         reasons=["same_source_record_conflicts_with_registered_family_or_class"],
                         candidates=[{"asset_uid": reg["asset_uid"], "reason": "same source record id",
                                      "registered": {"family": reg["family"], "sensitivity_class": reg["sensitivity_class"]}}])
            else:
                p.update(reconciliation="same_source_record", asset_uid=reg["asset_uid"], conflicts=_conflicts(r, reg))
                if p["conflicts"]:
                    p["reasons"] = ["new_source_version_differs_from_registered_values"]
            plan[rid] = p
            continue
        declared = [(x["source_id"], x["source_record_id"]) for x in (r.get("same_as") or [])]
        hits = set().union(*(resolved.get(k, set()) for k in declared)) if declared else set()
        if len(hits) > 1:
            p.update(reconciliation="unmerged_review", review_state="pending_review", reasons=["declared_cross_reference_ambiguous"],
                     candidates=[{"asset_uid": a, "reason": "named by a declared cross-reference"} for a in sorted(hits)])
        elif len(hits) == 1:
            a = next(iter(hits))
            tgt = reg_of[a]
            if (tgt["family"], tgt["sensitivity_class"]) != (r["family"], r["sensitivity_class"]) \
                    or C.is_dam_internal(tgt["asset_type"]) != C.is_dam_internal(r["asset_type"]):
                p.update(reconciliation="unmerged_review", review_state="pending_review",
                         reasons=["declared_cross_reference_conflicts_in_family_or_class"],
                         candidates=[{"asset_uid": a, "reason": "named by a declared cross-reference",
                                      "registered": {"family": tgt["family"], "sensitivity_class": tgt["sensitivity_class"]}}])
            else:
                p.update(reconciliation="declared_cross_reference", asset_uid=a, conflicts=_conflicts(r, tgt))
        elif declared:
            p["reasons"] = ["declared_cross_reference_not_registered"]        # informational: the named record is unknown here
        plan[rid] = p

    # proximity review of the records no identifier matched
    open_ids = [rid for rid, p in plan.items() if p["reconciliation"] is None]
    if open_ids:
        deg = 2 * C.REVIEW_PROXIMITY_M / 100_000.0                                 # a generous degree pre-filter (≥ 50 m)
        wanted = set(open_ids)
        for rid, a, s_id, s_rec, dist, haus in _x(conn, _NEAR_REGISTERED, rows=json.dumps([x for x in rows if x["id"] in wanted]),
                                                  srid=srid, deg=deg, near=C.REVIEW_PROXIMITY_M):
            p = plan[rid]
            if s_id != src:
                p["candidates"].append({"asset_uid": a, "source_id": s_id, "source_record_id": s_rec, "distance_m": dist,
                                        "hausdorff_m": haus, "reason": "another source, same family, within the review radius"})
                if "proximity_only_candidate_from_another_source" not in p["reasons"]:
                    p["reasons"].append("proximity_only_candidate_from_another_source")
            elif haus <= C.DUPLICATE_LOOKING_M:
                p["candidates"].append({"asset_uid": a, "source_id": s_id, "source_record_id": s_rec, "distance_m": dist,
                                        "hausdorff_m": haus, "reason": "same source, distinct record id, duplicate-looking geometry"})
                if "duplicate_looking_geometry_distinct_source_records" not in p["reasons"]:
                    p["reasons"].append("duplicate_looking_geometry_distinct_source_records")
        by_id = {r["source_record_id"]: r for r in records}
        pairs = [{"a": a, "b": b, "ga": json.dumps(by_id[a]["geometry"]), "gb": json.dumps(by_id[b]["geometry"])}
                 for a, b in _bundle_duplicate_pairs([by_id[i] for i in open_ids], srid)]
        if pairs:
            for a, b, haus in _x(conn, _PAIR_HAUSDORFF, rows=json.dumps(pairs), srid=srid):
                if haus is None or haus > C.DUPLICATE_LOOKING_M:
                    continue
                for one, other in ((a, b), (b, a)):
                    plan[one]["candidates"].append({"source_id": src, "source_record_id": other, "hausdorff_m": round(haus, 3),
                                                    "reason": "same bundle, distinct record id, duplicate-looking geometry"})
                    if "duplicate_looking_geometry_distinct_source_records" not in plan[one]["reasons"]:
                        plan[one]["reasons"].append("duplicate_looking_geometry_distinct_source_records")
        for rid in open_ids:
            p = plan[rid]
            if "proximity_only_candidate_from_another_source" in p["reasons"]:
                p.update(reconciliation="unmerged_review", review_state="pending_review")
            else:
                p.update(reconciliation="new_identity", asset_uid=str(uuid.uuid4()))
                if "duplicate_looking_geometry_distinct_source_records" in p["reasons"]:
                    p["review_state"] = "pending_review"

    # dam-internal components: the ONE physical dam (in this bundle, or registered from this source)
    by_id = {r["source_record_id"]: r for r in records}
    for r in records:
        rid = r["source_record_id"]
        if not C.is_dam_internal(r["asset_type"]) or plan[rid]["reconciliation"] != "new_identity":
            continue
        parent_id = r["component_of"]["source_record_id"]
        if parent_id in plan:
            pp = plan[parent_id]
            if pp["asset_uid"] is None:
                plan[rid].update(reconciliation="unmerged_review", asset_uid=None, review_state="pending_review",
                                 reasons=plan[rid]["reasons"] + ["component_dam_is_held_for_review"])
                continue
            parent_type = (by_id[parent_id]["asset_type"] if pp["reconciliation"] == "new_identity"
                           else (same.get(parent_id) or reg_of.get(pp["asset_uid"]) or {}).get("asset_type"))
            parent_uid = pp["asset_uid"]
        else:
            got = _x(conn, """SELECT i.asset_uid::text, i.asset_type FROM infrastructure_asset i
                                JOIN infrastructure_dataset x ON x.dataset_uid = i.dataset_uid
                               WHERE x.source_id = :s AND i.source_record_id = :r""", s=src, r=parent_id).first()
            if got is None:
                raise Refused(f"record {rid!r}: component_of names {parent_id!r}, which is neither in this bundle nor registered "
                              f"from {src} — a dam-internal component exists only linked to ONE physical dam")
            parent_uid, parent_type = got
        if parent_type not in C.DAM_PHYSICAL_TYPES:
            raise Refused(f"record {rid!r}: component_of names {parent_id!r}, which is not a physical dam "
                          f"({list(C.DAM_PHYSICAL_TYPES)})")
        plan[rid]["parent_asset_uid"] = parent_uid
    return plan


VERIFY = {
    "infrastructure_kind_assets_without_register_row": """
        SELECT count(*) FROM asset a WHERE a.kind = ANY(:kinds)
           AND NOT EXISTS (SELECT 1 FROM infrastructure_asset i WHERE i.asset_uid = a.asset_uid)""",
    "register_rows_without_sensitivity_class": """
        SELECT count(*) FROM infrastructure_asset WHERE sensitivity_class IS NULL OR sensitivity_class NOT IN ('C0', 'C4')""",
    "utility_assets_not_c4": "SELECT count(*) FROM infrastructure_asset WHERE family = 'utility' AND sensitivity_class <> 'C4'",
    "dam_internal_components_not_c4": f"SELECT count(*) FROM infrastructure_asset WHERE asset_type IN {_INTERNAL} AND sensitivity_class <> 'C4'",
    "dam_internal_components_without_their_dam": f"""
        SELECT count(*) FROM infrastructure_asset i WHERE i.asset_type IN {_INTERNAL}
           AND NOT EXISTS (SELECT 1 FROM infrastructure_component c WHERE c.component_asset_uid = i.asset_uid)""",
    "register_rows_without_current_geometry": """
        SELECT count(*) FROM infrastructure_asset i
         WHERE NOT EXISTS (SELECT 1 FROM asset_geometry_version v WHERE v.asset_uid = i.asset_uid AND v.superseded_at IS NULL
                              AND ST_SRID(v.geom) = 4326 AND ST_IsValid(v.geom))""",
    "register_rows_without_source_reference": """
        SELECT count(*) FROM infrastructure_asset i JOIN infrastructure_dataset d USING (dataset_uid)
         WHERE NOT EXISTS (SELECT 1 FROM asset_xref x WHERE x.asset_uid = i.asset_uid AND x.source_id = d.source_id
                              AND x.external_id = i.source_record_id)""",
    "register_rows_without_source_observation": """
        SELECT count(*) FROM infrastructure_asset i
         WHERE NOT EXISTS (SELECT 1 FROM infrastructure_observation o WHERE o.asset_uid = i.asset_uid
                              AND o.reconciliation = 'new_identity')""",
    "source_records_with_more_than_one_identity": """
        SELECT count(*) FROM (SELECT d.source_id, i.source_record_id FROM infrastructure_asset i JOIN infrastructure_dataset d
                                 USING (dataset_uid) GROUP BY 1, 2 HAVING count(*) > 1) x""",
    "synthetic_flag_disagreements": """
        SELECT count(*) FROM infrastructure_asset i JOIN infrastructure_dataset d USING (dataset_uid)
          JOIN asset a USING (asset_uid) JOIN provenance p ON p.provenance_uid = i.provenance_uid
         WHERE i.is_synthetic <> d.is_synthetic OR i.is_synthetic <> (a.origin_class = 'simulated')
            OR i.is_synthetic <> p.rests_on_simulation
            OR d.is_synthetic <> (d.source_id IN ('m10.synthetic_fixture', 'm10.synthetic_register', 'm10.synthetic_candidate'))""",
    "infrastructure_coverage_validated_or_synthetic": """
        SELECT count(*) FROM coverage_record c
         WHERE c.layer LIKE 'infrastructure\\_%' AND (c.state IN ('validated', 'validated_with_limitations')
                                                     OR 'simulated' = ANY (c.origin_basis))""",
    "generalised_cells_finer_than_the_grid": """
        SELECT count(*) FROM infrastructure_public_generalised
         WHERE cell_size_m < 500 OR ST_AsBinary(cell) <> ST_AsBinary(twin_infrastructure_generalise(cell))""",
    "grants_without_owner_decision": """
        SELECT count(*) FROM infrastructure_access_grant WHERE action = 'grant' AND owner_decision_uid IS NULL""",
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
