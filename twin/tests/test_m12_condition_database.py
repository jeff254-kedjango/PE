"""M12 (twin 0028) at the DATABASE, as the real restricted roles on a disposable PostgreSQL + PostGIS cluster: condition
attributes as assertions, the controlled vocabulary, provenance on 100 % of accepted assertions, history and conflicts,
deterministic precedence, unknown confidence, the refusal of professional verification without M13, the ownership link,
the audited owner path, row-level security and direct-SQL refusals, the BIM product register, and the M7 InSAR
dependency. Every building, owner, file reference and velocity is a SYNTHETIC test fixture."""
from __future__ import annotations

import json
import time
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin.condition import insar as INSAR

from . import m12_support as S
from .conftest import TwinDB, provision
from .m12_support import OTHER_OWNER, OWNER, STRANGER


@pytest.fixture(scope="module")
def db(cluster):
    """ONE migrated twin database for the module (each test makes its own buildings)."""
    name = "twin_m12_" + uuid.uuid4().hex[:10]
    provision(cluster, name)
    d = TwinDB(cluster, name, P.TWIN)
    d.migrate()
    yield d
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def eng(db):
    e = S.owner_engine(db)
    yield e
    e.dispose()


def pgcode(excinfo) -> str:
    return getattr(excinfo.value.orig, "pgcode", None)


def q(db, sql: str, role: str | None = None, **kw):
    e = db.engine(role)
    try:
        with e.connect() as c:
            return c.execute(text(sql), kw).all()
    finally:
        e.dispose()


def owned(db, eng, subject: str = OWNER, n: int = 1) -> list[str]:
    ids = S.make_buildings(db, n)
    for w in ids:
        S.attest(eng, w, subject)
    return ids


A = lambda attribute, value, unit="1", **kw: {"attribute": attribute, "value": value, "unit": unit, **kw}   # noqa: E731


# ---- the vocabulary and the assertion trigger ----------------------------------------------------------------------------
def test_the_vocabulary_is_reference_data_with_units_and_no_engineering_conclusion(db):
    rows = q(db, "SELECT attribute, value_kind, unit, allowed_values, data_class, owner_submittable, basis FROM condition_attribute ORDER BY 1",
             db.model.readonly[0])
    names = [r[0] for r in rows]
    assert names == sorted(["construction_year", "construction_material", "storeys_above_ground", "primary_use", "roof_material",
                            "last_major_renovation_year", "last_inspection_date", "owner_reported_condition",
                            "visible_cracks_reported", "water_ingress_reported", "occupancy_status", "insar_vertical_velocity"])
    assert all(r[2] and r[6] for r in rows)                                    # every attribute has a unit and a documented basis
    values = " ".join(v for r in rows for v in (r[3] or [])) + " " + " ".join(names)
    for word in ("safe", "unsafe", "sound", "certified", "habitable", "compliant", "risk"):
        assert word not in values, word                                        # nothing in the vocabulary is a conclusion
    by = {r[0]: r for r in rows}
    assert by["insar_vertical_velocity"][2:] == ("mm/yr", None, "C1", False, by["insar_vertical_velocity"][6])
    assert by["occupancy_status"][4] == "C3" and by["construction_year"][2] == "year"
    # no attribute another milestone writes was taken over
    assert not set(names) & {"height_m", "levels", "use", "level", "unit_label", "window_openings", "floor_levels"}
    for role in (db.model.readonly[0], db.model.readwrite[0], db.model.submitter_roles[0]):
        with pytest.raises(DBAPIError) as e:
            q(db, "INSERT INTO condition_attribute (attribute, label, value_kind, unit, data_class, owner_submittable, basis, note) "
                  "VALUES ('x', 'x', 'number', 'm', 'C1', false, 'x', 'x') RETURNING 1", role)
        assert pgcode(e) == "42501", role


@pytest.mark.parametrize("attribute, value, unit, why", [
    ("construction_year", 1999, "1", "unit"), ("construction_year", 1999.5, "year", "whole number"),
    ("construction_year", 1500, "year", "range"), ("construction_year", 2999, "year", "not happened"),
    ("construction_year", "1999", "year", "number"), ("construction_material", "adamantium", "1", "one of"),
    ("construction_material", 3, "1", "one of"), ("storeys_above_ground", 0, "1", "range"),
    ("last_inspection_date", "2024-13-45", "date", "date"), ("last_inspection_date", "2999-01-01", "date", "not happened"),
    ("last_inspection_date", "yesterday", "date", "date"), ("insar_vertical_velocity", -2.0, "mm/a", "unit"),
    ("insar_vertical_velocity", 5000, "mm/yr", "range")])
def test_the_database_validates_attribute_value_and_unit_for_every_writer(db, attribute, value, unit, why):
    """The registrar (twin_worker) is bound like anyone: a value outside the vocabulary never becomes an assertion."""
    w = S.make_buildings(db)[0]
    e = db.worker()
    try:
        with pytest.raises(DBAPIError) as exc, e.begin() as c:
            prov = S.simulated_provenance(c, label="voc-" + uuid.uuid4().hex[:8])
            c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class)
                              SELECT asset_uid, :a, CAST(:v AS jsonb), :u, CAST(:p AS uuid), 'simulated' FROM asset WHERE wsp_id = :w"""),
                      {"a": attribute, "v": json.dumps(value), "u": unit, "p": prov, "w": w})
        assert pgcode(exc) == "23514" and why in str(exc.value.orig), str(exc.value.orig)
    finally:
        e.dispose()
    assert q(db, "SELECT count(*) FROM attribute_assertion x JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=w) == [(0,)]


def test_no_writer_can_record_a_professionally_verified_condition_without_m13(db, eng):
    """M13 (verified credential + active assignment) is not installed: the registrar, the migration credential and the
    owner path are all refused — a condition record is never 'professionally_verified' by declaration."""
    w = owned(db, eng)[0]
    assert q(db, "SELECT twin_professional_verification_available()") == [(False,)]
    for role in (db.model.readwrite[0], None):                                 # twin_worker, then a superuser
        e = db.engine(role)
        try:
            with pytest.raises(DBAPIError) as exc, e.begin() as c:
                prov = S.simulated_provenance(c, label="pv-" + uuid.uuid4().hex[:8])
                c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, evidence_state)
                                  SELECT asset_uid, 'construction_year', '1999', 'year', CAST(:p AS uuid), 'simulated', 'professionally_verified'
                                    FROM asset WHERE wsp_id = :w"""), {"p": prov, "w": w})
            assert pgcode(exc) == "0A000" and "M13" in str(exc.value.orig)
        finally:
            e.dispose()
    # the owner path always records 'submitted', whatever the document says
    S.submit(eng, w, {**S.submission([A("construction_year", 1999, "year")]), "evidence_state": "professionally_verified"})
    assert q(db, "SELECT DISTINCT evidence_state FROM attribute_assertion x JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=w) == [("submitted",)]


# ---- the ownership link ------------------------------------------------------------------------------------------------
def test_the_owner_path_needs_a_verified_session_and_an_ownership_link_in_force(db, eng):
    w = S.make_buildings(db)[0]
    doc = S.submission([A("construction_year", 2001, "year")])
    for fn in (lambda s: S.attest(eng, w, s), lambda s: S.submit(eng, w, doc, s), lambda s: S.read(eng, w, "condition", s),
               lambda s: S.bim_record(eng, w, S.bim_document(), s)):
        with pytest.raises(DBAPIError) as e:
            fn(None)                                                           # the credential alone: no database assertion
        assert pgcode(e) == "42501" and "no verified session" in str(e.value.orig)
    for fn in (lambda: S.submit(eng, w, doc), lambda: S.read(eng, w), lambda: S.bim_record(eng, w, S.bim_document()),
               lambda: S.read(eng, w, "bim_tiles")):
        with pytest.raises(DBAPIError) as e:
            fn()                                                               # verified, but no link
        assert pgcode(e) == "42501" and "no ownership link in force" in str(e.value.orig)
    link = S.attest(eng, w)
    assert link["development_data"] is True and link["identity_origin_class"] == "simulated" and link["renewed"] is True
    assert S.attest(eng, w)["renewed"] is False                                # a fresh link is not recorded twice
    assert S.submit(eng, w, doc)["replay"] is False
    # a link is for ONE subject and ONE building: another account, and the owner's reach to another building, are refused
    other = S.make_buildings(db)[0]
    for fn in (lambda: S.read(eng, w, subject=OTHER_OWNER), lambda: S.read(eng, w, subject=STRANGER, role="staff"),
               lambda: S.read(eng, w, subject="weespas-admin-0001", role="admin"), lambda: S.read(eng, other),
               lambda: S.submit(eng, other, S.submission([A("construction_year", 2001, "year")]))):
        with pytest.raises(DBAPIError) as e:
            fn()
        assert pgcode(e) == "42501"
    # an identifier that does not exist answers exactly like a building that is not the caller's
    with pytest.raises(DBAPIError) as e:
        S.read(eng, "wsp:building:" + "0" * 26)
    assert pgcode(e) == "42501" and "no ownership link in force" in str(e.value.orig)


def test_production_refuses_a_development_identity_and_the_link_expires(db, eng):
    w = S.make_buildings(db)[0]
    with pytest.raises(DBAPIError) as e:
        S.attest(eng, w, allow_development=False)                              # the production tap
    assert pgcode(e) == "23001" and "development identity is refused in production" in str(e.value.orig)
    assert q(db, "SELECT count(*) FROM property_owner_link l JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=w) == [(0,)]
    for bad in ({"seconds": 59}, {"seconds": 86401}, {"prop": "has space"}, {"sha": "zz"}):
        with pytest.raises(DBAPIError) as e:
            S.attest(eng, w, **bad)
        assert pgcode(e) == "22023", bad
    with pytest.raises(DBAPIError) as e:
        S.attest(eng, "wsp:building:" + "1" * 26)
    assert pgcode(e) == "P0002"
    # expiry: a link that has run out is not in force (written by the migration credential: no function writes one this short)
    m = db.migration_engine()
    try:
        with m.begin() as c:
            c.execute(text("""INSERT INTO property_owner_link (asset_uid, subject, role, authority, property_ref, attestation_sha256,
                                  development_data, valid_until, request_id)
                              SELECT asset_uid, :s, 'user', 'weespas_ownership_attestation', 'prop-x', repeat('a', 64), true,
                                     clock_timestamp() + interval '1 second', 'fixture' FROM asset WHERE wsp_id = :w"""), {"s": OWNER, "w": w})
    finally:
        m.dispose()
    assert S.read(eng, w)["section"] == "condition"
    time.sleep(1.3)
    with pytest.raises(DBAPIError) as e:
        S.read(eng, w)
    assert pgcode(e) == "42501"


# ---- assertions, provenance, history, conflicts, precedence ------------------------------------------------------------------
def test_an_owner_submission_records_assertions_with_provenance_evidence_and_unknown_confidence(db, eng):
    w = owned(db, eng)[0]
    doc = S.submission([A("construction_year", 1998, "year"), A("construction_material", "reinforced_concrete", confidence=0.7),
                        A("owner_reported_condition", "minor_defects_reported", valid_from="2026-06-01T00:00:00Z")],
                       basis="document", evidence=[S.evidence_ref(1), S.evidence_ref(2, "photo")], statement="from the completion file")
    done = S.submit(eng, w, doc)
    assert done["replay"] is False and done["development_data"] is True and len(done["assertions"]) == 3
    again = S.submit(eng, w, doc)                                              # idempotent on the key and the content
    assert again["replay"] is True and again["submission_uid"] == done["submission_uid"]
    assert sorted(a["assertion_uid"] for a in again["assertions"]) == sorted(a["assertion_uid"] for a in done["assertions"])
    with pytest.raises(DBAPIError) as e:
        S.submit(eng, w, {**doc, "basis": "photograph"})                       # the same key, other content
    assert pgcode(e) == "23505"
    rows = q(db, """SELECT x.attribute, x.value, x.unit, x.confidence, x.evidence_state, x.origin_class::text, x.valid_from IS NOT NULL,
                           x.recorded_at IS NOT NULL, x.superseded_at, p.source_id, p.access_class, p.review_state, p.method,
                           p.limitations, g.source_system, g.external_generation_id, r.run_kind, r.tool
                      FROM attribute_assertion x JOIN asset a USING (asset_uid) JOIN provenance p USING (provenance_uid)
                      JOIN dataset_generation g USING (generation_uid) JOIN processing_run r ON r.run_uid = p.run_uid
                     WHERE a.wsp_id = :w ORDER BY x.attribute""", w=w)
    assert [(r[0], r[1], r[2]) for r in rows] == [("construction_material", "reinforced_concrete", "1"), ("construction_year", 1998, "year"),
                                                  ("owner_reported_condition", "minor_defects_reported", "1")]
    assert [r[3] for r in rows] == [0.7, None, None]                           # unknown confidence is NULL — never a default, never 1
    for r in rows:
        assert r[4:6] == ("submitted", "field_observation") and r[7] and r[8] is None
        assert r[9:12] == ("owner.property_condition", "owner", "unreviewed") and "basis: document" in r[12]
        assert any("not a professional certification" in x for x in r[13]) and any("DEVELOPMENT DATA" in x for x in r[13])
        assert (r[14], r[15], r[16], r[17]) == ("owner_condition", done["submission_uid"], "field_collection", "weespas.property_condition")
    assert rows[2][6] is True and rows[0][6] is False                          # real-world validity only where it was stated
    sub = q(db, "SELECT basis, evidence, development_data, subject, document ->> 'statement' FROM condition_submission WHERE submission_uid = CAST(:u AS uuid)",
            u=done["submission_uid"])[0]
    assert sub[0] == "document" and [e["sha256"] for e in sub[1]] == [f"{1:064x}", f"{2:064x}"] and sub[2:] == (True, OWNER, "from the completion file")


def test_one_hundred_percent_of_condition_assertions_have_valid_provenance(db, eng):
    """Acceptance 6.6: after everything this module wrote, no assertion of a vocabulary attribute lacks a provenance record
    with a source, a method and a generation — and the schema makes one impossible."""
    w = owned(db, eng)[0]
    S.submit(eng, w, S.submission([A("primary_use", "residential"), A("roof_material", "iron_sheet")]))
    total, with_provenance = q(db, """
        SELECT count(*), count(*) FILTER (WHERE p.provenance_uid IS NOT NULL AND p.source_id <> '' AND p.method <> ''
                                            AND g.generation_uid IS NOT NULL AND ds.source_id IS NOT NULL)
          FROM attribute_assertion x JOIN condition_attribute v USING (attribute)
          LEFT JOIN provenance p USING (provenance_uid) LEFT JOIN dataset_generation g USING (generation_uid)
          LEFT JOIN data_source ds ON ds.source_id = p.source_id""")[0]
    assert total >= 2 and total == with_provenance
    e = db.worker()
    try:
        for sql in ("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class)
                       SELECT asset_uid, 'primary_use', '"residential"', '1', NULL, 'simulated' FROM asset WHERE wsp_id = :w""",
                    """INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class)
                       SELECT asset_uid, 'primary_use', '"residential"', '1', gen_random_uuid(), 'simulated' FROM asset WHERE wsp_id = :w"""):
            with pytest.raises(DBAPIError) as exc, e.begin() as c:
                c.execute(text(sql), {"w": w})
            assert pgcode(exc) in ("23502", "23503")                            # NOT NULL / the provenance foreign key
    finally:
        e.dispose()


def test_history_and_conflicting_values_are_kept_and_exposed(db, eng):
    w = S.make_buildings(db)[0]
    S.attest(eng, w, OWNER)
    S.attest(eng, w, OTHER_OWNER, prop="prop-0002")                            # two linked owners of the same building (synthetic)
    first = S.submit(eng, w, S.submission([A("storeys_above_ground", 3)]))
    S.submit(eng, w, S.submission([A("storeys_above_ground", 4)]), OTHER_OWNER)
    doc = S.read(eng, w)["data"]
    cur = [c for c in doc["current"] if c["attribute"] == "storeys_above_ground"][0]
    assert cur["has_conflict"] is True and cur["live_assertions"] == 2 and cur["value"] == 4     # most recent within the tier
    live = [a for a in doc["assertions"] if a["attribute"] == "storeys_above_ground" and a["live"]]
    assert sorted(a["value"] for a in live) == [3, 4] and {a["submission"]["submitted_by_caller"] for a in live} == {True, False}
    # the owner corrects their OWN assertion: the earlier row is closed (never edited), the correction is live
    old = first["assertions"][0]["assertion_uid"]
    S.submit(eng, w, S.submission([A("storeys_above_ground", 4, supersedes=old)]))
    doc = S.read(eng, w)["data"]
    rows = [a for a in doc["assertions"] if a["attribute"] == "storeys_above_ground"]
    assert len(rows) == 3 and [a["live"] for a in rows if a["assertion_uid"] == old] == [False]
    closed = [a for a in rows if a["assertion_uid"] == old][0]
    assert closed["superseded_at"] is not None and closed["value"] == 3          # history: the value it had is still there
    cur = [c for c in doc["current"] if c["attribute"] == "storeys_above_ground"][0]
    assert cur["has_conflict"] is False and cur["live_assertions"] == 2 and cur["value"] == 4
    # nobody supersedes another submitter's assertion, an assertion of another attribute, or one that is already closed
    theirs = [a["assertion_uid"] for a in rows if a["submission"]["submitted_by_caller"] is False][0]
    for target in (theirs, old):
        with pytest.raises(DBAPIError) as e:
            S.submit(eng, w, S.submission([A("storeys_above_ground", 9, supersedes=target)]))
        assert pgcode(e) == "23001"
    assert len([a for a in S.read(eng, w)["data"]["assertions"] if a["attribute"] == "storeys_above_ground"]) == 3   # nothing half-written
    # no row is ever edited or deleted: not by the registrar, not by the owner of the table
    for role in (db.model.readwrite[0], None):
        with pytest.raises(DBAPIError):
            q(db, "UPDATE attribute_assertion SET value = '99' WHERE assertion_uid = CAST(:u AS uuid) RETURNING 1", role, u=old)
        with pytest.raises(DBAPIError):
            q(db, "DELETE FROM attribute_assertion WHERE assertion_uid = CAST(:u AS uuid) RETURNING 1", role, u=old)


def test_precedence_is_deterministic_and_the_tier_function_equals_the_view(db, eng):
    """04 §5: professionally verified > surveyed / authoritative > measured remote sensing > derived > the rest; the most
    recent within a tier. A later value of a LOWER tier never becomes current."""
    w = owned(db, eng)[0]
    S.submit(eng, w, S.submission([A("storeys_above_ground", 5)]))             # tier 2 (owner-declared field observation)
    e = db.worker()
    try:
        with e.begin() as c:                                                   # recorded LATER, tier 5 (simulated)
            prov = S.simulated_provenance(c, label="prec-" + uuid.uuid4().hex[:8])
            c.execute(text("""INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class, evidence_state)
                              SELECT asset_uid, 'storeys_above_ground', '7', '1', CAST(:p AS uuid), 'simulated', 'not_applicable'
                                FROM asset WHERE wsp_id = :w"""), {"p": prov, "w": w})
    finally:
        e.dispose()
    for _ in range(3):                                                         # the same answer every time
        cur = [c for c in S.read(eng, w)["data"]["current"] if c["attribute"] == "storeys_above_ground"][0]
        assert (cur["value"], cur["precedence_tier"], cur["has_conflict"], cur["live_assertions"]) == (5, 2, True, 2)
    # the function M12 reports tiers with is the view's own ranking, for every live row of the database
    assert q(db, """SELECT count(*) FROM v_attribute_current c WHERE c.tier <> twin_attribute_tier(c.evidence_state, c.origin_class)""") == [(0,)]
    assert q(db, """SELECT twin_attribute_tier('professionally_verified', 'simulated'), twin_attribute_tier('submitted', 'field_observation'),
                           twin_attribute_tier('submitted', 'external_reference'), twin_attribute_tier('not_applicable', 'satellite_derived'),
                           twin_attribute_tier('not_applicable', 'derived'), twin_attribute_tier('not_applicable', 'simulated')""") == [(1, 2, 2, 3, 4, 5)]
    ties = q(db, """SELECT count(*) FROM (SELECT asset_uid, attribute FROM v_attribute_current GROUP BY 1, 2 HAVING count(*) > 1) d""")
    assert ties == [(0,)]                                                      # exactly one current value per (building, attribute)


def test_a_submission_is_all_or_nothing_and_bounded(db, eng):
    w = owned(db, eng)[0]
    before = q(db, "SELECT (SELECT count(*) FROM condition_submission), (SELECT count(*) FROM provenance), (SELECT count(*) FROM dataset_generation)")
    bad = [
        (S.submission([A("construction_year", 1990, "year"), A("made_up_attribute", 1)]), "23514"),
        (S.submission([A("insar_vertical_velocity", -2.0, "mm/yr")]), "23514"),            # a measurement is not declared by an owner
        (S.submission([A("construction_year", 1990, "1")]), "23514"),
        (S.submission([A("construction_material", "reinforced_concrete", confidence=1.5)]), "23514"),
        (S.submission([]), "22023"), (S.submission([A("primary_use", "residential")] * 21), "22023"),
        (S.submission([A("primary_use", "residential")], basis="document"), "22023"),      # a document basis without a file
        (S.submission([A("primary_use", "residential")], basis="hearsay"), "22023"),
        (S.submission([A("primary_use", "residential")], key="short"), "22023"),
        (S.submission([A("primary_use", "residential")], basis="photograph", evidence=[{"ref": "x", "sha256": "nope"}]), "22023"),
        (S.submission([A("primary_use", "residential", valid_from="2026-02-01T00:00:00Z", valid_to="2026-01-01T00:00:00Z")]), "23514"),
        (S.submission([A("primary_use", "residential")], statement="x" * 501), "22023"),
    ]
    for doc, code in bad:
        with pytest.raises(DBAPIError) as e:
            S.submit(eng, w, doc)
        assert pgcode(e) == code, (doc, str(e.value.orig))
    assert q(db, "SELECT (SELECT count(*) FROM condition_submission), (SELECT count(*) FROM provenance), (SELECT count(*) FROM dataset_generation)") == before
    assert q(db, "SELECT count(*) FROM attribute_assertion x JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", w=w) == [(0,)]


# ---- access: row-level security and direct SQL, as the real roles ----------------------------------------------------------
def test_owner_controlled_records_are_invisible_and_unwritable_to_every_other_credential(db, eng):
    w = owned(db, eng)[0]
    S.submit(eng, w, S.submission([A("occupancy_status", "vacant"), A("construction_year", 2010, "year")], basis="photograph",
                                  evidence=[S.evidence_ref(5)]))
    S.bim_record(eng, w, S.bim_document())
    api, reviewer, contributor, worker = db.model.readonly[0], db.model.submitter_roles[0], db.model.submitter_roles[1], db.model.readwrite[0]
    assert q(db, "SELECT count(*) FROM attribute_assertion x JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", worker, w=w) == [(2,)]
    for role in (api, reviewer):
        # the assertion rows, the precedence view over them — and the building itself stays visible
        assert q(db, "SELECT count(*) FROM attribute_assertion x JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", role, w=w) == [(0,)], role
        assert q(db, "SELECT count(*) FROM v_attribute_current c JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", role, w=w) == [(0,)], role
        assert q(db, "SELECT count(*) FROM asset WHERE wsp_id = :w", role, w=w) == [(1,)], role
        assert q(db, "SELECT count(*) FROM attribute_assertion x JOIN provenance p USING (provenance_uid) WHERE p.access_class <> 'public'", role) == [(0,)]
    for role in (api, reviewer, contributor):
        for table in ("property_owner_link", "condition_submission", "bim_product"):
            with pytest.raises(DBAPIError) as e:
                q(db, f"SELECT count(*) FROM {table}", role)
            assert pgcode(e) == "42501", (role, table)
    with pytest.raises(DBAPIError) as e:                                       # the contribution credential reads no assertion at all
        q(db, "SELECT count(*) FROM attribute_assertion", contributor)
    assert pgcode(e) == "42501"
    # nobody but the audited functions writes: not the API's credentials, not the registrar
    writes = {
        "property_owner_link": "INSERT INTO property_owner_link (asset_uid, subject, role, authority, property_ref, attestation_sha256, development_data, valid_until, request_id) "
                               "SELECT asset_uid, 'mallory', 'user', 'weespas_ownership_attestation', 'p', repeat('a', 64), true, now() + interval '1 hour', 'r' FROM asset LIMIT 1 RETURNING 1",
        "condition_submission": "DELETE FROM condition_submission RETURNING 1",
        "bim_product": "UPDATE bim_product SET status = 'accepted' RETURNING 1",
    }
    for role in (api, reviewer, contributor, worker):
        for table, sql in writes.items():
            with pytest.raises(DBAPIError) as e:
                q(db, sql, role)
            assert pgcode(e) == "42501", (role, table)
    for role in (api, reviewer, contributor):
        with pytest.raises(DBAPIError) as e:
            q(db, "INSERT INTO attribute_assertion (asset_uid, attribute, value, unit, provenance_uid, origin_class) "
                  "SELECT asset_uid, 'construction_year', '1990', 'year', gen_random_uuid(), 'simulated' FROM asset LIMIT 1 RETURNING 1", role)
        assert pgcode(e) == "42501", role
    # the API's read credential and the contribution credential cannot call the owner functions at all
    for role in (api, contributor, worker):
        for sql in ("SELECT twin_condition_read(:w, 'condition', 'curious', 'r')", "SELECT twin_condition_submit(:w, '{}'::jsonb, 'r')",
                    "SELECT twin_condition_owner_attest(:w, 'p', repeat('a', 64), 600, true, 'r')",
                    "SELECT twin_bim_record(:w, '{}'::jsonb, 'r')", "SELECT twin_bim_withdraw(:w, gen_random_uuid(), 'why', 'r')",
                    "SELECT twin_condition_owner_context(:w)", "SELECT twin_property_owner_link_in_force(gen_random_uuid(), 'x')"):
            with pytest.raises(DBAPIError) as e:
                q(db, sql, role, w=w)
            assert pgcode(e) == "42501", (role, sql)
    # the tables are append-only even for their owner
    for table in ("property_owner_link", "condition_submission", "bim_product"):
        m = db.migration_engine()
        try:
            with pytest.raises(DBAPIError) as e, m.begin() as c:
                c.execute(text(f"DELETE FROM {table}"))
            assert pgcode(e) == "23001", table
        finally:
            m.dispose()


def test_every_owner_read_and_change_is_attributed_to_the_verified_subject(db, eng):
    w = S.make_buildings(db)[0]
    S.attest(eng, w, request_id="rq-1")
    S.submit(eng, w, S.submission([A("primary_use", "commercial")]), request_id="rq-2")
    S.read(eng, w, "condition", reason="reviewing my records", request_id="rq-3")
    S.read(eng, w, "bim", request_id="rq-4")
    done = S.bim_record(eng, w, S.bim_document(), request_id="rq-5")
    S.read(eng, w, "bim_tiles", request_id="rq-6")
    S.call(eng, "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'no longer current', 'rq-7')", {"w": w, "p": done["product_uid"]})
    rows = q(db, """SELECT r.action, r.subject, r.role, r.request_id, r.reason FROM restricted_access_audit r JOIN asset a USING (asset_uid)
                     WHERE a.wsp_id = :w ORDER BY r.at""", w=w)
    assert [(r[0], r[3]) for r in rows] == [
        ("condition.owner_link.attested", "rq-1"), ("condition.submitted", "rq-2"), ("condition.condition.read_owner", "rq-3"),
        ("condition.bim.read_owner", "rq-4"), ("bim.accepted", "rq-5"), ("condition.bim_tiles.read_owner", "rq-6"), ("bim.withdrawn", "rq-7")]
    assert {(r[1], r[2]) for r in rows} == {(OWNER, "user")} and rows[2][4] == "reviewing my records"
    with pytest.raises(DBAPIError) as e:
        S.read(eng, w, reason="  ")                                            # a read states why
    assert pgcode(e) == "22023"
    for role in (db.model.readonly[0], db.model.submitter_roles[0]):           # the trail is not readable by the API's credentials
        with pytest.raises(DBAPIError):
            q(db, "SELECT count(*) FROM restricted_access_audit", role)


# ---- the BIM product register --------------------------------------------------------------------------------------------
def test_the_bim_register_keeps_the_previous_product_until_a_new_one_is_accepted_and_is_idempotent(db, eng):
    w = owned(db, eng)[0]
    first = S.bim_record(eng, w, S.bim_document(sha="11" * 32))
    assert first["status"] == "accepted" and first["replay"] is False and first["storage_key"] == first["product_uid"]
    again = S.bim_record(eng, w, S.bim_document(sha="11" * 32))                # the same bytes, the same converter: the same product
    assert again["replay"] is True and again["product_uid"] == first["product_uid"]
    for status in ("rejected", "quarantined"):                                 # a later file that is not accepted changes nothing
        out = S.bim_record(eng, w, S.bim_document(status, sha="22" * 32))
        assert out["status"] == status and out["provenance_uid"] is None and out["storage_key"] is None
        assert S.read(eng, w, "bim_tiles")["data"]["product_uid"] == first["product_uid"]
    second = S.bim_record(eng, w, S.bim_document(sha="11" * 32, version="2"))  # reprocessed by a newer converter: a new product
    assert second["replay"] is False and S.read(eng, w, "bim_tiles")["data"]["product_uid"] == second["product_uid"]
    bim = S.read(eng, w, "bim")["data"]
    assert bim["current_product_uid"] == second["product_uid"]
    by = {b["product_uid"]: b for b in bim["products"]}
    assert [b["status"] for b in bim["products"]].count("accepted") == 2 and by[first["product_uid"]]["current"] is False
    # traceability: an accepted product names its original (hash, bytes) and its processing provenance; nothing else has one
    acc = by[second["product_uid"]]
    assert acc["provenance"]["source_id"] == "owner.bim_ifc" and acc["provenance"]["access_class"] == "owner" and acc["provenance"]["crs"] == "EPSG:4979"
    assert acc["provenance"]["processing_run"]["tool_version"] == "2" and acc["provenance"]["processing_run"]["config_id"] == "pe-bim-ifc-profile/1"
    assert acc["provenance"]["processing_run"]["inputs"] == [{"role": "ifc_original", "sha256": "11" * 32, "bytes": 4096}]
    assert any("not surveyed" in x for x in acc["provenance"]["limitations"]) and any("DEVELOPMENT DATA" in x for x in acc["provenance"]["limitations"])
    assert all(b["provenance"] is None and b["product_files"] is None for b in bim["products"] if b["status"] != "accepted")
    # the register refuses a product that claims acceptance without its validated manifest, and an accepted row with reasons
    for doc in (S.bim_document(product_manifest_sha256=None), S.bim_document(reasons=[{"code": "x", "message": "y"}]),
                S.bim_document("published"), S.bim_document(ifc_sha256="nope")):
        with pytest.raises(DBAPIError) as e:
            S.bim_record(eng, w, doc)
        assert pgcode(e) == "22023"
    # withdrawal: only the current product, by its owner; afterwards nothing is current and history stays
    with pytest.raises(DBAPIError) as e:
        S.call(eng, "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'old one', 'r')", {"w": w, "p": first["product_uid"]})
    assert pgcode(e) == "23001"
    S.call(eng, "SELECT twin_bim_withdraw(:w, CAST(:p AS uuid), 'sold the building', 'r')", {"w": w, "p": second["product_uid"]})
    assert S.read(eng, w, "bim_tiles")["data"] is None
    assert len(S.read(eng, w, "bim")["data"]["products"]) == 5                # every submission and the withdrawal stay as history


# ---- M7: InSAR as remote-sensing evidence -------------------------------------------------------------------------------------
def test_simulated_insar_is_never_genuine_condition_evidence(db, eng):
    """The state of M7 today: the active InSAR generation is synthetic. Production records nothing from it; development
    records it as SIMULATED (tier 5), labelled — and never above an owner's or a measured value."""
    w, bare = S.make_buildings(db, 2)
    S.link_insar_velocity(db, w, -4.5, generation="gen-m12-sim")
    wk = db.worker()
    try:
        api = db.api()
        with api.connect() as c:
            cur = c.connection.cursor()
            uid = q(db, "SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=w)[0][0]
            st = INSAR.building_state(cur, uid)
            assert (st["state"], st["measured_observations"], st["simulated_observations"]) == ("synthetic_only", 0, 1)
            bare_uid = q(db, "SELECT asset_uid::text FROM asset WHERE wsp_id = :w", w=bare)[0][0]
            assert INSAR.building_state(cur, bare_uid)["state"] == "no_linked_measurement"
            state = INSAR.database_state(cur)
            assert state["real_products_present"] is False and state["velocity_observations_by_origin"].get("simulated", 0) >= 1
            cur.close()
        api.dispose()
        rep = INSAR.derive(wk, production=True)
        assert rep["refused_simulated_in_production"] >= 1 and rep["recorded_measured"] == rep["recorded_simulated_development"] == 0
        assert q(db, "SELECT count(*) FROM attribute_assertion WHERE attribute = 'insar_vertical_velocity'") == [(0,)]
        rep = INSAR.derive(wk, production=False)
        assert rep["recorded_simulated_development"] == 1 and rep["recorded_measured"] == 0
        assert INSAR.derive(wk, production=False)["already_recorded"] == 1     # idempotent
        row = q(db, """SELECT x.value, x.unit, x.origin_class::text, x.evidence_state, x.confidence, p.rests_on_simulation, p.access_class,
                              twin_attribute_tier(x.evidence_state, x.origin_class)
                         FROM attribute_assertion x JOIN provenance p USING (provenance_uid) JOIN asset a USING (asset_uid)
                        WHERE a.wsp_id = :w AND x.attribute = 'insar_vertical_velocity'""", w=w)
        assert row == [(-4.5, "mm/yr", "simulated", "not_applicable", None, True, "public", 5)]
    finally:
        wk.dispose()


def test_a_measured_insar_product_becomes_a_remote_sensing_assertion_with_its_own_provenance(db, eng):
    """The code path of a REAL product, exercised with a fixture that has the shape of one (it is not a measurement)."""
    w = S.make_buildings(db)[0]
    link = S.link_insar_velocity(db, w, -1.75, measured=True, generation="gen-m12-measured", n=23)
    wk = db.worker()
    try:
        rep = INSAR.derive(wk, production=True)
        assert rep["recorded_measured"] == 1
        row = q(db, """SELECT x.value, x.origin_class::text, x.evidence_state, x.confidence, x.provenance_uid::text, x.valid_from IS NOT NULL,
                              twin_attribute_tier(x.evidence_state, x.origin_class), p.rests_on_simulation
                         FROM attribute_assertion x JOIN provenance p USING (provenance_uid) JOIN asset a USING (asset_uid)
                        WHERE a.wsp_id = :w AND x.attribute = 'insar_vertical_velocity'""", w=w)
        assert row == [(-1.75, "satellite_derived", "not_applicable", None, link["provenance_uid"], True, 3, False)]
        # public provenance: the API's read credential sees it (and still nothing owner-controlled)
        assert q(db, "SELECT count(*) FROM v_attribute_current c JOIN asset a USING (asset_uid) WHERE a.wsp_id = :w", db.model.readonly[0], w=w) == [(1,)]
    finally:
        wk.dispose()
