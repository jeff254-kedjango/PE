"""The development seeder: the NDC 199 allocator, the development-data contract, the M6 geographic location source,
the DEVELOPMENT TAP (development building identities issued by the twin for the plan's candidates; seeded shops linked
by the real reference workflow), listings / orders / fulfilment / simulated sales through the platform, the
simulator's retention, concurrency, rerun idempotency and resume after a kill — DISPOSABLE PostgreSQL only
(conftest.py).

The two-tap rule (Owner direction, 2026-12-17) as assertions: in a development database the seeded shops are LINKED —
by the workflow (export → twin → apply), to development identities (twin origin `simulated`, admission evidence class
`artificial_test_fixture`), labelled in ``synthetic_provenance``; under production settings every part of it is
refused; and the genuine identity and financial tables stay untouched (no real-data admission, no financial record).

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


# The geographic population: the test profile with FIVE businesses and ten shops — more businesses than counties, so
# at least one county holds shops of several businesses (pigeonhole) and a multi-business building is planned.
GEO_TARGETS = ("--target", "owners=5", "--target", "businesses=5", "--target", "shops=10", "--target", "managers=10")
GEO = {"businesses": 5, "shops": 10, "accounts": 5 + 10 + 8 + 10, "listings": 18, "orders": 24, "sales": 8}
REAL_ADMISSIONS = ("SELECT count(*) FROM identity_admission a JOIN m4_run r ON r.run_no = a.run_no "
                   "WHERE r.evidence_class <> 'artificial_test_fixture'")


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


def test_share_groups_put_several_shops_and_several_businesses_in_one_building():
    from PE.dev.seed.locations import share_groups
    # the default layout: 5 shops per business; a county's shops in index order; every 10th shop shares
    gs = list(range(60))
    groups = share_groups(gs, 10, lambda g: g // 5)
    assert sorted(g for grp in groups for g in grp) == gs                        # every shop exactly once
    shared = [grp for grp in groups if len(grp) > 1]
    assert len(shared) == 6 and len(groups) == 54
    multi = [grp for grp in shared if len({g // 5 for g in grp}) > 1]
    same = [grp for grp in shared if len({g // 5 for g in grp}) == 1]
    assert len(multi) == 3 and len(same) == 3                                    # both kinds, by construction
    assert share_groups(gs, 10, lambda g: g // 5) == groups                      # deterministic
    # two businesses of two shops each, every 2nd shop shares: the second business joins the first one's building
    small = share_groups([0, 1, 2, 3], 2, lambda g: g // 2)
    assert any(len({g // 2 for g in grp}) > 1 for grp in small), small
    # one business only: sharing falls back to the building of the shop before it
    assert share_groups([0, 1, 2, 3], 2, lambda g: 0) == [[0, 1], [2, 3]]
    assert share_groups([0, 1, 2], 0, lambda g: g) == [[0], [1], [2]]            # sharing off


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
    assert twin_before["asset"] == 0 and twin_before["identity_admission"] == 0
    r = cli("--apply", "--profile", "test", *GEO_TARGETS, "--workers", "2", "--batch-size", "4", env=env, timeout=3000)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-4000:]
    plans = list((cli.state_dir / "locations").glob("plan-*.json"))
    assert len(plans) == 1
    plan = json.loads(plans[0].read_text())
    com, sal, acc = (_manifest(cli.state_dir, p) for p in ("commerce", "sales", "accounts"))
    fin, idn, lnk = (_manifest(cli.state_dir, p) for p in ("financial", "identities", "links"))

    # --- the plan: genuine candidates, genuine counties, every point verified, determinism ---
    assert plan["format"] == "pe-dev-seed-location-plan/2"
    assert plan["tileset"]["processing_run_id"] == "m4run-315a9a014dfc261d"
    assert set(plan["coverage"]) == {"nairobi", "mombasa", "nakuru"}
    assert all(c["eligible"] > 0 for c in plan["coverage"].values())
    assert plan["weights"] == {c: plan["coverage"][c]["eligible"] for c in plan["coverage"]}
    assert "float32" in plan["derivation_caveat"] and "5 mm" in plan["derivation_caveat"]
    assert len(plan["shops"]) == GEO["shops"]
    assert all(s["candidate_id"].startswith("m4cand:") for s in plan["shops"])
    shared = [s for s in plan["shops"] if s["shared_by"] > 1]
    assert shared, "share_every=2 must place several shops on one candidate"
    # by construction: a building that holds shops of SEVERAL businesses, each shop at its own verified point
    assert any(s["businesses_in_building"] > 1 for s in plan["shops"]), [
        (s["g"], s["county"], s["shared_by"], s["businesses_in_building"]) for s in plan["shops"]]
    pts = {(s["lat"], s["lng"]) for s in plan["shops"]}
    assert len(pts) == GEO["shops"]                                       # distinct points, also on a shared candidate
    other = tmp_path / "other-state"
    r2 = cli("--prepare-locations", "--profile", "test", *GEO_TARGETS, py="twin",
             env={**env, "PE_DEMO_SEED_STATE_DIR": str(other)}, timeout=1200)
    assert r2.returncode == 0, r2.stderr[-3000:]
    plan2 = json.loads(next((other / "locations").glob("plan-*.json")).read_text())
    assert plan2["shops"] == plan["shops"] and plan2["coverage"] == plan["coverage"]   # reproducible

    # --- the shops: mapped through the API at exactly the planned point, inside footprint AND county ---
    targets = Targets.from_profile("test", {"owners": 5, "businesses": 5, "shops": 10, "managers": 10})
    layout = Layout.build(targets, weights=plan["weights"], county_basis="x", listings_possible=True)
    rows = {r[0]: r for r in _q(stack, "commerce", "SELECT id, location_status, lat, lng, wsp_id, "
                                                   "building_identity_status, location_revision, business_id "
                                                   "FROM shops")}
    by_g, sid_of = {}, {}
    for s in plan["shops"]:
        sid_of[s["g"]] = shop_id(*layout.shop_of(s["g"]))
        row = rows[sid_of[s["g"]]]
        assert row[1] == "mapped" and (row[2], row[3]) == (s["lat"], s["lng"]), row
        assert row[6] >= 1                                                # the point arrived as a location change
        by_g[s["g"]] = (row[2], row[3])
    assert all(c == (True, True, True) for c in _wkt_checks(stack, plan, by_g))
    # the SAME verified point in the shop row and in its placement row — never a centroid substituted
    placements = {p[0]: p for p in _q(stack, "commerce", "SELECT shop_id, candidate_id, county_code, label, "
                                                         "m4_processing_run_id, lat, lng FROM dev_shop_placements")}
    assert len(placements) == GEO["shops"]
    assert {p[3] for p in placements.values()} == {"simulated_development_placement"}
    assert {p[4] for p in placements.values()} == {"m4run-315a9a014dfc261d"}
    for s in plan["shops"]:
        p, row = placements[sid_of[s["g"]]], rows[sid_of[s["g"]]]
        assert (p[5], p[6]) == (row[2], row[3]) == (s["lat"], s["lng"]) and p[1] == s["candidate_id"]

    # --- THE DEVELOPMENT TAP: identities issued by the twin, shops linked by the reference workflow ---
    candidates = {s["candidate_id"] for s in plan["shops"]}
    n_ident = _totals(idn, "development_identities")
    assert n_ident["created"] == len(candidates) and n_ident["blocked"] == 0, idn["reasons"]
    di = idn["notes"]["development_identities"]
    assert di["evidence_class"] == "artificial_test_fixture" and di["policy_scope"] == "test_fixture"
    assert di["origin_class"] == "simulated" and di["real_data_admissions"] == 0 and di["buildings_not_simulated"] == 0
    assert di["limitation"] == "development identity for an M4 candidate footprint; not a real-data admission"
    assert di["registry_integrity"]["status"] == "PASS"
    # the twin: one simulated, ledger-issued, admitted (non-real class) identity per candidate — and nothing real
    assert _q(stack, "twin", "SELECT count(*), count(*) FILTER (WHERE origin_class = 'simulated' AND status = 'active')"
                             " FROM asset WHERE kind = 'building'")[0] == (len(candidates), len(candidates))
    assert _q(stack, "twin", "SELECT count(*) FROM wsp_identity_ledger")[0][0] == len(candidates)
    assert _q(stack, "twin", REAL_ADMISSIONS)[0][0] == 0                  # no real-data admission row
    assert _q(stack, "twin", "SELECT count(*) FROM m4_run WHERE evidence_class <> 'artificial_test_fixture'")[0][0] == 0
    from PE.dev.seed import safety
    assert _q(stack, "twin", safety.ADMITTED_IDENTITIES_SQL)[0][0] == 0   # no genuine admitted identity appeared
    cand_of = dict(_q(stack, "twin", "SELECT s.wsp_id, x.value ->> 'candidate_id' FROM asset s JOIN "
                                     "attribute_assertion x USING (asset_uid) "
                                     "WHERE x.attribute = 'development_m4_candidate'"))
    assert set(cand_of.values()) == candidates and not any(w.startswith("m4cand") for w in cand_of)
    # the commerce phase itself linked nothing: at its end no shop held a wsp_id or a building status
    assert com["notes"]["buildings"]["building_linked_shops"] == 0
    assert com["notes"]["buildings"]["shops_with_wsp_id"] == 0
    assert com["notes"]["buildings"]["shops_with_building_identity_status"] == 0
    # … the reference workflow did (export → twin → apply): every seeded shop linked to the identity of ITS candidate
    rr = lnk["notes"]["reference_round"]
    assert rr["sent_seeded_references"] == GEO["shops"] and rr["twin"]["counts"] == {"linked": GEO["shops"]}, rr
    assert rr["twin"]["dry_run"] is False and rr["apply"]["status"] == "complete"
    assert rr["apply"]["changed"] == GEO["shops"] and rr["apply"]["counts"] == {"linked": GEO["shops"]}
    assert rr["apply"]["review_required"] == 0 and rr["apply"]["skipped_stale"] == 0
    assert "commerce_references" in rr["references_credential"]
    assert _totals(lnk, "building_links")["created"] == GEO["shops"], lnk["reasons"]
    for s in plan["shops"]:
        row = rows[sid_of[s["g"]]]
        assert row[5] == "linked" and re.fullmatch(r"wsp:building:[0-7][0-9A-HJKMNP-TV-Z]{25}", row[4]), row
        assert cand_of[row[4]] == s["candidate_id"]                       # the building it was placed in
    dl = lnk["notes"]["development_links"]
    assert dl["linked_to_development_identity"] == GEO["shops"] and dl["linked_to_other_identity"] == 0
    assert dl["linked_to_a_development_building_other_than_its_placement"] == 0
    assert dl["buildings_with_several_shops"] >= 1 and dl["buildings_with_several_businesses"] >= 1, dl
    # several shops of several businesses in ONE building — in the database, not only in the plan
    by_building: dict = {}
    for row in rows.values():
        by_building.setdefault(row[4], []).append(row[7])
    assert any(len(v) > 1 and len(set(v)) > 1 for v in by_building.values()), by_building
    # the twin holds the references the workflow opened — unreviewed, by point, one per shop
    xr = _q(stack, "twin", "SELECT match_method, review_state, count(*) FROM asset_xref "
                           "WHERE source_id = 'commerce.shop' AND valid_to IS NULL GROUP BY 1, 2")
    assert xr == [("ws2:point_in_footprint", "unreviewed", GEO["shops"])], xr
    # no reviewer was designated, no review opened, no Owner decision created
    assert _n(stack, "SELECT count(*) FROM shop_building_reviews") == 0
    assert _n(stack, "SELECT count(*) FROM building_reviewer_designations") == 0
    if _q(stack, "commerce", "SELECT to_regclass('public.owner_decisions') IS NOT NULL")[0][0]:
        assert _n(stack, "SELECT count(*) FROM owner_decisions") == 0
    ver = lnk["notes"]["placement_verification"]
    assert ver["total"]["shops_with_valid_mapped_locations"] == GEO["shops"]
    assert ver["total"]["db_point_outside_footprint"] == 0 and ver["total"]["db_point_outside_county"] == 0
    assert ver["total"]["db_shop_point_equals_placement_point"] == GEO["shops"]
    assert ver["total"]["db_shop_point_differs_from_placement_point"] == 0
    assert ver["total"]["shops_linked"] == GEO["shops"]
    assert ver["total"]["linked_to_development_identity_of_its_candidate"] == GEO["shops"]
    assert ver["total"]["linked_to_another_identity"] == 0
    assert ver["total"]["linked_point_inside_identity_geometry"] == GEO["shops"]      # the twin's stored geometry
    assert ver["twin_genuine_admitted_building_identities"] == 0 and ver["twin_admissions_of_real_evidence"] == 0
    assert ver["twin_development_building_identities"] == len(candidates)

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
    assert _totals(com, "shop_profiles")["created"] == GEO["shops"]
    assert _n(stack, "SELECT count(DISTINCT shop_id) FROM shop_opening_hours") == GEO["shops"]
    assert com["notes"]["progress"]["orders"]["status"] == "complete"         # per-step progress and timing
    assert set(com["notes"]["progress"]) == set(com["notes"]["step_seconds"])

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
    assert prov == {"account": GEO["accounts"], "business": GEO["businesses"], "shop": GEO["shops"],
                    "shop_placement": GEO["shops"], "listing": 18, "order": 24, "simulated_sale": 8,
                    "shop_building_link": GEO["shops"]}, prov               # … every link labelled a development link
    assert _n(stack, "SELECT count(*) FROM synthetic_provenance p WHERE p.entity_kind = 'order' AND NOT EXISTS "
                     "(SELECT 1 FROM shop_orders o WHERE o.id = p.entity_id)") == 0
    assert acc["notes"]["phone_allocator"]["scheme"] == "ndc199-role-block/v1"
    for man in (acc, com, sal, fin, idn, lnk):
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
    r = cli("--simulate-browsing", "--profile", "test", *GEO_TARGETS, "--duration", "4", "--concurrency", "2",
            "--rate", "10", "--sessions", "2", "--shops", "10", env=env)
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
    r = cli("--simulator-cleanup", "--profile", "test", *GEO_TARGETS, "--retain-seconds", "0", env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    assert json.loads(r.stdout)["deleted_simulator_view_rows"] == len(sim_rows)
    left = {r[0] for r in _q(stack, "commerce", "SELECT id FROM shop_view_events")}
    assert left == {"genuine-row-1", "sim-prefix-without-provenance"}           # genuine rows untouched

    # --- rerun: nothing new, everything verified — no duplicate identity, link, order or simulated sale ---
    tables = ("businesses", "shops", "memberships", "listings", "listing_variants", "offers", "shop_orders",
              "shop_order_lines", "shop_order_events", "dev_shop_placements", "dev_simulated_sales",
              "synthetic_provenance", "shop_opening_hours")
    twin_tables = ("asset", "identity_admission", "wsp_identity_ledger", "m4_run", "attribute_assertion", "asset_xref")
    counts = {t: _n(stack, f"SELECT count(*) FROM {t}") for t in tables}
    twin_counts = {t: _q(stack, "twin", f"SELECT count(*) FROM {t}")[0][0] for t in twin_tables}
    linked_before = sorted(_q(stack, "commerce", "SELECT id, wsp_id, building_identity_status, "
                                                 "building_identity_checked_at FROM shops"))
    users = len(_q(stack, "weespas", "SELECT id FROM users"))
    r = cli("--apply", "--profile", "test", *GEO_TARGETS, "--workers", "2", env=env, timeout=3000)
    assert r.returncode == 0, r.stderr[-3000:]
    com = _manifest(cli.state_dir, "commerce")
    for e in ("businesses", "shops", "shop_locations", "placements", "listings", "orders", "fulfilment",
              "shop_profiles"):
        t = _totals(com, e)
        assert t["created"] == 0 and t["blocked"] == 0 and t["already_present"] > 0, (e, t, com["reasons"].get(e))
    assert _totals(_manifest(cli.state_dir, "sales"), "sales")["already_present"] == 8
    t = _totals(_manifest(cli.state_dir, "identities"), "development_identities")
    assert t["created"] == 0 and t["already_present"] == len(candidates) and t["blocked"] == 0
    lnk2 = _manifest(cli.state_dir, "links")
    t = _totals(lnk2, "building_links")
    assert t["created"] == 0 and t["already_present"] == GEO["shops"] and t["blocked"] == 0, lnk2["reasons"]
    assert lnk2["notes"]["reference_round"]["twin"]["counts"] == {"already_linked": GEO["shops"]}
    assert lnk2["notes"]["reference_round"]["apply"]["changed"] == 0
    assert {t: _n(stack, f"SELECT count(*) FROM {t}") for t in tables} == counts
    assert {t: _q(stack, "twin", f"SELECT count(*) FROM {t}")[0][0] for t in twin_tables} == twin_counts
    assert sorted(_q(stack, "commerce", "SELECT id, wsp_id, building_identity_status, building_identity_checked_at "
                                        "FROM shops")) == linked_before      # same links, not even re-stamped
    assert len(_q(stack, "weespas", "SELECT id FROM users")) == users
    assert all(ids.is_synthetic_phone(u[0]) for u in _q(stack, "weespas", "SELECT phone FROM users"))
    for table in FINANCIAL:
        assert _n(stack, f"SELECT count(*) FROM {table}") == 0, table

    # --- --status: read-only, what the databases and the manifests show (per entity × county, timing, progress) ---
    r = cli("--status", "--profile", "test", *GEO_TARGETS, env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    out = json.loads(r.stdout)
    assert out["writes"] == 0
    assert out["database"]["commerce"]["synthetic_provenance_by_kind"]["shop_building_link"] == GEO["shops"]
    assert out["database"]["twin"]["development_building_identities"] == len(candidates)
    assert out["database"]["twin"]["admitted_building_identities"] == 0          # genuine identities: still none
    assert {p: v["status"] for p, v in out["phases"].items() if p != "browsing"} == {
        p: "complete" for p in ("accounts", "identities", "commerce", "links", "sales", "financial")}
    assert out["phases"]["commerce"]["progress"]["fulfilment"]["status"] == "complete"
    assert sum(c["already_present"] for c in out["phases"]["links"]["counters"]["building_links"].values()) == GEO["shops"]
    assert {t: _n(stack, f"SELECT count(*) FROM {t}") for t in tables} == counts   # the status wrote nothing


def test_the_production_tap_refuses_the_development_pathway(stack, cli):
    """Production settings: no development identity is issued, no shop reference is resolved, nothing is written —
    whatever the markers and flags say."""
    env = _geo_env(cli)
    tables = {"twin": ("asset", "identity_admission", "wsp_identity_ledger", "m4_run", "identity_policy", "asset_xref"),
              "commerce": ("shops", "synthetic_provenance", "dev_shop_placements")}
    before = {(k, t): _q(stack, k, f"SELECT count(*) FROM {t}")[0][0] for k, ts in tables.items() for t in ts}
    for var in ("TWIN_ENV", "COMMERCE_ENV", "APP_ENV"):
        for phase, py in (("identities", "twin"), ("links", "commerce"), ("all", "commerce")):
            r = cli("--apply", "--phase", phase, "--profile", "test", *GEO_TARGETS, py=py,
                    env={**env, var: "production", "PE_DEMO_SEED_STANDING_DEVELOPMENT": "1"})
            assert r.returncode == 3 and "production" in r.stderr, (var, phase, r.stderr[-800:])
    # development, but without the m6-tiles source no candidate is named: the building phases refuse, invent nothing
    r = cli("--apply", "--phase", "identities", "--profile", "test", py="twin")
    assert r.returncode == 3 and "m6-tiles" in r.stderr, r.stderr[-800:]
    # the twin's own module refuses production too (the seeder is not the only gate)
    code = ("import os, sys\nfrom PE.twin.identity import development as D\n"
            "try:\n    D.refuse_unless_development(os.environ)\nexcept D.Refused as e:\n    print('REFUSED', e); sys.exit(3)\n")
    r = subprocess.run([S.python("twin"), "-c", code], env=S._env(TWIN_ENV="production"), capture_output=True,
                       text=True, cwd=S.import_root(), timeout=120, check=False)  # nosec B603
    assert r.returncode == 3 and "REFUSED" in r.stdout
    assert {(k, t): _q(stack, k, f"SELECT count(*) FROM {t}")[0][0] for k, ts in tables.items() for t in ts} == before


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
