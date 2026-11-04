#!/usr/bin/env python3
"""End-to-end: a Weespas revocation ends InSAR and commerce tokens ALREADY handed out.

Starts a THROWAWAY stack on private ports — nothing here touches a developer's database,
Redis or SMS provider:

  * redis-server        one instance, shared by all three services (the epoch store)
  * Postgres + PostGIS  disposable cluster for commerce (initdb, removed afterwards)
  * weespas  (uvicorn)  SQLite file, APP_ENV=test, codes delivered to a test outbox file
  * commerce (uvicorn)  COMMERCE_AUTH_EPOCH_REDIS_URL → the shared Redis
  * InSAR    (uvicorn)  INSAR_AUTH_EPOCH_REDIS_URL   → the shared Redis, demo.duckdb

and then, through the real HTTP APIs only, for each downstream service and for each
revocation path (phone change, password change, sign out other devices):

  1. sign up → Weespas access token
  2. mint the downstream token (GET /commerce/session-token, /insar/session-token)
  3. the downstream token works on a PROTECTED downstream endpoint
       commerce: GET /api/v1/me/saves      InSAR: GET /aois
  4. revoke (phone change / password change / sign-out-others)
  5. the SAME downstream token on the SAME endpoint → 401 immediately
  6. a new downstream token minted with the fresh Weespas token works
  7. a second user's tokens are unaffected throughout

Usage (from the repo root; needs each service's .venv, redis-server, initdb with PostGIS,
the dev RSA keypair in dev/keys and InSAR-Final-main/backend/data/demo.duckdb):

    weespas/.venv/bin/python dev/e2e/downstream_revocation_e2e.py
    weespas/.venv/bin/python dev/e2e/downstream_revocation_e2e.py --baseline

`--baseline` starts commerce and InSAR WITHOUT the epoch store (their pre-revocation
behaviour: offline signature + scope + exp only) to show the vulnerability — the
"rejected immediately" checks are then expected to FAIL.

Exit 0 when every check passes; non-zero otherwise.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[2]
BASELINE = "--baseline" in sys.argv
PORTS = {"redis": 16595, "pg": 15955, "weespas": 18950, "commerce": 18953, "insar": 18952}
KEYS = REPO / "dev" / "keys"
PASSWORD = "correct-horse-battery-1"

checks: list[tuple[str, bool]] = []


def redis_lib():
    import redis
    return redis


def store_db():
    return redis_lib().Redis(port=PORTS["redis"], db=5, decode_responses=True)


def wait_store_verified(timeout: float = 30.0) -> bool:
    """Until Weespas' worker has verified the shared store (health endpoint 200)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{PORTS['weespas']}/health/revocation", timeout=5).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    return False


def never_accepted(tokens: list[tuple[str, str]], seconds: float = 3.0) -> tuple[bool, set]:
    """Poll commerce + InSAR with these (commerce, InSAR) token pairs for a while: True iff no
    request was ever answered 200. Also returns every status seen."""
    seen: set = set()
    deadline = time.time() + seconds
    while time.time() < deadline:
        for pair in tokens:
            seen.update(downstream(*pair))
        time.sleep(0.1)
    return 200 not in seen, seen


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, ok))
    print(f"  {'✓' if ok else '✗'} {name}{'' if ok else '  — ' + detail}")


def wait_http(url: str, label: str, log: Path, tries: int = 120) -> None:
    for _ in range(tries):
        try:
            if httpx.get(url, timeout=2).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    sys.stderr.write(f"{label} did not come up at {url}\n{log.read_text()[-3000:]}\n")
    raise SystemExit(2)


class Stack:
    def __init__(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="pe-revoke-e2e-"))
        self.procs: list[subprocess.Popen] = []
        self.pg_ctl = None

    def spawn(self, name: str, argv: list[str], env: dict, cwd: Path) -> Path:
        log = self.dir / f"{name}.log"
        self.procs.append(subprocess.Popen(argv, env={**os.environ, **env}, cwd=cwd,
                                           stdout=log.open("w"), stderr=subprocess.STDOUT))
        return log

    def start(self) -> None:
        d = self.dir
        root = d / "root"
        root.mkdir()
        (root / "PE").symlink_to(REPO)          # the code imports PE.weespas / PE.commerce
        redis_url = f"redis://127.0.0.1:{PORTS['redis']}"

        self.redis_argv = ["redis-server", "--port", str(PORTS["redis"]), "--bind", "127.0.0.1",
                           "--save", "", "--appendonly", "no", "--dir", str(d), "--dbfilename", "dump.rdb"]
        self.spawn("redis", self.redis_argv, {}, d)
        self.redis_proc = self.procs[-1]

        pgbin = Path(sorted(Path("/usr/lib/postgresql").glob("*/bin"))[-1])
        self.pg_ctl = pgbin / "pg_ctl"
        subprocess.run([pgbin / "initdb", "-D", d / "pg", "-U", "e2e", "--auth=trust",
                        "-E", "UTF8", "--locale=C"], check=True, capture_output=True)
        (d / "pgsock").mkdir()
        subprocess.run([self.pg_ctl, "-D", d / "pg", "-w", "-l", d / "pg.log", "-o",
                        f"-p {PORTS['pg']} -c listen_addresses=127.0.0.1 -k {d / 'pgsock'} -c fsync=off",
                        "start"], check=True, capture_output=True)
        subprocess.run([pgbin / "createdb", "-h", "127.0.0.1", "-p", str(PORTS["pg"]), "-U", "e2e",
                        "commerce"], check=True)
        subprocess.run([pgbin / "createdb", "-h", "127.0.0.1", "-p", str(PORTS["pg"]), "-U", "e2e",
                        "weespas"], check=True)

        self.outbox = d / "sms-outbox.jsonl"
        weespas_env = {
            "PYTHONPATH": str(root), "APP_ENV": "test", "SMS_PROVIDER": "test_outbox",
            "SMS_TEST_OUTBOX_PATH": str(self.outbox), "COOKIE_SECURE": "false",
            # Weespas on real PostgreSQL too (row locks / SKIP LOCKED of the revocation outbox).
            "DATABASE_URL": f"postgresql+psycopg2://e2e@127.0.0.1:{PORTS['pg']}/weespas",
            # The in-process propagation worker, fast for the run; a short checkpoint so a
            # stale-snapshot restore is observable within the run.
            "REVOCATION_WORKER_ENABLED": "true", "REVOCATION_WORKER_INTERVAL_S": "0.5",
            "AUTH_STORE_CHECKPOINT_TTL_S": "4",
            "SECRET_KEY": secrets.token_urlsafe(48),
            "REDIS_URL": f"{redis_url}/0", "AUTH_EPOCH_REDIS_URL": f"{redis_url}/5",
            "CELERY_BROKER_URL": f"{redis_url}/1", "CELERY_RESULT_BACKEND": f"{redis_url}/1",
            "INSAR_JWT_PRIVATE_KEY_PATH": str(KEYS / "insar_jwt_private.pem"),
            "INSAR_JWT_PUBLIC_KEY_PATH": str(KEYS / "insar_jwt_public.pem"),
            "OTP_SEND_COOLDOWN_S": "1",
        }
        (d / "wcwd").mkdir()
        subprocess.run([REPO / "weespas/.venv/bin/python", "-c",
                        "import PE.weespas.main; from PE.weespas.core.database import create_tables; create_tables()"],
                       env={**os.environ, **weespas_env}, cwd=d / "wcwd", check=True, capture_output=True)
        self.weespas_spec = ([str(REPO / "weespas/.venv/bin/python"), "-m", "uvicorn",
                              "PE.weespas.main:app", "--host", "127.0.0.1",
                              "--port", str(PORTS["weespas"])], weespas_env, d / "wcwd")
        wlog = self.spawn("weespas", *self.weespas_spec)
        self.weespas_proc = self.procs[-1]
        self.redis_url = redis_url
        (d / "ccwd").mkdir()
        clog = self.spawn("commerce", [str(REPO / "commerce/.venv/bin/python"), "-m", "uvicorn",
                                       "PE.commerce.main:app", "--host", "127.0.0.1",
                                       "--port", str(PORTS["commerce"])], {
            "PYTHONPATH": str(root), "COMMERCE_ENV": "development",
            "DATABASE_URL": f"postgresql+psycopg2://e2e@127.0.0.1:{PORTS['pg']}/commerce",
            "COMMERCE_JWT_PUBLIC_KEY_PATH": str(KEYS / "insar_jwt_public.pem"),
            "REDIS_URL": f"{redis_url}/3",
            "COMMERCE_AUTH_EPOCH_REDIS_URL": "" if BASELINE else f"{redis_url}/5",
        }, d / "ccwd")
        backend = REPO / "InSAR-Final-main/backend"
        ilog = self.spawn("insar", [str(backend / ".venv/bin/python"), "-m", "uvicorn", "app.main:app",
                                    "--host", "127.0.0.1", "--port", str(PORTS["insar"])], {
            "INSAR_ENV": "development",
            "INSAR_JWT_PUBLIC_KEY_PATH": str(KEYS / "insar_jwt_public.pem"),
            "INSAR_AUTH_EPOCH_REDIS_URL": "" if BASELINE else f"{redis_url}/5", "REDIS_URL": "",
        }, backend)
        wait_http(f"http://127.0.0.1:{PORTS['weespas']}/health", "weespas", wlog)
        wait_http(f"http://127.0.0.1:{PORTS['commerce']}/health", "commerce", clog)
        wait_http(f"http://127.0.0.1:{PORTS['insar']}/health", "insar", ilog, tries=240)

    def kill_redis(self) -> None:
        """Hard stop (SIGKILL): nothing is saved; with --save "" a restart comes back EMPTY."""
        self.redis_proc.kill()
        self.redis_proc.wait(timeout=10)
        self.procs.remove(self.redis_proc)

    def start_redis(self, from_snapshot: str | None = None) -> None:
        (self.dir / "dump.rdb").unlink(missing_ok=True)
        if from_snapshot:
            shutil.copy(self.dir / from_snapshot, self.dir / "dump.rdb")
        self.spawn("redis-restarted", self.redis_argv, {}, self.dir)
        self.redis_proc = self.procs[-1]
        for _ in range(100):
            try:
                if redis_lib().Redis(port=PORTS["redis"]).ping():
                    return
            except Exception:
                time.sleep(0.05)
        raise RuntimeError("redis did not come back")

    def snapshot_redis(self, name: str) -> None:
        r = redis_lib().Redis(port=PORTS["redis"])
        r.save()
        shutil.copy(self.dir / "dump.rdb", self.dir / name)

    def restart_weespas(self) -> None:
        """Stop the Weespas API and start it again on the same database and Redis."""
        self.weespas_proc.send_signal(signal.SIGTERM)
        self.weespas_proc.wait(timeout=15)
        self.procs.remove(self.weespas_proc)
        log = self.spawn("weespas-restarted", *self.weespas_spec)
        self.weespas_proc = self.procs[-1]
        wait_http(f"http://127.0.0.1:{PORTS['weespas']}/health", "weespas (restarted)", log)

    def stop(self) -> None:
        for p in self.procs:
            p.send_signal(signal.SIGTERM)
        for p in self.procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        if self.pg_ctl and (self.dir / "pg").exists():
            subprocess.run([self.pg_ctl, "-D", self.dir / "pg", "-m", "immediate", "stop"],
                           capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)


# ----------------------------------------------------------------------------------------

W = f"http://127.0.0.1:{PORTS['weespas']}/api/v1"
C = f"http://127.0.0.1:{PORTS['commerce']}/api/v1"
I = f"http://127.0.0.1:{PORTS['insar']}"


def bearer(t: str) -> dict:
    return {"Authorization": f"Bearer {t}"}


def code_for(stack: Stack, phone: str, seen: int) -> str:
    for _ in range(100):
        rows = [json.loads(l) for l in stack.outbox.read_text().splitlines() if l.strip()] \
            if stack.outbox.exists() else []
        hits = [r for r in rows if r.get("to") == phone]
        if len(hits) > seen:
            return hits[-1]["code"]
        time.sleep(0.1)
    raise AssertionError(f"no code for {phone}")


def codes_to(stack: Stack, phone: str) -> int:
    if not stack.outbox.exists():
        return 0
    return sum(1 for l in stack.outbox.read_text().splitlines() if l.strip() and json.loads(l).get("to") == phone)


def new_phone() -> str:
    return "+2547" + "".join(secrets.choice("0123456789") for _ in range(8))


def signup(stack: Stack, tag: str) -> dict:
    phone = new_phone()
    email = f"{tag}-{secrets.token_hex(4)}@revoke-e2e.example"
    r = httpx.post(f"{W}/auth/register", json={"name": f"E2E {tag}", "email": email,
                                               "phone": phone, "password": PASSWORD})
    assert r.status_code == 202, r.text
    done = httpx.post(f"{W}/auth/register/verify", json={
        "registration_id": r.json()["registration_id"], "otp": code_for(stack, phone, 0)})
    assert done.status_code == 201, done.text
    return {"token": done.json()["token"], "phone": phone, "password": PASSWORD, "email": email}


def mint(weespas_token: str) -> tuple[str, str]:
    c = httpx.get(f"{W}/commerce/session-token", headers=bearer(weespas_token))
    i = httpx.get(f"{W}/insar/session-token", headers=bearer(weespas_token))
    assert c.status_code == 200 and i.status_code == 200, (c.text, i.text)
    return c.json()["token"], i.json()["token"]


def downstream(commerce_tok: str, insar_tok: str) -> tuple[int, int]:
    return (httpx.get(f"{C}/me/saves", headers=bearer(commerce_tok)).status_code,
            httpx.get(f"{I}/aois", headers=bearer(insar_tok)).status_code)


def change_phone(stack: Stack, user: dict) -> str:
    target = new_phone()
    seen = codes_to(stack, target)
    r = httpx.post(f"{W}/me/phone/start-change", headers=bearer(user["token"]),
                   json={"new_phone": target, "current_password": user["password"]})
    assert r.status_code == 200, r.text
    ok = httpx.post(f"{W}/me/phone/confirm", headers=bearer(user["token"]),
                    json={"otp": code_for(stack, target, seen)})
    assert ok.status_code == 200, ok.text
    user["phone"] = target
    return ok.json()["token"]


def change_password(user: dict) -> str:
    new_pw = "another-horse-battery-" + secrets.token_hex(2)
    r = httpx.post(f"{W}/auth/change-password", headers=bearer(user["token"]),
                   json={"old_password": user["password"], "new_password": new_pw})
    assert r.status_code == 200, r.text
    user["password"] = new_pw
    return r.json()["token"]


def sign_out_others(user: dict) -> str:
    r = httpx.delete(f"{W}/me/sessions", headers=bearer(user["token"]))
    assert r.status_code == 200, r.text
    return r.json()["token"]


def scenario(stack: Stack, label: str, revoke, alice: dict, bob: dict) -> None:
    print(f"\n[{label}]")
    a_c, a_i = mint(alice["token"])
    b_c, b_i = mint(bob["token"])
    check("alice: commerce + InSAR tokens work before revocation", downstream(a_c, a_i) == (200, 200),
          str(downstream(a_c, a_i)))
    check("bob:   commerce + InSAR tokens work before revocation", downstream(b_c, b_i) == (200, 200))

    alice["token"] = revoke(alice)

    after = downstream(a_c, a_i)
    check("alice: the SAME commerce token is rejected immediately (401)", after[0] == 401, str(after))
    check("alice: the SAME InSAR token is rejected immediately (401)", after[1] == 401, str(after))
    again = downstream(a_c, a_i)
    check("alice: replaying them again is still rejected", again == (401, 401), str(again))

    n_c, n_i = mint(alice["token"])
    check("alice: fresh downstream tokens (from the fresh Weespas token) work",
          downstream(n_c, n_i) == (200, 200), str(downstream(n_c, n_i)))
    check("bob:   unaffected — his downstream tokens still work", downstream(b_c, b_i) == (200, 200),
          str(downstream(b_c, b_i)))
    check("bob:   unaffected — his Weespas session still works",
          httpx.get(f"{W}/auth/me", headers=bearer(bob["token"])).status_code == 200)


def sign_in(user: dict, agent: str) -> str:
    r = httpx.post(f"{W}/auth/login", json={"email": user["email"], "password": user["password"]},
                   headers={"User-Agent": agent})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def sid_of(token: str) -> str:
    import base64
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["sid"]


def me(token: str) -> int:
    return httpx.get(f"{W}/auth/me", headers=bearer(token)).status_code


def per_device_scenario(stack: Stack, carol: dict, bob: dict) -> None:
    """Devices A, B, C of one account; B is signed out from A. No account-wide revocation."""
    import concurrent.futures
    import redis as redis_lib
    print("\n[per-device sign-out]")
    a = carol["token"]
    b, c = sign_in(carol, "device-B"), sign_in(carol, "device-C")
    check("three independent sessions (distinct sid)", len({sid_of(t) for t in (a, b, c)}) == 3)
    tokens = {k: mint(t) for k, t in (("a", a), ("b", b), ("c", c))}
    check("all three devices reach commerce + InSAR",
          all(downstream(*tokens[k]) == (200, 200) for k in "abc"))
    store = redis_lib.Redis.from_url(f"{stack.redis_url}/5", decode_responses=True)
    epoch_key = f"pe:auth_epoch:{json.loads(__import__('base64').urlsafe_b64decode(a.split('.')[1] + '==').decode())['sub']}"
    epoch_before = store.get(epoch_key)

    # Mints for B racing B's sign-out (real concurrency, real HTTP).
    def mint_b():
        # 16 concurrent requests on a single SQLite-backed worker: allow for queueing. A mint
        # that times out handed the client no token, so it counts as "nothing minted".
        try:
            r = httpx.get(f"{W}/commerce/session-token", headers=bearer(b), timeout=30)
        except httpx.TimeoutException:
            return None
        return r.json()["token"] if r.status_code == 200 else None
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        racers = [pool.submit(mint_b) for _ in range(16)]
        t0 = time.monotonic()
        rv = httpx.delete(f"{W}/me/sessions/{sid_of(b)}", headers=bearer(a), timeout=60)
        print(f"    (sign-out answered in {time.monotonic() - t0:.1f}s under 16 concurrent mints)")
        raced = [f.result() for f in racers]
    check("B signed out from A (200, propagation complete)",
          rv.status_code == 200 and rv.json().get("propagation") == "complete", f"{rv.status_code} {rv.text[:100]}")
    check("B: Weespas token refused", me(b) == 401)
    after = downstream(*tokens["b"])
    check("B: its EXISTING commerce token refused by commerce", after[0] == 401, str(after))
    check("B: its EXISTING InSAR token refused by InSAR", after[1] == 401, str(after))
    check("B: /insar/verify refuses its InSAR token",
          httpx.get(f"{W}/insar/verify", headers=bearer(tokens["b"][1])).status_code == 401)
    check("B: cannot mint new commerce / InSAR tokens",
          httpx.get(f"{W}/commerce/session-token", headers=bearer(b)).status_code == 401
          and httpx.get(f"{W}/insar/session-token", headers=bearer(b)).status_code == 401)
    live = [t for t in raced if t and httpx.get(f"{C}/me/saves", headers=bearer(t)).status_code != 401]
    check(f"B: none of the {sum(1 for t in raced if t)} tokens minted in the race works", not live)
    check("A and C: Weespas + their own downstream tokens still work",
          me(a) == 200 and me(c) == 200
          and downstream(*tokens["a"]) == (200, 200) and downstream(*tokens["c"]) == (200, 200))
    check("account epoch unchanged by a per-device sign-out", store.get(epoch_key) == epoch_before)
    check("another account unaffected", me(bob["token"]) == 200)
    again = httpx.delete(f"{W}/me/sessions/{sid_of(b)}", headers=bearer(a))
    check("repeating the sign-out is safe (200 complete again)",
          again.status_code == 200 and again.json().get("propagation") == "complete")

    # Restart Weespas, then lose the whole shared store.
    stack.restart_weespas()
    check("after a Weespas restart: B still refused, A still works", me(b) == 401 and me(a) == 200)
    store.flushdb()
    ok, seen = never_accepted([tokens["b"]])
    check("store lost: B's tokens are never accepted while the store is rebuilt "
          "(503 until verified, then 401)", ok and seen <= {401, 503}, str(seen))
    check("store lost: B still cannot mint",
          httpx.get(f"{W}/commerce/session-token", headers=bearer(b)).status_code == 401)
    check("store lost: the worker rebuilds and verifies it", wait_store_verified())
    check("store rebuilt: B's old downstream tokens refused (401)", downstream(*tokens["b"]) == (401, 401),
          str(downstream(*tokens["b"])))
    healed = mint(a)
    check("store rebuilt: A re-mints and works again (self-healing)", downstream(*healed) == (200, 200))
    carol["token"] = a


def infrastructure_scenario(stack: Stack, dave: dict, bob: dict) -> None:
    """The store dies mid-revocation, comes back empty, and is later restored from a STALE
    snapshot that still says "active" for a since-revoked device."""
    print("\n[infrastructure failures: store killed, restarted empty, restored stale]")
    a = dave["token"]
    b, c = sign_in(dave, "device-B"), sign_in(dave, "device-C")
    toks = {k: mint(t) for k, t in (("a", a), ("b", b), ("c", c))}
    check("all devices work before the outage", all(downstream(*toks[k]) == (200, 200) for k in "abc"))

    stack.kill_redis()
    t0 = time.monotonic()
    rv = httpx.delete(f"{W}/me/sessions/{sid_of(b)}", headers=bearer(a), timeout=30)
    took = time.monotonic() - t0
    check("store down: sign-out of B answers 202 PENDING (not done, not an error)",
          rv.status_code == 202 and rv.json().get("propagation") == "pending", f"{rv.status_code} {rv.text[:120]}")
    check(f"store down: the request answered promptly ({took:.1f}s)", took < 8)
    check("store down: Weespas refuses B at once (database)", me(b) == 401)
    check("store down: A's and B's downstream tokens fail CLOSED (503), never 200",
          downstream(*toks["a"]) == (503, 503) and downstream(*toks["b"]) == (503, 503),
          f"{downstream(*toks['a'])} {downstream(*toks['b'])}")
    h = httpx.get(f"http://127.0.0.1:{PORTS['weespas']}/health/revocation", timeout=10)
    check("store down: /health/revocation is 503 and names the problem",
          h.status_code == 503 and "store unreachable" in h.json().get("problems", []), h.text[:200])
    st = httpx.get(f"{W}/me/sessions/{sid_of(b)}/revocation", headers=bearer(a))
    check("store down: B's sign-out status stays 'pending'", st.status_code == 202)

    stack.start_redis()                                   # back — EMPTY
    ok, seen = never_accepted([toks["a"], toks["b"]])
    check("store back (empty): no token of B, nor of A (its marker was lost), is ever accepted "
          "while the store is rebuilt", ok, str(seen))
    check("store back: worker drains the backlog and rebuilds the store", wait_store_verified())
    st = httpx.get(f"{W}/me/sessions/{sid_of(b)}/revocation", headers=bearer(a))
    check("store back: B's sign-out now 'complete'", st.status_code == 200 and st.json()["propagation"] == "complete")
    check("store back: B's tokens refused by commerce + InSAR", downstream(*toks["b"]) == (401, 401))
    fresh_a, fresh_c = mint(a), mint(c)
    check("store back: A and C re-mint and work", downstream(*fresh_a) == (200, 200) and downstream(*fresh_c) == (200, 200))

    # Stale snapshot: taken while C is active; then C is revoked (complete); then restored.
    stack.snapshot_redis("stale.rdb")
    rc = httpx.delete(f"{W}/me/sessions/{sid_of(c)}", headers=bearer(a))
    check("C signed out: 200 complete", rc.status_code == 200 and rc.json()["propagation"] == "complete")
    check("C: its tokens refused", downstream(*fresh_c) == (401, 401))
    time.sleep(5)                                         # the snapshot's checkpoint ages out
    stack.kill_redis()
    stack.start_redis(from_snapshot="stale.rdb")
    marker = store_db().get(f"pe:auth_session:{sid_of(c)}")
    print(f"    (C's marker right after the restore: {marker!r} — 'active' = the stale snapshot, "
          f"'revoked' = the worker already repaired it)")
    ok, seen = never_accepted([fresh_c])
    check("stale restore: C's tokens are never accepted while / after the store is repaired", ok, str(seen))
    check("stale restore: the worker detects the regression and rebuilds", wait_store_verified())
    check("stale restore: C refused (401) by commerce + InSAR after recovery",
          downstream(*fresh_c) == (401, 401), str(downstream(*fresh_c)))
    check("stale restore: A works again after a re-mint", downstream(*mint(a)) == (200, 200))
    check("another account unaffected throughout", me(bob["token"]) == 200)


def main() -> int:
    stack = Stack()
    try:
        stack.start()
        if not wait_store_verified(60):
            raise SystemExit("the shared store was never verified by Weespas' worker")
        alice, bob = signup(stack, "alice"), signup(stack, "bob")
        scenario(stack, "phone change", lambda u: change_phone(stack, u), alice, bob)
        scenario(stack, "password change", change_password, alice, bob)
        scenario(stack, "sign out other devices", sign_out_others, alice, bob)
        per_device_scenario(stack, signup(stack, "carol"), bob)
        infrastructure_scenario(stack, signup(stack, "dave"), bob)
    finally:
        stack.stop()
    failed = [n for n, ok in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
