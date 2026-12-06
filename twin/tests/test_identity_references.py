"""M5.2 Workstream 2 — native application references (twin/identity/references.py, migration 0013, the twin API).

What is established here, on a disposable database with SYNTHETIC fixtures (tests/operations_support.py):
  * a listing, a shop and an InSAR building record are tied to an existing permanent building identity — and to
    nothing else: no asset is created, changed, merged or retired by a reference;
  * several native identifiers may name one building; one identifier names at most one building at a time;
  * nothing is guessed: a point outside every footprint is `unresolved`, a point in two footprints is `ambiguous`,
    a neighbouring building is never returned;
  * retries, repeated bundles and concurrent registrations create no duplicate;
  * a dwelling, an ended identity, a non-native identifier are refused — by the module AND by the database;
  * where a LISTING is, is shown to identity reviewers only (PRIV-DEF-02) — in references, resolution and lineage;
  * InSAR observations reach a building only through an open reference of the same dataset generation and are
    returned exactly as stored.

These scenarios show that the implementation behaves correctly for the cases they represent. They are not evidence
about real listings, shops or InSAR records: none was linked.
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import psycopg2
import pytest
from sqlalchemy import text

from PE.twin import migrate as M
from PE.twin import publish_insar as PUB
from PE.twin.api import queries as Q
from PE.twin.identity import hierarchy as H
from PE.twin.identity import lifecycle as L
from PE.twin.identity import references as XR

from .api_support import Api, api, keys, mint  # noqa: F401
from .identity_support import importer_env, package_alias
from .operations_support import MS_SCENARIO, SCENARIO, ops, point, simulated_provenance, ws1_runs, ws1_template  # noqa: F401
from .test_twin_api import err

GHOST = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC"            # well-formed, never issued
LISTING = "3f2c9a1e-7b54-4d0a-9c1e-5a6b7c8d9e0f"            # the shape of properties.id (a uuid string)
STATE_TABLES = ("asset", "asset_geometry_version", "asset_registration", "asset_hierarchy", "identity_resolution")


def link(ops, **kw) -> dict:
    eng = ops.worker()
    try:
        return XR.link(eng, actor="test", reason="synthetic reference", **{"source_version": "UNKNOWN", **kw})
    finally:
        eng.dispose()


def unlink(ops, **kw) -> dict:
    eng = ops.worker()
    try:
        return XR.unlink(eng, actor="test", reason="synthetic reference", **kw)
    finally:
        eng.dispose()


def state(ops) -> dict:
    return {t: ops.scalar(f"SELECT count(*) FROM {t}") for t in STATE_TABLES} | {
        "assets": ops.rows("SELECT wsp_id, kind, status, valid_to FROM asset ORDER BY 1")}


def open_refs(ops, source_id: str | None = None) -> list:
    return [tuple(r) for r in ops.rows(
        """SELECT x.source_id, x.external_id, s.wsp_id, x.source_version, x.match_method, x.review_state
             FROM asset_xref x JOIN asset s USING (asset_uid)
            WHERE x.valid_to IS NULL AND x.source_id IN ('weespas.property', 'commerce.shop', 'insar.building_id')
              AND (CAST(:s AS text) IS NULL OR x.source_id = :s) ORDER BY 1, 2""", s=source_id)]


def bundle(source_id: str, refs: list, *, version: str = "UNKNOWN", actor: str = "test export", producer: str | None = None) -> dict:
    doc = {"format": XR.BUNDLE_FORMAT, "source_id": source_id, "producer": producer or XR.NATIVE_SOURCES[source_id],
           "source_version": version, "actor": actor, "references": refs}
    doc["bundle_sha256"] = XR.body_sha256(doc)
    return doc


def apply(ops, doc: dict, **kw) -> dict:
    eng = ops.worker()
    try:
        return XR.apply_bundle(eng, doc, **kw)
    finally:
        eng.dispose()


# ---- the migration ---------------------------------------------------------------------------------------------------
def test_migration_0013_adds_three_reference_namespaces_and_changes_nothing_else(ops):
    assert M.latest_version() >= 14         # 2026-12-04 (M7): later migrations (0015 …) exist; this test is about 0013 / 0014
    got = {r[0]: tuple(r[1:]) for r in ops.rows(
        "SELECT source_id, origin_class::text, distribution_clearance, licence_verified, internal_use, legal_review "
        "FROM data_source WHERE source_id IN ('weespas.property', 'commerce.shop', 'insar.building_id')")}
    # 0014: nothing is marked licence-verified or owner-authorised that no review or decision covers (ADR-0008)
    assert got == {"weespas.property": ("external_reference", "restricted", False, "not_authorized", "pending"),
                   "commerce.shop": ("external_reference", "not_applicable", False, "not_authorized", "pending"),
                   "insar.building_id": ("external_reference", "not_applicable", False, "not_authorized", "pending")}
    assert set(XR.NATIVE_SOURCES) == set(got) and set(XR.RESTRICTED_SOURCES) == {"weespas.property"} == set(Q.RESTRICTED_REFERENCE_SOURCES)
    # nothing was linked by the migration, and no permanent identity came from it
    assert open_refs(ops) == [] and ops.scalar("SELECT count(*) FROM asset") == 0


# ---- linking ---------------------------------------------------------------------------------------------------------
def test_a_listing_a_shop_and_an_insar_record_name_an_existing_building_and_create_none(ops):
    b = ops.admit(ops.candidate("FAR"))
    before = state(ops)
    lon, lat = point(SCENARIO["FAR"])
    assert link(ops, source_id="weespas.property", external_id=LISTING, lon=lon, lat=lat) == {
        "status": "linked", "wsp_id": b.wsp_id, "match_method": "ws2:point_in_footprint"}
    assert link(ops, source_id="commerce.shop", external_id="1041", lon=lon, lat=lat)["wsp_id"] == b.wsp_id
    assert link(ops, source_id="commerce.shop", external_id="1042", wsp_id=b.wsp_id) == {
        "status": "linked", "wsp_id": b.wsp_id, "match_method": "ws2:application_asserted"}       # a second shop in the building
    assert link(ops, source_id="insar.building_id", external_id="insar:huruma:building:17", source_version="gen-20261101",
                wsp_id=b.wsp_id)["status"] == "linked"
    assert open_refs(ops) == [
        ("commerce.shop", "1041", b.wsp_id, "UNKNOWN", "ws2:point_in_footprint", "unreviewed"),
        ("commerce.shop", "1042", b.wsp_id, "UNKNOWN", "ws2:application_asserted", "unreviewed"),
        ("insar.building_id", "insar:huruma:building:17", b.wsp_id, "gen-20261101", "ws2:application_asserted", "unreviewed"),
        ("weespas.property", LISTING, b.wsp_id, "UNKNOWN", "ws2:point_in_footprint", "unreviewed")]
    # the registry is what it was: no identity created, changed or ended; the building keeps its identifier
    assert state(ops) == before
    assert ops.scalar("SELECT count(*) FROM asset_lineage WHERE event_type = 'source_reference_added'") == 4
    w = ops.db.worker()
    try:
        with w.connect() as c:
            assert XR.resolve(c, "commerce.shop", "1042") == b.wsp_id and XR.resolve(c, "commerce.shop", "9999") is None
    finally:
        w.dispose()


def test_a_retry_changes_nothing_and_a_new_source_version_refreshes_the_same_reference(ops):
    b = ops.admit(ops.candidate("FAR"))
    kw = dict(source_id="insar.building_id", external_id="insar:huruma:building:3", wsp_id=b.wsp_id)
    assert link(ops, source_version="gen-a", **kw)["status"] == "linked"
    rows_before = ops.scalar("SELECT count(*) FROM asset_xref")
    for _ in range(3):
        assert link(ops, source_version="gen-a", **kw)["status"] == "already_linked"
    assert ops.scalar("SELECT count(*) FROM asset_xref") == rows_before
    out = link(ops, source_version="gen-b", **kw)
    assert (out["status"], out["wsp_id"], out["previous_source_version"]) == ("refreshed", b.wsp_id, "gen-a")
    # history is kept: the old generation's reference is closed, not rewritten; exactly one is open
    got = ops.rows("SELECT source_version, valid_to IS NULL FROM asset_xref WHERE source_id = 'insar.building_id' ORDER BY valid_from")
    assert [tuple(r) for r in got] == [("gen-a", False), ("gen-b", True)]


def test_a_point_outside_every_footprint_is_unresolved_and_a_neighbour_is_never_returned(ops):
    b = ops.admit(ops.candidate("FAR"))
    x, y, w, h = SCENARIO["FAR"]
    before = state(ops)
    for name, box in (("1 m outside the wall", (x + w + 1, y, 0, 0)), ("40 m away", (x + 40, y + 40, 0, 0))):
        lon, lat = point(box)
        out = link(ops, source_id="commerce.shop", external_id="77", lon=lon, lat=lat)
        assert (out["status"], out["wsp_id"]) == ("unresolved", None), name
    # a footprint that was never admitted is not a building identity: a point inside it resolves to nothing
    lon, lat = point(SCENARIO["DUP"])
    assert link(ops, source_id="weespas.property", external_id=LISTING, lon=lon, lat=lat)["status"] == "unresolved"
    assert open_refs(ops) == [] and state(ops) == before and b.wsp_id            # nothing linked, nothing minted


def test_a_point_in_two_footprints_is_ambiguous_and_is_not_linked(ops):
    g = ops.admit(ops.candidate("DUP"))
    m = ops.admit(ops.candidate("DUP", "microsoft"))                     # two identities whose footprints overlap
    lon, lat = point((704, 1450, 16, 10))                                # inside both
    out = link(ops, source_id="commerce.shop", external_id="88", lon=lon, lat=lat)
    assert (out["status"], out["wsp_id"]) == ("ambiguous", None) and sorted(out["candidates"]) == sorted([g.wsp_id, m.wsp_id])
    assert open_refs(ops) == []
    # the application (or a person) names the building: that is a link, recorded as asserted — and still unreviewed
    out = link(ops, source_id="commerce.shop", external_id="88", wsp_id=m.wsp_id)
    assert (out["status"], out["match_method"]) == ("linked", "ws2:application_asserted")
    assert open_refs(ops) == [("commerce.shop", "88", m.wsp_id, "UNKNOWN", "ws2:application_asserted", "unreviewed")]
    # a point in the part only one of them covers resolves to that one
    lon, lat = point((700, 1450, 3, 10))
    assert link(ops, source_id="commerce.shop", external_id="89", lon=lon, lat=lat)["wsp_id"] == g.wsp_id


def test_an_open_reference_to_another_building_is_a_conflict_unless_replaced_explicitly(ops):
    a, b = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("DUP"))
    assert link(ops, source_id="commerce.shop", external_id="5", wsp_id=a.wsp_id)["status"] == "linked"
    out = link(ops, source_id="commerce.shop", external_id="5", wsp_id=b.wsp_id)
    assert (out["status"], out["wsp_id"], out["open_reference"], out["requested"]) == ("conflict", None, a.wsp_id, b.wsp_id)
    assert [r[2] for r in open_refs(ops)] == [a.wsp_id]                  # left as it was
    out = link(ops, source_id="commerce.shop", external_id="5", wsp_id=b.wsp_id, replace=True)
    assert (out["status"], out["wsp_id"], out["previous"]) == ("relinked", b.wsp_id, a.wsp_id)
    hist = ops.rows("SELECT s.wsp_id, x.valid_to IS NULL FROM asset_xref x JOIN asset s USING (asset_uid) "
                    "WHERE x.source_id = 'commerce.shop' ORDER BY x.valid_from")
    assert [tuple(r) for r in hist] == [(a.wsp_id, False), (b.wsp_id, True)]
    # the building was NAMED for this shop: a point — wherever it lies — never overrides that
    for box in ((SCENARIO["FAR"][0] + 60, SCENARIO["FAR"][1] + 60, 0, 0), SCENARIO["FAR"]):
        lon, lat = point(box)
        out = link(ops, source_id="commerce.shop", external_id="5", lon=lon, lat=lat)
        assert (out["status"], out["wsp_id"], out["match_method"]) == ("already_linked", b.wsp_id, "ws2:application_asserted")
    # an invalid request changes nothing and says what stays in force
    out = link(ops, source_id="commerce.shop", external_id="5", wsp_id=GHOST)
    assert (out["status"], out["open_reference"]) == ("invalid", b.wsp_id) and [r[2] for r in open_refs(ops)] == [b.wsp_id]
    # unlink: closed, kept on record; a second unlink finds nothing
    assert unlink(ops, source_id="commerce.shop", external_id="5") == {"status": "unlinked", "wsp_id": b.wsp_id}
    assert unlink(ops, source_id="commerce.shop", external_id="5") == {"status": "not_linked", "wsp_id": None}
    assert open_refs(ops) == [] and ops.scalar("SELECT count(*) FROM asset_xref WHERE source_id = 'commerce.shop'") == 2


def test_a_point_derived_reference_is_closed_when_the_point_no_longer_establishes_the_building(ops):
    """The shop moved (or the footprint did): the registry stops saying it is in the old building. Nothing is linked
    instead, and the closed reference stays on record."""
    a, g = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("DUP"))
    lon, lat = point(SCENARIO["FAR"])
    assert link(ops, source_id="commerce.shop", external_id="6", lon=lon, lat=lat)["wsp_id"] == a.wsp_id
    # the same point again, any number of times: nothing changes
    assert link(ops, source_id="commerce.shop", external_id="6", lon=lon, lat=lat)["status"] == "already_linked"
    # a point inside ANOTHER single building: a conflict, reported — not moved silently
    lon2, lat2 = point((700, 1450, 3, 10))
    out = link(ops, source_id="commerce.shop", external_id="6", lon=lon2, lat=lat2)
    assert (out["status"], out["open_reference"], out["requested"]) == ("conflict", a.wsp_id, g.wsp_id)
    # a point in no footprint: unresolved — and the stale reference is closed, not kept in force
    away = point((SCENARIO["FAR"][0] + 60, SCENARIO["FAR"][1] + 60, 0, 0))
    out = link(ops, source_id="commerce.shop", external_id="6", lon=away[0], lat=away[1])
    assert (out["status"], out["wsp_id"], out["closed_reference"]) == ("unresolved", None, a.wsp_id)
    assert open_refs(ops) == [] and ops.scalar("SELECT count(*) FROM asset_xref WHERE source_id = 'commerce.shop'") == 1
    out = link(ops, source_id="commerce.shop", external_id="6", lon=away[0], lat=away[1])
    assert out["status"] == "unresolved" and "closed_reference" not in out and "open_reference" not in out


def test_an_insar_record_key_of_a_new_generation_is_another_record(ops):
    """Building number 5 of one generation and number 5 of the next are different rows: the new generation's
    reference replaces the old one without being asked to, and an old one the new generation does not establish is
    closed."""
    a, g = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("DUP"))
    key = dict(source_id="insar.building_id", external_id="insar:huruma:building:5")
    pa, pg, away = point(SCENARIO["FAR"]), point((700, 1450, 3, 10)), point((SCENARIO["FAR"][0] + 60, SCENARIO["FAR"][1] + 60, 0, 0))
    assert link(ops, source_version="gen-1", lon=pa[0], lat=pa[1], **key)["wsp_id"] == a.wsp_id
    # within ONE generation a record does not move between buildings silently
    assert link(ops, source_version="gen-1", lon=pg[0], lat=pg[1], **key)["status"] == "conflict"
    out = link(ops, source_version="gen-2", lon=pg[0], lat=pg[1], **key)
    assert (out["status"], out["wsp_id"], out["previous"]) == ("relinked", g.wsp_id, a.wsp_id)
    assert open_refs(ops) == [("insar.building_id", "insar:huruma:building:5", g.wsp_id, "gen-2", "ws2:point_in_footprint", "unreviewed")]
    out = link(ops, source_version="gen-3", lon=away[0], lat=away[1], **key)
    assert (out["status"], out["closed_reference"]) == ("unresolved", g.wsp_id) and open_refs(ops) == []
    hist = ops.rows("SELECT source_version, valid_to IS NULL FROM asset_xref WHERE source_id = 'insar.building_id' ORDER BY valid_from")
    assert [tuple(r) for r in hist] == [("gen-1", False), ("gen-2", False)]


def test_invalid_references_are_refused_and_nothing_is_written(ops):
    b = ops.admit(ops.candidate("FAR"))
    g = ops.admit(ops.candidate("DUP"))
    w = ops.worker()
    L.retire(w, g.wsp_id, actor="registrar", reason="admitted in error (synthetic)")
    prov = simulated_provenance(ops.db)
    dw = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic", actor_subject="weespas-user-0042",
                         idempotency_key="ws2-dwelling-0001", parent_wsp_id=b.wsp_id, attributes={"level": 1, "unit_label": "1A"},
                         geometry="SRID=4326;POINT(%s %s)" % point(SCENARIO["FAR"]))
    w.dispose()
    lon, lat = point(SCENARIO["FAR"])
    cases = {
        "an identifier that was never issued": dict(source_id="commerce.shop", external_id="1", wsp_id=GHOST),
        "not a canonical identifier": dict(source_id="commerce.shop", external_id="1", wsp_id="building-17"),
        "a dwelling": dict(source_id="weespas.property", external_id=LISTING, wsp_id=dw["wsp_id"]),
        "a retired identity": dict(source_id="commerce.shop", external_id="1", wsp_id=g.wsp_id),
        "a source that is not a native namespace": dict(source_id="footprints.osm", external_id="way/1", wsp_id=b.wsp_id),
        "a source-record key posing as a native id": dict(source_id="commerce.shop", external_id="srk1:abc", wsp_id=b.wsp_id),
        "an empty identifier": dict(source_id="commerce.shop", external_id="", wsp_id=b.wsp_id),
        "an identifier with a space": dict(source_id="commerce.shop", external_id="1 OR 1=1", wsp_id=b.wsp_id),
        "an InSAR key of the wrong shape": dict(source_id="insar.building_id", external_id="17", source_version="gen-a", wsp_id=b.wsp_id),
        "an InSAR key without its generation": dict(source_id="insar.building_id", external_id="insar:huruma:building:17", wsp_id=b.wsp_id),
        "neither identifier nor point": dict(source_id="commerce.shop", external_id="1"),
        "a point off the globe": dict(source_id="commerce.shop", external_id="1", lon=lon, lat=91.0),
        "a point that is not a number": dict(source_id="commerce.shop", external_id="1", lon="36.8", lat=lat),
        "a confidence outside [0, 1]": dict(source_id="commerce.shop", external_id="1", wsp_id=b.wsp_id, match_confidence=1.5),
    }
    for name, kw in cases.items():
        out = link(ops, **kw)
        assert (out["status"], out["wsp_id"]) == ("invalid", None), (name, out)
        assert dw["wsp_id"] not in json.dumps(out), name                 # a refusal never echoes a restricted identifier
    # a retired building's footprint is not a live building: a point in it is unresolved, not linked to the ended identity
    lon_d, lat_d = point(SCENARIO["DUP"])
    assert link(ops, source_id="commerce.shop", external_id="1", lon=lon_d, lat=lat_d)["status"] == "unresolved"
    # the dwelling sits at a point inside the building: the point resolves to the BUILDING, never to the dwelling
    assert link(ops, source_id="commerce.shop", external_id="2", lon=lon, lat=lat)["wsp_id"] == b.wsp_id
    assert open_refs(ops) == [("commerce.shop", "2", b.wsp_id, "UNKNOWN", "ws2:point_in_footprint", "unreviewed")]


def test_the_database_enforces_the_rules_for_any_writer(ops):
    """The rules do not depend on references.py: direct SQL with the worker's credential is refused the same way."""
    a, b = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("DUP"))
    w = ops.worker()
    prov = simulated_provenance(ops.db)
    dw = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic", actor_subject="weespas-user-0042",
                         idempotency_key="ws2-dwelling-0002", parent_wsp_id=a.wsp_id, attributes={"level": 1, "unit_label": "1A"},
                         geometry="SRID=4326;POINT(%s %s)" % point(SCENARIO["FAR"]))
    ins = text("""INSERT INTO asset_xref (asset_uid, source_id, external_id, source_version, match_method, review_state, valid_from)
                  SELECT asset_uid, :s, :e, :v, 'direct-sql', 'unreviewed', clock_timestamp() FROM asset WHERE wsp_id = :w""")

    def refused(**kw) -> str:
        with pytest.raises(Exception) as exc:
            with w.begin() as c:
                c.execute(ins, kw)
        return str(exc.value)

    try:
        with w.begin() as c:
            c.execute(ins, dict(s="commerce.shop", e="7", v="UNKNOWN", w=a.wsp_id))
        assert "ux_asset_xref_open_native_reference" in refused(s="commerce.shop", e="7", v="UNKNOWN", w=b.wsp_id)   # a second open reference
        assert "ux_asset_xref_open_native_reference" in refused(s="commerce.shop", e="7", v="other", w=a.wsp_id)
        assert "names a building" in refused(s="weespas.property", e=LISTING, v="UNKNOWN", w=dw["wsp_id"])
        assert "not a native identifier" in refused(s="commerce.shop", e="srk1:x", v="UNKNOWN", w=a.wsp_id)
        assert "names its dataset generation" in refused(s="insar.building_id", e="insar:huruma:building:1", v="UNKNOWN", w=a.wsp_id)
        assert "names its dataset generation" in refused(s="insar.building_id", e="huruma.1", v="gen-a", w=a.wsp_id)   # a native id, not an InSAR key
        assert "not a native identifier" in refused(s="insar.building_id", e="huruma/1", v="gen-a", w=a.wsp_id)
        L.retire(w, b.wsp_id, actor="registrar", reason="admitted in error (synthetic)")
        assert "active identity only" in refused(s="commerce.shop", e="8", v="UNKNOWN", w=b.wsp_id)
        # the worker cannot remove the guard or the reference data
        for sql in ("ALTER TABLE asset_xref DISABLE TRIGGER trg_asset_xref_native_reference",
                    "DROP INDEX ux_asset_xref_open_native_reference",
                    "UPDATE data_source SET distribution_clearance = 'not_applicable' WHERE source_id = 'weespas.property'",
                    "DELETE FROM asset_xref"):
            with pytest.raises(Exception):
                with w.begin() as c:
                    c.execute(text(sql))
    finally:
        w.dispose()
    # the API's read credential registers nothing
    r = ops.db.api()
    try:
        with pytest.raises(Exception):
            with r.begin() as c:
                c.execute(ins, dict(s="commerce.shop", e="9", v="UNKNOWN", w=a.wsp_id))
    finally:
        r.dispose()
    assert open_refs(ops) == [("commerce.shop", "7", a.wsp_id, "UNKNOWN", "direct-sql", "unreviewed")]


def test_concurrent_registrations_of_one_identifier_leave_exactly_one_open_reference(ops):
    a, b = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("DUP"))
    outs, start = [], threading.Barrier(8)

    def go(i: int) -> None:
        start.wait()
        outs.append(link(ops, source_id="commerce.shop", external_id="42", wsp_id=(a if i % 2 else b).wsp_id))

    threads = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    statuses = sorted(o["status"] for o in outs)
    assert len(outs) == 8 and statuses.count("linked") == 1 and set(statuses) <= {"linked", "already_linked", "conflict"}, statuses
    (ref,) = open_refs(ops)
    winner = next(o["wsp_id"] for o in outs if o["status"] == "linked")
    assert ref[2] == winner and ops.scalar("SELECT count(*) FROM asset_xref WHERE source_id = 'commerce.shop'") == 1


# ---- bundles ---------------------------------------------------------------------------------------------------------
def test_a_bundle_is_applied_reference_by_reference_and_applying_it_again_changes_nothing(ops):
    b = ops.admit(ops.candidate("FAR"))
    lon, lat = point(SCENARIO["FAR"])
    far = point((SCENARIO["FAR"][0] + 60, SCENARIO["FAR"][1] + 60, 0, 0))
    doc = bundle("commerce.shop", [
        {"external_id": "1", "action": "link", "lon": lon, "lat": lat},
        {"external_id": "2", "action": "link", "lon": far[0], "lat": far[1]},
        {"external_id": "3", "action": "link", "wsp_id": GHOST},
        {"external_id": "4", "action": "unlink"},
        {"external_id": "5", "action": "link", "lon": lon, "lat": lat}])
    before = state(ops)
    dry = apply(ops, doc, dry_run=True)
    assert dry["dry_run"] and dry["changed"] == 0 and dry["counts"] == {"linked": 2, "not_linked": 1, "unresolved": 1, "invalid": 1}
    assert open_refs(ops) == [] and ops.scalar("SELECT count(*) FROM asset_lineage WHERE event_type = 'source_reference_added'") == 0
    res = apply(ops, doc)
    assert [(r["external_id"], r["status"], r["wsp_id"]) for r in res["results"]] == [
        ("1", "linked", b.wsp_id), ("2", "unresolved", None), ("3", "invalid", None), ("4", "not_linked", None), ("5", "linked", b.wsp_id)]
    assert (res["format"], res["bundle_sha256"], res["source_id"], res["references"], res["changed"]) == (
        XR.RESULT_FORMAT, doc["bundle_sha256"], "commerce.shop", 5, 2)
    assert res["result_sha256"] == XR.body_sha256(res, "result_sha256")
    again = apply(ops, doc)
    assert again["changed"] == 0 and again["counts"] == {"already_linked": 2, "not_linked": 1, "unresolved": 1, "invalid": 1}
    assert [r[1] for r in open_refs(ops)] == ["1", "5"] and state(ops) == before
    # the shop closed: the next bundle unlinks it
    gone = apply(ops, bundle("commerce.shop", [{"external_id": "5", "action": "unlink"}]))
    assert gone["results"][0]["status"] == "unlinked" and [r[1] for r in open_refs(ops)] == ["1"]


def test_a_bundle_that_is_not_what_it_says_is_refused_as_a_whole(ops):
    b = ops.admit(ops.candidate("FAR"))
    good = bundle("commerce.shop", [{"external_id": "1", "action": "link", "wsp_id": b.wsp_id}])
    edited = json.loads(json.dumps(good))
    edited["references"][0]["wsp_id"] = GHOST                                        # edited after export
    twice = bundle("commerce.shop", [{"external_id": "1", "action": "link", "wsp_id": b.wsp_id}] * 2)
    cases = {"edited after export": edited,
             "another format": {**good, "format": "pe-identity-reference-bundle/2"},
             "another application's identifiers": bundle("weespas.property", [], producer="commerce"),
             "a source that is not native": bundle("commerce.shop", []) | {"source_id": "footprints.osm"},
             "no actor": bundle("commerce.shop", [], actor="  "),
             "no source version": bundle("commerce.shop", [], version=""),
             "an identifier twice": twice,
             "an unknown action": bundle("commerce.shop", [{"external_id": "1", "action": "merge"}]),
             "not a document": ["commerce.shop"]}
    for name, doc in cases.items():
        if isinstance(doc, dict) and name in ("another format", "a source that is not native"):
            doc["bundle_sha256"] = XR.body_sha256(doc)                               # consistent, and still refused
        with pytest.raises(XR.Refused):
            apply(ops, doc)
    assert open_refs(ops) == []
    assert apply(ops, good)["counts"] == {"linked": 1}


def test_a_result_echoes_the_action_and_the_state_each_reference_was_exported_for(ops):
    """Commerce WP-C7 hardening. A result is applied by the application later than its bundle was exported, and a hash
    only proves the document was not edited. Each reference may name the state of the application's record it was
    exported for (`source_state` — Commerce: `mapped:<revision>` / `unmapped:<revision>` of the shop's location); the
    result entry carries it back UNCHANGED, with the `action`, whatever the outcome — so the application can refuse an
    answer that is no longer about the record as it is. The twin does not interpret it: the outcomes are exactly what
    they are without it. The bundle below is written as `commerce/services/building_identity.py export_bundle` writes one."""
    b = ops.admit(ops.candidate("FAR"))
    lon, lat = point(SCENARIO["FAR"])
    far = point((SCENARIO["FAR"][0] + 60, SCENARIO["FAR"][1] + 60, 0, 0))
    refs = [{"external_id": "shop-in", "action": "link", "lon": lon, "lat": lat, "source_state": "mapped:0"},
            {"external_id": "shop-out", "action": "link", "lon": far[0], "lat": far[1], "source_state": "mapped:7"},
            {"external_id": "shop-bad", "action": "link", "wsp_id": GHOST, "source_state": "mapped:2"},
            {"external_id": "shop-none", "action": "unlink", "source_state": "unmapped:3"},
            {"external_id": "shop-plain", "action": "link", "lon": lon, "lat": lat}]         # another exporter: no state
    doc = bundle("commerce.shop", refs)
    before = state(ops)
    for dry_run in (True, False):
        res = apply(ops, doc, dry_run=dry_run)
        assert [(r["external_id"], r["action"], r["status"], r.get("source_state")) for r in res["results"]] == [
            ("shop-in", "link", "linked", "mapped:0"), ("shop-out", "link", "unresolved", "mapped:7"),
            ("shop-bad", "link", "invalid", "mapped:2"), ("shop-none", "unlink", "not_linked", "unmapped:3"),
            ("shop-plain", "link", "linked", None)]
        assert "source_state" not in res["results"][4]                    # absent in, absent out: nothing is invented
        assert res["bundle_sha256"] == doc["bundle_sha256"] and res["references"] == 5
        assert res["result_sha256"] == XR.body_sha256(res, "result_sha256")          # the echo is under the result's hash
    assert state(ops) == before

    # the shop's point is removed: Commerce exports an unlink for the NEW state; the answer names that state
    gone = apply(ops, bundle("commerce.shop", [{"external_id": "shop-in", "action": "unlink", "source_state": "unmapped:1"}]))
    assert gone["results"] == [{"external_id": "shop-in", "action": "unlink", "status": "unlinked", "wsp_id": b.wsp_id,
                                "asset_status": "active", "source_state": "unmapped:1"}]
    # … and placed again in the building: a new state, a new link — the earlier results still say which state they were for
    back = apply(ops, bundle("commerce.shop", [{"external_id": "shop-in", "action": "link", "lon": lon, "lat": lat,
                                                "source_state": "mapped:2"}]))
    assert (back["results"][0]["status"], back["results"][0]["source_state"]) == ("linked", "mapped:2")
    assert res["results"][0]["source_state"] == "mapped:0" and gone["results"][0]["source_state"] == "unmapped:1"

    # an outcome can never replace what the reference said (the entry's identity is the bundle's)
    real = XR.unlink_tx
    try:
        XR.unlink_tx = lambda cur, **kw: {"status": "not_linked", "wsp_id": None, "action": "link",
                                          "external_id": "another-shop", "source_state": "mapped:99"}
        forged = apply(ops, bundle("commerce.shop", [{"external_id": "shop-none", "action": "unlink", "source_state": "unmapped:3"},
                                                     {"external_id": "shop-void", "action": "unlink"}]))
    finally:
        XR.unlink_tx = real
    assert [(r["external_id"], r["action"], r.get("source_state")) for r in forged["results"]] == [
        ("shop-none", "unlink", "unmapped:3"), ("shop-void", "unlink", None)]

    # a state token that is not a token is refused with the whole bundle — never repaired, dropped or echoed
    open_before = open_refs(ops)
    for bad in ("", " mapped:0", "mapped:0\n", "mapped 0", "état:0", "x" * 201, 7, None, ["mapped:0"], {"revision": 0}):
        with pytest.raises(XR.Refused, match="source_state"):
            apply(ops, bundle("commerce.shop", [{"external_id": "shop-in", "action": "link", "lon": lon, "lat": lat},
                                                {"external_id": "shop-x", "action": "unlink", "source_state": bad}]))
    assert open_refs(ops) == open_before


def test_the_command_line_applies_a_bundle_and_writes_a_private_result(ops, tmp_path):
    b = ops.admit(ops.candidate("FAR"))
    lon, lat = point(SCENARIO["FAR"])
    src, out = tmp_path / "bundle.json", tmp_path / "out" / "result.json"
    XR.write_private(src, bundle("weespas.property", [{"external_id": LISTING, "action": "link", "lon": lon, "lat": lat}]))
    assert stat.S_IMODE(os.stat(src).st_mode) == 0o600
    with package_alias() as alias:
        env = importer_env(alias, ops.db.url(ops.db.model.readwrite[0]))
        run = lambda *args: subprocess.run([sys.executable, "-m", "PE.twin.identity", "link-references", *args], env=env,   # noqa: E731
                                           capture_output=True, text=True, timeout=120)
        r = run(str(src), "--out", str(out), "--dry-run")
        assert r.returncode == 0, r.stderr
        assert json.loads(out.read_text())["dry_run"] is True and open_refs(ops) == []
        r = run(str(src), "--out", str(out))
        assert r.returncode == 0, r.stderr
        res = json.loads(out.read_text())
        assert res["results"] == [{"external_id": LISTING, "action": "link", "status": "linked", "wsp_id": b.wsp_id,
                                   "match_method": "ws2:point_in_footprint", "asset_status": "active"}]
        assert stat.S_IMODE(os.stat(out).st_mode) == 0o600
        # what the command prints is a summary: neither the listing nor its building
        assert LISTING not in r.stdout + r.stderr and b.wsp_id not in r.stdout + r.stderr
        # a bundle edited after export: refused, exit 1, the earlier result is not replaced
        doc = json.loads(src.read_text())
        doc["references"][0]["lat"] += 0.001
        src.write_text(json.dumps(doc))
        r = run(str(src), "--out", str(out))
        assert r.returncode == 1 and "REFUSED" in r.stderr and json.loads(out.read_text()) == res
        # the API's read-only credential cannot register references: every reference is refused, none is written
        out2 = tmp_path / "ro.json"
        XR.write_private(src, bundle("commerce.shop", [{"external_id": "1", "action": "link", "wsp_id": b.wsp_id}]))
        r = subprocess.run([sys.executable, "-m", "PE.twin.identity", "link-references", str(src), "--out", str(out2)],
                           env=importer_env(alias, ops.db.url(ops.db.model.readonly[0])), capture_output=True, text=True, timeout=120)
        assert open_refs(ops, "commerce.shop") == []
        assert r.returncode != 0 or json.loads(out2.read_text())["counts"] == {"invalid": 1}


# ---- the twin API: who sees which reference ---------------------------------------------------------------------------
def test_where_a_listing_is_is_shown_to_identity_reviewers_only(api):
    ops = api.ops
    b = ops.admit(ops.candidate("FAR"))
    lon, lat = point(SCENARIO["FAR"])
    assert link(ops, source_id="weespas.property", external_id=LISTING, lon=lon, lat=lat)["status"] == "linked"
    assert link(ops, source_id="commerce.shop", external_id="1041", lon=lon, lat=lat)["status"] == "linked"
    pro = {"Authorization": "Bearer " + mint(api.keys, "weespas-pro-0003", role="professional")}
    agent = {"Authorization": "Bearer " + mint(api.keys, "weespas-agent-0005", role="agent")}
    api.authority.account("weespas-agent-0005", "agent")
    for name, who in (("user", api.user()), ("professional", pro), ("agent", agent)):
        refs = api.get(f"/v1/assets/{b.wsp_id}/xrefs", headers=who)
        assert refs.status_code == 200, name
        sources = [x["source_id"] for x in refs.json()["items"]]
        assert "weespas.property" not in sources and "commerce.shop" in sources, name
        assert LISTING not in refs.text, name
        # resolving the listing answers exactly as an identifier that refers to nothing
        got = api.get("/v1/xrefs/resolve", headers=who, source_id="weespas.property", external_id=LISTING)
        nothing = api.get("/v1/xrefs/resolve", headers=who, source_id="weespas.property", external_id="0" + LISTING[1:])
        assert got.status_code == nothing.status_code == 200 and got.json()["assets"] == nothing.json()["assets"] == [], name
        # the shop resolves for everyone with a session
        shop = api.get("/v1/xrefs/resolve", headers=who, source_id="commerce.shop", external_id="1041").json()["assets"]
        assert [(x["wsp_id"], x["open"]) for x in shop] == [(b.wsp_id, True)], name
        # the building's lineage does not say that a listing refers to it
        events = api.get(f"/v1/assets/{b.wsp_id}/lineage", headers=who).json()["events"]
        assert [e.get("reference_source") for e in events if e["event_type"] == "source_reference_added"] == ["commerce.shop"], name
        # nor does any other route of the building
        for path in ("", "/attributes", "/hierarchy", "/geometry-versions", "/observations"):
            assert LISTING not in api.get(f"/v1/assets/{b.wsp_id}{path}", headers=who).text, (name, path)
        got = api.get("/v1/assets", headers=who, lon=lon, lat=lat, radius_m=20)
        assert LISTING not in got.text and "weespas.property" not in got.text, name
    # an identity reviewer sees it
    for who in (api.staff(), api.admin()):
        items = api.get(f"/v1/assets/{b.wsp_id}/xrefs", headers=who).json()["items"]
        assert sorted((x["source_id"], x["external_id"]) for x in items if x["source_id"] in XR.NATIVE_SOURCES) == [
            ("commerce.shop", "1041"), ("weespas.property", LISTING)]
        got = api.get("/v1/xrefs/resolve", headers=who, source_id="weespas.property", external_id=LISTING).json()["assets"]
        assert [(x["wsp_id"], x["open"]) for x in got] == [(b.wsp_id, True)]
        events = api.get(f"/v1/assets/{b.wsp_id}/lineage", headers=who).json()["events"]
        assert sorted(e["reference_source"] for e in events if e["event_type"] == "source_reference_added") == [
            "commerce.shop", "weespas.property"]
    # without a session: nothing
    for path in (f"/v1/assets/{b.wsp_id}/xrefs", f"/v1/assets/{b.wsp_id}/observations",
                 f"/v1/xrefs/resolve?source_id=weespas.property&external_id={LISTING}"):
        assert api.client.get(path).status_code == 401


def test_an_identifier_resolves_to_one_building_whatever_the_application_that_asks(api):
    """Listing, shop and InSAR record of one building resolve to the same wsp_id; an unlinked or unknown identifier
    resolves to nothing — never to a neighbour."""
    ops = api.ops
    b, other = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("DUP"))
    lon, lat = point(SCENARIO["FAR"])
    link(ops, source_id="weespas.property", external_id=LISTING, lon=lon, lat=lat)
    link(ops, source_id="commerce.shop", external_id="1041", lon=lon, lat=lat)
    link(ops, source_id="insar.building_id", external_id="insar:huruma:building:17", source_version="gen-a", wsp_id=b.wsp_id)
    link(ops, source_id="commerce.shop", external_id="2000", wsp_id=other.wsp_id)
    resolved = {s: [x["wsp_id"] for x in api.get("/v1/xrefs/resolve", source_id=s, external_id=e).json()["assets"]]
                for s, e in (("weespas.property", LISTING), ("commerce.shop", "1041"), ("insar.building_id", "insar:huruma:building:17"))}
    assert set(map(tuple, resolved.values())) == {(b.wsp_id,)}
    assert api.get("/v1/xrefs/resolve", source_id="commerce.shop", external_id="2000").json()["assets"][0]["wsp_id"] == other.wsp_id
    assert api.get("/v1/xrefs/resolve", source_id="commerce.shop", external_id="1040").json()["assets"] == []
    unlink(ops, source_id="commerce.shop", external_id="1041")
    closed = api.get("/v1/xrefs/resolve", source_id="commerce.shop", external_id="1041").json()["assets"]
    assert all(not x["open"] for x in closed)                            # history may be shown; nothing is in force


# ---- InSAR observations ----------------------------------------------------------------------------------------------
def _publish(ops, data_dir, **kw):
    eng = ops.worker()
    try:
        return PUB.publish(eng, Path(data_dir), **kw)
    finally:
        eng.dispose()


def test_insar_observations_reach_a_building_only_through_a_reference_of_the_same_generation(api, insar_fixtures):
    ops = api.ops
    b, other = ops.admit(ops.candidate("FAR")), ops.admit(ops.candidate("DUP"))
    _publish(ops, insar_fixtures["synthetic_dir"], expect_origin="simulated")
    gen = insar_fixtures["generation_b"]
    stored = ops.rows("""SELECT o.observation_uid::text, o.subject_ref, o.quantity, o.value, o.unit, o.asset_uid
                           FROM observation o JOIN provenance p USING (provenance_uid) JOIN dataset_generation g USING (generation_uid)
                          WHERE g.external_generation_id = :g ORDER BY o.subject_ref, o.quantity""", g=gen)
    assert stored and all(r[5] is None for r in stored)                  # the producer wrote no asset: nothing was guessed
    subject = stored[0][1]
    mine = [r for r in stored if r[1] == subject]
    before = ops.rows("SELECT md5(string_agg(o::text, '|' ORDER BY observation_uid)) FROM observation o")[0][0]
    path = f"/v1/assets/{b.wsp_id}/observations"
    # no reference: no observation — for either building
    assert api.get(path).json()["observations"] == [] and api.get(f"/v1/assets/{other.wsp_id}/observations").json()["observations"] == []
    # a reference that names ANOTHER generation: still none (a building number means nothing outside its generation)
    assert link(ops, source_id="insar.building_id", external_id=subject, source_version="gen-of-another-day", wsp_id=b.wsp_id)["status"] == "linked"
    assert api.get(path).json()["observations"] == []
    # the same record, the generation the observations belong to
    assert link(ops, source_id="insar.building_id", external_id=subject, source_version=gen, wsp_id=b.wsp_id)["status"] == "refreshed"
    for who in (api.user(), api.staff()):
        got = api.get(path, headers=who).json()
        assert got["wsp_id"] == b.wsp_id and got["truncated"] is False and got["count"] == len(mine)
        assert sorted((o["observation_uid"], o["subject_ref"], o["quantity"], o["value"], o["unit"]) for o in got["observations"]) == sorted(
            (r[0], r[1], r[2], r[3], r[4]) for r in mine)                # value and unit exactly as stored
        assert {o["generation_id"] for o in got["observations"]} == {gen}
        assert {o["reference_review_state"] for o in got["observations"]} == {"unreviewed"}
    # the other building got none of them; the observation rows themselves were not touched
    assert api.get(f"/v1/assets/{other.wsp_id}/observations").json()["observations"] == []
    assert ops.rows("SELECT md5(string_agg(o::text, '|' ORDER BY observation_uid)) FROM observation o")[0][0] == before
    assert ops.scalar("SELECT count(*) FROM observation WHERE asset_uid IS NOT NULL") == 0
    # bounded
    one = api.get(path, limit=1).json()
    assert one["count"] == 1 and one["truncated"] is (len(mine) > 1)
    # unlinked: nothing again
    unlink(ops, source_id="insar.building_id", external_id=subject)
    assert api.get(path).json()["observations"] == []
    # unknown and malformed identifiers, as on every asset route
    assert err(api.get(f"/v1/assets/{GHOST}/observations")) == (404, "not_found")
    assert err(api.get("/v1/assets/building-17/observations")) == (422, "invalid_input")


def test_observations_of_a_dwelling_identifier_follow_the_restricted_gate(api):
    ops = api.ops
    b = ops.admit(ops.candidate("FAR"))
    prov = simulated_provenance(ops.db)
    w = ops.worker()
    dw = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic", actor_subject="weespas-user-0042",
                         idempotency_key="ws2-dwelling-0003", parent_wsp_id=b.wsp_id, attributes={"level": 1, "unit_label": "1A"},
                         geometry="SRID=4326;POINT(%s %s)" % point(SCENARIO["FAR"]))
    w.dispose()
    path = f"/v1/assets/{dw['wsp_id']}/observations"
    got, ghost = api.get(path, headers=api.user()), api.get(f"/v1/assets/{GHOST}/observations", headers=api.user())
    assert err(got) == err(ghost) == (404, "not_found") and got.json()["error"]["message"] == ghost.json()["error"]["message"]
    audits = lambda: ops.scalar("SELECT count(*) FROM restricted_access_audit")   # noqa: E731
    n = audits()
    assert err(api.get(path)) == (400, "invalid_request") and audits() == n       # a reviewer states why
    r = api.client.get(path, headers={**api.staff(), "X-Access-Reason": "checking a unit report (synthetic)"})
    # twin 0021: a restricted read is two audited steps — the committed request (who asks, for what, why), then the read
    assert r.status_code == 200 and r.json()["observations"] == [] and audits() == n + 2
    trail = ops.rows("SELECT u.action, u.reason, a.wsp_id FROM restricted_access_audit u JOIN asset a USING (asset_uid) "
                     "ORDER BY u.at")[n:]
    assert trail == [(f"observations.{step}", "checking a unit report (synthetic)", dw["wsp_id"])
                     for step in ("read_requested", "read_restricted")]
    assert ops.scalar("SELECT count(DISTINCT (subject, role, request_id)) FROM restricted_access_audit") == 1   # one reviewer, one request


def test_a_result_names_the_lifecycle_status_of_the_identity_it_reports(ops):
    """An identity can END while a reference to it stays open (a retirement — incl. a D-1 withdrawal of an incorrect
    footprint — closes no reference). Every outcome that names a `wsp_id` carries that identity's status as read in the
    same transaction, so a consumer never presents an ended identity as a building's current one (2026-12-05)."""
    from PE.twin.identity import lifecycle as L
    b = ops.admit(ops.candidate("FAR"))
    res = apply(ops, bundle("commerce.shop", [{"external_id": "41", "action": "link", "wsp_id": b.wsp_id},
                                              {"external_id": "42", "action": "link", "wsp_id": GHOST}]))
    by = {r["external_id"]: r for r in res["results"]}
    assert (by["41"]["status"], by["41"]["asset_status"]) == ("linked", "active")
    assert by["42"]["wsp_id"] is None and "asset_status" not in by["42"]            # nothing named, nothing claimed
    eng = ops.worker()
    try:
        L.withdraw_incorrect_footprint(eng, b.wsp_id, actor="test", reason="the outline is a shadow (synthetic)",
                                       kind="not_a_building")
    finally:
        eng.dispose()
    again = apply(ops, bundle("commerce.shop", [{"external_id": "41", "action": "link", "wsp_id": b.wsp_id}]))
    (r,) = again["results"]
    # a reference is opened on an active identity only: re-asserting the ended one is refused; the reference that stays
    # open (nothing is silently re-pointed or closed) is named — with the status of the identity it points at
    assert (r["status"], r["wsp_id"], r["open_reference"], r["open_reference_status"]) == ("invalid", None, b.wsp_id, "retired")
    assert "asset_status" not in r
    assert again["result_sha256"] == XR.body_sha256(again, "result_sha256")
