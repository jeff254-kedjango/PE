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

        self.spawn("redis", ["redis-server", "--port", str(PORTS["redis"]), "--bind", "127.0.0.1",
                             "--save", "", "--appendonly", "no"], {}, d)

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

        self.outbox = d / "sms-outbox.jsonl"
        weespas_env = {
            "PYTHONPATH": str(root), "APP_ENV": "test", "SMS_PROVIDER": "test_outbox",
            "SMS_TEST_OUTBOX_PATH": str(self.outbox), "COOKIE_SECURE": "false",
            "DATABASE_URL": f"sqlite:///{d / 'weespas.sqlite3'}",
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
        wlog = self.spawn("weespas", [str(REPO / "weespas/.venv/bin/python"), "-m", "uvicorn",
                                      "PE.weespas.main:app", "--host", "127.0.0.1",
                                      "--port", str(PORTS["weespas"])], weespas_env, d / "wcwd")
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
    return {"token": done.json()["token"], "phone": phone, "password": PASSWORD}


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


def main() -> int:
    stack = Stack()
    try:
        stack.start()
        alice, bob = signup(stack, "alice"), signup(stack, "bob")
        scenario(stack, "phone change", lambda u: change_phone(stack, u), alice, bob)
        scenario(stack, "password change", change_password, alice, bob)
        scenario(stack, "sign out other devices", sign_out_others, alice, bob)
    finally:
        stack.stop()
    failed = [n for n, ok in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
