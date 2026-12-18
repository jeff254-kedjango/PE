"""The DEVELOPMENT building-identity pathway (twin/identity/development.py) — the development tap of the two-tap rule.

On a disposable database, with GENUINE M4 candidate footprints read from the M6 tiles (read-only) and the genuine
geoBoundaries ADM1 file, this establishes that:

  * the operation refuses production, an unstated tap, a database without a development marker and a database that
    holds real-data identity evidence — and writes nothing when it refuses;
  * a development identity is issued by the twin's NORMAL path (decision → twin_mint_wsp_id → asset → admission
    record → ledger), with the schema's non-real classes (run `artificial_test_fixture`, policy scope `test_fixture`,
    asset origin `simulated`) and the limitation text — never a real-data admission;
  * the M4 candidate_id is kept as provenance (an attribute assertion), never as the identity;
  * the registration is deterministic and idempotent: the same candidate keeps the same identity on every rerun, with
    or without the work directory, and a grown selection registers only what is new — no duplicates;
  * the REAL reference workflow (twin/identity/references.py) links a shop whose point lies inside exactly one
    development building, several shops to one building, and never a shop that is merely near one;
  * the API's asset record carries the facts a consumer needs to tell a development identity from a real one.

These are development identities: none of this is evidence about a real building, and no shop linked here is a
genuine linked shop.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from PE.twin.api import queries as Q
from PE.twin.identity import development as D
from PE.twin.identity import keys as K
from PE.twin.identity import references as XR

TILESET = Path(os.environ.get("PE_M6_TILESET", Path.home() /
                              ".local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v4-ellipsoidal-s804e651c"))
MARKER = "pe-demo-seed:disposable"
ACTOR = "test-suite:development-identities"


def _env(db, **extra) -> dict:
    return {"TWIN_ENV": "development", "TWIN_MIGRATION_DATABASE_URL": db.url(db.model.migrator), **extra}


def _mark(db, marker=MARKER) -> None:
    db.cluster.admin(f'COMMENT ON DATABASE "{db.name}" IS ' + ("NULL" if marker is None else f"'{marker}'"))


def _rows(db, sql: str, **kw) -> list:
    eng = db.superuser()
    try:
        with eng.connect() as c:
            return [tuple(r) for r in c.execute(text(sql), kw)]
    finally:
        eng.dispose()


def _one(db, sql: str, **kw):
    return _rows(db, sql, **kw)[0][0]


@pytest.fixture(scope="module")
def tiles():
    from PE.twin.urban import candidates as C
    if not (TILESET / "tileset-manifest.json").is_file():
        pytest.fail(f"the M6 tile output is not at {TILESET} (PE_M6_TILESET)")
    return C.CandidateTiles(TILESET)


@pytest.fixture(scope="module")
def picks(tiles):
    """Twelve genuine candidates of the first Nairobi leaf and six of the first Mombasa leaf (≥ 30 m², by id)."""
    from PE.twin.urban import geometry as G
    out = []
    leaves = tiles.leaf_tiles(None)
    for county, n in (("nairobi", 12), ("mombasa", 6)):
        _c, uri, abs_m = next(l for l in leaves if l[0] == county)
        t = tiles.read_tile(county, uri)
        from PE.twin.urban.candidates import footprints
        fps = footprints(t, abs_m)
        ids = t.table["candidate_id"]
        good = []
        for k in range(t.count):
            polys = fps.get(k)
            if polys and len(polys) == 1:
                frame = G.LocalFrame(*polys[0][0][0])
                # ≥ 30 m², and at least 25 m from every other pick: no two picks are neighbours of each other
                if G.polygon_area(frame.polygon_xy(polys[0])) >= 30:
                    good.append((ids[k], polys[0]))
        chosen: list = []
        for cid, poly in sorted(good):
            frame = G.LocalFrame(*poly[0][0])
            mine = frame.polygon_xy(poly)
            if all(G.polygon_distance(mine, frame.polygon_xy(other)) >= 25 for _c, other in chosen):
                chosen.append((cid, poly))
            if len(chosen) == n:
                break
        good = [cid for cid, _p in chosen]
        out += [{"candidate_id": cid, "county": county, "tile": uri} for cid in sorted(good)[:n]]
    assert len(out) == 18, len(out)
    return out


def _selection(tiles, cands) -> dict:
    return {"format": D.SELECTION_FORMAT, "tileset_manifest_sha256": tiles.manifest_sha256,
            "m4_processing_run_id": tiles.manifest["input"]["processing_run_id"], "candidates": list(cands)}


def _register(db, tiles, cands, work, **kw) -> dict:
    eng = db.worker()
    try:
        return D.register(eng, tileset=tiles, selection=_selection(tiles, cands), work=work, actor=ACTOR,
                          env=_env(db), log=lambda m: None, **kw)
    finally:
        eng.dispose()


@pytest.fixture(scope="module")
def registered(cluster, tiles, picks, tmp_path_factory):
    """One marked database with the first 14 candidates registered (module scope: the M4 pipeline runs once)."""
    import uuid

    from PE.ops.db import privileges as P

    from .conftest import TwinDB, provision
    name = "twin_dev_" + uuid.uuid4().hex[:10]
    provision(cluster, name)
    db = TwinDB(cluster, name, P.TWIN)
    db.migrate()
    _mark(db)
    work = tmp_path_factory.mktemp("development-work")
    before = {t: _one(db, f"SELECT count(*) FROM {t}") for t in ("asset", "identity_admission", "wsp_identity_ledger")}
    report = _register(db, tiles, picks[:14], work)
    yield {"db": db, "work": work, "report": report, "before": before}
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


# ---- refusals: nothing is written --------------------------------------------------------------------------------
def test_the_tap_must_be_stated_and_must_be_development():
    for env in ({}, {"TWIN_ENV": ""}, {"TWIN_ENV": "production"}, {"TWIN_ENV": "Production"}, {"TWIN_ENV": "staging"}):
        with pytest.raises(D.Refused):
            D.refuse_unless_development(env)
    D.refuse_unless_development({"TWIN_ENV": "development"})


def test_a_database_with_real_identity_evidence_or_without_a_marker_is_refused_by_its_own_facts():
    ok = {"database": "x", "login": "twin_worker", "marker": MARKER, "real_data_runs": 0, "buildings_not_simulated": 0,
          "admissions_of_real_evidence": 0}
    D.refuse_unless_development_database(ok)
    D.refuse_unless_development_database({**ok, "marker": "pe-demo-seed:development"})
    D.refuse_unless_development_database({**ok, "marker": "pe-demo-seed:disposable:test-fixture"})
    for bad in ({"marker": None}, {"marker": ""}, {"marker": "production"}, {"marker": "pe-demo-seed:developmentX"},
                {"real_data_runs": 1}, {"buildings_not_simulated": 3}, {"admissions_of_real_evidence": 1}):
        with pytest.raises(D.Refused):
            D.refuse_unless_development_database({**ok, **bad})


def test_production_and_unmarked_databases_are_refused_and_nothing_is_written(twin, tiles, picks, tmp_path):
    tables = ("asset", "identity_admission", "wsp_identity_ledger", "m4_run", "identity_policy", "attribute_assertion",
              "dataset_generation")
    before = {t: _one(twin, f"SELECT count(*) FROM {t}") for t in tables}
    eng = twin.worker()
    try:
        sel = _selection(tiles, picks[:3])
        # production, and an unstated tap — at the application level, before the database is looked at
        for env in ({"TWIN_ENV": "production"}, {}):
            with pytest.raises(D.Refused):
                D.register(eng, tileset=tiles, selection=sel, work=tmp_path, actor=ACTOR,
                           env={**_env(twin), **env} if env else {}, log=lambda m: None)
        # development, but the database carries no development marker — the database-level condition
        with pytest.raises(D.Refused) as exc:
            D.register(eng, tileset=tiles, selection=sel, work=tmp_path, actor=ACTOR, env=_env(twin), log=lambda m: None)
        assert "development marker" in str(exc.value)
        # the policy row cannot be written there either (the migration credential, the same condition)
        with pytest.raises(D.Refused):
            D.ensure_policy(_env(twin))
        with pytest.raises(D.Refused):
            D.ensure_policy({**_env(twin), "TWIN_ENV": "production"})
        # a selection of another tileset, a candidate that is not in the tile it names
        _mark(twin)
        with pytest.raises(D.Refused):
            D.register(eng, tileset=tiles, selection={**sel, "tileset_manifest_sha256": "0" * 64}, work=tmp_path,
                       actor=ACTOR, env=_env(twin), log=lambda m: None)
        wrong = [{**picks[0], "candidate_id": "m4cand:" + "0" * 20}]
        with pytest.raises(D.Refused):
            D.register(eng, tileset=tiles, selection=_selection(tiles, wrong), work=tmp_path, actor=ACTOR,
                       env=_env(twin), log=lambda m: None)
        # a dry run in a marked database reads and writes nothing
        rep = D.register(eng, tileset=tiles, selection=sel, work=tmp_path, actor=ACTOR, env=_env(twin), dry_run=True,
                         log=lambda m: None)
        assert rep["dry_run"] is True and rep["to_register"] == 3 and rep["outcomes"] == {"would_register": 3}
    finally:
        eng.dispose()
    assert {t: _one(twin, f"SELECT count(*) FROM {t}") for t in tables} == before
    assert not list(tmp_path.iterdir())                       # not even a work file


def test_the_command_line_refuses_production(twin, tmp_path):
    import PE
    root = str(Path(list(PE.__path__)[0]).parent)
    sel = tmp_path / "selection.json"
    sel.write_text(json.dumps({"format": D.SELECTION_FORMAT, "candidates": [{"candidate_id": "x", "county": "nairobi",
                                                                             "tile": "y"}]}))
    for tap in ("production", ""):
        env = {**os.environ, "PYTHONPATH": root, "TWIN_ENV": tap, "TWIN_DATABASE_URL": twin.url(twin.model.readwrite[0])}
        r = subprocess.run([sys.executable, "-m", "PE.twin.identity.development", "register", "--tileset", str(TILESET),
                            "--selection", str(sel), "--work", str(tmp_path / "w"), "--actor", "x"],
                           env=env, capture_output=True, text=True, timeout=120)
        assert r.returncode == 3 and "REFUSED" in r.stderr, r.stderr[-500:]
    assert _one(twin, "SELECT count(*) FROM asset") == 0


# ---- the identities ------------------------------------------------------------------------------------------------
def test_development_identities_are_issued_by_the_normal_path_with_the_non_real_classes(registered, picks):
    db, rep = registered["db"], registered["report"]
    assert rep["outcomes"] == {"registered": 14}, rep["outcomes"]
    assert rep["by_county"] == {"mombasa": {"registered": 2}, "nairobi": {"registered": 12}}
    assert rep["evidence_class"] == "artificial_test_fixture" and rep["policy_scope"] == "test_fixture"
    assert rep["limitation"] == "development identity for an M4 candidate footprint; not a real-data admission"
    assert "float32" in rep["footprint_caveat"] and "5 mm" in rep["footprint_caveat"]
    assert rep["real_data_admissions"] == 0 and rep["buildings_not_simulated"] == 0
    assert rep["registry_integrity"]["status"] == "PASS"
    assert rep["admissions_by_evidence_class"] == {"artificial_test_fixture": 14}
    wsps = [rep["candidates"][c["candidate_id"]]["wsp_id"] for c in picks[:14]]
    assert len(set(wsps)) == 14 and all(K.is_canonical_wsp_id(w) and w.startswith("wsp:building:") for w in wsps)
    # the candidate_id is provenance, never the identity
    assert not any("m4cand" in w for w in wsps)
    rows = _rows(db, """
        SELECT s.wsp_id, s.kind, s.status, s.origin_class::text, r.evidence_class, d.policy_id, p.scope, d.reason, d.actor_kind,
               (SELECT count(*) FROM wsp_identity_ledger l WHERE l.wsp_id = s.wsp_id AND l.asset_uid = s.asset_uid),
               (SELECT count(*) FROM asset_geometry_version v WHERE v.asset_uid = s.asset_uid AND v.superseded_at IS NULL),
               pr.origin_class::text, pr.rests_on_simulation
          FROM asset s
          JOIN identity_admission a ON a.asset_uid = s.asset_uid
          JOIN m4_run r ON r.run_no = a.run_no
          JOIN identity_decision d ON d.decision_uid = a.decision_uid
          JOIN identity_policy p ON p.policy_id = d.policy_id AND p.policy_version = d.policy_version
          JOIN provenance pr ON pr.provenance_uid = a.geometry_provenance_uid""")
    assert sorted(r[0] for r in rows) == sorted(wsps)
    for wsp, kind, status, origin, cls, policy, scope, reason, actor_kind, ledger, geoms, p_origin, sim in rows:
        assert (kind, status, origin) == ("building", "active", "simulated")
        assert cls == "artificial_test_fixture" and (policy, scope) == (D.POLICY[0], "test_fixture")
        assert D.LIMITATION in reason and actor_kind == "system"
        assert ledger == 1 and geoms == 1                         # issued through the ledger, one current geometry
        assert p_origin == "simulated" and sim is True
    # what the pathway added — and nothing of the real-data kind
    assert _one(db, "SELECT count(*) FROM asset") == registered["before"]["asset"] + 14
    assert _one(db, "SELECT count(*) FROM m4_run WHERE evidence_class <> 'artificial_test_fixture'") == 0
    assert _one(db, "SELECT count(*) FROM asset WHERE origin_class <> 'simulated'") == 0
    assert _rows(db, "SELECT policy_id, scope FROM identity_policy WHERE policy_id NOT LIKE 'owner.%'") == \
        [(D.POLICY[0], "test_fixture")]
    assert "not an Owner approval" in _one(db, "SELECT approval_ref FROM identity_policy WHERE policy_id = :p",
                                            p=D.POLICY[0])


def test_the_candidate_is_kept_as_provenance_and_the_geometry_is_the_tile_footprint(registered, tiles, picks):
    db, rep = registered["db"], registered["report"]
    fps, _prov = D.read_footprints(tiles, _selection(tiles, picks[:14]))
    for c in picks[:14]:
        cid = c["candidate_id"]
        wsp = rep["candidates"][cid]["wsp_id"]
        value = _one(db, "SELECT x.value FROM attribute_assertion x JOIN asset s USING (asset_uid) "
                         "WHERE s.wsp_id = :w AND x.attribute = :a", w=wsp, a=D.ATTRIBUTE)
        assert value["candidate_id"] == cid and value["m4_processing_run_id"] == "m4run-315a9a014dfc261d"
        assert value["tileset_manifest_sha256"] == tiles.manifest_sha256 and value["tile"] == c["tile"]
        assert value["limitation"] == D.LIMITATION and "never an identity" in value["note"]
        # the admitted geometry is the tile footprint after the M4 normalisation (a 1e-7 degree grid: about 1 cm)
        hausdorff, covers = _rows(db, """
            SELECT ST_HausdorffDistance(v.geom, ST_SetSRID(ST_GeomFromGeoJSON(:g), 4326)),
                   ST_Covers(v.geom, ST_PointOnSurface(ST_SetSRID(ST_GeomFromGeoJSON(:g), 4326)))
              FROM v_asset_current_geometry v JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w""",
                                  g=fps[cid]["geometry"], w=wsp)[0]
        assert hausdorff < 3e-7 and covers is True, (cid, hausdorff)
    # the candidate_id is nowhere an identifier of the registry
    assert _one(db, "SELECT count(*) FROM asset WHERE wsp_id LIKE '%m4cand%'") == 0
    assert _one(db, "SELECT count(*) FROM asset_xref WHERE external_id LIKE 'm4cand%'") == 0


def test_registration_is_deterministic_and_idempotent(registered, tiles, picks, tmp_path):
    db, first = registered["db"], registered["report"]
    counts = lambda: {t: _one(db, f"SELECT count(*) FROM {t}") for t in (  # noqa: E731
        "asset", "identity_admission", "wsp_identity_ledger", "m4_run", "attribute_assertion", "identity_decision",
        "asset_geometry_version", "identity_policy")}
    before = counts()
    ids = {c: first["candidates"][c]["wsp_id"] for c in first["candidates"]}
    # the same selection again, with the work directory — and without it (a lost work directory changes nothing)
    for work in (registered["work"], tmp_path / "another-work"):
        again = _register(db, tiles, picks[:14], work)
        assert again["outcomes"] == {"already_registered": 14} and again["to_register"] == 0
        assert {c: again["candidates"][c]["wsp_id"] for c in again["candidates"]} == ids
        assert counts() == before
    assert not (tmp_path / "another-work").exists()                 # nothing to build: no acquisition was written
    # a grown selection registers ONLY the new candidates; the earlier identities are the same identities
    grown = _register(db, tiles, picks, tmp_path / "grown-work")
    (Path(os.environ.get("PE_REPORTS") or tmp_path) / "development-grown-report.json").write_text(
        json.dumps(grown, indent=1, sort_keys=True, default=str))
    new = {c["candidate_id"]: grown["candidates"][c["candidate_id"]] for c in picks[14:]}
    assert grown["outcomes"]["already_registered"] == 14 and grown["to_register"] == 4, grown["outcomes"]
    assert {c: grown["candidates"][c]["wsp_id"] for c in ids} == ids
    # each new candidate is registered — or left a candidate by the M4 pipeline's own rules, WITH the reason (a
    # footprint outside the processing extent of this acquisition, …): never registered silently, never invented
    made = [r for r in new.values() if r["outcome"] == "registered"]
    left = [r for r in new.values() if r["outcome"] != "registered"]
    assert len(made) >= 3 and all(r["outcome"] == "not_registered" and r["reason"] for r in left), new
    after = counts()
    assert after["asset"] == before["asset"] + len(made)
    assert after["identity_admission"] == before["identity_admission"] + len(made)
    assert after["m4_run"] == before["m4_run"] + 1 and after["identity_policy"] == before["identity_policy"]
    wsps = [r["wsp_id"] for r in grown["candidates"].values() if r.get("wsp_id")]
    assert len(wsps) == len(set(wsps)) == 14 + len(made)                         # one identity per candidate
    # … and a third run registers nothing more (the one left a candidate is examined again, not duplicated)
    third = _register(db, tiles, picks, tmp_path / "third-work")
    assert third["outcomes"].get("registered", 0) == 0 and counts()["asset"] == after["asset"]
    assert {c: r.get("wsp_id") for c, r in third["candidates"].items()} == \
        {c: r.get("wsp_id") for c, r in grown["candidates"].items()}
    assert _one(db, "SELECT count(*) FROM (SELECT value ->> 'candidate_id' FROM attribute_assertion "
                    "WHERE attribute = :a GROUP BY 1 HAVING count(*) > 1) x", a=D.ATTRIBUTE) == 0
    eng = db.worker()
    try:
        with eng.connect() as conn:
            st = D.status(conn)
    finally:
        eng.dispose()
    assert st["development_identities"] == 14 + len(made) == st["active"] and st["policy_installed"] is True
    assert st["admissions_of_real_evidence"] == 0 and st["buildings_not_simulated"] == 0


# ---- the reference workflow on development identities --------------------------------------------------------------
def _bundle(refs: list) -> dict:
    doc = {"format": XR.BUNDLE_FORMAT, "source_id": "commerce.shop", "source_version": "UNKNOWN", "producer": "commerce",
           "actor": "test-suite", "references": refs}
    doc["bundle_sha256"] = XR.body_sha256(doc)
    return doc


def test_shops_link_through_the_reference_workflow_and_proximity_never_links(registered, picks):
    db, rep = registered["db"], registered["report"]
    a, b = (rep["candidates"][picks[i]["candidate_id"]]["wsp_id"] for i in (0, 1))
    pt = lambda wsp: _rows(db, """  -- noqa: E731
        SELECT ST_X(p), ST_Y(p), ST_X(q), ST_Y(q) FROM (
            SELECT ST_PointOnSurface(v.geom) AS p,
                   -- 3 m beyond the footprint's east edge, at the height of its interior point: NEAR, not inside
                   ST_SetSRID(ST_MakePoint(ST_XMax(v.geom) + 3.0 / 111320.0, ST_Y(ST_PointOnSurface(v.geom))), 4326) AS q
              FROM v_asset_current_geometry v JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w) x""", w=wsp)[0]
    ax, ay, nx, ny = pt(a)
    bx, by, _, _ = pt(b)
    assets_before = _one(db, "SELECT count(*) FROM asset")
    near_free = _one(db, """SELECT count(*) FROM asset s JOIN v_asset_current_geometry v USING (asset_uid)
                             WHERE ST_Covers(v.geom, ST_SetSRID(ST_MakePoint(:x, :y), 4326))""", x=nx, y=ny)
    assert near_free == 0, "the near point must lie in no registered footprint for this scenario"
    refs = [{"external_id": "shop-one", "action": "link", "lon": ax, "lat": ay, "source_state": "mapped:1"},
            # a second shop — of another business — in the SAME building: several shops share one building
            {"external_id": "shop-two-other-business", "action": "link", "lon": ax, "lat": ay, "source_state": "mapped:1"},
            {"external_id": "shop-in-b", "action": "link", "lon": bx, "lat": by, "source_state": "mapped:2"},
            {"external_id": "shop-three-metres-away", "action": "link", "lon": nx, "lat": ny, "source_state": "mapped:1"},
            {"external_id": "shop-without-point", "action": "unlink", "source_state": "unmapped:0"}]
    eng = db.worker()
    try:
        res = XR.apply_bundle(eng, _bundle(refs))
        got = {r["external_id"]: r for r in res["results"]}
        assert res["format"] == XR.RESULT_FORMAT and res["dry_run"] is False
        assert got["shop-one"]["status"] == "linked" and got["shop-one"]["wsp_id"] == a
        assert got["shop-one"]["match_method"] == XR.BY_POINT and got["shop-one"]["asset_status"] == "active"
        assert got["shop-two-other-business"]["status"] == "linked" and got["shop-two-other-business"]["wsp_id"] == a
        assert got["shop-in-b"]["status"] == "linked" and got["shop-in-b"]["wsp_id"] == b
        # proximity never links: 3 m from the building is in no building
        assert got["shop-three-metres-away"]["status"] == "unresolved" and got["shop-three-metres-away"]["wsp_id"] is None
        assert got["shop-without-point"]["status"] == "not_linked"
        assert [r["source_state"] for r in res["results"]] == [r["source_state"] for r in refs]   # echoed unchanged
        again = XR.apply_bundle(eng, _bundle(refs))                  # the same bundle again changes nothing
        assert again["changed"] == 0 and again["counts"]["already_linked"] == 3
        with eng.connect() as conn:
            assert XR.resolve(conn, "commerce.shop", "shop-one") == a
            assert XR.resolve(conn, "commerce.shop", "shop-three-metres-away") is None
            assert D.status(conn)["open_shop_references_on_development_identities"] == 3
    finally:
        eng.dispose()
    # a reference created, changed or retired NO asset
    assert _one(db, "SELECT count(*) FROM asset") == assets_before
    assert _one(db, "SELECT count(*) FROM asset_xref WHERE source_id = 'commerce.shop' AND valid_to IS NULL") == 3


def test_the_asset_record_says_what_a_development_identity_is(registered, picks):
    """The facts a consumer (the discovery eligibility of WP-C11) reads server-side: origin `simulated`, an admission
    record whose evidence class is not real data, issued through the ledger, active."""
    db, rep = registered["db"], registered["report"]
    wsp = rep["candidates"][picks[0]["candidate_id"]]["wsp_id"]
    eng = db.api()
    try:
        with eng.connect() as conn:
            a = Q.asset(conn.connection.cursor(), wsp)
    finally:
        eng.dispose()
    assert a["origin_class"] == "simulated" and a["status"] == "active" and a["kind"] == "building"
    assert a["issued_at"] is not None                                # the issuance ledger
    assert a["admission"]["evidence_class"] == "artificial_test_fixture" and a["admission"]["evidence_class"] != "real_data"
    assert a["provenance"]["rests_on_simulation"] is True and a["geometry"] is not None
