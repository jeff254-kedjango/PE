"""Round 3 of the development seeder (2026-12-16): the NDC 199 allocator, the development-data contract, the M6
geographic location source, listings / orders / fulfilment / simulated sales through the platform, the simulator's
retention, concurrency, rerun idempotency and resume after a kill — DISPOSABLE PostgreSQL only (conftest.py).

The location source reads the genuine M6 tileset (read-only) and the genuine ADM1 counties the templates load into the
disposable twin with ingest_m3 (stack.py). To stay quick it reads the first PE_DEMO_SEED_M6_MAX_LEAF_TILES leaf tiles
of each county (a partial, deterministic scan — the volume run reads them all).
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess  # nosec B404
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stack as S

FINANCIAL = ("financial_records", "shop_receipts", "receipts", "receipt_outbox", "financial_delegations",
             "receipt_delivery_attempts")


def _manifest(state_dir: Path, phase: str) -> dict:
    found = list(Path(state_dir).glob(f"*/manifest-{phase}.json"))
    assert len(found) == 1, found
    return json.loads(found[0].read_text())


def _totals(man: dict, entity: str) -> dict:
    out: dict = {}
    for cell in man["counters"].get(entity, {}).values():
        for k, v in cell.items():
            out[k] = out.get(k, 0) + v
    return out


def _q(stack, kind, sql, params=None):
    return stack.cluster.admin(sql, stack.dbs[kind], params)


def _n(stack, sql, params=None):
    return _q(stack, "commerce", sql, params)[0][0]


def _geo_env(cli, **extra):
    return cli.env(PE_DEMO_SEED_LOCATION_SOURCE="m6-tiles", PE_DEMO_SEED_M6_TILESET=str(S.M6_TILESET),
                   PE_DEMO_SEED_M6_MAX_LEAF_TILES="25", PE_DEMO_SEED_LOCATION_SHARE_EVERY="2", **extra)


# ----------------------------- the NDC 199 allocator -----------------------------

def test_phone_allocator_is_deterministic_unique_and_ndc199():
    from PE.dev.seed import ids
    from PE.dev.seed.config import Targets
    t = Targets.from_profile("default")
    seen = set()
    for role in ids.ROLES:
        n = t.account_count(role)
        assert n <= ids.phone_capacity(role)
        for i in range(n):
            p = ids.phone(role, i)
            assert re.fullmatch(r"\+254199\d{6}", p), p              # +254 199 XXX XXX: 9-digit NSN in NDC 199
            assert ids.phone_owner(p) == (role, i)
            seen.add(p)
    assert len(seen) == t.total_accounts() == 36_000                # no two accounts share a number
    assert ids.phone("customer", 17) == ids.phone("customer", 17)    # deterministic
    for role in ids.ROLES:                                           # the role blocks never overlap
        base, cap = ids.PHONE_BLOCKS[role]
        for other, (b2, c2) in ids.PHONE_BLOCKS.items():
            if other != role:
                assert base + cap <= b2 or b2 + c2 <= base
    with pytest.raises(ValueError):
        ids.phone("owner", ids.phone_capacity("owner"))             # beyond the block: refused, never invented
    assert not ids.is_synthetic_phone("+254700000001") and not ids.is_synthetic_phone("+25419900000")


def test_weespas_validation_is_unchanged_and_accepts_ndc199():
    """The REAL Weespas validator (weespas venv): 199 numbers pass unchanged in every typed form; malformed input is
    still refused. Nothing in Weespas was changed for the seeder."""
    code = (
        "import os, json; os.environ.setdefault('SECRET_KEY', 'x' * 64)\n"
        "from PE.weespas.schemas.auth import normalize_phone, RegisterRequest, LoginRequest\n"
        "ok = [normalize_phone(v) for v in ('+254199000123', '254199000123', '0199000123', '199000123', "
        "'+254 199 000 123')]\n"
        "bad = []\n"
        "for v in ('12345', '+2541990001234', 'abc', '+1 555 0100', '01990001'):\n"
        "    try:\n"
        "        normalize_phone(v); bad.append([v, 'accepted'])\n"
        "    except ValueError:\n"
        "        bad.append([v, 'refused'])\n"
        "login = LoginRequest(phone='0199000123', password='x' * 8).phone\n"
        "print(json.dumps({'ok': ok, 'bad': bad, 'login': login}))\n")
    r = subprocess.run([S.python("weespas"), "-c", code], capture_output=True, text=True, cwd=S.import_root(),
                       env=S._env(), timeout=120, check=False)  # nosec B603
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert set(out["ok"]) == {"+254199000123"} and out["login"] == "+254199000123"
    assert all(v == "refused" for _x, v in out["bad"]), out["bad"]
    # the seeder never edits Weespas validation (the same checkout, no diff in the file)
    diff = subprocess.run(["git", "-C", str(S.REPO), "diff", "--quiet", "HEAD", "--", "weespas/schemas/auth.py",
                           "weespas-frontend/src/utils/phone.ts"], check=False)  # nosec B603 B607
    assert diff.returncode == 0


# ----------------------------- the development-data contract at the database -----------------------------

def test_development_tables_refuse_runtime_writers_production_databases_and_rewrites(stack):
    db = stack.dbs["commerce"]
    app = create_engine(stack.url("commerce"))
    mig = create_engine(stack.cluster.url(db, "commerce_migrator"))
    row = "INSERT INTO synthetic_provenance (id, entity_kind, entity_id, seed_namespace, seed_run_id) " \
          "VALUES (:i, 'business', :e, 'pe-dev-seed/v1', 'test')"
    try:
        # the runtime role: no INSERT privilege (migration-only) — and it reads (SELECT policy)
        with pytest.raises(DBAPIError) as exc:
            with app.begin() as c:
                c.execute(text(row), {"i": "a", "e": "x"})
        assert exc.value.orig.pgcode == "42501"
        with app.connect() as c:
            assert c.execute(text("SELECT count(*) FROM synthetic_provenance")).scalar() == 0
        # the migration credential in a database WITHOUT the disposable marker: refused by the database
        stack.cluster.admin(f"COMMENT ON DATABASE {db} IS NULL")
        with pytest.raises(DBAPIError) as exc:
            with mig.begin() as c:
                c.execute(text("SET ROLE commerce_owner"))
                c.execute(text(row), {"i": "b", "e": "y"})
        assert exc.value.orig.pgcode == "42501" and "disposable" in str(exc.value)
        for table, values in (("dev_simulated_sales", "('s', 'no-order', 1, 'KES', 'simulated_paid', 'test')"),):
            with pytest.raises(DBAPIError):
                with mig.begin() as c:
                    c.execute(text("SET ROLE commerce_owner"))
                    c.execute(text(f"INSERT INTO {table} VALUES {values}"))
        # marked disposable: the owner inserts — and can never rewrite or erase it (append-only for every role)
        stack.cluster.admin(f"COMMENT ON DATABASE {db} IS '{S.MARKER}'")
        with mig.begin() as c:
            c.execute(text("SET ROLE commerce_owner"))
            c.execute(text(row), {"i": "c", "e": "z"})
        for stmt in ("UPDATE synthetic_provenance SET seed_run_id = 'x'", "DELETE FROM synthetic_provenance",
                     "TRUNCATE synthetic_provenance"):
            with pytest.raises(DBAPIError) as exc:
                with mig.begin() as c:
                    c.execute(text("SET ROLE commerce_owner"))
                    c.execute(text(stmt))
            assert exc.value.orig.pgcode == "42501", stmt
        assert _n(stack, "SELECT count(*) FROM synthetic_provenance") == 1
    finally:
        app.dispose()
        mig.dispose()


def test_location_source_refusals(stack, cli, tmp_path):
    # not configured: the apply runs, shops stay unmapped (proven elsewhere); --prepare-locations is refused
    r = cli("--prepare-locations", "--profile", "test", py="twin")
    assert r.returncode == 3 and "explicitly configured" in r.stderr, r.stderr
    # a tileset that is not on the allowlist
    fake = tmp_path / "fake-tiles"
    fake.mkdir()
    (fake / "tileset-manifest.json").write_text('{"format": "pe-m6-lod1-tileset/4"}')
    r = cli("--prepare-locations", "--profile", "test", py="twin",
            env=cli.env(PE_DEMO_SEED_LOCATION_SOURCE="m6-tiles", PE_DEMO_SEED_M6_TILESET=str(fake)))
    assert r.returncode == 3 and "allowlist" in r.stderr, r.stderr
    # production, and the test-fixture source at the same time
    for extra, expect in (({"COMMERCE_ENV": "production"}, "production"), ({"TWIN_ENV": "production"}, "production"),
                          ({"PE_DEMO_SEED_TEST_FIXTURE_LOCATIONS": "1"}, "exclude each other")):
        r = cli("--prepare-locations", "--profile", "test", py="twin", env=_geo_env(cli, **extra))
        assert r.returncode == 3 and expect in r.stderr, (extra, r.stderr)
    # configured but the plan was never prepared: every apply phase that needs it is refused, nothing written
    assert cli("--apply", "--phase", "accounts", "--profile", "test", py="weespas",
               env=_geo_env(cli)).returncode == 3
    r = cli("--apply", "--phase", "commerce", "--profile", "test", env=_geo_env(cli))
    assert r.returncode == 3 and "not prepared" in r.stderr, r.stderr
    assert _n(stack, "SELECT count(*) FROM shops") == 0
    assert len(_q(stack, "weespas", "SELECT id FROM users")) == 0


# ----------------------------- the geographic population, end to end -----------------------------

def _wkt_checks(stack, plan, shops):
    """Independent PostGIS check (cluster superuser, read-only use) of every stored shop point."""
    out = []
    for s in plan["shops"]:
        lat, lng = shops[s["g"]]
        b = plan["twin"]["counties"][s["county"]]["boundary_uid"]
        row = _q(stack, "twin", "SELECT ST_IsValid(ST_GeomFromText(:w, 4326)), "
                                "ST_Contains(ST_GeomFromText(:w, 4326), ST_SetSRID(ST_MakePoint(:x, :y), 4326)), "
                                "(SELECT ST_Contains(geom, ST_SetSRID(ST_MakePoint(:x, :y), 4326)) "
                                " FROM admin_boundary_version WHERE boundary_uid = CAST(:b AS uuid))",
                 {"w": s["footprint_wkt"], "x": lng, "y": lat, "b": b})[0]
        out.append(tuple(row))
    return out


def test_geographic_population_through_the_platform(stack, cli, redis_url, tmp_path):
    if not redis_url:
        pytest.fail("PE_SEED_TEST_REDIS_URL is required (the order path checks the Redis denylist)")
    from PE.dev.seed import ids
    from PE.dev.seed.commerce import shop_id
    from PE.dev.seed.config import Targets
    from PE.dev.seed.plan import Layout
    env = _geo_env(cli)
    twin_before = {t: _q(stack, "twin", f"SELECT count(*) FROM {t}")[0][0]
                   for t in ("asset", "identity_admission", "wsp_identity_ledger", "admin_unit")}
    r = cli("--apply", "--profile", "test", "--workers", "2", "--batch-size", "4", env=env, timeout=2400)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-4000:]
    plans = list((cli.state_dir / "locations").glob("plan-*.json"))
    assert len(plans) == 1
    plan = json.loads(plans[0].read_text())
    com, sal, acc = (_manifest(cli.state_dir, p) for p in ("commerce", "sales", "accounts"))
    fin = _manifest(cli.state_dir, "financial")

    # --- the plan: genuine candidates, genuine counties, every point verified, determinism ---
    assert plan["tileset"]["processing_run_id"] == "m4run-315a9a014dfc261d"
    assert set(plan["coverage"]) == {"nairobi", "mombasa", "nakuru"}
    assert all(c["eligible"] > 0 for c in plan["coverage"].values())
    assert plan["weights"] == {c: plan["coverage"][c]["eligible"] for c in plan["coverage"]}
    assert "float32" in plan["derivation_caveat"] and "5 mm" in plan["derivation_caveat"]
    assert len(plan["shops"]) == 6
    assert all(s["candidate_id"].startswith("m4cand:") for s in plan["shops"])
    shared = [s for s in plan["shops"] if s["shared_by"] > 1]
    assert shared, "share_every=2 must place two shops on one candidate"
    pts = {(s["lat"], s["lng"]) for s in plan["shops"]}
    assert len(pts) == 6                                                  # distinct points, also on a shared candidate
    other = tmp_path / "other-state"
    r2 = cli("--prepare-locations", "--profile", "test", py="twin",
             env={**env, "PE_DEMO_SEED_STATE_DIR": str(other)}, timeout=1200)
    assert r2.returncode == 0, r2.stderr[-3000:]
    plan2 = json.loads(next((other / "locations").glob("plan-*.json")).read_text())
    assert plan2["shops"] == plan["shops"] and plan2["coverage"] == plan["coverage"]   # reproducible

    # --- the shops: mapped through the API at exactly the planned point, inside footprint AND county ---
    layout = Layout.build(Targets.from_profile("test"), weights=plan["weights"], county_basis="x",
                          listings_possible=True)
    rows = {r[0]: r for r in _q(stack, "commerce", "SELECT id, location_status, lat, lng, wsp_id, "
                                                   "building_identity_status, location_revision FROM shops")}
    by_g = {}
    for s in plan["shops"]:
        row = rows[shop_id(*layout.shop_of(s["g"]))]
        assert row[1] == "mapped" and (row[2], row[3]) == (s["lat"], s["lng"]), row
        assert row[4] is None and row[5] is None                          # NO wsp_id, no building status
        assert row[6] >= 1                                                # the point arrived as a location change
        by_g[s["g"]] = (row[2], row[3])
    assert all(c == (True, True, True) for c in _wkt_checks(stack, plan, by_g))
    ver = com["notes"]["placement_verification"]
    assert ver["total"]["shops_with_valid_mapped_locations"] == 6
    assert ver["total"]["db_point_outside_footprint"] == 0 and ver["total"]["db_point_outside_county"] == 0
    assert ver["total"]["canonical_wsp_id_created"] == 0
    assert ver["identity_references_created_or_changed"] == {"shop_building_reviews_of_seeded_shops": 0,
                                                             "building_events_of_seeded_shops": 0}
    placements = _q(stack, "commerce", "SELECT shop_id, candidate_id, county_code, label, m4_processing_run_id "
                                       "FROM dev_shop_placements")
    assert len(placements) == 6 and {p[3] for p in placements} == {"simulated_development_placement"}
    assert {p[4] for p in placements} == {"m4run-315a9a014dfc261d"}
    assert _n(stack, "SELECT count(*) FROM shop_building_reviews") == 0
    assert {t: _q(stack, "twin", f"SELECT count(*) FROM {t}")[0][0] for t in twin_before} == twin_before

    # --- listings, orders, fulfilment: through the API ---
    assert _totals(com, "listings")["created"] == 18
    assert _n(stack, "SELECT count(*) FROM listings WHERE catalogue_status = 'published'") == 18
    assert _n(stack, "SELECT count(*) FROM catalogue_events") >= 18            # the publication history
    assert _totals(com, "orders")["created"] == 24, com["reasons"].get("orders")
    assert _n(stack, "SELECT count(*) FROM shop_orders") == 24
    assert _n(stack, "SELECT count(*) FROM shop_order_lines") > 24             # multi-line baskets
    assert _totals(com, "fulfilment")["blocked"] == 0, com["reasons"].get("fulfilment")
    states = dict(_q(stack, "commerce", "SELECT fulfilment_status, count(*) FROM shop_orders GROUP BY 1"))
    assert states.get("collected", 0) >= 8 and len(states) >= 3, states
    assert _n(stack, "SELECT count(*) FROM shop_order_events WHERE to_status = 'collected'") == states["collected"]
    assert _totals(com, "shop_profiles")["created"] == 6
    assert _n(stack, "SELECT count(DISTINCT shop_id) FROM shop_opening_hours") == 6

    # --- simulated sales: isolated from money ---
    assert _totals(sal, "sales")["created"] == 8
    sales = _q(stack, "commerce", "SELECT s.order_id, s.amount_cents, o.total_cents, o.fulfilment_status, s.outcome "
                                  "FROM dev_simulated_sales s JOIN shop_orders o ON o.id = s.order_id")
    assert len(sales) == 8 and all(x[1] == x[2] and x[3] == "collected" and x[4] == "simulated_paid" for x in sales)
    for table in FINANCIAL:
        assert _n(stack, f"SELECT count(*) FROM {table}") == 0, table
    assert sal["notes"]["financial_tables_unchanged"]["unchanged"] is True
    assert fin["notes"]["financial"]["status"] == "BLOCKED"                    # no authority: no real payment

    # --- provenance for every generated entity kind ---
    prov = dict(_q(stack, "commerce", "SELECT entity_kind, count(*) FROM synthetic_provenance GROUP BY 1"))
    assert prov == {"account": 27, "business": 3, "shop": 6, "shop_placement": 6, "listing": 18, "order": 24,
                    "simulated_sale": 8}, prov
    assert _n(stack, "SELECT count(*) FROM synthetic_provenance p WHERE p.entity_kind = 'order' AND NOT EXISTS "
                     "(SELECT 1 FROM shop_orders o WHERE o.id = p.entity_id)") == 0
    assert acc["notes"]["phone_allocator"]["scheme"] == "ndc199-role-block/v1"
    for man in (acc, com, sal, fin):
        assert man["notes"]["tripwire"]["non_loopback_connections_refused"] == 0
        assert man["notes"]["tripwire"]["provider_calls_refused"] == 0

    # --- the simulator: provenance, three counties, retention touches ONLY simulator rows ---
    genuine = "genuine-viewer-session-1"
    sid0 = shop_id(*layout.shop_of(plan["shops"][0]["g"]))
    stack.cluster.admin("INSERT INTO shop_view_events (id, shop_id, viewer_uuid, session_id, viewed_at, "
                        "last_heartbeat_at, source) VALUES ('genuine-row-1', :s, NULL, :sess, now() - interval '2 days', "
                        "now() - interval '2 days', 'storefront_page'), ('sim-prefix-without-provenance', :s, NULL, "
                        "'pe-demo-sim-9999-0', now() - interval '2 days', now() - interval '2 days', 'storefront_page')",
                        stack.dbs["commerce"], {"s": sid0, "sess": genuine})
    r = cli("--simulate-browsing", "--profile", "test", "--duration", "4", "--concurrency", "2", "--rate", "10",
            "--sessions", "2", "--shops", "6", env=env)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout)
    assert out["heartbeats"] > 0 and out["errors"] == 0, out
    assert sum(1 for v in out["heartbeats_by_county"].values() if v) >= 2, out
    sim_rows = _q(stack, "commerce", "SELECT id, session_id FROM shop_view_events WHERE session_id LIKE "
                                     "'pe-demo-sim-%' AND id <> 'sim-prefix-without-provenance'")
    assert 0 < len(sim_rows) <= out["max_rows_bound"]
    prov_ids = {r[0] for r in _q(stack, "commerce", "SELECT entity_id FROM synthetic_provenance "
                                                     "WHERE entity_kind = 'view_event'")}
    assert {r[0] for r in sim_rows} <= prov_ids
    r = cli("--simulator-cleanup", "--profile", "test", "--retain-seconds", "0", env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    assert json.loads(r.stdout)["deleted_simulator_view_rows"] == len(sim_rows)
    left = {r[0] for r in _q(stack, "commerce", "SELECT id FROM shop_view_events")}
    assert left == {"genuine-row-1", "sim-prefix-without-provenance"}           # genuine rows untouched

    # --- rerun: nothing new, everything verified ---
    tables = ("businesses", "shops", "memberships", "listings", "listing_variants", "offers", "shop_orders",
              "shop_order_lines", "shop_order_events", "dev_shop_placements", "dev_simulated_sales",
              "synthetic_provenance", "shop_opening_hours")
    counts = {t: _n(stack, f"SELECT count(*) FROM {t}") for t in tables}
    users = len(_q(stack, "weespas", "SELECT id FROM users"))
    r = cli("--apply", "--profile", "test", "--workers", "2", env=env, timeout=2400)
    assert r.returncode == 0, r.stderr[-3000:]
    com = _manifest(cli.state_dir, "commerce")
    for e in ("businesses", "shops", "shop_locations", "placements", "listings", "orders", "fulfilment",
              "shop_profiles"):
        t = _totals(com, e)
        assert t["created"] == 0 and t["blocked"] == 0 and t["already_present"] > 0, (e, t, com["reasons"].get(e))
    assert _totals(_manifest(cli.state_dir, "sales"), "sales")["already_present"] == 8
    assert {t: _n(stack, f"SELECT count(*) FROM {t}") for t in tables} == counts
    assert len(_q(stack, "weespas", "SELECT id FROM users")) == users
    assert all(ids.is_synthetic_phone(u[0]) for u in _q(stack, "weespas", "SELECT phone FROM users"))


@pytest.mark.parametrize("stack", [S.TEST_MARKER], indirect=True)
def test_commerce_phase_resumes_after_a_kill_without_duplicates(stack, cli, redis_url):
    if not redis_url:
        pytest.fail("PE_SEED_TEST_REDIS_URL is required")
    env = cli.env(PE_DEMO_SEED_TEST_FIXTURE_LOCATIONS="1")
    assert cli("--apply", "--phase", "accounts", "--profile", "test", py="weespas", env=env).returncode == 0
    p = subprocess.Popen([S.python("commerce"), "-m", "PE.dev.seed", "--apply", "--phase", "commerce", "--profile",
                          "test", "--batch-size", "1", "--workers", "2"], env=env, cwd=S.import_root(),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)  # nosec B603
    deadline, man_path = time.monotonic() + 600, None
    while time.monotonic() < deadline:
        found = list(Path(cli.state_dir).glob("*/manifest-commerce.json"))
        if found:
            man_path = found[0]
            try:
                data = json.loads(man_path.read_text())
                if len(data["chunks"].get("commerce:listings", {}).get("done", [])) >= 3:
                    break
            except (ValueError, KeyError):
                pass
        time.sleep(0.05)
    os.killpg(p.pid, signal.SIGKILL)                     # the parent AND its worker processes
    p.wait(timeout=60)
    interrupted = json.loads(man_path.read_text())
    assert interrupted["status"] == "running"
    r = cli("--apply", "--phase", "commerce", "--profile", "test", "--batch-size", "3", "--workers", "2", env=env)
    assert r.returncode == 0, r.stderr[-3000:]
    com = _manifest(cli.state_dir, "commerce")
    assert com["runs"] == 2 and com["status"] == "complete"
    for entity, n in (("businesses", 3), ("shops", 6), ("listings", 18), ("orders", 24)):
        t = _totals(com, entity)
        assert t["created"] + t["already_present"] == n and t["blocked"] == 0, (entity, t, com["reasons"])
    assert _totals(com, "listings")["already_present"] >= 3                    # made before the kill
    for table, n in (("businesses", 3), ("shops", 6), ("listings", 18), ("shop_orders", 24)):
        assert _n(stack, f"SELECT count(*) FROM {table}") == n, table
    assert _n(stack, "SELECT count(*) FROM synthetic_provenance WHERE entity_kind = 'listing'") == 18
    assert _n(stack, "SELECT count(*) FROM dev_shop_placements") == 0          # test-fixture points: no placement


def test_an_assertion_that_expires_mid_request_and_the_corrected_stand_in(stack, cli):
    """Root cause of the two 500s of the first volume run (POST /businesses/{id}/invitations): the seeder's stand-in
    reused an assertion for up to 90 s of its 120 s; a request that outlives its assertion had its post-commit refresh
    refused by pe_auth and then ended in an unhandled 500 (now a 503, Commerce fix). The stand-in now hands out
    assertions with ≥ 105 s left, and an unhandled application exception is reported with its type."""
    r = subprocess.run([S.python("commerce"), str(Path(__file__).with_name("assertion_expiry_check.py"))],
                       env=cli.env(), capture_output=True, text=True, cwd=S.import_root(), timeout=300,
                       check=False)  # nosec B603
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["seeder_authority_min_remaining_s"] >= 100
    assert out["control"]["status"] == 201, out
    exp = out["expired_mid_request"]
    # Commerce (lead fix, 2026-12-16: core/tenancy.py rolls back an aborted transaction, main.py maps an assertion
    # refusal to 503 + Retry-After): an assertion that expires mid-request is refused, never an unhandled 500
    assert exp["status"] == 503, out
    print(json.dumps(out))
