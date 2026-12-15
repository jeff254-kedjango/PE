"""Test support of the M10 infrastructure register: SYNTHETIC infrastructure records and SYNTHETIC county squares.

EVERYTHING HERE IS INVENTED. No record below is a road, bridge, dam, utility or facility of the real world; the
county squares are placement boxes (helpers.COUNTY_TEST_BBOXES), not boundaries; the operators are named
"SYNTHETIC Operator n". The Project-Owner key below is a SYNTHETIC TEST KEY generated in memory per test session and
registered ONLY in disposable databases created by the suite; the decisions it signs stand in for Owner decisions that
do not exist. No Owner key is registered in any standing database. A result on these fixtures is a test of the
software — never accuracy, quality or acceptance of any real dataset."""
from __future__ import annotations

import copy
import json
import random

from sqlalchemy import text

from PE.ops.db import assertions as A
from PE.twin import infrastructure_contract as C
from PE.twin import infrastructure_owner_decisions as OD
from PE.twin import ingest_infrastructure as I

from .conftest import twin_assertion
from .helpers import COUNTY_TEST_BBOXES, FIXTURE_LIMITATION, simulated_provenance

ISO = {"KE-30": "nairobi", "KE-28": "mombasa", "KE-31": "nakuru"}
AUTHORITY, STAFF, OTHER_AUTHORITY, USER = ("weespas-authority-0300", "weespas-user-0042", "weespas-authority-0301",
                                           "weespas-user-0007")
TEST_GRANT = "TEST FIXTURE: stands in for a Project Owner decision (synthetic account, disposable database)"
TEST_STATEMENT = "SYNTHETIC TEST DECISION signed by a throwaway test key in a disposable database — not an Owner decision"

# ---- the SYNTHETIC Project-Owner test key (one per session, in memory; disposable databases only) -------------------------
OWNER_KEYS: dict = {}
_SEQ = [0]


def owner_signer(kid: str = "test-owner-1", issuer: str = A.ISSUER_PROJECT_OWNER):
    if kid not in OWNER_KEYS:
        OWNER_KEYS[kid] = A.generate_signer(kid, issuer, lifetime_s=120)
    return OWNER_KEYS[kid][0]


def register_owner_key(db, kid: str = "test-owner-1", *, issuer: str = A.ISSUER_PROJECT_OWNER, purposes=("owner_decision",)) -> str:
    """Registers the PUBLIC half of a synthetic test Owner key with the superuser credential (as an operator would the
    real one) — in a DISPOSABLE database. Presented by the migration credential only (profile twin-owner-decision)."""
    signer = owner_signer(kid, issuer)
    prof = A.PROFILES["twin-owner-decision"]
    prefix = db.model.owner[: -len("twin_owner")]
    with db.superuser().begin() as c:
        if not c.execute(text("SELECT 1 FROM pe_auth.issuer_key WHERE kid = :k"), {"k": kid}).first():
            A.register_key(c, kid=kid, issuer=issuer, audience=prof["audience"], public_pem=OWNER_KEYS[kid][1],
                           purposes=list(purposes), presenters=[prefix + r for r in prof["presenters"]], max_lifetime_s=300)
    return signer.kid


def revoke_owner_key(db, kid: str = "test-owner-1") -> None:
    with db.superuser().begin() as c:
        assert A.revoke_key(c, kid, "test: the Owner key is withdrawn")


def owner_assertion(kind: str, document_text: str, *, kid: str = "test-owner-1", purpose: str = "owner_decision",
                    issuer: str = A.ISSUER_PROJECT_OWNER, dsh=None, okid=None, dkd=None) -> str:
    return owner_signer(kid, issuer).mint(audience=A.AUD_TWIN, purpose=purpose, subject="project-owner.synthetic-test-key",
                                          cnf=A.process_presenter().jwk(),
                                          extra={"dkd": dkd or kind, "dsh": dsh or OD.digest(document_text), "okid": okid or kid})


def record_decision(db, kind: str, authorises: dict, *, kid: str = "test-owner-1", **assertion_kw) -> str:
    """A SYNTHETIC decision: the document, signed (digest) by the synthetic test key, presented by the migration
    credential. Returns its decision_uid."""
    _SEQ[0] += 1                                     # a distinct document each time (a digest is recorded once)
    doc = OD.document(kind, authorises, statement=f"{TEST_STATEMENT} (#{_SEQ[0]})", decided_on="2026-12-15")
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            return OD.record(c, kind=kind, document_text=doc, assertion=owner_assertion(kind, doc, kid=kid, **assertion_kw))
    finally:
        eng.dispose()


def generalisation_decision(db, *, source_id: str = C.SYNTHETIC_SOURCE_ID, source_version: str = "synthetic-1",
                            families=("utility", "facility"), counties=("KE-28", "KE-30", "KE-31"), kid: str = "test-owner-1") -> str:
    register_owner_key(db, kid)
    return record_decision(db, "infrastructure_c4_public_generalisation",
                           {"source_id": source_id, "source_version": source_version, "families": list(families),
                            "counties": list(counties), "cell_size_m": 1000}, kid=kid)


def activate_policy(db, family: str, iso: str, *, action: str = "activate", kid: str = "test-owner-1") -> None:
    """A restricted disclosure policy (generalised presence of C4 of a family in a county) — activation on a SYNTHETIC
    decision; deactivation needs none."""
    uid = None
    if action == "activate":
        register_owner_key(db, kid)
        uid = record_decision(db, "infrastructure_disclosure_policy_activation",
                              {"policy": "c4_generalised_presence", "family": family, "county": iso, "cell_size_m": 1000}, kid=kid)
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("""INSERT INTO infrastructure_disclosure_policy (policy, family, admin_unit_uid, cell_size_m, action,
                                  owner_decision_uid) SELECT 'c4_generalised_presence', :f, admin_unit_uid, 1000, :a, CAST(:d AS uuid)
                                FROM admin_unit WHERE code = :iso"""), {"f": family, "a": action, "d": uid, "iso": iso})
    finally:
        eng.dispose()


def publish_generalised(db, families=("utility", "facility"), counties=("KE-28", "KE-30", "KE-31")) -> None:
    for fam in families:
        for iso in counties:
            activate_policy(db, fam, iso)


def county_squares(db) -> dict:
    """Country + the three counties as administrative units with SYNTHETIC square 'boundaries' (legal_status
    test_fixture). Returns {iso: admin_unit_uid}."""
    eng = db.worker()
    try:
        with eng.begin() as c:
            prov = simulated_provenance(c, label="m10-county-squares", layer="synthetic_county_squares")
            ke = c.execute(text("INSERT INTO admin_unit (code, level, name) VALUES ('KE', 'country', 'Kenya (test unit)') "
                                "RETURNING admin_unit_uid::text")).scalar()
            out = {}
            for iso, key in ISO.items():
                w, s, e, n = COUNTY_TEST_BBOXES[key]
                uid = c.execute(text("INSERT INTO admin_unit (code, level, name, parent_uid) VALUES (:c, 'county', :n, CAST(:p AS uuid)) "
                                     "RETURNING admin_unit_uid::text"), {"c": iso, "n": C.COUNTIES[iso], "p": ke}).scalar()
                c.execute(text("INSERT INTO admin_boundary_version (admin_unit_uid, version, geom, provenance_uid, legal_status, "
                               "valid_from) VALUES (CAST(:u AS uuid), 1, ST_Multi(ST_MakeEnvelope(:w, :s, :e, :n, 4326)), "
                               "CAST(:p AS uuid), 'test_fixture', '2026-01-01')"), {"u": uid, "w": w, "s": s, "e": e, "n": n, "p": prov})
                out[iso] = uid
            return out
    finally:
        eng.dispose()


def sign(doc: dict) -> dict:
    """Recomputes the bundle's integrity hash — what anyone can do: it shows a bundle was not altered, nothing more."""
    doc["bundle_sha256"] = I.body_sha256(doc)
    return doc


def changed(bundle: dict, change) -> dict:
    doc = copy.deepcopy(bundle)
    change(doc)
    return sign(doc)


COMPACT_HALF_DEG = 0.035


def compact_box(iso: str) -> tuple:
    """(west, south, east, north) that holds every COMPACT synthetic record of a county square: about 87 km²."""
    w, s, e, n = COUNTY_TEST_BBOXES[ISO[iso]]
    cx, cy = (w + e) / 2, (s + n) / 2
    return (round(cx - COMPACT_HALF_DEG - 0.005, 6), round(cy - COMPACT_HALF_DEG - 0.005, 6),
            round(cx + COMPACT_HALF_DEG + 0.010, 6), round(cy + COMPACT_HALF_DEG + 0.008, 6))


def _record(rng, iso: str, family: str, i: int, spread: bool = False) -> dict:
    w, s, e, n = COUNTY_TEST_BBOXES[ISO[iso]]
    if spread:                                       # over the whole county square (the performance workload)
        x, y = rng.uniform(w + 0.02, e - 0.02), rng.uniform(s + 0.02, n - 0.02)
    else:                                            # within a compact box, so that one bounded request can hold them
        cx, cy = (w + e) / 2, (s + n) / 2
        x, y = rng.uniform(cx - COMPACT_HALF_DEG, cx + COMPACT_HALF_DEG), rng.uniform(cy - COMPACT_HALF_DEG, cy + COMPACT_HALF_DEG)
    rid = f"SYN-{iso}-{family}-{i:05d}"
    line = {"type": "LineString", "coordinates": [[round(x, 6), round(y, 6)], [round(x + 0.004, 6), round(y + 0.003, 6)]]}
    point = {"type": "Point", "coordinates": [round(x, 6), round(y, 6)]}
    poly = {"type": "Polygon", "coordinates": [[[round(x, 6), round(y, 6)], [round(x + 0.003, 6), round(y, 6)],
                                                [round(x + 0.003, 6), round(y + 0.002, 6)], [round(x, 6), round(y + 0.002, 6)],
                                                [round(x, 6), round(y, 6)]]]}
    shape, typ, cls = {
        "road": (line, "road_segment", "C0"),
        "bridge": (line, "road_bridge", "C0"),
        "dam_reservoir": (poly, "reservoir", "C0"),
        "utility": (point if i % 2 else line, "power_substation" if i % 2 else "water_pipeline", "C4"),
        # a facility is public or sensitive PER RECORD — the class is stated, never defaulted
        "facility": (point, "health_facility" if i % 3 else "other", "C0" if i % 3 else "C4"),
    }[family]
    rec = {"source_record_id": rid, "family": family, "asset_type": typ, "sensitivity_class": cls,
           "sensitivity_basis": "synthetic fixture rule (not a classification decision)", "county_iso": iso,
           "asset_class": f"SYNTHETIC class {i % 4}", "owner_operator": f"SYNTHETIC Operator {i % 3}",
           "source_date": "2026-06-30", "missing_metadata": [], "geometry": shape}
    if i % 10 == 9:                                  # one record in ten does not know its operator
        rec["owner_operator"] = None
        rec["missing_metadata"] = ["owner_operator"]
    return rec


def synthetic_bundle(*, per_cell: int = 12, seed: int = 20261215, counties=("KE-30", "KE-28", "KE-31"), families=None,
                     c4_public_disclosure: str = "withheld", decision_uid=None, version: str = "synthetic-1",
                     spread: bool = False, source_id: str = C.SYNTHETIC_SOURCE_ID, evidence_kind=None, records=None) -> dict:
    """A signed pe-infrastructure-bundle/2 of INVENTED records: `per_cell` per county × family, deterministic (or the
    given `records`)."""
    rng = random.Random(seed)
    if records is None:
        records = [_record(rng, iso, fam, i, spread) for iso in counties for fam in (families or C.FAMILIES) for i in range(per_cell)]
    return sign({
        "format": C.BUNDLE_FORMAT, "contract_version": C.CONTRACT_VERSION,
        "dataset": {"source_id": source_id, "catalogue_ref": "NOT APPLICABLE", "source_version": version,
                    "evidence_kind": evidence_kind or C.SYNTHETIC_SOURCES[source_id] or "authoritative_register",
                    "source_date": "2026-06-30", "licence": "generated in-house; no third-party licence",
                    "licence_state": "synthetic_no_licence", "agreement_ref": None, "synthetic": True,
                    "labels": [C.SYNTHETIC_LABEL, "TEST FIXTURE"], "crs": "EPSG:4326",
                    "generator": {"tool": "twin/tests/infrastructure_support.py", "version": "1", "seed": seed,
                                  "scenario": FIXTURE_LIMITATION, "parameters": {"per_cell": per_cell}},
                    "c4_public_disclosure": c4_public_disclosure, "c4_disclosure_decision_uid": decision_uid},
        "records": records})


def ingest(db, doc, **kw):
    eng = db.worker()
    try:
        return I.ingest(eng, doc, **kw)
    finally:
        eng.dispose()


def q(db, sql, **kw):
    with db.superuser().connect() as c:
        return c.execute(text(sql), kw).all()


GRANT_ORGANISATION, GRANT_AGREEMENT = "SYNTHETIC Operator (test)", "TEST-ONLY agreement"


def grant_decision(db, subject: str, family: str, iso: str, *, capability: str = "institutional_read", valid_until=None,
                   kid: str = "test-owner-1") -> str:
    register_owner_key(db, kid)
    return record_decision(db, "infrastructure_c4_access_grant",
                           {"subject": subject, "capability": capability, "family": family, "county": iso,
                            "valid_until": valid_until, "organisation": GRANT_ORGANISATION, "agreement_reference": GRANT_AGREEMENT},
                           kid=kid)


def insert_grant(db, subject: str, family: str, iso: str, *, capability: str = "institutional_read", action: str = "grant",
                 valid_until=None, decision_uid=None, approval_reference: str = "TEST-ONLY") -> None:
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("""INSERT INTO infrastructure_access_grant (subject, capability, family, admin_unit_uid, action,
                                  valid_until, organisation, agreement_reference, granted_by, approval_reference, owner_decision_uid)
                              SELECT :s, :cap, :f, admin_unit_uid, :a, CAST(:vu AS timestamptz), :org, :agr, :by, :ref,
                                     CAST(:d AS uuid) FROM admin_unit WHERE code = :iso"""),
                      {"s": subject, "cap": capability, "f": family, "a": action, "vu": valid_until, "by": TEST_GRANT, "iso": iso,
                       "org": GRANT_ORGANISATION, "agr": GRANT_AGREEMENT, "ref": approval_reference, "d": decision_uid})
    finally:
        eng.dispose()


def grant(db, subject: str, family: str, iso: str, *, capability: str = "institutional_read", action: str = "grant",
          valid_until=None) -> None:
    """TEST FIXTURE: a grant to read C4 infrastructure, written with the migration credential (the table is
    migration-only) in a disposable database, resting on a SYNTHETIC Owner decision signed by the synthetic test key.
    A withdrawal needs no decision."""
    uid = grant_decision(db, subject, family, iso, capability=capability, valid_until=valid_until) if action == "grant" else None
    insert_grant(db, subject, family, iso, capability=capability, action=action, valid_until=valid_until, decision_uid=uid)


def reviewer_engine(db):
    return db.engine(db.model.submitter_roles[0])               # twin_reviewer: the API's review credential


def read_request(eng, scope: dict, reason: str, request_id: str, subject=None, role=None):
    """Step 1 (committed). `subject` None = no assertion is presented."""
    with eng.begin() as c:
        if subject is not None:
            A.establish(c, twin_assertion(subject, role), A.AUD_TWIN)
        return c.execute(text("SELECT twin_infrastructure_read_request(CAST(:s AS jsonb), :r, :q)"),
                         {"s": json.dumps(scope), "r": reason, "q": request_id}).scalar()


def read(eng, request_uid, subject=None, role=None):
    """Step 2, in its own transaction."""
    with eng.begin() as c:
        if subject is not None:
            A.establish(c, twin_assertion(subject, role), A.AUD_TWIN)
        return c.execute(text("SELECT twin_infrastructure_read(CAST(:u AS uuid))"), {"u": str(request_uid)}).scalar()


def restricted(eng, scope: dict, reason: str, request_id: str, subject: str, role: str):
    req = read_request(eng, scope, reason, request_id, subject, role)
    return None if req is None else read(eng, req, subject, role)
