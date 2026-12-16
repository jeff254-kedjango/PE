"""The development seeder against DISPOSABLE PostgreSQL databases (Weespas, Commerce, twin) — see conftest.py.

Every write-capable assertion runs on clones of templates built the production way (stack.py). A "write trap" (a
statement trigger that raises on any INSERT / UPDATE / DELETE / TRUNCATE of the seeded tables) proves the runs that must
write nothing.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess  # nosec B404
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stack as S

TRAP = "PE-SEED-WRITE-TRAP"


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


def _q(stack, kind, sql):
    return stack.cluster.admin(sql, stack.dbs[kind])


def _ids(stack, kind, table, col="id"):
    return sorted(r[0] for r in _q(stack, kind, f"SELECT {col}::text FROM {table}"))


# ----------------------------- refusals (nothing written) -----------------------------

@pytest.mark.parametrize("var", ["COMMERCE_ENV", "TWIN_ENV", "APP_ENV"])
def test_production_is_refused_before_anything(stack, cli, var):
    S.install_write_trap(stack)
    before = {k: S.table_fingerprint(stack, k) for k in ("weespas", "commerce")}
    for args in (["--apply"], ["--dry-run"]):
        r = cli(*args, env=cli.env(**{var: "production"}))
        assert r.returncode == 3, r.stderr
        assert "production" in r.stderr and TRAP not in r.stderr + r.stdout
    assert {k: S.table_fingerprint(stack, k) for k in ("weespas", "commerce")} == before


@pytest.mark.parametrize("url_fix, expect", [
    (lambda u: u.replace("127.0.0.1", "192.0.2.10"), "not loopback"),          # TEST-NET-1: never routed
    (lambda u: u.replace("@127.0.0.1:", "@db.example.invalid:"), "not loopback"),
    (lambda u: u + "?host=/tmp", "connection overrides"),
    # a standing cluster's port: refused from the URL alone — no connection is ever opened (the database named here
    # does not exist anywhere; the refusal happens before libpq is called)
    (lambda u: "postgresql+psycopg2://pe_seed_nobody@127.0.0.1:5433/pe_seed_never_connected", "standing cluster"),
])
def test_remote_or_unexpected_hosts_are_refused_before_any_write(stack, cli, url_fix, expect):
    S.install_write_trap(stack)
    before = S.table_fingerprint(stack, "commerce")
    env = cli.env()
    env["PE_DEMO_SEED_COMMERCE_DATABASE_URL"] = url_fix(env["PE_DEMO_SEED_COMMERCE_DATABASE_URL"])
    r = cli("--apply", "--phase", "commerce", env=env)
    assert r.returncode == 3, r.stdout + r.stderr
    assert expect in r.stderr
    assert TRAP not in r.stderr + r.stdout
    assert S.table_fingerprint(stack, "commerce") == before


def test_apply_refuses_without_opt_in_marker_or_with_a_privileged_login(stack, cli):
    S.install_write_trap(stack)
    before = {k: S.table_fingerprint(stack, k) for k in ("weespas", "commerce")}
    r = cli("--apply", env=cli.env(allow=False))
    assert r.returncode == 3 and "PE_DEMO_SEED_ALLOW=1" in r.stderr
    stack.cluster.admin(f"COMMENT ON DATABASE {stack.dbs['commerce']} IS NULL")
    r = cli("--apply")
    assert r.returncode == 3 and "disposable marker" in r.stderr
    stack.cluster.admin(f"COMMENT ON DATABASE {stack.dbs['commerce']} IS '{S.MARKER}'")
    env = cli.env()
    env["PE_DEMO_SEED_WEESPAS_DATABASE_URL"] = stack.cluster.url(stack.dbs["weespas"])     # the superuser
    r = cli("--apply", env=env)
    assert r.returncode == 3 and "SUPERUSER" in r.stderr
    assert TRAP not in r.stderr + r.stdout
    assert {k: S.table_fingerprint(stack, k) for k in ("weespas", "commerce")} == before


def test_dry_run_writes_nothing(stack, cli):
    S.install_write_trap(stack)
    before = {k: S.table_fingerprint(stack, k) for k in ("weespas", "commerce")}
    r = cli("--dry-run", "--profile", "default")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["writes"] == 0 and out["apply_permitted"] is True
    assert out["facts"]["twin"]["admitted_building_identities"] == 0
    assert out["buildings"]["building_linked_shops_planned"] == 0
    # the NDC 199 allocator: every role's default target fits its block (the former 3 000-number cap is gone)
    assert out["accounts_planned"] == {"owner": 1000, "manager": 5000, "staff": 10000, "customer": 20000}
    assert "listings" in out["plan"]["reasons"] and "unmapped" in out["plan"]["reasons"]["listings"][0]
    assert out["location_source"]["kind"] is None                  # nothing configured: shops would stay unmapped
    assert out["tripwire"]["non_loopback_connections_refused"] == 0
    assert TRAP not in r.stderr
    assert {k: S.table_fingerprint(stack, k) for k in ("weespas", "commerce")} == before
    # the dry run of a weespas-venv interpreter is equally read-only
    r = cli("--dry-run", "--profile", "test", py="weespas")
    assert r.returncode == 0, r.stderr
    assert {k: S.table_fingerprint(stack, k) for k in ("weespas", "commerce")} == before


# ----------------------------- the population -----------------------------

def test_apply_creates_the_population_through_the_platform(stack, cli):
    r = cli("--apply", "--profile", "test", "--batch-size", "4")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    acc = _manifest(cli.state_dir, "accounts")
    com = _manifest(cli.state_dir, "commerce")
    fin = _manifest(cli.state_dir, "financial")
    for entity, n in (("owners", 3), ("managers", 6), ("staff", 8), ("customers", 10)):
        assert _totals(acc, entity)["created"] == n
    assert _totals(com, "businesses")["created"] == 3
    assert _totals(com, "shops")["created"] == 6
    assert _totals(com, "manager_memberships")["created"] == 6
    assert _totals(com, "staff_memberships")["created"] == 8
    # no authorised location source: listings blocked, orders skipped, sales skipped — all with reasons
    assert _totals(com, "listings")["blocked"] == 18 and _totals(com, "listings")["created"] == 0
    assert _totals(com, "orders")["skipped"] == 24
    assert fin["notes"]["financial"]["status"] == "SKIPPED"
    assert com["notes"]["buildings"]["building_linked_shops"] == 0
    assert com["notes"]["buildings"]["unlinked_shops"] == 6
    for man in (acc, com, fin):
        assert man["notes"]["tripwire"]["non_loopback_connections_refused"] == 0
        assert man["notes"]["tripwire"]["provider_calls_refused"] == 0
    # the database agrees
    assert len(_ids(stack, "weespas", "users")) == 27
    assert _q(stack, "commerce", "SELECT count(*) FROM businesses")[0][0] == 3
    assert _q(stack, "commerce", "SELECT count(*) FROM shops")[0][0] == 6
    assert _q(stack, "commerce", "SELECT count(*) FROM listings")[0][0] == 0
    assert _q(stack, "commerce", "SELECT count(*) FROM shop_view_events")[0][0] == 0      # simulator off


def test_governance_follows_od29_od30(stack, cli):
    keys_before = _q(stack, "commerce", "SELECT count(*) FROM pe_auth.issuer_key")[0][0]
    assert cli("--apply", "--profile", "test", "--batch-size", "5").returncode == 0
    owners = dict(_q(stack, "commerce", "SELECT id, owner_user_uuid FROM businesses"))
    rows = _q(stack, "commerce", "SELECT business_id, shop_id, user_uuid, role, duty_profile, granted_by "
                                 "FROM memberships WHERE revoked_at IS NULL")
    managers = {(r[0], r[1]): r[2] for r in rows if r[3] == "manager"}
    staff = [r for r in rows if r[3] == "staff"]
    assert len(managers) == 6 and len(staff) == 8
    for (bid, sid), uid in managers.items():
        assert sid is not None                                    # one Manager per shop location
        assert [r for r in rows if r[2] == uid][0][5] == owners[bid]          # appointed by the Owner only
    approved = {"sales_assistant", "cashier", "stock_assistant", "catalogue_assistant", "customer_assistant",
                "fulfilment_assistant"}
    for bid, sid, uid, role, duty, granted_by in staff:
        assert duty in approved and sid is not None
        assert granted_by == managers[(bid, sid)]                 # the Manager of THAT shop invited the Staff
    # nothing granted outside the platform: no new key, Owner decision, approval or delegation
    assert _q(stack, "commerce", "SELECT count(*) FROM pe_auth.issuer_key")[0][0] == keys_before
    for table in ("owner_decisions", "permission_approvals", "financial_delegations"):
        if _q(stack, "commerce", f"SELECT to_regclass('public.{table}') IS NOT NULL")[0][0]:
            assert _q(stack, "commerce", f"SELECT count(*) FROM {table}")[0][0] == 0, table


def test_identities_are_distinct_and_no_geography_is_invented(stack, cli):
    from PE.dev.seed import ids
    twin_before = {t: _q(stack, "twin", f"SELECT count(*) FROM {t}")[0][0]
                   for t in ("asset", "identity_admission", "wsp_identity_ledger", "admin_unit")}
    assert cli("--apply", "--profile", "test").returncode == 0
    bids = set(_ids(stack, "commerce", "businesses"))
    sids = set(_ids(stack, "commerce", "shops"))
    uids = set(_ids(stack, "weespas", "users"))
    assert bids and sids and not (bids & sids) and not (bids & uids) and not (sids & uids)
    shops = _q(stack, "commerce", "SELECT wsp_id, building_identity_status, location_status, lat, lng, geog IS NULL "
                                  "FROM shops")
    assert all(s[0] is None and s[1] is None and s[2] == "unmapped" and s[3] is None and s[4] is None and s[5]
               for s in shops)
    assert {t: _q(stack, "twin", f"SELECT count(*) FROM {t}")[0][0] for t in twin_before} == twin_before
    users = _q(stack, "weespas", "SELECT email, phone, name FROM users")
    assert all(u[0].endswith("@example.invalid") and u[2].endswith("(demo)") for u in users)
    # NDC 199 (CA Kenya numbering plan, May 2025: internal network-testing resource), one number per account
    assert all(ids.is_synthetic_phone(u[1]) and u[1].startswith("+254199") and len(u[1]) == 13 for u in users)
    assert len({u[1] for u in users}) == len(users)


def test_determinism_two_stacks_same_ids(templates, tmp_path, redis_url):
    from conftest import Cli
    seen = []
    for n in range(2):
        st = S.clone(templates, f"det{n}{os.getpid()}")
        try:
            c = Cli(st, tmp_path / f"s{n}", redis_url)
            assert c("--apply", "--profile", "test", "--batch-size", "3").returncode == 0
            seen.append({t: _ids(st, k, t) for k, t in (("weespas", "users"), ("commerce", "businesses"),
                                                         ("commerce", "shops"), ("commerce", "memberships"),
                                                         ("commerce", "membership_invitations"))})
        finally:
            S.drop(st)
    assert seen[0] == seen[1]
    assert all(seen[0].values())


def test_rerun_creates_no_duplicates_and_changes_nothing(stack, cli):
    assert cli("--apply", "--profile", "test").returncode == 0
    fp = {k: S.table_fingerprint(stack, k) for k in ("weespas",)}
    counts = {t: _q(stack, "commerce", f"SELECT count(*) FROM {t}")[0][0]
              for t in ("businesses", "shops", "memberships", "membership_invitations", "sellers")}
    r = cli("--apply", "--profile", "test")
    assert r.returncode == 0, r.stderr[-2000:]
    com = _manifest(cli.state_dir, "commerce")
    acc = _manifest(cli.state_dir, "accounts")
    assert _totals(acc, "owners")["already_present"] == 3 and _totals(acc, "owners")["created"] == 0
    for e in ("businesses", "shops", "manager_memberships", "staff_memberships"):
        assert _totals(com, e)["created"] == 0 and _totals(com, e)["already_present"] > 0, e
    assert {k: S.table_fingerprint(stack, k) for k in ("weespas",)} == fp
    assert {t: _q(stack, "commerce", f"SELECT count(*) FROM {t}")[0][0] for t in counts} == counts


def test_existing_accounts_are_never_touched_and_collisions_are_refused(stack, cli):
    from PE.dev.seed import ids
    # a real-looking (non-demo) account holding the telephone of owner #0, and the demo id of owner #1 holding a
    # different e-mail: both are collisions — those synthetic accounts are blocked, the rows never change
    stack.cluster.admin(
        "INSERT INTO users (id, name, email, phone, hashed_password, role, is_active, auth_epoch, notify_inquiries_sms, "
        "notify_inquiries_email, notify_digest_email, notify_push) VALUES "
        f"('pre-existing-1', 'Existing Person', 'someone@example.invalid', '{ids.phone('owner', 0)}', '!', 'user', true, 0, false, false, false, false), "
        f"('{ids.account_id('owner', 1)}', 'Squatter', 'other@example.invalid', '+254700002999', '!', 'user', true, 0, false, false, false, false)",
        stack.dbs["weespas"])
    before = _q(stack, "weespas", "SELECT * FROM users ORDER BY id")
    r = cli("--apply", "--profile", "test")
    assert r.returncode == 0, r.stderr[-2000:]
    acc = _manifest(cli.state_dir, "accounts")
    assert _totals(acc, "owners")["blocked"] == 2 and _totals(acc, "owners")["created"] == 1
    assert any("collision" in k for k in acc["reasons"]["owners"])
    after = {r[0]: r for r in _q(stack, "weespas", "SELECT * FROM users ORDER BY id")}
    for row in before:
        assert after[row[0]] == row                               # unchanged, column for column
    com = _manifest(cli.state_dir, "commerce")
    assert _totals(com, "businesses")["created"] == 1 and _totals(com, "businesses")["skipped"] == 2


def test_interrupted_run_resumes_without_duplicates(stack, cli):
    env = cli.env()
    p = subprocess.Popen([S.python("weespas"), "-m", "PE.dev.seed", "--apply", "--phase", "accounts", "--profile",
                          "test", "--batch-size", "1"], env=env, cwd=S.import_root(),
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # nosec B603
    deadline = time.monotonic() + 120
    man_path = None
    while time.monotonic() < deadline:
        found = list(Path(cli.state_dir).glob("*/manifest-accounts.json"))
        if found:
            man_path = found[0]
            try:
                data = json.loads(man_path.read_text())
                if len(data["chunks"].get("accounts:manager", {}).get("done", [])) >= 2:
                    break
            except (ValueError, KeyError):
                pass
        time.sleep(0.05)
    p.send_signal(signal.SIGKILL)
    p.wait(timeout=30)
    interrupted = json.loads(man_path.read_text())
    assert interrupted["status"] == "running"                     # it really was cut short
    r = cli("--apply", "--profile", "test", "--batch-size", "1")
    assert r.returncode == 0, r.stderr[-2000:]
    acc = _manifest(cli.state_dir, "accounts")
    assert acc["runs"] == 2 and acc["status"] == "complete"
    for entity, n in (("owners", 3), ("managers", 6), ("staff", 8), ("customers", 10)):
        t = _totals(acc, entity)
        assert t["created"] + t["already_present"] == n and t["blocked"] == 0, (entity, t)
    assert _totals(acc, "owners")["already_present"] == 3          # created before the interruption
    assert len(_ids(stack, "weespas", "users")) == 27
    assert _q(stack, "weespas", "SELECT count(DISTINCT email) FROM users")[0][0] == 27


def test_synthetic_credentials_work_through_the_real_login(stack, cli):
    assert cli("--apply", "--phase", "accounts", "--profile", "test", py="weespas").returncode == 0
    env = cli.env()
    env["DATABASE_URL"] = stack.url("weespas")
    r = subprocess.run([S.python("weespas"), str(Path(__file__).with_name("login_check.py")), "owner", "0", "2"],
                       env=env, capture_output=True, text=True, cwd=S.import_root(), timeout=300)  # nosec B603
    assert r.returncode == 0, r.stderr[-3000:]
    lines = [json.loads(x) for x in r.stdout.splitlines()]
    results = [x for x in lines if "role" in x]
    assert len(results) == 2
    for x in results:
        assert x["ok"] and x["has_token"] and x["sub_matches"] and x["wrong_password_refused"], x
        # the NDC 199 number signs in through the real phone + password path, unchanged by the real validator
        assert x["phone_ok"] and x["phone_sub_matches"] and x["phone_normalised"].startswith("+254199"), x
    assert lines[-1]["tripwire"]["non_loopback_connections_refused"] == 0


# ----------------------------- listings, orders, sales (test-fixture locations only) -----------------------------

def _authority(stack):
    """Put a SYNTHETIC financial authority in force in THIS disposable database (commerce/tests harness pattern)."""
    os.environ.setdefault("DATABASE_URL", "sqlite://")
    from PE.commerce.core import financial_authority as fa
    from PE.commerce.tests import owner_decision_support as ODS
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    owner = ODS.TestOwner("seed")
    eng = create_engine(stack.cluster.url(stack.dbs["commerce"]))
    with eng.begin() as c:
        owner.register(c, "commerce_migrator")
    eng.dispose()
    doc = {"note": "TEST-ONLY synthetic financial authority (dev/seed tests) — not policy",
           "manager": {k: "allowed" for k in sorted(fa.MANAGER_KEYS)}, "delegable": sorted(fa.PAYMENT_ACTIONS)}
    rec_engine = ODS.owner_engine(make_url(stack.url("commerce")), "commerce_migrator", "commerce_owner")
    try:
        ODS.pg_recorder(rec_engine, owner)("financial_authority", ODS.text_of(doc))
    finally:
        rec_engine.dispose()


@pytest.mark.parametrize("stack", [S.TEST_MARKER], indirect=True)
def test_orders_and_the_financial_gate(stack, cli, redis_url):
    if not redis_url:
        pytest.fail("PE_SEED_TEST_REDIS_URL is required (the order path checks the Redis denylist)")
    env = cli.env(PE_DEMO_SEED_TEST_FIXTURE_LOCATIONS="1")
    r = cli("--apply", "--profile", "test", "--batch-size", "6", env=env)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    com = _manifest(cli.state_dir, "commerce")
    fin = _manifest(cli.state_dir, "financial")
    assert _totals(com, "listings")["created"] == 18
    assert _totals(com, "orders")["created"] == 24
    # no Owner-approved authority: BLOCKED with the exact reason, nothing financial written
    assert fin["notes"]["financial"]["status"] == "BLOCKED"
    assert "financial_authority.current returned None" in fin["notes"]["financial"]["reason"]
    assert _totals(fin, "sales")["blocked"] == 8 and _totals(fin, "sales")["created"] == 0
    for table in ("financial_records", "shop_receipts", "receipts"):
        if _q(stack, "commerce", f"SELECT to_regclass('public.{table}') IS NOT NULL")[0][0]:
            assert _q(stack, "commerce", f"SELECT count(*) FROM {table}")[0][0] == 0, table
    # the test-only synthetic authority (disposable database): the protected workflow completes the sales
    _authority(stack)
    r = cli("--apply", "--phase", "financial", "--profile", "test", "--batch-size", "6", env=env)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    fin = _manifest(cli.state_dir, "financial")
    assert fin["notes"]["financial"]["status"] == "RAN", fin["notes"]
    assert _totals(fin, "sales")["created"] == 8, fin["reasons"]
    assert fin["notes"]["financial"]["receipts_seen"] == 8
    assert fin["notes"]["financial"]["commission_not_assessed"] == 8
    # a rerun replays (deterministic Idempotency-Key) — no second payment
    r = cli("--apply", "--phase", "financial", "--profile", "test", "--batch-size", "6", env=env)
    assert r.returncode == 0
    fin = _manifest(cli.state_dir, "financial")
    assert _totals(fin, "sales")["created"] == 0 and _totals(fin, "sales")["already_present"] == 8, fin["reasons"]
    # a rerun of the whole commerce phase: nothing new
    r = cli("--apply", "--phase", "commerce", "--profile", "test", env=env)
    com = _manifest(cli.state_dir, "commerce")
    assert _totals(com, "orders")["created"] == 0 and _totals(com, "orders")["already_present"] == 24
    assert _totals(com, "listings")["already_present"] == 18


def test_test_fixture_locations_are_refused_on_an_ordinary_target(stack, cli):
    env = cli.env(PE_DEMO_SEED_TEST_FIXTURE_LOCATIONS="1")
    assert cli("--apply", "--phase", "accounts", "--profile", "test", env=env, py="weespas").returncode == 0
    r = cli("--apply", "--phase", "commerce", "--profile", "test", env=env)
    assert r.returncode == 3 and "test-fixture" in r.stderr
    assert _q(stack, "commerce", "SELECT count(*) FROM shops")[0][0] == 0


# ----------------------------- network / providers / simulator -----------------------------

def test_network_guard_refuses_non_loopback():
    import socket

    from PE.dev.seed import safety
    safety.install_network_guard()
    s = socket.socket()
    s.settimeout(0.2)
    with pytest.raises(ConnectionRefusedError):
        s.connect(("192.0.2.10", 80))
    s.close()
    with pytest.raises(OSError):
        socket.getaddrinfo("example.com", 443)
    assert safety.TRIPWIRE.network_refused >= 2


def test_simulator_is_off_unless_explicitly_started(stack, cli):
    assert cli("--apply", "--profile", "test").returncode == 0
    assert _q(stack, "commerce", "SELECT count(*) FROM shop_view_events")[0][0] == 0
    r = cli("--simulate-browsing", "--profile", "test", "--duration", "2", env=cli.env(allow=False))
    assert r.returncode == 3
    assert _q(stack, "commerce", "SELECT count(*) FROM shop_view_events")[0][0] == 0
    r = cli("--simulate-browsing", "--profile", "test", "--duration", "3", "--concurrency", "2", "--rate", "10",
            "--sessions", "2")
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout)
    assert out["heartbeats"] > 0 and out["errors"] == 0, out
    rows = _q(stack, "commerce", "SELECT session_id, viewer_uuid FROM shop_view_events")
    assert 0 < len(rows) <= out["max_rows_bound"]
    assert all(r[0].startswith("pe-demo-sim-") for r in rows)
