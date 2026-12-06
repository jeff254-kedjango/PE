"""M7 — a withdrawn footprint and the static 3D tiles (twin/tiles3d, twin/api/tiles3d.py; 14 §16).

Owner decision D-1 (4 December 2026): an INCORRECT footprint leaves active operational use — "the map, selection, the
spatial API's default answers …" — through the identity lifecycle, and nothing is erased. The 3D tiles are static
files built from the M4 run and an identity map exported from the registry. These tests follow one withdrawal the
whole way:

    registry (asset.status, lineage)  ->  identity map (export)  ->  build (what is drawn)  ->  manifest
        ->  what the API serves (scene description, tilesets, tiles, validators)  ->  the lookups a pick leads to

and establish that (a) the NORMAL refresh — export the map again, build into a new directory, serve it — leaves the
withdrawn footprint out of every tile, and (b) an output built BEFORE the withdrawal is recognised as stale against
the registry and is not served as current. On the checkpoint 85389df both failed: the export carried the retired
identity as a pair (the rebuilt tiles showed the withdrawn footprint WITH its wsp_id), and nothing compared a served
output with the registry.

EVERYTHING IS SYNTHETIC (twin/tests/owner_decisions_support.py): invented footprints in a disposable database.
"""
from __future__ import annotations

import datetime as dt
import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.twin.api import config as api_config
from PE.twin.db import ConfigurationError
from PE.twin.identity import admission as A
from PE.twin.identity import lifecycle as L
from PE.twin.identity import references as XR
from PE.twin.tiles3d import Tiles3DError, builder, glb, validate, wire
from PE.twin.tiles3d import identity as T3

from . import inventory_fixture as F
from . import tiles3d_support as S
from .api_support import Api, keys  # noqa: F401
from .owner_decisions_support import ACTOR, BOXES, MB, d_production_template, d_runs, dprod  # noqa: F401
from .test_twin_api import err

WITHDRAWER = "agent:weespas-user-0042"
REASON = "the outline is a parking shade, not a building; the building is next to it (ARTIFICIAL)"
GOOGLE = "footprints.google_open_buildings"


@pytest.fixture(scope="module")
def scene_inputs(tmp_path_factory):
    base = tmp_path_factory.mktemp("m7-withdrawal-3d")
    return {"grids": S.write_grids(base / "elevation"), "geoid": S.write_geoid(base / "geoid")}


def export_map(d, path, scope: str = "test"):
    """The registry export as the read-only API credential (what `python -m PE.twin.tiles3d identity-map` does)."""
    eng = d.db.api()
    try:
        with eng.connect() as conn:
            doc, stats = T3.export_from_registry(conn, d.rid, scope, "disposable test registry (SYNTHETIC)")
            conn.rollback()
    finally:
        eng.dispose()
    path.write_text(json.dumps(doc))
    return doc, stats


def generation(d, inputs, out, *, with_map: bool = True) -> dict:
    """The NORMAL refresh of the 3D output: export the identity map from the registry as it is now, build into a NEW
    directory with the real builder, and validate it (deep, against the M4 run) with the real validator."""
    out.parent.mkdir(parents=True, exist_ok=True)
    map_path = out.parent / (out.name + ".identity-map.json")
    doc, stats = export_map(d, map_path) if with_map else (None, None)
    builder.build(d.runs["a"], out, inputs["grids"], workers=1, identity_map=map_path if with_map else None,
                  geoid_dir=inputs["geoid"], max_per_tile=6, parent_keep=3, subtree_max_tiles=3, log=lambda *_: None)
    summary, findings = validate.validate(out, deep=True, inventory_run=d.runs["a"], geoid_dir=inputs["geoid"],
                                          log=lambda *_: None)
    assert findings == [], findings
    return {"out": out, "map": map_path, "doc": doc, "stats": stats, "manifest": S.manifest(out), "summary": summary}


def serve(d, keys, out, **env) -> Api:  # noqa: F811
    return Api(d, keys, review=False, env={"TWIN_TILES3D_ROOT": str(out), **env})


def served(api, out) -> dict:
    """Everything the API sends for the output it serves: every tile (leaf and inner) as the GLB and in its wire form,
    every tileset document — decoded to per-building rows, and kept as bytes for a plain search."""
    user, m = api.user(), S.manifest(out)
    rows, blobs = [], []
    r = api.client.get("/v1/3d/tiles/tileset.json", headers=user)
    assert r.status_code == 200, r.text
    blobs.append(r.content)
    for county, cm in sorted(m["counties"].items()):
        for uri in ["tileset.json"] + [ts["uri"] for ts in cm.get("tilesets", [])] if cm["tiles"] else []:
            r = api.client.get(f"/v1/3d/tiles/{county}/{uri}", headers=user)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-store", (uri, r.text)
            blobs.append(r.content)
        for rec in cm["tiles"]:
            url = f"/v1/3d/tiles/{county}/{rec['uri']}"
            r = api.client.get(url, headers=user)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-store", (url, r.text)
            w = api.client.get(url, headers={**user, "Accept-Encoding": "gzip", "Accept": wire.MEDIA_TYPE})
            assert w.status_code == 200 and w.headers["cache-control"] == "no-store"
            assert (wire.decode(w.content) if w.headers["content-type"] == wire.MEDIA_TYPE else w.content) == r.content
            blobs.append(r.content)
            t = glb.decode(r.content)
            refs = t.refs()                                  # what a pick resolves: building_ref, else the candidate id
            for k in range(t.count):
                rows.append({"county": county, "url": url, "leaf": rec["leaf"], "etag": r.headers["etag"],
                             "candidate_id": t.table["candidate_id"][k], "identity_kind": t.table["identity_kind"][k],
                             "wsp_id": t.table["wsp_id"][k] if "wsp_id" in t.table else "", "building_ref": refs[k]})
    return {"rows": rows, "blobs": blobs,
            "candidates": {r["candidate_id"] for r in rows}, "wsp_ids": {r["wsp_id"] for r in rows if r["wsp_id"]},
            "refs": {r["building_ref"] for r in rows}}


def scene(api) -> dict:
    r = api.client.get("/v1/3d", headers=api.user())
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store", r.text
    return r.json()["buildings"]


def withdraw(d, wsp_id: str, replacement: str | None = None) -> dict:
    w = d.db.worker()
    try:
        return L.withdraw_incorrect_footprint(w, wsp_id, actor=WITHDRAWER, kind="not_a_building", reason=REASON,
                                              replacement_wsp_id=replacement, evidence_ref="site visit 2026-12-06 (ARTIFICIAL)")
    finally:
        w.dispose()


def centre(source: str, name: str) -> tuple[float, float]:
    x, y, w, h = BOXES[source][name]
    return F.rect(MB, x + w / 2, y + h / 2, 0, 0)[0]


def scenario(d) -> dict:
    d.register()
    wrong_c, repl_c = d.candidate("WRONG", "google"), d.candidate("P_REPL", "project")
    wrong, repl = d.wsp(wrong_c), d.wsp(repl_c)
    assert wrong and repl and wrong != repl
    return {"wrong_c": wrong_c, "repl_c": repl_c, "wrong": wrong, "repl": repl}


# ---- E2 steps 1 – 4, 7: build, withdraw, refresh; the footprint is gone from the tiles and the API, the history stays ---
def test_a_withdrawn_footprint_is_absent_from_the_rebuilt_tileset_and_default_api_results_and_its_history_stays(
        dprod, keys, scene_inputs, tmp_path):  # noqa: F811
    d, s = dprod, scenario(dprod)
    wrong_c, wrong, repl_c, repl = s["wrong_c"], s["wrong"], s["repl_c"], s["repl"]

    # 1. a valid tileset in which the footprint is drawn under its (test) identity, and a pick of it resolves
    gen1 = generation(d, scene_inputs, tmp_path / "gen1")
    assert dict(gen1["doc"]["entries"])[wrong_c] == wrong and gen1["manifest"]["identity"]["scope"] == "test"
    a = serve(d, keys, gen1["out"])
    try:
        got = served(a, gen1["out"])
        drawn = [r for r in got["rows"] if r["candidate_id"] == wrong_c and r["leaf"]]
        assert [(r["wsp_id"], r["identity_kind"], r["building_ref"]) for r in drawn] == [(wrong, "wsp_id", wrong)]
        body = a.client.get(f"/v1/assets/{wrong}", headers=a.user()).json()
        assert (body["wsp_id"], body["status"], body["identity"]["current"]) == (wrong, "active", [wrong])
        assert scene(a)["available"] is True and scene(a)["buildings"] == gen1["manifest"]["totals"]["buildings"]
    finally:
        a.close()
    before = {t: d.scalar(f"SELECT count(*) FROM {t}") for t in (
        "asset", "wsp_identity_ledger", "identity_admission", "identity_decision", "asset_geometry_version", "asset_xref",
        "source_record", "m4_source_footprint", "m4_candidate")}
    key = d.scalar("SELECT x.external_id FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w AND x.valid_to IS NULL",
                   w=wrong)

    # 2. the approved mechanism: actor, reason, kind, time and the replacement are on record with the event
    t0 = d.scalar("SELECT clock_timestamp()")
    out = withdraw(d, wrong, repl)
    assert out["status"] == "retired" and len(out["lineage_event_uids"]) == 2

    # 3. the normal refresh: the map is exported again and a NEW output is built from it and validated
    gen2 = generation(d, scene_inputs, tmp_path / "gen2")
    pairs = dict(gen2["doc"]["entries"])
    assert wrong_c not in pairs and wrong not in pairs.values() and pairs[repl_c] == repl
    assert gen2["doc"]["ended"] == [[wrong_c, wrong, "retired"]]
    assert gen2["stats"]["pairs"] == gen1["stats"]["pairs"] - 1 and gen2["stats"]["ended_identities"] == 1
    m2 = gen2["manifest"]
    assert m2["identity"]["ended"]["entries"] == [[wrong_c, wrong, "retired"]] and m2["identity"]["ended"]["count"] == 1
    assert m2["counties"][MB]["ended_not_drawn"] == [wrong_c]
    assert m2["totals"]["buildings"] == gen1["manifest"]["totals"]["buildings"] - 1
    assert gen2["summary"]["wsp_id_rows"] == gen1["summary"]["wsp_id_rows"] - 1
    assert m2["identity"]["registry_state"]["lineage_event_seq"] > gen1["manifest"]["identity"]["registry_state"]["lineage_event_seq"]

    # 4. absent from everything the API serves of the new output: feature metadata, the wsp_id column, what a pick
    #    resolves, tileset documents, the scene description — and from the default API answers
    a = serve(d, keys, gen2["out"])
    try:
        got = served(a, gen2["out"])
        assert wrong_c not in got["candidates"] and wrong not in got["wsp_ids"] and wrong not in got["refs"]
        assert not any(wrong.encode() in b or wrong_c.encode() in b for b in got["blobs"])
        assert [(r["wsp_id"], r["building_ref"]) for r in got["rows"] if r["candidate_id"] == repl_c and r["leaf"]] == [(repl, repl)]
        sc = scene(a)
        assert sc["available"] is True and sc["currency"]["status"] == "current"
        assert sc["buildings"] == m2["totals"]["buildings"] and wrong not in json.dumps(sc)
        user = a.user()
        lon, lat = centre("google", "WRONG")
        at = {"lon": lon, "lat": lat, "radius_m": 5}
        assert [f["wsp_id"] for f in a.client.get("/v1/assets", headers=user, params=at).json()["features"]] == []
        asked = a.client.get("/v1/assets", headers=user, params={**at, "status": "retired"}).json()["features"]
        assert [(f["wsp_id"], f["status"]) for f in asked] == [(wrong, "retired")]     # only when asked for
        found = a.client.post("/v1/assets/search", headers=user,
                              json={"geometry": {"type": "Point", "coordinates": [lon, lat]}, "radius_m": 5}).json()["features"]
        assert found == []
        # the historical lookup of the identifier still answers, says what it is, and leads to the replacement
        body = a.client.get(f"/v1/assets/{wrong}", headers=user).json()
        assert (body["status"], body["identity"]["permanent"], body["identity"]["current"]) == ("retired", True, [repl])
        assert body["identity"]["valid_to"] is not None
        events = a.client.get(f"/v1/assets/{wrong}/lineage", headers=user).json()["events"]
        assert sorted(e["event_type"] for e in events) == ["replaced_by", "retirement"]
        xrefs = a.client.get("/v1/xrefs/resolve", headers=user, params={"source_id": GOOGLE, "external_id": key}).json()["assets"]
        assert [(x["wsp_id"], x["status"], x["open"]) for x in xrefs] == [(wrong, "retired", True)]    # named, and named as ended
    finally:
        a.close()
    raw = d.db.worker().raw_connection()
    try:
        cur = raw.cursor()                                   # point resolution of a native reference (InSAR, Commerce, …)
        lon, lat = centre("google", "WRONG")
        assert XR._target(cur, wsp_id=None, lon=lon, lat=lat)["status"] == "unresolved"
        assert XR._target(cur, wsp_id=wrong, lon=None, lat=None)["status"] == "invalid"
    finally:
        raw.rollback()
        raw.close()

    # 7. nothing was erased: asset row, ledger, admission, decision, geometry, source reference; the event says who, why, when
    assert {t: d.scalar(f"SELECT count(*) FROM {t}") for t in before} == before
    assert d.rows("SELECT status, valid_to IS NOT NULL FROM asset WHERE wsp_id = :w", w=wrong) == [("retired", True)]
    assert d.scalar("SELECT count(*) FROM wsp_identity_ledger WHERE wsp_id = :w", w=wrong) == 1
    with d.db.api().connect() as c:
        hist, state = L.history(c, wrong), L.identity_state(c, wrong)
    assert [(e["event_type"], e["to"]) for e in hist] == [("retirement", []), ("replaced_by", [repl])]
    ev = json.loads(hist[0]["evidence_ref"])
    assert ev["actor"] == WITHDRAWER and ev["reason"] == REASON and hist[0]["recorded_at"] >= t0
    assert json.loads(ev["evidence_ref"]) == {"correction": "incorrect_footprint", "kind": "not_a_building",
                                              "replacement_wsp_id": repl, "ref": "site visit 2026-12-06 (ARTIFICIAL)"}
    assert state["status"] == "retired" and state["current"] == [repl] and state["issued_at"] is not None
    # the identifier is never issued again, and the candidate does not get a second identity
    for eng in (d.db.worker(), d.db.superuser()):
        with eng.connect() as c, pytest.raises(DBAPIError, match="asset_wsp_id_key|wsp_identity_ledger_pkey"):
            c.execute(text("INSERT INTO asset (wsp_id, kind, origin_class) VALUES (:w, 'building', 'simulated')"), {"w": wrong})
        eng.dispose()
    w = d.db.worker()
    try:
        again = A.admit(w, processing_run_id=d.rid, candidate_id=wrong_c, policy_id="owner.d-1.google", policy_version=1,
                        idempotency_key="after-withdrawal-3d-0001", actor=ACTOR, reason="x")
        assert (again.created, again.wsp_id) == (False, wrong)
    finally:
        w.dispose()


# ---- E2 steps 5 – 6: an output built before the withdrawal is not served as current; validators cannot revive it --------
def test_an_output_built_before_a_withdrawal_is_recognised_as_stale_and_is_not_served_as_current(
        dprod, keys, scene_inputs, tmp_path):  # noqa: F811
    d, s = dprod, scenario(dprod)
    wrong_c, wrong, repl = s["wrong_c"], s["wrong"], s["repl"]
    gen1 = generation(d, scene_inputs, tmp_path / "gen1")
    a = serve(d, keys, gen1["out"])
    try:
        user = a.user()
        tile = next(r for r in served(a, gen1["out"])["rows"] if r["candidate_id"] == wrong_c and r["leaf"])
        county = tile["county"]
        urls = [tile["url"], f"/v1/3d/tiles/{county}/tileset.json", "/v1/3d/tiles/tileset.json"]
        etags = {u: a.client.get(u, headers=user).headers["etag"] for u in urls}
        assert a.client.get(tile["url"], headers={**user, "If-None-Match": etags[tile["url"]]}).status_code == 304
        sc = scene(a)
        assert sc["available"] is True and sc["currency"]["status"] == "current" and sc["tileset_document"]

        withdraw(d, wrong, repl)             # the registry moves on; the files, and this API process, do not

        # 5. the SAME process, the SAME files: the output now shows a footprint that was withdrawn after it was built
        sc = scene(a)
        assert sc["available"] is False and sc["unavailable_reason"] == "stale_identity_registry"
        assert "tileset" not in sc and "tileset_document" not in sc
        assert (sc["currency"]["status"], sc["currency"]["ended_identities_in_tileset"]) == ("stale", 1)
        assert sc["generation"]["manifest_sha256"] == S.sha(gen1["out"] / "tileset-manifest.json")
        # 6. no tile, no tileset, in no representation — and a validator a client kept does not turn into "not modified"
        for u in urls:
            for extra in ({}, {"If-None-Match": etags[u]}, {"If-None-Match": "W/" + etags[u].removeprefix("W/")},
                          {"Accept-Encoding": "gzip", "Accept": wire.MEDIA_TYPE}):
                r = a.client.get(u, headers={**user, **extra})
                assert err(r) == (503, "content_stale"), (u, extra, r.status_code)
                assert r.headers["cache-control"] == "no-store" and "etag" not in r.headers
                assert wrong.encode() not in r.content and wrong_c.encode() not in r.content
        assert err(a.client.get(tile["url"])) == (401, "unauthenticated")           # still nothing without a session
    finally:
        a.close()
    # a process STARTED on the stale output says the same (nothing is remembered from before)
    a = serve(d, keys, gen1["out"])
    try:
        assert scene(a)["available"] is False and err(a.client.get(tile["url"], headers=a.user())) == (503, "content_stale")
    finally:
        a.close()
    # the operator's status check names what is wrong; it reads the registry and the manifest, nothing else
    eng = d.db.api()
    try:
        with eng.connect() as c:
            state = T3.registry_currency(c.connection.cursor(), gen1["manifest"])
            c.rollback()
    finally:
        eng.dispose()
    assert state["status"] == "stale" and state["ended_in_tileset"] == [[wrong_c, wrong, "retired"]]
    assert state["reinstated_missing"] == []
    assert state["registry"]["lineage_event_seq"] > gen1["manifest"]["identity"]["registry_state"]["lineage_event_seq"]

    # the stale output cannot be refreshed in place: another identity map is another build, in another directory
    gen2_map = tmp_path / "gen2.identity-map.json"
    export_map(d, gen2_map)
    with pytest.raises(Tiles3DError, match="different inputs or parameters"):
        builder.build(d.runs["a"], gen1["out"], scene_inputs["grids"], workers=1, resume=True, identity_map=gen2_map,
                      geoid_dir=scene_inputs["geoid"], max_per_tile=6, parent_keep=3, subtree_max_tiles=3, log=lambda *_: None)
    assert S.manifest(gen1["out"]) == gen1["manifest"]                              # … and it was left as it was

    # the new generation is current, is another generation by every identity it has, and old validators do not match it
    gen2 = generation(d, scene_inputs, tmp_path / "gen2")
    a = serve(d, keys, gen2["out"])
    try:
        sc = scene(a)
        assert sc["available"] is True and sc["currency"]["status"] == "current"
        g1, g2 = S.sha(gen1["out"] / "tileset-manifest.json"), sc["generation"]["manifest_sha256"]
        assert g2 == S.sha(gen2["out"] / "tileset-manifest.json") != g1
        assert sc["generation"]["identity_map_sha256"] == S.sha(gen2["map"]) != S.sha(gen1["map"])
        assert sc["generation"]["registry_state"]["lineage_event_seq"] == gen2["manifest"]["identity"]["registry_state"]["lineage_event_seq"]
        r = a.client.get(tile["url"], headers={**a.user(), "If-None-Match": etags[tile["url"]]})
        assert r.status_code in (200, 404)                   # the tile that held the footprint: other bytes, or no such tile
        if r.status_code == 200:
            assert r.headers["etag"] != etags[tile["url"]] and wrong.encode() not in r.content
        assert wrong_c not in served(a, gen2["out"])["candidates"]
    finally:
        a.close()


def test_an_output_without_an_identity_map_is_checked_against_the_registry_all_the_same(dprod, keys, scene_inputs, tmp_path):  # noqa: F811
    """identity_scope 'none' (the accepted real output today): every footprint is drawn as a candidate. A withdrawal
    in the registry still means that footprint may not be shown — the output knows no identity, the registry does."""
    d, s = dprod, scenario(dprod)
    gen = generation(d, scene_inputs, tmp_path / "candidates-only", with_map=False)
    assert gen["manifest"]["identity"]["scope"] == "none" and gen["manifest"]["identity"]["ended"]["entries"] == []
    a = serve(d, keys, gen["out"])
    try:
        got = served(a, gen["out"])
        assert s["wrong_c"] in got["candidates"] and got["wsp_ids"] == set() and scene(a)["currency"]["status"] == "current"
        url = next(r["url"] for r in got["rows"] if r["candidate_id"] == s["wrong_c"])
        withdraw(d, s["wrong"])
        assert scene(a)["available"] is False and err(a.client.get(url, headers=a.user())) == (503, "content_stale")
    finally:
        a.close()


def test_a_reinstated_identity_returns_with_the_same_identifier_and_an_output_without_it_is_flagged(
        dprod, keys, scene_inputs, tmp_path):  # noqa: F811
    """The approved rule for a withdrawal that was itself the mistake (lifecycle.reinstate): the SAME identifier is
    active again. An output built while it was withdrawn lacks an active building: that is flagged, not refused (it
    shows nothing that was withdrawn)."""
    d, s = dprod, scenario(dprod)
    wrong_c, wrong = s["wrong_c"], s["wrong"]
    n_ids = d.scalar("SELECT count(DISTINCT wsp_id) FROM asset")
    gen1 = generation(d, scene_inputs, tmp_path / "gen1")
    withdraw(d, wrong, s["repl"])
    gen2 = generation(d, scene_inputs, tmp_path / "gen2")
    w = d.db.worker()
    try:
        L.reinstate(w, wrong, actor=WITHDRAWER, reason="the withdrawal was the mistake (ARTIFICIAL)")
    finally:
        w.dispose()
    a = serve(d, keys, gen2["out"])
    try:
        sc = scene(a)
        assert sc["available"] is True and sc["tileset"] == "/v1/3d/tiles/tileset.json"
        assert (sc["currency"]["status"], sc["currency"]["ended_identities_in_tileset"],
                sc["currency"]["reinstated_identities_missing"]) == ("stale", 0, 1)
        assert wrong_c not in served(a, gen2["out"])["candidates"]                  # served: it shows nothing withdrawn
    finally:
        a.close()
    a = serve(d, keys, gen1["out"])          # the output from before the withdrawal agrees with the registry again
    try:
        assert scene(a)["currency"]["status"] == "current" and wrong in served(a, gen1["out"])["wsp_ids"]
    finally:
        a.close()
    gen3 = generation(d, scene_inputs, tmp_path / "gen3")
    assert dict(gen3["doc"]["entries"])[wrong_c] == wrong and gen3["doc"]["ended"] == []
    assert gen3["manifest"]["totals"]["buildings"] == gen1["manifest"]["totals"]["buildings"]
    a = serve(d, keys, gen3["out"])
    try:
        assert scene(a)["currency"]["status"] == "current"
        assert [r["wsp_id"] for r in served(a, gen3["out"])["rows"] if r["candidate_id"] == wrong_c and r["leaf"]] == [wrong]
        body = a.client.get(f"/v1/assets/{wrong}", headers=a.user()).json()
        assert (body["status"], body["identity"]["current"]) == ("active", [wrong])
    finally:
        a.close()
    assert d.scalar("SELECT count(DISTINCT wsp_id) FROM asset") == n_ids                        # no identifier was issued or lost
    with d.db.api().connect() as c:
        assert [e["event_type"] for e in L.history(c, wrong)] == ["retirement", "replaced_by", "reinstatement"]


def test_serving_a_stale_output_flagged_is_an_explicit_development_setting_never_a_production_one(
        dprod, keys, scene_inputs, tmp_path):  # noqa: F811
    d, s = dprod, scenario(dprod)
    gen1 = generation(d, scene_inputs, tmp_path / "gen1")
    withdraw(d, s["wrong"], s["repl"])
    a = serve(d, keys, gen1["out"], TWIN_TILES3D_SERVE_STALE="true")
    try:
        sc = scene(a)
        assert sc["available"] is True and (sc["currency"]["status"], sc["currency"]["served_although_stale"]) == ("stale", True)
        assert sc["currency"]["ended_identities_in_tileset"] == 1
        url = next(r["url"] for r in served(a, gen1["out"])["rows"] if r["candidate_id"] == s["wrong_c"])
        assert a.client.get(url, headers=a.user()).headers["cache-control"] == "no-store"
    finally:
        a.close()
    env = {"TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": "x", "TWIN_TILES3D_SERVE_STALE": "true"}
    assert api_config.load({**env, "TWIN_ENV": "development"}).tiles3d_serve_stale is True
    assert api_config.load({"TWIN_ENV": "development", **{k: v for k, v in env.items() if k != "TWIN_TILES3D_SERVE_STALE"}}
                           ).tiles3d_serve_stale is False
    with pytest.raises(ConfigurationError, match="TWIN_TILES3D_SERVE_STALE"):
        api_config.load({**env, "TWIN_ENV": "production"})
    with pytest.raises(ConfigurationError, match="TWIN_TILES3D_SERVE_STALE"):
        api_config.load({**env, "TWIN_ENV": "development", "TWIN_TILES3D_SERVE_STALE": "maybe"})


# ---- the pieces: export, identity map, build, validator ----------------------------------------------------------------
def test_every_ended_identity_leaves_the_export_and_the_drawing_and_the_map_contract_is_enforced(dprod, scene_inputs, tmp_path):  # noqa: F811
    d, s = dprod, scenario(dprod)
    g_only = d.candidate("G_ONLY", "google")
    demolished = d.wsp(g_only)
    withdraw(d, s["wrong"])
    w = d.db.worker()
    try:
        L.demolish(w, demolished, actor=WITHDRAWER, reason="the structure was removed (ARTIFICIAL)", effective_date=dt.date(2026, 12, 5))
    finally:
        w.dispose()
    doc, stats = export_map(d, tmp_path / "map.json")
    assert doc["format"] == T3.MAP_FORMAT
    assert doc["ended"] == sorted([[s["wrong_c"], s["wrong"], "retired"], [g_only, demolished, "demolished"]])
    assert not {s["wrong_c"], g_only} & set(dict(doc["entries"])) and stats["ended_identities"] == 2
    assert doc["registry_state"]["lineage_events"] == d.scalar("SELECT count(*) FROM asset_lineage") == 2
    assert doc["registry_state"]["lineage_event_seq"] == d.scalar("SELECT max(event_seq) FROM asset_lineage")
    loaded = T3.load(tmp_path / "map.json", d.rid)
    assert loaded.ended == {s["wrong_c"]: (s["wrong"], "retired"), g_only: (demolished, "demolished")}
    out = tmp_path / "out"
    builder.build(d.runs["a"], out, scene_inputs["grids"], workers=1, identity_map=tmp_path / "map.json",
                  geoid_dir=scene_inputs["geoid"], max_per_tile=6, parent_keep=3, log=lambda *_: None)
    rows = S.table_rows(out)
    assert not {s["wrong_c"], g_only} & set(rows) and not {s["wrong"], demolished} & {r.get("wsp_id") for r in rows.values()}
    assert S.manifest(out)["counties"][MB]["ended_not_drawn"] == sorted([s["wrong_c"], g_only])
    summary, findings = validate.validate(out, deep=True, inventory_run=d.runs["a"], log=lambda *_: None)
    assert findings == []

    # the validator: an output that DRAWS a candidate its manifest lists as ended is refused, and so is a manifest
    # that hides a candidate of the run behind that list
    bad = S.copy_output(out, tmp_path / "drawn-though-ended")
    m = S.manifest(bad)
    victim = sorted(c for c, r in rows.items() if r["county"] == MB)[0]
    m["identity"]["ended"]["entries"].append([victim, "wsp:building:0" + "0" * 25, "retired"])
    m["identity"]["ended"]["count"] += 1
    (bad / "tileset-manifest.json").write_text(json.dumps(m))
    _, findings = validate.validate(bad, deep=True, log=lambda *_: None)
    assert any("ended" in f and "drawn" in f for f in findings), findings
    bad = S.copy_output(out, tmp_path / "ended-but-not-listed")
    m = S.manifest(bad)
    m["identity"]["ended"]["entries"] = [e for e in m["identity"]["ended"]["entries"] if e[0] != g_only]
    m["identity"]["ended"]["count"] -= 1
    (bad / "tileset-manifest.json").write_text(json.dumps(m))
    _, findings = validate.validate(bad, deep=True, inventory_run=d.runs["a"], log=lambda *_: None)
    assert any("ended_not_drawn" in f or "neither drawn nor" in f for f in findings), findings

    # the identity-map contract: an ended entry is a well-formed triple, once, and never also a pair
    def refused(change, message):
        bad_doc = json.loads(json.dumps(doc))
        change(bad_doc)
        p = tmp_path / "bad-map.json"
        p.write_text(json.dumps(bad_doc))
        with pytest.raises(Tiles3DError, match=message):
            T3.load(p, d.rid)

    refused(lambda m: m["entries"].append([g_only, demolished]), "both a pair and an ended")
    refused(lambda m: m["ended"].append([s["wrong_c"], s["wrong"], "retired"]), "appears twice")
    refused(lambda m: m["ended"].append(["not-a-candidate", s["wrong"], "retired"]), "malformed ended")
    refused(lambda m: m["ended"].__setitem__(0, [m["ended"][0][0], m["ended"][0][1], "active"]), "malformed ended")
    refused(lambda m: m.__setitem__("ended", "none"), "malformed ended")


def test_the_operator_commands_export_only_active_identities_and_report_a_stale_output(
        dprod, scene_inputs, tmp_path, monkeypatch, capsys):  # noqa: F811
    """`python -m PE.twin.tiles3d identity-map` and `… currency`, through the command line's own entry point and the
    runtime credential of a deployment (TWIN_DATABASE_URL, the readiness gate of twin/db.py)."""
    from PE.twin.tiles3d.__main__ import main
    d, s = dprod, scenario(dprod)
    monkeypatch.setenv("TWIN_DATABASE_URL", d.db.url(d.db.model.readonly[0]))
    monkeypatch.setenv("TWIN_ENV", "development")
    m1, out = tmp_path / "m1.json", tmp_path / "gen1"
    assert main(["identity-map", d.rid, "--out", str(m1)]) == 0
    said = json.loads(capsys.readouterr().out)
    assert said["scope"] == "test" and said["ended_identities"] == 0 and said["pairs"] == len(json.loads(m1.read_text())["entries"])
    builder.build(d.runs["a"], out, scene_inputs["grids"], workers=1, identity_map=m1, geoid_dir=scene_inputs["geoid"],
                  max_per_tile=6, parent_keep=3, log=lambda *_: None)
    assert main(["currency", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "current"
    withdraw(d, s["wrong"], s["repl"])
    assert main(["currency", str(out)]) == 1
    said = json.loads(capsys.readouterr().out)
    assert said["status"] == "stale" and said["ended_in_tileset"] == [[s["wrong_c"], s["wrong"], "retired"]]
    m2 = tmp_path / "m2.json"
    assert main(["identity-map", d.rid, "--out", str(m2)]) == 0
    assert json.loads(capsys.readouterr().out)["ended_identities"] == 1
    doc = json.loads(m2.read_text())
    assert doc["ended"] == [[s["wrong_c"], s["wrong"], "retired"]] and s["wrong_c"] not in dict(doc["entries"])
    assert main(["currency", str(tmp_path / "nothing-here")]) == 1 and "no readable tileset-manifest.json" in capsys.readouterr().err


def test_when_the_registry_cannot_be_read_no_building_content_is_served(dprod, keys, scene_inputs, tmp_path):  # noqa: F811
    """What cannot be checked is not served: the answer is the API's database error, never the tile."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool
    d = dprod
    gen = generation(d, scene_inputs, tmp_path / "gen", with_map=False)
    a = serve(d, keys, gen["out"])
    try:
        user = a.user()
        county, cm = next((c, m) for c, m in sorted(gen["manifest"]["counties"].items()) if m["tiles"])
        url = f"/v1/3d/tiles/{county}/{cm['tiles'][0]['uri']}"
        etag = a.client.get(url, headers=user).headers["etag"]
        assert scene(a)["currency"]["status"] == "current"
        gate = a.app.state.tiles3d_currency
        working, gate.engine = gate.engine, create_engine("postgresql+psycopg2://nobody@127.0.0.1:1/none", poolclass=NullPool,
                                                          connect_args={"connect_timeout": 2})
        try:
            for u, extra in ((url, {}), (url, {"If-None-Match": etag}), ("/v1/3d/tiles/tileset.json", {}), ("/v1/3d", {})):
                r = a.client.get(u, headers={**user, **extra})
                assert err(r) == (503, "database_unavailable"), (u, extra, r.status_code)
                assert r.headers["cache-control"] == "no-store" and "etag" not in r.headers
        finally:
            gate.engine.dispose()
            gate.engine = working
        assert a.client.get(url, headers=user).status_code == 200                   # the registry answers again
    finally:
        a.close()
