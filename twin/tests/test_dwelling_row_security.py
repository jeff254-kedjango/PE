"""Migration 0018 — dwelling privacy enforced by the database (PRIV-DWL-03; OD-12 option (b), directed by the
Owner's assignment of 2026-12-05). What test_database_privilege_boundary.py does not cover:

  * the contract of the audited reviewer read twin_restricted_read(): it works only with a reason, writes exactly one
    restricted_access_audit row in the caller's transaction, returns one record only, cannot be pointed at a building
    or at another table, is callable by twin_reviewer alone and leaves a server-log trace a ROLLBACK does not remove;
  * readiness: a twin database without the row security, its FORCE, its exact policies or the pinned function is
    reported as NOT ready by the start-up check of every runtime credential;
  * upgrade: from 0017 (the schema of f5f7030, where the API's credential read every dwelling row — reproduced here)
    the migration is additive (no row moved or changed), idempotent, and ends in the schema of a fresh install;
  * cost: building reads with and without the policies (set TWIN_DWELLING_RLS_LATENCY_OUT to keep the measurement).

Every dwelling here is SYNTHETIC (it rests on simulation): no real dwelling record can exist (0012).
"""
from __future__ import annotations

import json
import os
import statistics
import time
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import schema_check

from .api_support import Api, api, keys  # noqa: F401
from .identity_support import catalog_lines
from .operations_support import (SCENARIO, Ops, install_policies, ops, point, reviewer_engine, simulated_provenance,  # noqa: F401
                                 ws1_runs, ws1_template)
from .conftest import twin_assertion
from .test_database_privilege_boundary import PATHS, PUBLIC_ROWS, dwelling, q, reads, refused, restricted_read
from .test_identity_matching import setup_scenarios

# twin 0021: a COMMITTED request, then the read; WHO reads is the session authority's verified assertion (no argument)
REQUEST = "SELECT twin_restricted_read_request(:w, :s, :reason, :rid)"
OK = {"s": "asset", "reason": "checking a unit report (synthetic)", "rid": "req-rls-00000001"}
REVIEWER = ("weespas-user-0042", "staff")

POLICY_SQL = """SELECT 'pol ' || c.relname || ' ' || p.polname || ' ' || p.polcmd || ' ' || p.polpermissive || ' '
                       || ARRAY(SELECT CASE WHEN r = 0 THEN 'public' ELSE pg_get_userbyid(r) END FROM unnest(p.polroles) r ORDER BY 1)::text
                       || ' ' || coalesce(pg_get_expr(p.polqual, p.polrelid), '') || ' / ' || coalesce(pg_get_expr(p.polwithcheck, p.polrelid), '')
                  FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid
                UNION ALL SELECT 'rls ' || c.relname || ' ' || c.relrowsecurity || ' ' || c.relforcerowsecurity FROM pg_class c
                 WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
                UNION ALL SELECT 'fnacl ' || p.proname || ' ' || coalesce(p.proacl::text, '') || ' ' || coalesce(array_to_string(p.proconfig, ','), '')
                  FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.proname LIKE 'twin\\_restricted\\_%'"""


def schema_lines(engine) -> set[str]:
    with engine.connect() as c:
        return catalog_lines(engine) | {r[0] for r in c.execute(text(POLICY_SQL))}


def audit_count(ops) -> int:
    return ops.scalar("SELECT count(*) FROM restricted_access_audit")


def read(review, wsp_id, section="asset", **kw):
    p = {**OK, "s": section, **kw}
    return restricted_read(review, wsp_id, p["s"], p["reason"], p["rid"], *REVIEWER)


def request_refused(review, match, *, assertion=True, **params):
    """The request, as the reviewer credential would file it — refused with `match`; nothing is recorded."""
    from PE.ops.db import assertions as A
    with pytest.raises(DBAPIError, match=match):
        with review.begin() as c:
            if assertion:
                A.establish(c, twin_assertion(*REVIEWER), A.AUD_TWIN)
            c.execute(text(REQUEST), params)


# ---- the audited read ------------------------------------------------------------------------------------------------
def test_the_audited_read_needs_a_reason_and_a_committed_request_and_reads_one_record(ops):
    from PE.ops.db import assertions as A
    s = setup_scenarios(ops)
    building = s["assets"]["FAR"]
    d = dwelling(ops, building)
    db = ops.db
    su, review = db.superuser(), reviewer_engine(db)
    try:
        # with a reason: the record, and two audit rows — the committed request, then the read in its own transaction
        doc = read(review, d["wsp_id"])
        assert doc["data"]["wsp_id"] == d["wsp_id"] and doc["data"]["kind"] == "dwelling" and doc["asset"]["kind"] == "dwelling"
        assert q(su, "SELECT subject, role, action, reason, request_id, recorded_by FROM restricted_access_audit ORDER BY at") == [
            (*REVIEWER, "asset.read_requested", OK["reason"], OK["rid"], "twin_reviewer"),
            (*REVIEWER, "asset.read_restricted", OK["reason"], OK["rid"], "twin_reviewer")]
        assert q(su, "SELECT request_uid::text FROM restricted_read_request") == [(doc["request_uid"],)]
        # every section of the one record, each audited (request + read); the 'hierarchy' section also of a building (its
        # restricted relations), every other section of a building is refused: this path is not a way around the read credential
        for n, section in enumerate(("xrefs", "observations", "geometry_versions", "lineage", "attributes", "hierarchy", "adjudications"), 2):
            got = read(review, d["wsp_id"], section)
            assert got["section"] == section and audit_count(ops) == 2 * n, section
        h = read(review, building.wsp_id, "hierarchy")
        assert d["wsp_id"] in [x["child_wsp_id"] for x in h["data"]["children"]]
        assert q(su, "SELECT action FROM restricted_access_audit ORDER BY at DESC LIMIT 1") == [("hierarchy.read_restricted",)]
        for section in ("asset", "xrefs", "geometry_versions", "lineage", "attributes", "observations", "adjudications"):
            request_refused(review, "is not a restricted record", **{**OK, "s": section, "w": building.wsp_id})
        # what it returns belongs to the named record only
        x, a = read(review, d["wsp_id"], "geometry_versions"), read(review, d["wsp_id"], "attributes")
        assert len(x["data"]) == q(su, "SELECT count(*) FROM asset_geometry_version v JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w",
                                   w=d["wsp_id"])[0][0]
        assert sorted(r["attribute"] for r in a["data"]) == sorted(r[0] for r in q(su, """SELECT DISTINCT attribute FROM attribute_assertion t
            JOIN asset s USING (asset_uid) WHERE s.wsp_id = :w""", w=d["wsp_id"]))
        before = audit_count(ops)

        # refused without a reason, without a verified reviewer, with a section or identifier it does not know
        for bad, match in (({"reason": None}, "a stated reason is required"), ({"reason": ""}, "a stated reason is required"),
                           ({"reason": "   "}, "a stated reason is required"), ({"reason": "ab"}, "a stated reason is required"),
                           ({"reason": "x" * 501}, "a stated reason is required"),
                           ({"rid": None}, "request id is required"), ({"rid": "short"}, "request id is required"),
                           ({"s": "asset_registration"}, "unknown section"), ({"s": None}, "unknown section"),
                           ({"w": "wsp:dwelling:x' OR 'a' = 'a"}, "not a permanent identifier"), ({"w": None}, "not a permanent identifier")):
            request_refused(review, match, **{**OK, "w": d["wsp_id"], **bad})
        request_refused(review, "no verified reviewer session", assertion=False, **{**OK, "w": d["wsp_id"]})
        # an identifier that was never issued: nothing read, nothing recorded
        with review.begin() as c:
            A.establish(c, twin_assertion(*REVIEWER), A.AUD_TWIN)
            assert c.execute(text(REQUEST), {**OK, "w": "wsp:dwelling:01M8HR6FWM27TH6T93MWHCHKDC"}).scalar() is None
        assert audit_count(ops) == before

        # a ROLLBACK of the read removes the read's row — but the committed request (who, which record, why) stays:
        # 0018's residual (the reader kept the data and the trail was gone) is closed
        with review.begin() as c:
            A.establish(c, twin_assertion(*REVIEWER), A.AUD_TWIN)
            req = c.execute(text(REQUEST), {**OK, "w": d["wsp_id"], "rid": "req-rolled-back-01"}).scalar()
        with review.connect() as c:
            A.establish(c, twin_assertion(*REVIEWER), A.AUD_TWIN)
            gone = c.execute(text("SELECT twin_restricted_read(:q)"), {"q": req}).scalar()
            c.rollback()
        assert gone["data"]["wsp_id"] == d["wsp_id"] and audit_count(ops) == before + 1
        assert q(su, "SELECT subject, action, request_id FROM restricted_access_audit ORDER BY at DESC LIMIT 1") == [
            (REVIEWER[0], "asset.read_requested", "req-rolled-back-01")]

        # nobody else can call either function; the search path is pinned; they change nothing but the audit tables
        for role in ("twin_api", "twin_worker", "twin_contributor", "twin_backup"):
            refused(db.engine(role), REQUEST, "permission denied for function", **{**OK, "w": d["wsp_id"]})
            refused(db.engine(role), "SELECT twin_restricted_read(:q)", "permission denied for function", q=req)
        assert q(su, "SELECT proname, prosecdef, pg_get_userbyid(proowner), array_to_string(proconfig, ',') FROM pg_proc "
                     "WHERE proname IN ('twin_restricted_read', 'twin_restricted_read_request') ORDER BY 1") == [
            ("twin_restricted_read", True, "twin_owner", "search_path=pg_catalog, public, pg_temp"),
            ("twin_restricted_read_request", True, "twin_owner", "search_path=pg_catalog, public, pg_temp")]
        counts = {t: q(su, f"SELECT count(*) FROM {t}")[0][0] for t in (*PUBLIC_ROWS, "provenance", "adjudication_request")}
        with review.begin() as c:
            c.execute(text("SET LOCAL search_path = pg_temp, pg_catalog"))      # a caller's path does not reach inside
            A.establish(c, twin_assertion(*REVIEWER), A.AUD_TWIN)
            assert c.execute(text("SELECT public.twin_restricted_read_request(:w, :s, :reason, :rid)"), {**OK, "w": d["wsp_id"]}).scalar()
        assert {t: q(su, f"SELECT count(*) FROM {t}")[0][0] for t in counts} == counts and audit_count(ops) == before + 2
    finally:
        su.dispose()
        review.dispose()


# ---- readiness -------------------------------------------------------------------------------------------------------
BREAKS = {
    "ALTER TABLE asset DISABLE ROW LEVEL SECURITY": ("ALTER TABLE asset ENABLE ROW LEVEL SECURITY",
                                                    "row-level security is not enabled on asset"),
    "ALTER TABLE asset_hierarchy NO FORCE ROW LEVEL SECURITY": ("ALTER TABLE asset_hierarchy FORCE ROW LEVEL SECURITY",
                                                                "row-level security is not FORCED on asset_hierarchy"),
    "CREATE POLICY open_all ON asset_xref USING (true)": ("DROP POLICY open_all ON asset_xref", "unexpected row-security policy open_all"),
    "ALTER POLICY wsp_identity_ledger_public ON wsp_identity_ledger USING (true)": (
        "ALTER POLICY wsp_identity_ledger_public ON wsp_identity_ledger USING (kind <> 'dwelling')",
        "row-security policy wsp_identity_ledger_public on wsp_identity_ledger restricts nothing"),
    "ALTER POLICY attribute_assertion_registrar ON attribute_assertion TO twin_api": (
        "ALTER POLICY attribute_assertion_registrar ON attribute_assertion TO twin_worker",
        "row-security policy attribute_assertion_registrar on attribute_assertion applies to"),
    "ALTER FUNCTION twin_restricted_read(uuid, date, timestamptz) RESET search_path": (
        "ALTER FUNCTION twin_restricted_read(uuid, date, timestamptz) "
        "SET search_path = pg_catalog, public, pg_temp", "twin_restricted_read is not a SECURITY DEFINER function"),
}


def test_a_twin_database_without_the_row_security_is_not_ready(ops):
    s = setup_scenarios(ops)
    d = dwelling(ops, s["assets"]["FAR"])
    db = ops.db
    su = db.superuser()
    engines = {r: db.engine(r) for r in ("twin_api", "twin_reviewer", "twin_contributor", "twin_worker")}
    try:
        for name, eng in engines.items():
            with eng.connect() as c:
                assert schema_check.ready(c, db.model) == [], name
        for brk, (fix, finding) in BREAKS.items():
            with su.begin() as c:
                c.execute(text(brk))
            try:
                for name, eng in engines.items():
                    with eng.connect() as c:
                        found = schema_check.ready(c, db.model)
                    assert any(f.startswith(finding) for f in found) and len(found) == 1, (brk, name, found)
                if brk.startswith("ALTER TABLE asset DISABLE"):           # why it matters: the read credential reads the dwelling
                    assert reads(engines["twin_api"], d["wsp_id"])["by identifier"] == 1
            finally:
                with su.begin() as c:
                    c.execute(text(fix))
        assert reads(engines["twin_api"], d["wsp_id"]) == {p: 0 for p in PATHS}
        for name, eng in engines.items():
            with eng.connect() as c:
                assert schema_check.ready(c, db.model) == [], name
        # the privilege audit of the deployment check knows the one SECURITY DEFINER function and who may call it
        with su.begin() as c:
            assert P.audit(c, db.model) == []
            c.execute(text("GRANT EXECUTE ON FUNCTION twin_restricted_read(uuid, date, timestamptz) TO twin_api"))
            assert P.audit(c, db.model) == ["twin_api may EXECUTE SECURITY DEFINER function "
                                            "twin_restricted_read(uuid,date,timestamp with time zone)"]
            c.rollback()
        with su.begin() as c:
            c.execute(text("GRANT EXECUTE ON FUNCTION twin_restricted_read_request(text, text, text, text) TO PUBLIC"))
            found = P.audit(c, db.model)
            assert "PUBLIC may EXECUTE SECURITY DEFINER function twin_restricted_read_request(text,text,text,text)" in found, found
            c.rollback()
    finally:
        for e in (su, *engines.values()):
            e.dispose()


# ---- upgrade ---------------------------------------------------------------------------------------------------------
def test_an_0017_database_with_dwellings_upgrades_additively_and_the_known_gap_closes(new_twin, ws1_runs):
    """The schema of f5f7030 is version 17 (0001–0017 are byte-identical to it). There the API's read credential
    reads a synthetic dwelling on every path — the KNOWN GAP that commit pinned. After 0018 it reads none, and nothing
    else changed: every row as before, the schema of a fresh install, a second run applies nothing."""
    db = new_twin(target=17)
    ops = Ops(db, ws1_runs)
    ops.import_run("a")
    install_policies(db)
    building = ops.admit(ops.candidate("FAR"))
    d = dwelling(ops, building)
    su, api_eng = db.superuser(), db.api()
    try:
        before = reads(api_eng, d["wsp_id"])
        assert all(n >= 1 for n in before.values()), before                  # the KNOWN GAP of f5f7030, reproduced
        digest = {t: q(su, f"SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x")
                  for t in (*PUBLIC_ROWS, "restricted_access_audit", "provenance")}
        assert db.migrate(target=18) == [18]
        assert reads(api_eng, d["wsp_id"]) == {p: 0 for p in PATHS}
        assert {t: q(su, f"SELECT count(*), md5(string_agg(md5(x::text), '' ORDER BY md5(x::text))) FROM {t} x") for t in digest} == digest
        db.migrate()                                                           # any later migration of this release
        assert db.migrate() == []                                              # idempotent: nothing is applied twice
        assert schema_lines(su) == schema_lines(new_twin().superuser())        # the schema of a fresh install
        with api_eng.connect() as c:
            assert schema_check.ready(c, db.model) == []
        assert q(api_eng, "SELECT count(*) FROM asset WHERE wsp_id = :w", w=building.wsp_id) == [(1,)]
    finally:
        su.dispose()
        api_eng.dispose()


# ---- cost ------------------------------------------------------------------------------------------------------------
def pct(values: list, p: float) -> float:
    v = sorted(values)
    return v[min(len(v) - 1, max(0, int(round(p * len(v) + 0.5)) - 1))]


def timed(fn, n: int) -> dict:
    for _ in range(5):
        fn()
    t = []
    for _ in range(n):
        t0 = time.perf_counter()
        fn()
        t.append((time.perf_counter() - t0) * 1000.0)
    return {"samples": n, "p50_ms": round(pct(t, .5), 3), "p95_ms": round(pct(t, .95), 3), "mean_ms": round(statistics.fmean(t), 3)}


def set_row_security(su, on: bool) -> None:
    with su.begin() as c:
        for t in P.TWIN_ROW_SECURITY_TABLES:
            c.execute(text(f"ALTER TABLE {t} {'ENABLE' if on else 'DISABLE'} ROW LEVEL SECURITY"))
            c.execute(text(f"ALTER TABLE {t} {'' if on else 'NO '}FORCE ROW LEVEL SECURITY"))


def test_the_cost_of_row_security_on_building_reads_is_measured(api):
    """A DEV-class measurement on a throwaway cluster (a baseline, not a target), bounded and in-process:
      1. the API's building reads and the dwelling gate, with the policies and — on this throwaway database only —
         with row security switched off by the superuser (the state of f5f7030 for these tables);
      2. the spatial lookup of the read credential against N synthetic building footprints (TWIN_RLS_PERF_BUILDINGS,
         default 20 000), inserted by the superuser, with the policies and without. PostgreSQL uses a caller's condition
         as an index condition below a row-security qualifier only when its operator is LEAKPROOF: provisioning marks
         PostGIS's `&&` so, and the read credential's lookup keeps the GiST index (asserted); the worker has no
         qualifier at all (constant-true policy). The plan of each is recorded."""
    ops = api.ops
    s = setup_scenarios(ops)
    b = s["assets"]["FAR"]
    d = dwelling(ops, b)
    n = int(os.environ.get("TWIN_RLS_PERF_SAMPLES", "30"))
    lon, lat = point(SCENARIO["FAR"])
    reason = {"X-Access-Reason": "measuring the audited read (synthetic)"}
    cases = {"building by identifier (user)": (f"/v1/assets/{b.wsp_id}", api.user(), {}, 200),
             "building geometry versions (user)": (f"/v1/assets/{b.wsp_id}/geometry-versions", api.user(), {}, 200),
             "building hierarchy (user)": (f"/v1/assets/{b.wsp_id}/hierarchy", api.user(), {}, 200),
             "spatial lookup, point 50 m (user)": ("/v1/assets", api.user(), {"lon": lon, "lat": lat, "radius_m": 50}, 200),
             "dwelling, denied (user)": (f"/v1/assets/{d['wsp_id']}", api.user(), {}, 404),
             "dwelling, reviewer without a reason": (f"/v1/assets/{d['wsp_id']}", api.staff(), {}, 400),
             "dwelling, reviewer with a reason (audited)": (f"/v1/assets/{d['wsp_id']}", {**api.staff(), **reason}, {}, 200)}
    su = ops.db.superuser()
    out: dict = {"what": "twin 0018 row security: cost on building reads and on the dwelling gate", "class": "DEV — baseline, not a target",
                 "load_average_1_5_15": list(os.getloadavg()), "cpu_count": os.cpu_count(), "api": {}}
    try:
        def run(label: str):
            res = {}
            for name, (url, hdr, params, status) in cases.items():
                def one():
                    assert api.client.get(url, headers=hdr, params=params).status_code == status
                res[name] = timed(one, n)
            out["api"][label] = res
        audited = audit_count(ops)
        run("row security on (0018)")
        set_row_security(su, False)
        try:
            run("row security off (superuser, throwaway database)")
        finally:
            set_row_security(su, True)
        assert audit_count(ops) == audited + 4 * (n + 5)     # two runs; every granted read left its request and read rows

        # 2. N synthetic building footprints (disposable database; triggers off for the bulk insert only)
        m = int(os.environ.get("TWIN_RLS_PERF_BUILDINGS", "20000"))
        prov = simulated_provenance(ops.db, label="rls-perf")
        with su.begin() as c:
            c.execute(text("SET LOCAL session_replication_role = replica"))
            c.execute(text("""
                WITH a AS (INSERT INTO asset (wsp_id, kind, origin_class)
                           SELECT 'wsp:building:' || lpad(i::text, 26, '0'), 'building', 'simulated' FROM generate_series(1, :m) i
                           RETURNING asset_uid, wsp_id)
                INSERT INTO asset_geometry_version (asset_uid, version, geom, provenance_uid)
                SELECT a.asset_uid, 1, ST_MakeEnvelope(36.70 + (i % 200) * 0.0005, -1.40 + (i / 200) * 0.0005,
                                                      36.70 + (i % 200) * 0.0005 + 0.0002, -1.40 + (i / 200) * 0.0005 + 0.0002, 4326),
                       CAST(:p AS uuid)
                  FROM a, LATERAL (SELECT substr(a.wsp_id, 14)::bigint AS i) k"""), {"m": m, "p": prov})
        with su.connect() as c:
            c.execution_options(isolation_level="AUTOCOMMIT").execute(text("ANALYZE asset; ANALYZE asset_geometry_version"))
        from PE.twin.api import queries as Q
        box = [36.70 + 0.01, -1.40 + 0.01, 36.70 + 0.012, -1.40 + 0.012]       # ~ 0.05 km², a handful of footprints

        def spatial(eng):
            raw = eng.raw_connection()
            try:
                cur = raw.cursor()
                got = Q.assets_in_bbox(cur, box, status="active", cursor=None, limit=500)
                raw.rollback()
                return got
            finally:
                raw.close()

        def plan(eng) -> str:
            raw = eng.raw_connection()
            try:
                cur = raw.cursor()
                cur.execute("EXPLAIN " + Q._FEATURE_SQL.format(spatial="v.geom && ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326) "
                                                                       "AND ST_Intersects(v.geom, ST_MakeEnvelope(%(w)s, %(s)s, %(e)s, %(n)s, 4326))"),
                            {**dict(zip("wsen", box)), "status": "active", "after": None, "limit": 501})
                txt = "\n".join(r[0] for r in cur.fetchall())
                raw.rollback()
                return txt
            finally:
                raw.close()
        api_eng, worker = ops.db.api(), ops.db.worker()
        try:
            found = {r["wsp_id"] for r in spatial(api_eng)["features"]}
            assert found and found == {r["wsp_id"] for r in spatial(worker)["features"]}   # the same buildings, either way
            k = max(10, n // 3)
            spatial_out = {"buildings": m, "bbox": box, "features_found": len(found),
                           "read credential (twin_api), row security on": {**timed(lambda: spatial(api_eng), k), "plan": plan(api_eng)},
                           "worker (constant-true policy), row security on": {**timed(lambda: spatial(worker), k), "plan": plan(worker)}}
            set_row_security(su, False)
            try:
                spatial_out["read credential (twin_api), row security off"] = {**timed(lambda: spatial(api_eng), k), "plan": plan(api_eng)}
            finally:
                set_row_security(su, True)
        finally:
            api_eng.dispose()
            worker.dispose()
        out["spatial_lookup_at_scale"] = spatial_out
        assert "ix_asset_geometry_geom" in spatial_out["worker (constant-true policy), row security on"]["plan"]
        # … and the read credential's too: provisioning marks PostGIS's bounding-box `&&` LEAKPROOF (RoleModel
        # leakproof_functions), so it can be an index condition below the row-security qualifier
        assert "ix_asset_geometry_geom" in spatial_out["read credential (twin_api), row security on"]["plan"]
        assert "ix_asset_geometry_geom" in spatial_out["read credential (twin_api), row security off"]["plan"]
    finally:
        su.dispose()
    path = os.environ.get("TWIN_DWELLING_RLS_LATENCY_OUT", "").strip()
    if path:
        Path(path).write_text(json.dumps(out, indent=1))
