"""M12 test support: SYNTHETIC buildings, owners and InSAR fixtures in disposable twin databases. Every record made here
is a test fixture — no real building, owner, file or measurement."""
from __future__ import annotations

import datetime as dt
import json
import random
import uuid

import jwt
from sqlalchemy import text

from PE.ops.db import assertions as A
from PE.twin.condition import attestation as AT

from .conftest import twin_assertion
from .helpers import insert_assets_with_footprints, new_ulid, simulated_provenance

OWNER, OTHER_OWNER, STRANGER = "weespas-owner-1001", "weespas-owner-1002", "weespas-user-0007"
NAIROBI = (36.8219, -1.2921)
INSAR_GENERATION = "gen-m12-test-fixture"


def owner_engine(db):
    """The API's audited credential (twin_reviewer): the only runtime role that may EXECUTE the owner functions."""
    return db.engine(db.model.submitter_roles[0])


def make_buildings(db, n: int = 1, *, label: str | None = None, lon: float = NAIROBI[0], lat: float = NAIROBI[1], seed: int = 11) -> list[str]:
    """`n` simulated building identities with a 12 m square footprint, 60 m apart (the worker credential). Returns wsp_ids."""
    label = label or uuid.uuid4().hex[:8]
    eng = db.worker()
    try:
        with eng.begin() as c:
            prov = simulated_provenance(c, label=f"m12-{label}", layer="m12_buildings", seed=seed)
            pts = [(lon + 0.00055 * i, lat, "KE-30") for i in range(n)]
            before = {r[0] for r in c.execute(text("SELECT wsp_id FROM asset"))}
            insert_assets_with_footprints(c, prov, pts, seed=random.Random(label).randrange(1 << 30))
            rows = c.execute(text("""SELECT a.wsp_id FROM asset a JOIN asset_geometry_version v USING (asset_uid)
                                      WHERE v.provenance_uid = CAST(:p AS uuid) ORDER BY ST_X(ST_Centroid(v.geom))"""), {"p": prov}).all()
        return [r[0] for r in rows if r[0] not in before]
    finally:
        eng.dispose()


def call(eng, sql: str, params: dict, subject: str | None = OWNER, role: str = "user"):
    """One committed transaction on `eng`; `subject` None = no database assertion is presented."""
    with eng.begin() as c:
        if subject is not None:
            A.establish(c, twin_assertion(subject, role), A.AUD_TWIN)
        return c.execute(text(sql), params).scalar()


def attest(eng, wsp_id: str, subject: str | None = OWNER, *, role: str = "user", prop: str = "prop-0001", seconds: int = 3600,
           allow_development: bool = True, sha: str | None = None, request_id: str = "req-attest"):
    return call(eng, "SELECT twin_condition_owner_attest(:w, :p, :h, :s, :d, :r)",
                {"w": wsp_id, "p": prop, "h": sha or uuid.uuid4().hex * 2, "s": seconds, "d": allow_development, "r": request_id},
                subject, role)


def submission(assertions: list[dict], *, key: str | None = None, basis: str = "owner_knowledge", evidence: list | None = None,
               statement: str | None = None) -> dict:
    doc = {"contract": "pe-m12-condition-submission/1", "idempotency_key": key or "key-" + uuid.uuid4().hex,
           "basis": basis, "assertions": assertions, "evidence": evidence or []}
    if statement:
        doc["statement"] = statement
    return doc


def evidence_ref(n: int = 1, kind: str = "condition_evidence") -> dict:
    return {"ref": f"weespas:property_document:{uuid.UUID(int=n)}", "sha256": f"{n:064x}", "bytes": 1024 * n,
            "media_type": "application/pdf", "kind": kind}


def submit(eng, wsp_id: str, doc: dict, subject: str | None = OWNER, *, role: str = "user", request_id: str = "req-submit"):
    return call(eng, "SELECT twin_condition_submit(:w, CAST(:d AS jsonb), :r)",
                {"w": wsp_id, "d": json.dumps(doc, sort_keys=True, separators=(",", ":")), "r": request_id}, subject, role)


def read(eng, wsp_id: str, section: str = "condition", subject: str | None = OWNER, *, role: str = "user",
         reason: str = "test read", request_id: str = "req-read"):
    return call(eng, "SELECT twin_condition_read(:w, :s, :why, :r)", {"w": wsp_id, "s": section, "why": reason, "r": request_id},
                subject, role)


def bim_document(status: str = "accepted", *, sha: str | None = None, version: str = "1", product_uid: str | None = None, **kw) -> dict:
    doc = {"product_uid": product_uid or str(uuid.uuid4()), "status": status, "reasons": [], "ifc_sha256": sha or "ab" * 32,
           "ifc_bytes": 4096, "original_ref": "weespas:property_document:" + str(uuid.UUID(int=7)), "profile": "pe-bim-ifc-profile/1",
           "converter": "PE.twin.bim", "converter_version": version, "facts": {"schema": "IFC4"}}
    if status == "accepted":
        doc.update(product_manifest_sha256="cd" * 32,
                   product_files={"tileset.json": {"sha256": "01" * 32, "bytes": 10}, "shell.glb": {"sha256": "02" * 32, "bytes": 20}})
    else:
        doc["reasons"] = [{"code": "bim.unsupported_schema", "message": "synthetic test reason"}]
    doc.update(kw)
    return doc


def bim_record(eng, wsp_id: str, doc: dict, subject: str | None = OWNER, *, role: str = "user", request_id: str = "req-bim"):
    return call(eng, "SELECT twin_bim_record(:w, CAST(:d AS jsonb), :r)", {"w": wsp_id, "d": json.dumps(doc), "r": request_id}, subject, role)


def ownership_attestation(keys, subject: str, wsp_id: str, *, prop: str = "prop-0001", ttl_s: int = 120, scope: str = AT.SCOPE,
                          key: str | None = None, iat_offset: int = 0, **extra) -> str:
    """What the Weespas API signs for the verified owner of a property linked to `wsp_id` (TEST key)."""
    now = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=iat_offset)
    claims = {"scope": scope, "sub": subject, "wsp": wsp_id, "prop": prop, "iat": now, "exp": now + dt.timedelta(seconds=ttl_s),
              "jti": uuid.uuid4().hex, **extra}
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key or keys["private"], algorithm="RS256")


def link_insar_velocity(db, wsp_id: str, value: float = -3.25, *, measured: bool = False, generation: str = INSAR_GENERATION,
                        n: int = 17) -> dict:
    """A SYNTHETIC InSAR generation with one building-summary velocity observation, linked to `wsp_id` through an open
    insar.building_id reference (the worker credential). measured=False: origin simulated (as the active InSAR generation
    is today). measured=True: a FIXTURE with the SHAPE of a satellite-derived product (hashed input + product record) —
    it exercises the code path of a measured product; it is not an InSAR measurement."""
    origin = "satellite_derived" if measured else "simulated"
    kind = "satellite_processing" if measured else "simulation"
    subject_ref = f"insar:testaoi:building:{n}"
    eng = db.worker()
    try:
        with eng.begin() as c:
            gen = c.execute(text("""
                INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                    created_at, producer, origin_summary, manifest)
                VALUES ('insar', :g, repeat('0', 64), 0, now(), '{"tool": "twin/tests/m12_support.py"}', CAST(:o AS data_origin[]),
                        '{"fixture": true}') RETURNING generation_uid::text"""), {"g": generation, "o": "{" + origin + "}"}).scalar()
            run = c.execute(text("""
                INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, missing_metadata)
                VALUES (CAST(:g AS uuid), 'testaoi', :k, 'twin/tests/m12_support.py', 'test', NULL, '{config_id}')
                RETURNING run_uid::text"""), {"g": gen, "k": kind}).scalar()
            if measured:
                c.execute(text("INSERT INTO processing_input (run_uid, input_path, sha256, bytes, role) "
                               "VALUES (CAST(:r AS uuid), 'fixture-stack', repeat('1', 64), 1, 'stack')"), {"r": run})
                missing = ["provider", "platform", "sensor_mode", "product_type", "acquisition_start", "acquisition_end",
                           "orbit_direction", "relative_orbit", "polarisation", "processing_software",
                           "processing_software_version", "processing_parameters", "spatial_resolution_m", "crs", "units",
                           "quality", "checksum_sha256", "licence"]
                c.execute(text("INSERT INTO satellite_product (run_uid, product_ref, missing_metadata) "
                               "VALUES (CAST(:r AS uuid), 'FIXTURE-not-a-real-product', :m)"), {"r": run, "m": missing})
            else:
                c.execute(text("""INSERT INTO simulation_run (run_uid, generator, generator_version, random_seed, seed_derivation,
                                      scenario, parameters, crs, units, missing_metadata)
                                  VALUES (CAST(:r AS uuid), 'twin/tests/m12_support.py', 'test', 1, 'fixed', 'fixture', '{}',
                                          'EPSG:4326', '{"velocity": "mm/yr"}', '{}')"""), {"r": run})
            prov = c.execute(text("""
                INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                    run_uid, run_kind, method, limitations, observed_range)
                VALUES (CAST(:g AS uuid), 'testaoi', 'velocity', CAST(:o AS data_origin), CAST(:b AS data_origin[]), :src, :cls,
                    CAST(:r AS uuid), :k, 'fixture', ARRAY['synthetic TEST FIXTURE: not an InSAR measurement'],
                    daterange('2025-01-01', '2026-01-01'))
                RETURNING provenance_uid::text"""),
                             {"g": gen, "o": origin, "b": "{" + origin + "}", "r": run, "k": kind,
                              "src": "insar.sentinel1.hyp3_mintpy" if measured else "insar.simulation.seed_synthetic",
                              "cls": "measured" if measured else "synthetic"}).scalar()
            c.execute(text("""
                INSERT INTO observation (provenance_uid, origin_class, source_record_key, subject_ref, quantity, value, unit,
                    uncertainty, uncertainty_kind, observed_range, geom, position_accuracy_m, position_accuracy_basis, method)
                SELECT CAST(:p AS uuid), CAST(:o AS data_origin), :k, :s, 'vertical_velocity', :v, 'mm/yr', 0.8, '1sigma',
                       tstzrange('2025-01-01', '2026-01-01'), ST_Centroid(g.geom), NULL, 'not_assessed', 'fixture'
                  FROM asset a JOIN asset_geometry_version g USING (asset_uid) WHERE a.wsp_id = :w"""),
                      {"p": prov, "o": origin, "k": f"{n}:vertical_velocity", "s": subject_ref, "v": value, "w": wsp_id})
            c.execute(text("""
                INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, match_confidence, review_state)
                SELECT a.asset_uid, 'insar.building_id', :s, :g, 'test fixture', NULL, 'reviewed' FROM asset a WHERE a.wsp_id = :w"""),
                      {"s": subject_ref, "g": generation, "w": wsp_id})
        return {"provenance_uid": prov, "subject_ref": subject_ref, "origin": origin}
    finally:
        eng.dispose()


__all__ = [n for n in dir() if not n.startswith("_")] + ["new_ulid"]
