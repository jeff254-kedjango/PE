"""M5.2 Workstream 1, deliverable E — the property hierarchy: optional parcels, building parts, restricted dwellings,
bi-temporal relations, and what is deliberately NOT stored (ownership, tenure, occupants).

SYNTHETIC units only: every parcel, part and dwelling here is registered on a provenance record that rests on
simulation. No real parcel source exists in the catalogue and no real dwelling record may be loaded before the DPIA
(owner decision D-6): with real data this hierarchy is empty, and that is the correct state."""
from __future__ import annotations

import datetime as dt

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.identity import admission as A
from PE.twin.identity import hierarchy as H
from PE.twin.identity import lifecycle as L

from .operations_support import ops, simulated_provenance, ws1_runs, ws1_template  # noqa: F401

PARCEL = "SRID=4326;POLYGON((36.8148 -1.2820,36.8152 -1.2820,36.8152 -1.2816,36.8148 -1.2816,36.8148 -1.2820))"
SUBJECT = "weespas-user-0042"


def unit(ops, kind, prov, key, **kw):
    eng = ops.worker()
    try:
        return H.register_unit(eng, kind=kind, provenance_uid=prov, basis="synthetic test unit", actor_subject=SUBJECT,
                               idempotency_key=key, **kw)
    finally:
        eng.dispose()


def read(ops, fn, wsp_id, as_worker: bool = False, **kw):
    eng = ops.db.worker() if as_worker else ops.db.api()          # the read-only credential, unless said otherwise
    try:
        with eng.connect() as c:
            return fn(c, wsp_id, **kw)
    finally:
        eng.dispose()


def test_parcels_are_optional_and_a_building_is_complete_without_one(ops):
    b = ops.admit(ops.candidate("FAR"))
    assert read(ops, H.parents, b.wsp_id) == [] and read(ops, H.children, b.wsp_id) == []
    prov = simulated_provenance(ops.db)
    p = unit(ops, "parcel", prov, "parcel-0001-key", geometry=PARCEL)
    assert p["created"] and p["wsp_id"].startswith("wsp:parcel:") and p["relation_uid"] is None
    w = ops.worker()
    rel = H.link(w, parent_wsp_id=p["wsp_id"], child_wsp_id=b.wsp_id, provenance_uid=prov, basis="synthetic: building drawn inside the parcel",
                 actor_subject=SUBJECT, valid_from=dt.date(2020, 1, 1))
    (up,) = read(ops, H.parents, b.wsp_id)
    assert (up["relation"], up["parent_wsp_id"], up["parent_kind"], up["access_class"]) == (
        "parcel_contains_building", p["wsp_id"], "parcel", "public")
    assert up["relation_uid"] == rel and up["valid_from"] == dt.date(2020, 1, 1) and up["rests_on_simulation"] is True
    assert up["provenance_review_state"] == "unreviewed"                 # never 'verified' by default
    (down,) = read(ops, H.children, p["wsp_id"])
    assert down["child_wsp_id"] == b.wsp_id and down["child_kind"] == "building"
    # the building's identity is independent of the parcel: nothing about the building row changed
    assert ops.rows("SELECT wsp_id, status, parent_uid FROM asset WHERE wsp_id = :w", w=b.wsp_id) == [(b.wsp_id, "active", None)]
    # a building is on at most one current parcel; a second one needs the first relation closed
    p2 = unit(ops, "parcel", prov, "parcel-0002-key", geometry=PARCEL)
    with pytest.raises(H.HierarchyRefused, match="ux_asset_hierarchy_current"):
        H.link(w, parent_wsp_id=p2["wsp_id"], child_wsp_id=b.wsp_id, provenance_uid=prov, basis="x", actor_subject=SUBJECT)
    H.end_relation(w, rel, valid_to=dt.date(2024, 6, 30))                # the parcel was subdivided
    H.link(w, parent_wsp_id=p2["wsp_id"], child_wsp_id=b.wsp_id, provenance_uid=prov, basis="synthetic: after the subdivision",
           actor_subject=SUBJECT, valid_from=dt.date(2024, 7, 1))
    w.dispose()
    # valid time: which parcel on which date; both relations stay on record
    assert [r["parent_wsp_id"] for r in read(ops, H.parents, b.wsp_id, valid_at=dt.date(2022, 5, 1))] == [p["wsp_id"]]
    assert [r["parent_wsp_id"] for r in read(ops, H.parents, b.wsp_id, valid_at=dt.date(2025, 1, 1))] == [p2["wsp_id"]]
    assert read(ops, H.parents, b.wsp_id, valid_at=dt.date(2019, 1, 1)) == []
    assert len(read(ops, H.parents, b.wsp_id)) == 2


def test_building_parts_and_restricted_dwellings(ops):
    b = ops.admit(ops.candidate("FAR"))
    prov = simulated_provenance(ops.db)
    part = unit(ops, "building_part", prov, "part-0001-key", parent_wsp_id=b.wsp_id, attributes={"levels": 3, "height_m": 9.5})
    d1 = unit(ops, "dwelling", prov, "dwelling-0001", parent_wsp_id=part["wsp_id"], attributes={"level": 1, "unit_label": "1A"})
    d2 = unit(ops, "dwelling", prov, "dwelling-0002", parent_wsp_id=b.wsp_id, attributes={"level": 0, "unit_label": "G1"})
    assert part["wsp_id"].startswith("wsp:building_part:") and d1["wsp_id"].startswith("wsp:dwelling:")
    assert len({b.wsp_id, part["wsp_id"], d1["wsp_id"], d2["wsp_id"]}) == 4       # every level has its own identity
    # default read: the part is visible, the dwellings are NOT
    public = read(ops, H.children, b.wsp_id)
    assert [(r["relation"], r["child_wsp_id"]) for r in public] == [("building_has_part", part["wsp_id"])]
    assert read(ops, H.children, part["wsp_id"]) == []
    # twin 0018: for the read-only credential the DATABASE hides them — whatever the application asks for, and whether
    # any exist (until 2026-12-05 this credential read them with include_restricted=True and was told they existed)
    assert read(ops, H.children, b.wsp_id, include_restricted=True) == public and read(ops, H.restricted_children_exist, b.wsp_id) is False
    assert read(ops, H.parents, d1["wsp_id"], include_restricted=True) == []
    # a credential that may read restricted rows (the worker; a reviewer through the audited function) sees them, marked
    assert read(ops, H.restricted_children_exist, b.wsp_id, as_worker=True) is True
    full = read(ops, H.children, b.wsp_id, include_restricted=True, as_worker=True)
    assert [(r["relation"], r["access_class"]) for r in full] == [("building_has_dwelling", "restricted"), ("building_has_part", "public")]
    assert [r["child_wsp_id"] for r in read(ops, H.children, part["wsp_id"], include_restricted=True, as_worker=True)] == [d1["wsp_id"]]
    assert read(ops, H.parents, d1["wsp_id"], as_worker=True) == [] and read(
        ops, H.parents, d1["wsp_id"], include_restricted=True, as_worker=True)[0]["parent_wsp_id"] == part["wsp_id"]
    # the database itself refuses a dwelling that is not restricted, whoever writes it
    w = ops.worker()
    for sql, msg in (
            ("UPDATE asset_hierarchy SET access_class = 'public' WHERE relation = 'building_has_dwelling'", "only \\(valid_to, superseded_at\\) may change"),
            ("INSERT INTO asset_hierarchy (parent_uid, child_uid, relation, access_class, provenance_uid, basis, actor_subject) "
             "SELECT parent_uid, child_uid, relation, 'public', provenance_uid, 'x', 'x' FROM asset_hierarchy WHERE relation = 'part_has_dwelling'",
             "asset_hierarchy_check"),
            ("INSERT INTO asset_registration (asset_uid, kind, provenance_uid, basis, access_class, idempotency_key, request_sha256, actor_subject) "
             "SELECT asset_uid, 'dwelling', provenance_uid, 'x', 'public', 'another-key-0001', repeat('0', 64), 'x' FROM asset_registration "
             "WHERE kind = 'dwelling' LIMIT 1", "asset_registration_check|asset_registration_pkey")):
        with pytest.raises(DBAPIError, match=msg):
            with w.begin() as c:
                c.execute(text(sql))
    w.dispose()
    # unit attributes are assertions with provenance like any other attribute
    rows = ops.rows("""SELECT s.kind, a.attribute, a.value, a.provenance_uid::text FROM attribute_assertion a JOIN asset s USING (asset_uid)
                        ORDER BY 1, 2, a.value::text""")
    assert [(r[0], r[1], r[2]) for r in rows] == [("building_part", "height_m", 9.5), ("building_part", "levels", 3),
                                                  ("dwelling", "level", 0), ("dwelling", "level", 1),
                                                  ("dwelling", "unit_label", "1A"), ("dwelling", "unit_label", "G1")]
    assert {r[3] for r in rows} == {prov}


def test_relations_are_checked_for_kind_and_never_edited(ops):
    b = ops.admit(ops.candidate("FAR"))
    b2 = ops.admit(ops.candidate("SAME"))
    prov = simulated_provenance(ops.db)
    part = unit(ops, "building_part", prov, "part-kinds-0001", parent_wsp_id=b.wsp_id)
    w = ops.worker()
    with pytest.raises(H.HierarchyRefused, match="a building has no building relation"):
        H.link(w, parent_wsp_id=b.wsp_id, child_wsp_id=b2.wsp_id, provenance_uid=prov, basis="x", actor_subject=SUBJECT)
    with pytest.raises(H.HierarchyRefused, match="a building_part has no building relation"):
        H.link(w, parent_wsp_id=part["wsp_id"], child_wsp_id=b.wsp_id, provenance_uid=prov, basis="x", actor_subject=SUBJECT)
    with pytest.raises(H.HierarchyRefused, match="belongs to a building"):
        unit(ops, "dwelling", prov, "orphan-dwelling-1")
    with pytest.raises(H.HierarchyRefused, match="a parcel has no parent here"):
        unit(ops, "parcel", prov, "parcel-with-parent", parent_wsp_id=b.wsp_id)
    with pytest.raises(A.NotFound):
        unit(ops, "building_part", prov, "part-of-nothing-1", parent_wsp_id="wsp:building:00000000000000000000000000")
    # the trigger says the same to anyone who bypasses the module
    with pytest.raises(DBAPIError, match="relates a parcel to a building"):
        with w.begin() as c:
            c.execute(text("""INSERT INTO asset_hierarchy (parent_uid, child_uid, relation, access_class, provenance_uid, basis, actor_subject)
                              SELECT CAST(:a AS uuid), CAST(:b AS uuid), 'parcel_contains_building', 'public', CAST(:p AS uuid), 'x', 'x'"""),
                      {"a": b.asset_uid, "b": b2.asset_uid, "p": prov})
    rel = ops.scalar("SELECT relation_uid::text FROM asset_hierarchy")
    for sql, msg in (("UPDATE asset_hierarchy SET parent_uid = child_uid", "may change"), ("DELETE FROM asset_hierarchy", "never deleted"),
                     ("UPDATE asset_hierarchy SET basis = 'edited'", "may change")):
        with pytest.raises(DBAPIError, match=msg):
            with w.begin() as c:
                c.execute(text(sql))
    # system time: a relation recorded by mistake is superseded, not removed — and can be asked about as it was known
    known = ops.scalar("SELECT clock_timestamp()")
    H.supersede_relation(w, rel)
    with pytest.raises(H.HierarchyRefused, match="already superseded"):
        H.supersede_relation(w, rel)
    assert read(ops, H.children, b.wsp_id) == []                                   # what the registry believes now
    then = read(ops, H.children, b.wsp_id, known_at=known)                         # what it believed then
    assert [r["child_wsp_id"] for r in then] == [part["wsp_id"]] and then[0]["superseded_at"] is not None
    assert ops.scalar("SELECT count(*) FROM asset_hierarchy") == 1                 # the row is still there
    with pytest.raises(DBAPIError, match="already set and cannot be changed"):
        with w.begin() as c:
            c.execute(text("UPDATE asset_hierarchy SET superseded_at = NULL"))
    w.dispose()


def test_a_unit_exists_only_with_its_provenance_and_never_claims_a_better_origin(ops):
    b = ops.admit(ops.candidate("FAR"))
    with pytest.raises(H.HierarchyRefused, match="PROVENANCE MISSING"):
        unit(ops, "building_part", "00000000-0000-0000-0000-000000000000", "no-provenance-01", parent_wsp_id=b.wsp_id)
    w = ops.worker()
    # a parcel or part that is not simulated cannot exist without a registration (checked at COMMIT); a dwelling that
    # is not simulated cannot exist at all — the database refuses it at the INSERT (migration 0012; OD-12 / D-6 open)
    for kind, refusal in (("parcel", "has no registration record"), ("building_part", "has no registration record"),
                          ("dwelling", "twin privacy: a real dwelling record is not admitted")):
        with pytest.raises(DBAPIError, match=refusal):
            with w.begin() as c:
                c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id(:k), :k, 'external_reference')"),
                          {"k": kind})
    # … and a registration cannot dress a simulated record up as an external reference (or the reverse)
    prov = simulated_provenance(ops.db)
    with pytest.raises(DBAPIError, match="does not match its provenance"):
        with w.begin() as c:
            uid = c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (twin_mint_wsp_id('parcel'), 'parcel', "
                                 "'external_reference') RETURNING asset_uid::text")).scalar()
            c.execute(text("""INSERT INTO asset_registration (asset_uid, kind, provenance_uid, basis, access_class, idempotency_key,
                                                              request_sha256, actor_subject)
                              VALUES (CAST(:u AS uuid), 'parcel', CAST(:p AS uuid), 'x', 'public', 'origin-laundering-1', repeat('0', 64), 'x')"""),
                      {"u": uid, "p": prov})
    w.dispose()
    assert ops.scalar("SELECT count(*) FROM asset WHERE kind <> 'building'") == 0
    # what IS registered says where it comes from: a synthetic unit is a simulated asset, visibly
    p = unit(ops, "parcel", prov, "parcel-origin-001", geometry=PARCEL)
    assert ops.rows("""SELECT s.origin_class::text, r.access_class, r.actor_subject, pr.rests_on_simulation
                         FROM asset s JOIN asset_registration r USING (asset_uid) JOIN provenance pr USING (provenance_uid)
                        WHERE s.wsp_id = :w""", w=p["wsp_id"]) == [("simulated", "public", SUBJECT, True)]
    # registration is idempotent; the key with other content is a conflict
    again = unit(ops, "parcel", prov, "parcel-origin-001", geometry=PARCEL)
    assert (again["wsp_id"], again["created"]) == (p["wsp_id"], False) and ops.scalar("SELECT count(*) FROM asset WHERE kind = 'parcel'") == 1
    with pytest.raises(A.IdempotencyConflict):
        unit(ops, "parcel", prov, "parcel-origin-001")


def test_no_legal_ownership_tenure_or_personal_data_is_stored(ops):
    b = ops.admit(ops.candidate("FAR"))
    prov = simulated_provenance(ops.db)
    for name in ("owner", "owner_name", "tenant", "occupant", "tenure", "title_number", "phone", "national_id", "household", "rent"):
        with pytest.raises(H.HierarchyRefused, match="structural attributes only"):
            unit(ops, "dwelling", prov, f"personal-data-{name}"[:40].ljust(8, "0"), parent_wsp_id=b.wsp_id, attributes={name: "x"})
    assert ops.scalar("SELECT count(*) FROM asset WHERE kind = 'dwelling'") == 0
    # the schema of the hierarchy has no place for such a fact: the columns are structural, temporal and provenance
    cols = {r[0] for r in ops.rows("""SELECT column_name FROM information_schema.columns
                                       WHERE table_name IN ('asset_hierarchy', 'asset_registration')""")}
    assert cols == {"relation_uid", "parent_uid", "child_uid", "relation", "access_class", "provenance_uid", "basis", "actor_subject",
                    "valid_from", "valid_to", "recorded_at", "superseded_at", "recorded_by", "asset_uid", "kind", "idempotency_key",
                    "request_sha256", "registered_at"}
    forbidden = ("owner", "tenant", "occup", "tenure", "title", "lessee", "landlord", "phone", "email", "name")
    assert not [c for c in cols if any(f in c for f in forbidden)]
    # `actor_subject` is who RECORDED the relation (an authenticated Weespas subject id) — not who owns or lives there
    assert ops.scalar("SELECT count(*) FROM data_source WHERE source_id LIKE '%parcel%' OR source_id LIKE '%cadast%' "
                      "OR source_id LIKE '%dwelling%'") == 0          # no parcel or dwelling source exists: nothing real to load


def test_a_part_or_dwelling_does_not_outlive_its_building(ops):
    b = ops.admit(ops.candidate("FAR"))
    prov = simulated_provenance(ops.db)
    part = unit(ops, "building_part", prov, "outlive-part-001", parent_wsp_id=b.wsp_id)
    d1 = unit(ops, "dwelling", prov, "outlive-dwell-01", parent_wsp_id=part["wsp_id"])
    d2 = unit(ops, "dwelling", prov, "outlive-dwell-02", parent_wsp_id=b.wsp_id)
    parcel = unit(ops, "parcel", prov, "outlive-parcel-1", geometry=PARCEL)
    w = ops.worker()
    H.link(w, parent_wsp_id=parcel["wsp_id"], child_wsp_id=b.wsp_id, provenance_uid=prov, basis="synthetic", actor_subject=SUBJECT)
    L.demolish(w, b.wsp_id, actor="county", reason="demolished (synthetic)", effective_date=dt.date(2026, 8, 1))
    got = dict(ops.rows("SELECT wsp_id, status FROM asset"))
    assert got[b.wsp_id] == "demolished" and {got[x["wsp_id"]] for x in (part, d1, d2)} == {"demolished"}
    assert got[parcel["wsp_id"]] == "active"                             # the land is still there
    closed = ops.rows("SELECT relation, valid_to FROM asset_hierarchy ORDER BY 1")
    assert closed == [("building_has_dwelling", dt.date(2026, 8, 1)), ("building_has_part", dt.date(2026, 8, 1)),
                      ("parcel_contains_building", None), ("part_has_dwelling", dt.date(2026, 8, 1))]
    # nothing new can be attached to a building that is gone; history is still readable
    with pytest.raises(H.HierarchyRefused, match="needs two active assets"):
        unit(ops, "building_part", prov, "outlive-part-002", parent_wsp_id=b.wsp_id)
    assert ops.scalar("SELECT count(*) FROM asset WHERE kind = 'building_part'") == 1          # the refused unit left nothing behind
    w.dispose()
    # (restricted relations are read with a credential that may read them — twin 0018: the read-only credential sees
    # the public one only)
    then = read(ops, H.children, b.wsp_id, include_restricted=True, valid_at=dt.date(2026, 7, 1), as_worker=True)
    assert len(then) == 2 and read(ops, H.children, b.wsp_id, include_restricted=True, valid_at=dt.date(2026, 9, 1), as_worker=True) == []
    assert [r["relation"] for r in read(ops, H.children, b.wsp_id, include_restricted=True, valid_at=dt.date(2026, 7, 1))] == ["building_has_part"]


def test_the_read_credential_cannot_write_the_hierarchy(ops):
    b = ops.admit(ops.candidate("FAR"))
    prov = simulated_provenance(ops.db)
    api = ops.db.api()
    with pytest.raises(Exception, match="permission denied"):
        H.register_unit(api, kind="building_part", provenance_uid=prov, basis="x", actor_subject=SUBJECT,
                        idempotency_key="api-cannot-write", parent_wsp_id=b.wsp_id)
    api.dispose()
    assert ops.scalar("SELECT count(*) FROM asset_registration") == 0
