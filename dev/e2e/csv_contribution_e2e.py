#!/usr/bin/env python3
"""End-to-end, M7: the Weespas professional CSV data contribution (twin API `POST /v1/contributions`) over REAL
processes and HTTP — docs/insar-city-digital-twin/16-m7-csv-data-contribution.md.

A THROWAWAY stack on private ports (nothing here touches a developer database, Redis or provider):

  * PostgreSQL (initdb)   two databases: `twin` (PostGIS; provisioned with the production role model and migrated
                          exactly as production — ops/db + twin/migrate), `weespas`
  * redis-server          Weespas' OTP / rate-limit store
  * Weespas  (uvicorn)    APP_ENV=test (codes to a test outbox); the SESSION AUTHORITY of the twin API: it answers
                          every introspection and signs the database assertion (AUTHORITY_DB_ASSERTION_KEY_PATH)
  * twin API (python -m PE.twin.api)   read credential twin_api, reviewer credential twin_reviewer, CONTRIBUTION
                          credential twin_contributor (TWIN_CONTRIBUTION_DATABASE_URL); introspects at the REAL Weespas
                          with its own caller secret — no test authority
  * the contribution worker (python -m PE.twin.contributions process --watch) on twin_worker
  * an RS256 key pair generated for the run (Weespas signs; the twin verifies) and a database-assertion key pair
    generated for the run (its public half registered in the twin database, as an operator registers the real one)

EVERYTHING IS SYNTHETIC: the accounts are created for the run through the Weespas HTTP API; the twin holds the
artificial M4 fixture of twin/tests/operations_support.py; the CSV files are the engineering fixtures of
twin/tests/fixtures/contributions/ and label files generated from the artificial run. The designations written to
`twin_operator_designation` (capability data_contribution, with the migration credential) stand in for the Owner's
decision IN THIS THROWAWAY STACK ONLY — every row says so. Nothing here is a production designation, account, key or
policy choice, and no figure is accuracy evidence.

What is checked (each a counted check; fewer than MIN_CHECKS fails the run):
  who may contribute     no token 401; an ordinary user, staff and an administrator 403 (a role confers nothing); an
                         account the Owner designated but the application did not grant 403; an account the application
                         granted but the Owner did NOT designate is refused BY THE DATABASE (403) and nothing is stored;
                         a designation makes it work and a withdrawal ends it
  accepted               a valid match-label file and a valid field-observation file, each registered as SYNTHETIC
                         (simulated), attributed in the database to the subject Weespas verified, filed by
                         twin_contributor and judged by twin_worker
  idempotency            the same bytes again is the same submission (200, replay); changed bytes are a new immutable
                         version and the earlier one is untouched
  not accepted           quarantined and rejected inputs (bad values, a spreadsheet named .csv, not UTF-8, a wrong
                         checksum, a reference the registry cannot honour, a self-declared independent reference) —
                         each with reasons, none of them in any operational table
  ownership              a contributor reads their own submissions; another contributor's submission is the same 404
                         as one that does not exist
  least privilege        no credential of the API reads the original bytes back; the contribution credential reads
                         only the rows of the verified session (twin 0022); the worker recovers a file byte for byte

Usage (from the repository root; twin and weespas virtualenvs; PostgreSQL 14 + PostGIS; redis-server):

    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
    .ci-work/venvs/twin/bin/python dev/e2e/csv_contribution_e2e.py --out EVIDENCE_DIR

WEESPAS_PYTHON overrides the Weespas interpreter (default .ci-work/venvs/weespas/bin/python).
--out (outside the repository) receives csv-contribution-e2e.json (every check, PASS / FAIL) and the service logs.
Exit 0 when every check passes, 1 otherwise, 2 when the stack could not be started.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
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
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import text

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "dev" / "m5"))

from PE.ops.db import assertions as A  # noqa: E402
from PE.ops.db import privileges as P  # noqa: E402
from PE.twin import schema_check  # noqa: E402
from PE.twin.contributions import contract as CT  # noqa: E402
from PE.twin.tests import conftest as C  # noqa: E402
from PE.twin.tests import inventory_fixture as F  # noqa: E402
from PE.twin.tests.contribution_support import (fixture, label_csv, label_declaration, labels_from,  # noqa: E402
                                                observation_declaration, pairs)
from PE.twin.tests.identity_support import build_m4_run  # noqa: E402
from PE.twin.tests.operations_support import Ops, install_policies, ws1_extra  # noqa: E402

SCOPE = "insar_telemetry"                       # the twin API accepts the token of the twin web client (= InSAR client)
MIN_CHECKS = 62                                 # a run that made fewer checks skipped something: it fails (raise when adding checks)
KID = "csv-e2e-authority"
PASSWORD = f"Csv-{secrets.token_urlsafe(12)}-9a"      # generated for the run: no credential, not even a test one, is written in this file
DESIGNATED_BY = "csv-e2e TEST FIXTURE (synthetic account; stands in for the Owner in a throwaway stack)"
OPERATIONAL = ("contribution_dataset_version", "dataset_generation", "publication_event", "active_publication", "processing_run",
               "processing_input", "provenance", "match_label_set", "match_label", "observation", "field_observation_detail",
               "observation_review", "simulation_run", "match_evaluation", "match_calibration")
FILED = ("contribution_submission", "contribution_original", "contribution_result")
checks: list[dict] = []


def check(name: str, ok: bool, detail="") -> bool:
    checks.append({"check": name, "result": "PASS" if ok else "FAIL", **({"detail": str(detail)[:800]} if not ok else {})})
    print(f"  {'✓' if ok else '✗'} {name}{'' if ok else '  — ' + str(detail)[:400]}", flush=True)
    return ok


def venv_python(service: str) -> str:
    return os.environ.get(f"{service.upper()}_PYTHON") or str(REPO / ".ci-work" / "venvs" / service / "bin" / "python")


def interpreters() -> dict:
    out = {"twin": sys.version.split()[0]}
    try:
        out["weespas"] = subprocess.run([venv_python("weespas"), "-c", "import sys; print(sys.version.split()[0])"],
                                        capture_output=True, text=True, timeout=30).stdout.strip()
    except OSError as exc:
        out["weespas"] = f"unavailable ({type(exc).__name__})"
    return out


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def claims(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ---- the stack -------------------------------------------------------------------------------------------------------
class Stack:
    def __init__(self, out: Path):
        self.out = out
        self.dir = Path(tempfile.mkdtemp(prefix="pe-csv-e2e-"))
        self.root = self.dir / "root"
        self.root.mkdir()
        (self.root / "PE").symlink_to(REPO)
        self.procs: dict[str, subprocess.Popen] = {}
        self.cluster = C.Cluster(superuser="e2e")
        self.cluster_started = False
        self.ports = {k: C.free_port() for k in ("redis", "weespas", "twin")}
        self.urls = {"weespas": f"http://127.0.0.1:{self.ports['weespas']}", "twin": f"http://127.0.0.1:{self.ports['twin']}"}
        self.secrets = {k: secrets.token_urlsafe(32) for k in ("commerce", "insar", "twin")}
        self.outbox = self.dir / "sms-outbox.jsonl"

    def spawn(self, name: str, argv, env: dict, cwd: Path) -> None:
        log = (self.dir / f"{name}.log").open("a")
        self.procs[name] = subprocess.Popen([str(a) for a in argv], env={**os.environ, **env}, cwd=cwd, stdout=log,
                                            stderr=subprocess.STDOUT)

    def stop_service(self, name: str) -> None:
        p = self.procs.pop(name)
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(timeout=10)

    def alive(self, name: str) -> bool:
        return name in self.procs and self.procs[name].poll() is None

    def log(self, name: str) -> str:
        f = self.dir / f"{name}.log"
        return f.read_text(errors="replace") if f.exists() else ""

    def wait(self, name: str, url: str, tries: int = 240) -> None:
        for _ in range(tries):
            if self.procs[name].poll() is not None:
                break
            try:
                if httpx.get(url, timeout=2).status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        raise SystemExit(f"{name} did not come up at {url}:\n{self.log(name)[-3000:]}")

    def keys(self) -> None:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.private_key = self.dir / "jwt-private.pem"
        self.public_key = self.dir / "jwt-public.pem"
        self.private_key.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                       serialization.NoEncryption()))
        os.chmod(self.private_key, 0o600)
        self.public_key.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                                  serialization.PublicFormat.SubjectPublicKeyInfo))
        # The session authority's DATABASE-assertion key (ops/db/assertions.py): its private half for the Weespas
        # process, its public half registered in the twin database (build_twin). The signer object is kept for ONE
        # purpose: the direct-SQL check of what the contribution credential reads under a verified session.
        self.signer, self.authority_public_pem = A.generate_signer(KID, A.ISSUER_AUTHORITY)
        self.authority_key = self.dir / "authority-db-assertion.pem"
        self.authority_key.write_text(self.signer.private_pem)
        os.chmod(self.authority_key, 0o600)

    def start(self) -> None:
        self.keys()
        self.cluster.start()
        self.cluster_started = True
        self.cluster.admin('CREATE DATABASE "weespas"')
        self.spawn("redis", ["redis-server", "--port", self.ports["redis"], "--bind", "127.0.0.1", "--save", "",
                             "--appendonly", "no", "--dir", self.dir], {}, self.dir)
        redis_url = f"redis://127.0.0.1:{self.ports['redis']}"
        self.wenv = {
            "PYTHONPATH": str(self.root), "APP_ENV": "test", "SMS_PROVIDER": "test_outbox",
            "SMS_TEST_OUTBOX_PATH": str(self.outbox), "COOKIE_SECURE": "false",
            "DATABASE_URL": self.cluster.url("weespas"), "SECRET_KEY": secrets.token_urlsafe(48),
            "REDIS_URL": f"{redis_url}/0", "AUTH_EPOCH_REDIS_URL": f"{redis_url}/5",
            "CELERY_BROKER_URL": f"{redis_url}/1", "CELERY_RESULT_BACKEND": f"{redis_url}/1",
            "INSAR_JWT_PRIVATE_KEY_PATH": str(self.private_key), "INSAR_JWT_PUBLIC_KEY_PATH": str(self.public_key),
            "OTP_SEND_COOLDOWN_S": "1",
            "COMMERCE_INTROSPECTION_SECRET": self.secrets["commerce"], "INSAR_INTROSPECTION_SECRET": self.secrets["insar"],
            "TWIN_INTROSPECTION_SECRET": self.secrets["twin"],
            "AUTHORITY_DB_ASSERTION_KEY_PATH": str(self.authority_key), "AUTHORITY_DB_ASSERTION_KID": KID,
        }
        wcwd = self.dir / "wcwd"
        wcwd.mkdir()
        subprocess.run([venv_python("weespas"), "-c",
                        "import PE.weespas.main; from PE.weespas.core.database import create_tables; create_tables()"],
                       env={**os.environ, **self.wenv}, cwd=wcwd, check=True, capture_output=True)
        self.spawn("weespas", [venv_python("weespas"), "-m", "uvicorn", "PE.weespas.main:app", "--host", "127.0.0.1",
                               "--port", self.ports["weespas"]], self.wenv, wcwd)
        self.wait("weespas", f"{self.urls['weespas']}/health")

    def twin_env(self, db) -> dict:
        return {"PYTHONPATH": str(self.root), "TWIN_ENV": "development", "TWIN_STATEMENT_TIMEOUT_MS": "30000"}

    def start_twin_api(self, db, contributor_subjects) -> None:
        env = {**self.twin_env(db),
               "TWIN_DATABASE_URL": db.url(db.model.readonly[0]), "TWIN_REVIEW_DATABASE_URL": db.url(db.model.submitter_roles[0]),
               "TWIN_CONTRIBUTION_DATABASE_URL": db.url("twin_contributor"),
               "TWIN_CONTRIBUTOR_SUBJECTS": ",".join(contributor_subjects),
               # the stack's own bounds: this run files more than the default 10 submissions a minute per contributor,
               # and waits for the worker (a separate process) rather than answering 202
               "TWIN_API_CONTRIBUTIONS_PER_MINUTE": "500", "TWIN_API_DECISION_WAIT_S": "45",
               "TWIN_JWT_PUBLIC_KEY_PATH": str(self.public_key), "TWIN_JWT_SCOPE": SCOPE,
               "TWIN_WEESPAS_URL": self.urls["weespas"], "TWIN_WEESPAS_INTROSPECTION_SECRET": self.secrets["twin"]}
        env.pop("DATABASE_URL", None)
        self.spawn("twin", [sys.executable, "-m", "PE.twin.api", "--port", self.ports["twin"]], env, self.dir)
        self.wait("twin", f"{self.urls['twin']}/readyz")

    def worker_env(self, db) -> dict:
        env = {**os.environ, **self.twin_env(db), "TWIN_DATABASE_URL": db.url(db.model.readwrite[0])}
        env.pop("DATABASE_URL", None)
        return env

    def start_worker(self, db) -> None:
        """The real worker process: `python -m PE.twin.contributions process --watch`, as twin_worker."""
        log = (self.dir / "contribution-worker.log").open("a")
        self.procs["contribution-worker"] = subprocess.Popen(
            [sys.executable, "-m", "PE.twin.contributions", "process", "--watch", "--poll-s", "0.2"],
            env=self.worker_env(db), cwd=self.dir, stdout=log, stderr=subprocess.STDOUT)
        time.sleep(3)                                           # (it has no port: a start-up refusal exits within this)
        if not self.alive("contribution-worker"):
            raise SystemExit(f"the contribution worker did not start:\n{self.log('contribution-worker')[-3000:]}")

    def worker_cli(self, db, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "PE.twin.contributions", *args], env=self.worker_env(db), cwd=self.dir,
                              capture_output=True, text=True, timeout=120)

    def stop(self) -> None:
        for name in list(self.procs):
            try:
                self.stop_service(name)
            except Exception:                                    # noqa: BLE001 — best effort at teardown
                pass
        for f in self.dir.glob("*.log"):
            shutil.copy(f, self.out / f.name)
        if self.cluster_started:
            self.cluster.stop()
        else:
            shutil.rmtree(self.cluster.dir, ignore_errors=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    def weespas_sql(self, code: str) -> str:
        """A test-environment seed step in the Weespas interpreter (roles: no API grants them)."""
        r = subprocess.run([venv_python("weespas"), "-c", code], env={**os.environ, **self.wenv}, cwd=self.dir,
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise SystemExit(f"weespas seed failed: {r.stderr[-2000:]}")
        return r.stdout.strip()


# ---- accounts (through the real Weespas HTTP API) --------------------------------------------------------------------
def code_for(stack: Stack, phone: str) -> str:
    for _ in range(100):
        rows = [json.loads(line) for line in stack.outbox.read_text().splitlines() if line.strip()] if stack.outbox.exists() else []
        hits = [r for r in rows if r.get("to") == phone]
        if hits:
            return hits[-1]["code"]
        time.sleep(0.1)
    raise SystemExit(f"no code for {phone}")


def signup(stack: Stack, tag: str) -> dict:
    w = f"{stack.urls['weespas']}/api/v1"
    phone = "+2547" + "".join(secrets.choice("0123456789") for _ in range(8))
    email = f"{tag}-{secrets.token_hex(4)}@csv-e2e.example"
    r = httpx.post(f"{w}/auth/register", json={"name": f"CSV {tag}", "email": email, "phone": phone, "password": PASSWORD}, timeout=30)
    assert r.status_code == 202, r.text
    done = httpx.post(f"{w}/auth/register/verify", json={"registration_id": r.json()["registration_id"], "otp": code_for(stack, phone)},
                      timeout=30)
    assert done.status_code == 201, done.text
    token = done.json()["token"]
    return {"tag": tag, "token": token, "sub": claims(token)["sub"], "email": email}


def login(stack: Stack, user: dict) -> str:
    """A fresh Weespas session by password (the login route of the real API) — used once, to show that a session
    obtained by LOGIN (not only by registration) carries the same verified subject."""
    r = httpx.post(f"{stack.urls['weespas']}/api/v1/auth/login", json={"email": user["email"], "password": PASSWORD}, timeout=30)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def telemetry(stack: Stack, user: dict, token: str | None = None) -> str:
    r = httpx.get(f"{stack.urls['weespas']}/api/v1/insar/session-token", headers=bearer(token or user["token"]), timeout=30)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def grant_role(stack: Stack, user: dict, role: str) -> None:
    stack.weespas_sql(f"""
from PE.weespas.core.database import SessionLocal
from PE.weespas.models.user import User, UserRole, UserRoleRow
db = SessionLocal()
u = db.query(User).filter(User.id == {user['sub']!r}).one()
u.role = UserRole({role!r})
db.query(UserRoleRow).filter(UserRoleRow.user_id == u.id).delete()
db.add(UserRoleRow(user_id=u.id, role={role!r}))
db.commit()
""")


# ---- the twin --------------------------------------------------------------------------------------------------------
def build_twin(stack: Stack, work: Path):
    """A twin database as production makes one (role model, migrations, the authority's public key registered as an
    operator registers it), holding the SYNTHETIC M4 run the label files refer to and one admitted synthetic building."""
    info = F.build_raw(work / "raw", ws1_extra())
    run_a, _, _ = build_m4_run(work, raw=work / "raw", info=info)
    runs = {"a": run_a, "manifest_a": json.loads((Path(run_a) / "run-manifest.json").read_text())}
    C.provision(stack.cluster, "twin")
    db = C.TwinDB(stack.cluster, "twin", P.TWIN)
    su = db.superuser()
    try:
        with su.begin() as c:
            prof = A.PROFILES["twin-session"]
            A.register_key(c, kid=KID, issuer=prof["issuer"], audience=prof["audience"], public_pem=stack.authority_public_pem,
                           purposes=prof["purposes"], presenters=list(prof["presenters"]))
    finally:
        su.dispose()
    db.migrate()
    ops = Ops(db, runs)
    ops.import_run("a")
    install_policies(db)
    building = ops.admit(ops.candidate("FAR"))
    return db, ops, building.wsp_id


def designate(db, subject: str, action: str = "designate") -> None:
    """The migration credential records a designation (twin_operator_designation is migration-only) — standing in for
    the Owner's decision, in this throwaway stack only."""
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("INSERT INTO twin_operator_designation (subject, capability, action, designated_by, approval_reference) "
                           "VALUES (:s, 'data_contribution', :a, :by, 'TEST-ONLY (csv-e2e)')"),
                      {"s": subject, "a": action, "by": DESIGNATED_BY})
    finally:
        eng.dispose()


def rows(db, sql: str, **kw) -> list:
    eng = db.superuser()
    try:
        with eng.connect() as c:
            return [tuple(r) for r in c.execute(text(sql), kw)]
    finally:
        eng.dispose()


def counts(db, tables=FILED + OPERATIONAL) -> dict:
    eng = db.superuser()
    try:
        with eng.connect() as c:
            return {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in tables}  # nosec B608: literal table names above
    finally:
        eng.dispose()


def delta(before: dict, after: dict) -> dict:
    return {k: after[k] - before[k] for k in after if after[k] != before[k]}


def digest(db, table: str, where: str = "true", **kw) -> tuple:
    return rows(db, f"SELECT count(*), md5(coalesce(string_agg(md5(x::text), '' ORDER BY md5(x::text)), '')) FROM {table} x WHERE {where}",  # nosec B608
                **kw)[0]


def denied(db, role: str, sql: str, assertion: str | None = None) -> bool:
    """True when `role` is refused `sql` by PostgreSQL (permission denied) — direct SQL on the real credential."""
    eng = db.engine(role)
    try:
        with eng.connect() as c:
            if assertion:
                A.establish(c, assertion, A.AUD_TWIN)
            c.execute(text(sql)).fetchall()
        return False
    except Exception as exc:                                     # noqa: BLE001
        return "permission denied" in str(exc)
    finally:
        eng.dispose()


def as_role(db, role: str, sql: str, assertion: str | None = None) -> list:
    eng = db.engine(role)
    try:
        with eng.connect() as c:
            if assertion:
                A.establish(c, assertion, A.AUD_TWIN)
            out = [tuple(r) for r in c.execute(text(sql))]
            c.rollback()
            return out
    finally:
        eng.dispose()


# ---- the scenario ----------------------------------------------------------------------------------------------------
def run(stack: Stack, work: Path) -> dict:
    T = stack.urls["twin"]
    print("[csv-e2e] twin: the production role model, migrations, the synthetic M4 run", flush=True)
    db, ops, building = build_twin(stack, work)

    print("[csv-e2e] accounts through the real Weespas HTTP API", flush=True)
    eng_, surveyor, plain, staff, admin, granted_only, designated_only = (
        signup(stack, t) for t in ("engineer", "surveyor", "user", "staff", "admin", "granted-only", "designated-only"))
    grant_role(stack, staff, "staff")
    grant_role(stack, admin, "admin")
    # The application grant (TWIN_CONTRIBUTOR_SUBJECTS) and the Owner's designation in the database are two gates:
    #   engineer, surveyor   both            granted-only   the grant, NO designation
    #   designated-only      the designation, NO grant      user / staff / admin   neither
    for u in (eng_, surveyor, designated_only):
        designate(db, u["sub"])
    stack.start_twin_api(db, [u["sub"] for u in (eng_, surveyor, granted_only)])
    stack.start_worker(db)
    tok = {u["tag"]: telemetry(stack, u) for u in (eng_, surveyor, plain, staff, admin, granted_only, designated_only)}
    A_, B_ = tok["engineer"], tok["surveyor"]

    def submit(token, content: bytes, declaration: dict, *, sha256: str | None = None, filename: str | None = None,
               content_type: str = "text/csv") -> httpx.Response:
        h = {"Content-Type": content_type,
             "Contribution-Declaration": base64.urlsafe_b64encode(json.dumps(declaration).encode()).decode().rstrip("=")}
        if token:
            h.update(bearer(token))
        if sha256:
            h["Content-SHA256"] = sha256
        if filename:
            h["Contribution-Filename"] = filename
        return httpx.post(f"{T}/v1/contributions", content=content, headers=h, timeout=120)

    def get(path: str, token=None, **params) -> httpx.Response:
        return httpx.get(f"{T}{path}", headers=bearer(token) if token else None, params=params or None, timeout=60)

    def rejected(resp: httpx.Response, kind: str) -> dict:
        """The submission of a 422 answer of `kind` (rejected / quarantined) — {} when the answer is something else."""
        if resp.status_code != 422 or resp.json().get("error", {}).get("code") != f"contribution_{kind}":
            return {}
        return resp.json()["error"]["details"]["submission"]

    def codes(sub: dict) -> set:
        return {r["code"] for r in sub.get("reasons", [])}

    ps = pairs(ops)
    if len(ps) < 21:
        raise SystemExit(f"the synthetic run has {len(ps)} evaluated pairs in nairobi; this scenario needs 21")
    labels_v1, label_decl = labels_from(ps[:6]), label_declaration(ops.rid)
    obs_v1, obs_v2, obs_decl = fixture("field_observations_valid_v1.csv"), fixture("field_observations_valid_v2.csv"), observation_declaration()

    # ---- the stack is what production is ---------------------------------------------------------------------------
    su = db.superuser()
    try:
        with su.connect() as c:
            audit, ready = P.audit(c, db.model), schema_check.findings(c, db.model)
    finally:
        su.dispose()
    check("stack: the twin database passes the production role-model audit and the schema readiness check (0 findings)",
          audit == [] and ready == [], (audit, ready))
    check("stack: the twin API started on twin_api + twin_reviewer + twin_contributor (it verifies all three at start-up) and "
          "the contribution worker process runs on twin_worker",
          stack.alive("twin") and stack.alive("contribution-worker") and get("/readyz").status_code == 200, stack.log("twin")[-400:])
    session = rows(db, "SELECT DISTINCT usename::text FROM pg_stat_activity WHERE datname = 'twin' AND usename LIKE 'twin\\_%' ORDER BY 1")
    check("stack: the processes hold the production credentials and no other (twin_api, twin_contributor, twin_reviewer, twin_worker)",
          [r[0] for r in session] == ["twin_api", "twin_contributor", "twin_reviewer", "twin_worker"], session)

    # ---- who may contribute ----------------------------------------------------------------------------------------
    print("[csv-e2e] unauthorised submissions", flush=True)
    start = counts(db)
    r = submit(None, labels_v1, label_decl)
    check("authz: no token → 401 unauthenticated", r.status_code == 401 and r.json()["error"]["code"] == "unauthenticated", r.text[:300])
    r = httpx.post(f"{T}/v1/contributions", content=labels_v1, timeout=60,
                   headers={"Content-Type": "text/csv", **bearer(eng_["token"]),
                            "Contribution-Declaration": base64.urlsafe_b64encode(json.dumps(label_decl).encode()).decode().rstrip("=")})
    check("authz: a Weespas APPLICATION session token (not the twin client's scoped token) is not accepted (401)",
          r.status_code == 401, (r.status_code, r.text[:200]))
    app_refusal = "Data contribution is limited to accounts that were granted it"
    for name, who in (("an ordinary signed-in user", "user"), ("a staff account (the role confers nothing)", "staff"),
                      ("an administrator (the role confers nothing)", "admin"),
                      ("an account the Owner designated but the application did not grant", "designated-only")):
        answers = [submit(tok[who], labels_v1, label_decl), get("/v1/contributions", tok[who]), get("/v1/contributions/contract", tok[who]),
                   get("/v1/contributions/00000000-0000-4000-8000-000000000000", tok[who])]
        check(f"authz: {name} → 403 on submit, list, contract and read",
              all(a.status_code == 403 and a.json()["error"]["code"] == "forbidden" for a in answers)
              and answers[0].json()["error"]["message"] == app_refusal, [(a.status_code, a.text[:120]) for a in answers])
    me = {who: get("/v1/me", tok[who]).json() for who in ("staff", "admin", "engineer")}
    check("authz: Weespas reports the roles (staff, admin, user) and only the granted account holds contributions:write",
          (me["staff"]["role"], me["admin"]["role"], me["engineer"]["role"]) == ("staff", "admin", "user")
          and "contributions:write" not in me["staff"]["permissions"] + me["admin"]["permissions"]
          and "contributions:write" in me["engineer"]["permissions"] and not me["engineer"]["is_reviewer"], me)
    r = submit(tok["granted-only"], labels_v1, label_decl)
    check("authz: an account the application granted but the Owner did NOT designate is refused BY THE DATABASE (403)",
          r.status_code == 403 and r.json()["error"]["code"] == "forbidden" and "not a designated contributor" in r.json()["error"]["message"]
          and r.json()["error"]["message"] != app_refusal, (r.status_code, r.text[:300]))
    check("authz: nothing was stored by any refused attempt (no submission, no bytes, no operational row)",
          counts(db) == start, delta(start, counts(db)))
    designate(db, granted_only["sub"])
    r_ok = submit(tok["granted-only"], labels_from(ps[18:20]), label_declaration(ops.rid, dataset_key="synthetic-gate"))
    check("authz: once designated (test-only, migration credential) the same account's submission is accepted — the "
          "designation in the database is the gate", r_ok.status_code == 201 and r_ok.json()["status"] == "accepted", r_ok.text[:300])
    designate(db, granted_only["sub"], "withdraw")
    before = counts(db)
    r = submit(tok["granted-only"], labels_from(ps[18:21]), label_declaration(ops.rid, dataset_key="synthetic-gate"))
    check("authz: the designation withdrawn, the next submission is refused by the database again and stores nothing",
          r.status_code == 403 and "not a designated contributor" in r.json()["error"]["message"] and counts(db) == before,
          (r.status_code, r.text[:200], delta(before, counts(db))))

    # ---- accepted: match labels --------------------------------------------------------------------------------------
    print("[csv-e2e] accepted submissions", flush=True)
    before = counts(db)
    r = submit(A_, labels_v1, label_decl, sha256=sha(labels_v1), filename="../../etc/holdout labels.csv")
    out = r.json() if r.status_code == 201 else {}
    v1 = out.get("dataset_version") or {}
    uid_labels = out.get("submission_uid")
    check("labels: a valid match_reference_labels file is accepted (201) as version 1, checksum verified, the file name sanitised",
          r.status_code == 201 and out["status"] == "accepted" and out["replay"] is False and v1.get("version") == 1
          and v1.get("records") == 6 and out["report"]["checksum"]["client_checksum"] == "verified"
          and out["original"] == {"filename": "holdout_labels.csv", "sha256": sha(labels_v1), "bytes": len(labels_v1)}
          and r.headers.get("location") == f"/v1/contributions/{uid_labels}", r.text[:500])
    label_set = (v1.get("available_to") or {}).get("label_set_id")
    sub = rows(db, """SELECT contributor_subject, contributor_role, submitted_by, authorization_evidence, original_sha256
                        FROM contribution_submission WHERE submission_uid = CAST(:u AS uuid)""", u=uid_labels)
    ev = sub[0][3] if sub else {}
    check("attribution: the submission in the DATABASE names the subject and role Weespas verified, the session it "
          "authenticated, and the filing credential twin_contributor",
          bool(sub) and sub[0][:3] == (eng_["sub"], "user", "twin_contributor") and sub[0][4] == sha(labels_v1)
          and ev.get("authority") == "weespas" and ev.get("contribution_grant") == "subject"
          and ev.get("session_id") == claims(A_).get("sid") and claims(A_)["sub"] == eng_["sub"], (sub, claims(A_).get("sid")))
    res = rows(db, "SELECT status, processed_by FROM contribution_result WHERE submission_uid = CAST(:u AS uuid)", u=uid_labels)
    check("boundary: the result was recorded by twin_worker (the worker PROCESS) — the API's credential filed, another judged",
          res == [("accepted", "twin_worker")], res)
    ls = rows(db, """SELECT s.reference_class, s.purpose, twin_match_label_set_evidence_class(s.label_set_id), g.contains_simulated,
                            g.source_system, g.manifest -> 'contributor' ->> 'subject', (SELECT count(*) FROM match_label l WHERE l.label_set_id = s.label_set_id)
                       FROM match_label_set s JOIN contribution_dataset_version v ON v.label_set_id = s.label_set_id
                       JOIN dataset_generation g ON g.generation_uid = v.generation_uid WHERE s.label_set_id = :s""", s=label_set)
    check("labels: registered as a SYNTHETIC fixture (artificial_test_fixture / synthetic_fixture, contains_simulated), "
          "for independent evaluation, with the contributor in the manifest",
          ls == [("artificial_test_fixture", "independent_evaluation", "synthetic_fixture", True, "weespas_contribution", eng_["sub"], 6)], ls)
    check("labels: exactly one version, one generation, one label set and six labels were registered",
          {k: v for k, v in delta(before, counts(db)).items() if k in ("contribution_submission", "contribution_dataset_version",
                                                                      "dataset_generation", "match_label_set", "match_label")}
          == {"contribution_submission": 1, "contribution_dataset_version": 1, "dataset_generation": 1, "match_label_set": 1,
              "match_label": 6}, delta(before, counts(db)))

    # ---- accepted: field observations ----------------------------------------------------------------------------------
    r = submit(A_, obs_v1, obs_decl)
    o1 = r.json() if r.status_code == 201 else {}
    ov1 = o1.get("dataset_version") or {}
    prov = (ov1.get("available_to") or {}).get("provenance_uid")
    p = rows(db, """SELECT origin_class::text, rests_on_simulation, run_kind, review_state, access_class,
                           (SELECT count(*) FROM observation o WHERE o.provenance_uid = p.provenance_uid),
                           (SELECT count(DISTINCT o.origin_class::text) FROM observation o WHERE o.provenance_uid = p.provenance_uid)
                      FROM provenance p WHERE p.provenance_uid = CAST(:p AS uuid)""", p=prov)
    check("observations: a valid field_observations file is accepted (201) as version 1 and registered as SIMULATED "
          "(a synthetic fixture never becomes a field measurement), unreviewed",
          r.status_code == 201 and ov1.get("version") == 1 and ov1.get("records") == 4
          and p == [("simulated", True, "simulation", "unreviewed", "professional", 4, 1)]
          and counts(db, ("field_observation_detail",))["field_observation_detail"] == 0, (r.text[:300], p))
    with_wsp = obs_v1.decode().replace("calibration_date\n", "calibration_date,wsp_id\n")
    lines = with_wsp.splitlines(keepends=True)
    known = "".join([lines[0]] + [ln.rstrip("\n") + f",{building}\n" if i == 0 else ln.rstrip("\n") + ",\n" for i, ln in enumerate(lines[1:])])
    r = submit(A_, known.encode(), observation_declaration(dataset_key="synthetic-with-building"))
    linked = rows(db, """SELECT count(*) FROM observation o JOIN asset a ON a.asset_uid = o.asset_uid
                          JOIN contribution_dataset_version v ON v.provenance_uid = o.provenance_uid
                         WHERE v.submission_uid = CAST(:u AS uuid) AND a.wsp_id = :w""",
                  u=r.json().get("submission_uid") if r.status_code == 201 else "00000000-0000-4000-8000-000000000000", w=building)
    check("observations: an optional wsp_id that names an active synthetic building is resolved to that building",
          r.status_code == 201 and linked == [(1,)], (r.text[:300], linked))
    before = counts(db)
    unknown = known.replace(building, "wsp:building:01H" + "Z" * 23)
    q_ = rejected(submit(A_, unknown.encode(), observation_declaration(dataset_key="synthetic-with-building-b")), "quarantined")
    check("observations: a wsp_id that names no active building quarantines the file (one answer, wsp_id_not_usable) — nothing registered",
          codes(q_) == {"wsp_id_not_usable"} and delta(before, counts(db)).keys() <= set(FILED), (q_.get("reasons"), delta(before, counts(db))))
    utm = submit(B_, fixture("field_observations_utm37s.csv"), observation_declaration(crs="EPSG:32737", dataset_key="synthetic-utm"))
    tr = (utm.json().get("dataset_version") or {}).get("transformations") if utm.status_code == 201 else None
    check("observations: a supported projected CRS (EPSG:32737) is accepted and the transformation to EPSG:4326 is on record",
          utm.status_code == 201 and [(t["what"], t["from"], t["to"]) for t in tr] == [("coordinates_transformed", "EPSG:32737", "EPSG:4326")],
          utm.text[:300])

    # ---- idempotency and versions ------------------------------------------------------------------------------------
    print("[csv-e2e] replay, new version, immutability", flush=True)
    before = counts(db)
    again = submit(A_, labels_v1, label_decl)
    check("replay: the same bytes and declaration again → 200, replay, the SAME submission and dataset version, no new row anywhere",
          again.status_code == 200 and again.json()["replay"] is True and again.json()["submission_uid"] == uid_labels
          and again.json()["dataset_version"] == v1 and counts(db) == before, (again.status_code, delta(before, counts(db))))
    renamed = submit(A_, labels_v1, label_decl, filename="another-name.csv", sha256=sha(labels_v1))
    relogged = submit(telemetry(stack, eng_, login(stack, eng_)), labels_v1, label_decl)
    check("replay: a different file name, a checksum header and a NEW Weespas session (login) of the same account are "
          "still the same submission", renamed.status_code == 200 and renamed.json()["submission_uid"] == uid_labels
          and relogged.status_code == 200 and relogged.json()["submission_uid"] == uid_labels and counts(db) == before,
          (renamed.status_code, relogged.status_code, relogged.text[:200]))
    other = submit(B_, labels_v1, label_decl)
    check("replay: ANOTHER contributor sending the same bytes files their own submission, version 1 of their own dataset",
          other.status_code == 201 and other.json()["submission_uid"] != uid_labels and other.json()["dataset_version"]["version"] == 1
          and rows(db, "SELECT contributor_subject FROM contribution_submission WHERE submission_uid = CAST(:u AS uuid)",
                   u=other.json()["submission_uid"]) == [(surveyor["sub"],)], other.text[:300])
    uid_other = other.json().get("submission_uid") if other.status_code == 201 else None
    frozen = {"labels": digest(db, "match_label", "label_set_id = :s", s=label_set),
              "label_set": digest(db, "match_label_set", "label_set_id = :s", s=label_set),
              "version": digest(db, "contribution_dataset_version", "submission_uid = CAST(:u AS uuid)", u=uid_labels),
              "observations": digest(db, "observation", "provenance_uid = CAST(:p AS uuid)", p=prov),
              "submission": digest(db, "contribution_submission", "submission_uid = CAST(:u AS uuid)", u=uid_labels),
              "bytes": digest(db, "contribution_original", "submission_uid = CAST(:u AS uuid)", u=uid_labels)}
    labels_v2 = labels_from(ps[:8])
    r2 = submit(A_, labels_v2, label_decl)
    v2 = r2.json().get("dataset_version") or {} if r2.status_code == 201 else {}
    was = get(f"/v1/contributions/{uid_labels}", A_).json()
    check("versions: changed bytes → a NEW submission, version 2, naming the version it supersedes; version 1 says is_current false",
          r2.status_code == 201 and (v2.get("version"), v2.get("supersedes_version_uid"), v2.get("is_current")) == (2, v1.get("version_uid"), True)
          and v2["available_to"]["label_set_id"] != label_set and was.get("dataset_version") == {**v1, "is_current": False},
          (r2.text[:300], was.get("dataset_version")))
    r = submit(A_, obs_v2, obs_decl)
    ov2 = r.json().get("dataset_version") or {} if r.status_code == 201 else {}
    superseded = rows(db, """SELECT count(*) FILTER (WHERE o.supersedes_observation_uid IS NOT NULL), count(*)
                               FROM observation o WHERE o.provenance_uid = CAST(:p AS uuid)""",
                      p=(ov2.get("available_to") or {}).get("provenance_uid"))
    check("versions: a changed observation file is version 2 whose records supersede those of the same record_id (append-only)",
          r.status_code == 201 and ov2.get("version") == 2 and ov2.get("supersedes_version_uid") == ov1.get("version_uid")
          and bool(superseded) and superseded[0][0] >= 1, (r.text[:300], superseded))
    now = {"labels": digest(db, "match_label", "label_set_id = :s", s=label_set),
           "label_set": digest(db, "match_label_set", "label_set_id = :s", s=label_set),
           "version": digest(db, "contribution_dataset_version", "submission_uid = CAST(:u AS uuid)", u=uid_labels),
           "observations": digest(db, "observation", "provenance_uid = CAST(:p AS uuid)", p=prov),
           "submission": digest(db, "contribution_submission", "submission_uid = CAST(:u AS uuid)", u=uid_labels),
           "bytes": digest(db, "contribution_original", "submission_uid = CAST(:u AS uuid)", u=uid_labels)}
    check("immutability: every stored row of version 1 (submission, bytes, version, label set, labels, observations) is "
          "byte-for-byte what it was before version 2", now == frozen, (frozen, now))
    before = counts(db)
    old = submit(A_, labels_v1, label_decl)
    check("retry safety: version 1's bytes sent again AFTER version 2 are still the submission on file — never a version 3",
          old.status_code == 200 and old.json()["replay"] is True and old.json()["dataset_version"]["version"] == 1
          and counts(db) == before, (old.status_code, delta(before, counts(db))))

    # ---- not accepted: nothing reaches an operational table --------------------------------------------------------------
    print("[csv-e2e] quarantined and rejected inputs", flush=True)
    before = counts(db)
    bad_values = fixture("field_observations_invalid_values.csv")
    qv = rejected(submit(A_, bad_values, observation_declaration(dataset_key="synthetic-bad-values")), "quarantined")
    check("quarantined: invalid numbers, units, duplicates, a formula and a time without an offset → 422 with row and column",
          {"invalid_number", "unsupported_unit", "duplicate_record", "formula_like_value", "timestamp_without_timezone"} <= codes(qv)
          and all(r_["row"] and r_["column"] for r_ in qv.get("reasons", [])) and qv.get("dataset_version") is None, qv.get("reasons"))
    t, e = "2026-10-10T09:15:00+03:00", "SYNTHETIC"
    unknown_fp = label_csv([(ps[10]["a"], ps[10]["b"], "same", "labeller-01", t, e), (ps[11]["a"], "m4fp-not-in-the-run", "same", "labeller-01", t, e)])
    qf = rejected(submit(A_, unknown_fp, label_declaration(ops.rid, dataset_key="synthetic-unknown")), "quarantined")
    check("quarantined: a footprint the declared run does not have → 422 unknown_footprint on its line",
          [(r_["code"], r_["row"]) for r_ in qf.get("reasons", [])] == [("unknown_footprint", 3)], qf.get("reasons"))
    leak = rejected(submit(B_, labels_from(ps[4:7]), label_declaration(ops.rid, role="calibration", dataset_key="synthetic-calibration")),
                    "quarantined")
    check("quarantined: a pair already labelled for EVALUATION cannot enter a CALIBRATION set (role_leak) — whoever contributes it",
          codes(leak) == {"role_leak"}, leak.get("reasons"))
    outside = rejected(submit(A_, "".join(fixture("field_observations_outside_extent.csv").decode().splitlines(keepends=True)[:2]
                                          + fixture("field_observations_outside_extent.csv").decode().splitlines(keepends=True)[3:]).encode(),
                              observation_declaration(dataset_key="synthetic-outside")), "quarantined")
    check("quarantined: coordinates outside the supported extent → 422 outside_supported_extent",
          codes(outside) == {"outside_supported_extent"}, outside.get("reasons"))
    declared_real = rejected(submit(A_, labels_from(ps[12:15]), label_declaration(
        ops.rid, dataset_key="synthetic-declared-real", evidence_class="real_world", reference_class="independent_reference",
        independence_statement="SYNTHETIC statement: a contributor's word, tried against an artificial run")), "quarantined")
    trusted = rows(db, """SELECT count(*) FILTER (WHERE reference_class = 'independent_reference'),
                                 count(*) FILTER (WHERE twin_match_label_set_evidence_class(label_set_id) = 'real_reference') FROM match_label_set""")
    check("trust: a contributor DECLARING independent_reference gains nothing — the file is quarantined here "
          "(reference_class_mismatch) and no label set is an independent or real reference",
          codes(declared_real) == {"reference_class_mismatch"} and trusted == [(0, 0)], (declared_real.get("reasons"), trusted))
    check("quarantined: none of the five quarantined files reached an operational table (only the submission, its bytes, "
          "its result and its history exist)", delta(before, counts(db)) == {t_: 5 for t_ in FILED}, delta(before, counts(db)))
    before = counts(db)
    rej = {}
    for name, code in (("match_labels_spreadsheet.xlsx.csv", "not_csv"), ("match_labels_latin1.csv", "not_utf8"),
                       ("match_labels_semicolon_separated.csv", "unknown_column"), ("match_labels_missing_column.csv", "missing_column")):
        rej[name] = (code, rejected(submit(A_, fixture(name), label_declaration(ops.rid, dataset_key="synthetic-rejected")), "rejected"))
    check("rejected: a spreadsheet named .csv, a Latin-1 file, a semicolon-separated file and a file without a required "
          "column are each rejected (422) with the reason", all(code in codes(sub_) for code, sub_ in rej.values()),
          {n: sorted(codes(s_)) for n, (_c, s_) in rej.items()})
    quoted = b"a_footprint_id,b_footprint_id,label,labelled_by,labelled_at,evidence_ref\nfa,fb,same,\"labeller-01,2026-10-10T09:15:00+03:00,x\n"
    r_quote = rejected(submit(A_, quoted, label_declaration(ops.rid, dataset_key="synthetic-rejected")), "rejected")
    r_decl = rejected(submit(A_, labels_v1, label_declaration(ops.rid, dataset_key="synthetic-rejected", approved=True)), "rejected")
    wrong_sum = rejected(submit(A_, labels_from(ps[15:18]), label_declaration(ops.rid, dataset_key="synthetic-rejected"),
                                sha256=sha(b"other bytes")), "rejected")
    check("rejected: a malformed quote (csv_syntax), an unknown declaration field and a checksum that does not match the bytes "
          "(the file is never read) are rejected",
          "csv_syntax" in codes(r_quote) and "unknown_declaration_field" in codes(r_decl) and codes(wrong_sum) == {"checksum_mismatch"}
          and "file" not in wrong_sum.get("report", {}), (codes(r_quote), codes(r_decl), wrong_sum.get("reasons")))
    check("rejected: none of the seven rejected files reached an operational table",
          delta(before, counts(db)) == {t_: 7 for t_ in FILED}, delta(before, counts(db)))
    before = counts(db)
    again_bad = submit(A_, bad_values, observation_declaration(dataset_key="synthetic-bad-values"))
    again_sub = rejected(again_bad, "quarantined")
    check("replay: a quarantined file sent again is the result on file (422, replay, the same submission) — no second row",
          again_sub.get("submission_uid") == qv.get("submission_uid") and again_sub.get("replay") is True and counts(db) == before,
          (again_bad.status_code, delta(before, counts(db))))
    for name, r_ in (("not text/csv (415)", submit(A_, labels_v1, label_decl, content_type="application/vnd.ms-excel")),
                     ("larger than 5 MiB (413)", submit(A_, b"x" * (CT.MAX_BYTES + 1), label_decl))):
        check(f"refused before anything is stored: {name}", r_.status_code == int(name[-4:-1]) and counts(db) == before,
              (r_.status_code, delta(before, counts(db))))
    stuck = rows(db, """SELECT count(*) FROM contribution_submission s WHERE NOT EXISTS (SELECT 1 FROM contribution_result r
                         WHERE r.submission_uid = s.submission_uid)""")
    statuses = dict(rows(db, "SELECT status, count(*) FROM contribution_result GROUP BY 1"))
    check("worker: every filed submission has exactly one result — none is pending, none was judged twice",
          stuck == [(0,)] and sum(statuses.values()) == counts(db, ("contribution_submission",))["contribution_submission"]
          and statuses.get("quarantined") == 6 and statuses.get("rejected") == 7, (stuck, statuses))
    orphan = rows(db, """SELECT (SELECT count(*) FROM contribution_dataset_version v JOIN contribution_result r USING (submission_uid) WHERE r.status <> 'accepted'),
                                (SELECT count(*) FROM dataset_generation g WHERE g.source_system = 'weespas_contribution'
                                    AND NOT EXISTS (SELECT 1 FROM contribution_dataset_version v WHERE v.generation_uid = g.generation_uid)),
                                (SELECT count(*) FROM contribution_result r WHERE r.status = 'accepted'
                                    AND NOT EXISTS (SELECT 1 FROM contribution_dataset_version v WHERE v.submission_uid = r.submission_uid))""")
    check("registry: every dataset version belongs to an ACCEPTED result, every contributed generation to a version, and "
          "every accepted result has its version", orphan == [(0, 0, 0)], orphan)

    # ---- ownership ---------------------------------------------------------------------------------------------------
    print("[csv-e2e] ownership and least privilege", flush=True)
    own = get(f"/v1/contributions/{uid_labels}", A_)
    listing_a = [s["submission_uid"] for s in get("/v1/contributions", A_, limit=200).json()["submissions"]]
    listing_b = [s["submission_uid"] for s in get("/v1/contributions", B_, limit=200).json()["submissions"]]
    expect = {who: {r_[0] for r_ in rows(db, "SELECT submission_uid::text FROM contribution_submission WHERE contributor_subject = :s", s=u["sub"])}
              for who, u in (("a", eng_), ("b", surveyor))}
    check("ownership: a contributor reads their own submission (status, reasons, version, history)",
          own.status_code == 200 and own.json()["status"] == "accepted"
          and [e_["event"] for e_ in own.json()["events"]] == ["submitted", "integrity_verified", "accepted", "registered", "made_available"],
          own.text[:300])
    check("ownership: each contributor's list is exactly the submissions filed under their own subject",
          set(listing_a) == expect["a"] and set(listing_b) == expect["b"] and not set(listing_a) & set(listing_b) and len(listing_a) > 10,
          (len(listing_a), len(expect["a"]), len(listing_b), len(expect["b"])))
    cross, cross2 = get(f"/v1/contributions/{uid_labels}", B_), get(f"/v1/contributions/{uid_other}", A_)
    ghost = get("/v1/contributions/00000000-0000-4000-8000-000000000000", B_)
    strip = lambda resp: {k: v for k, v in resp.json()["error"].items() if k != "request_id"}  # noqa: E731
    check("ownership: another contributor's submission is refused with the SAME 404 as one that does not exist (both ways)",
          cross.status_code == cross2.status_code == ghost.status_code == 404 and strip(cross) == strip(cross2) == strip(ghost)
          and eng_["sub"] not in cross.text, (cross.status_code, cross.text[:200], ghost.text[:200]))
    check("ownership: the application grant without ownership shows nothing — the granted-only account lists only its own one submission",
          [s["submission_uid"] for s in get("/v1/contributions", tok["granted-only"]).json()["submissions"]] == [r_ok.json()["submission_uid"]]
          and get(f"/v1/contributions/{uid_labels}", tok["granted-only"]).status_code == 404, "")

    # ---- least privilege: the bytes, and what the contribution credential reads (twin 0022) -----------------------------
    blob = json.dumps([own.json(), get("/v1/contributions", A_, limit=200).json()])
    check("bytes: no answer of the API carries a file — the label rows of the accepted file appear nowhere in what its "
          "contributor is shown", "no imagery was looked at" not in blob and ps[0]["a"] not in blob and "content" not in own.json()["original"],
          blob[:200])
    check("bytes: no credential of the API reads the original bytes back (twin_api, twin_contributor, twin_reviewer: permission denied)",
          all(denied(db, role, "SELECT content FROM contribution_original") for role in ("twin_api", "twin_contributor", "twin_reviewer")), "")
    target = work / "exported.csv"
    exported = stack.worker_cli(db, "export-original", uid_labels, "--out", str(target))
    check("bytes: the worker credential recovers the accepted file byte for byte (export-original, checksum verified)",
          exported.returncode == 0 and target.read_bytes() == labels_v1 and json.loads(exported.stdout)["sha256"] == sha(labels_v1),
          exported.stderr[-300:])
    qexp = work / "exported-quarantined.csv"
    exported_q = stack.worker_cli(db, "export-original", qv.get("submission_uid", "x"), "--out", str(qexp))
    check("bytes: … and the quarantined file too (source evidence is kept verbatim)",
          exported_q.returncode == 0 and qexp.read_bytes() == bad_values, exported_q.stderr[-300:])
    listed = stack.worker_cli(db, "label-sets", "--role", "evaluation")
    sets = json.loads(listed.stdout) if listed.returncode == 0 else []
    check("downstream: the operator command lists the CURRENT accepted evaluation sets (version 2 of the engineer's, the "
          "other contributors' own) — and none of a quarantined or rejected file",
          listed.returncode == 0 and v2.get("available_to", {}).get("label_set_id") in {s["label_set_id"] for s in sets}
          and label_set not in {s["label_set_id"] for s in sets}
          and all(s["reference_authority"] == "synthetic_fixture" and s["contains_simulated"] for s in sets) and len(sets) == 3,
          (listed.stderr[-200:], [(s["label_set_id"], s["version"]) for s in sets]))
    no_session = as_role(db, "twin_contributor", "SELECT (SELECT count(*) FROM contribution_submission), (SELECT count(*) FROM twin_operator_designation)")
    check("credential (0022): WITHOUT a verified session the contribution credential reads no submission and no designation",
          no_session == [(0, 0)], no_session)
    mint = lambda u: stack.signer.mint(audience=A.AUD_TWIN, purpose="session", subject=u["sub"], extra={"rol": "user"},  # noqa: E731
                                       cnf=A.process_presenter().jwk())
    seen_a = as_role(db, "twin_contributor", "SELECT DISTINCT contributor_subject FROM contribution_submission", mint(eng_))
    seen_d = as_role(db, "twin_contributor", "SELECT subject, capability FROM twin_operator_designation", mint(eng_))
    n_a = as_role(db, "twin_contributor", "SELECT count(*) FROM contribution_submission", mint(eng_))
    check("credential (0022): under the engineer's verified session it reads exactly the engineer's submissions and the "
          "engineer's own designation — no other contributor's row", seen_a == [(eng_["sub"],)] and n_a == [(len(expect["a"]),)]
          and seen_d == [(eng_["sub"], "data_contribution")], (seen_a, n_a, seen_d))
    unreadable = ("contribution_result", "contribution_dataset_version", "contribution_event", "v_contribution_submission", "match_label",
                  "match_label_set", "observation", "asset", "provenance", "dataset_generation", "adjudication_request", "identity_policy")
    check("credential (0022): it reads no result, version, history, view or registry table — with or without a session "
          f"({len(unreadable)} relations tried, permission denied on each)",
          all(denied(db, "twin_contributor", f"SELECT 1 FROM {t_} LIMIT 1") for t_ in unreadable)                 # nosec B608
          and all(denied(db, "twin_contributor", f"SELECT 1 FROM {t_} LIMIT 1", mint(eng_)) for t_ in unreadable), "")  # nosec B608
    check("credential: it cannot record a result, change a submission or write a label set (permission denied)",
          all(denied(db, "twin_contributor", s_, mint(eng_)) for s_ in (
              f"INSERT INTO contribution_result (submission_uid, status, reasons, report, validator_version) VALUES ('{qv.get('submission_uid')}', "
              "'accepted', '[]', '{}', 'forged') RETURNING 1",
              "UPDATE contribution_submission SET contributor_subject = 'x' RETURNING 1", "DELETE FROM contribution_submission RETURNING 1",
              "INSERT INTO match_label_set (label_set_id, run_no, reference_class, description) VALUES ('forged', 1, 'independent_reference', 'x') "
              "RETURNING 1")), "")
    api_reads = as_role(db, "twin_api", "SELECT count(*) FROM v_contribution_submission")
    check("credential: the read credential (twin_api) still serves own-submission reads through the view; the worker reads "
          "every submission", api_reads == [(counts(db, ("contribution_submission",))["contribution_submission"],)]
          and as_role(db, "twin_worker", "SELECT count(*) FROM contribution_submission") == api_reads, api_reads)

    # ---- the end state ---------------------------------------------------------------------------------------------------
    final = counts(db)
    accepted = statuses.get("accepted", 0)
    check("end state: versions = accepted results; every contributed observation is simulated; no field-observation detail, "
          "no evaluation, no calibration was written by the contribution path",
          final["contribution_dataset_version"] == accepted == rows(db, "SELECT count(*) FROM contribution_result WHERE status = 'accepted'")[0][0]
          and rows(db, "SELECT DISTINCT origin_class::text FROM observation") == [("simulated",)]
          and (final["field_observation_detail"], final["match_evaluation"], final["match_calibration"]) == (0, 0, 0), final)
    attributed = rows(db, """SELECT contributor_subject, count(*) FROM contribution_submission GROUP BY 1 ORDER BY 1""")
    check("attribution: every submission in the database is attributed to one of the three accounts Weespas verified and "
          "the Owner (test-only) designated — nobody else, and all filed by twin_contributor",
          {s for s, _n in attributed} == {eng_["sub"], surveyor["sub"], granted_only["sub"]}
          and rows(db, "SELECT DISTINCT submitted_by FROM contribution_submission") == [("twin_contributor",)], attributed)
    designations = rows(db, "SELECT count(*), count(*) FILTER (WHERE designated_by = :by) FROM twin_operator_designation", by=DESIGNATED_BY)
    check("fixtures: every designation in this throwaway database is marked TEST FIXTURE (none is an Owner decision)",
          designations[0][0] == designations[0][1] == 5, designations)
    twin_log, worker_log = stack.log("twin"), stack.log("contribution-worker")
    check("processes: the twin API and the worker are still running; neither logged an unhandled error or a traceback",
          stack.alive("twin") and stack.alive("contribution-worker") and stack.alive("weespas")
          and "Traceback" not in twin_log and "unhandled_error" not in twin_log and "Traceback" not in worker_log
          and "worker_failed" not in worker_log and "processing_failed" not in worker_log, (twin_log[-300:], worker_log[-300:]))
    return {"twin_counts_final": final, "results_by_status": statuses, "submissions_by_contributor": len(attributed),
            "schema_version": rows(db, "SELECT max(version) FROM twin_schema_migrations")[0][0],
            "accounts": {"engineer": "granted + designated", "surveyor": "granted + designated", "granted-only": "granted, not designated "
                         "(designated, then withdrawn, during the run)", "designated-only": "designated, not granted",
                         "user / staff / admin": "neither"}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    out = a.out.expanduser().resolve()
    if REPO == out or REPO in out.parents:
        raise SystemExit("--out is written outside the repository")
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    stack = Stack(out)
    detail, status, error = {}, None, None
    try:
        try:
            stack.start()
        except BaseException as exc:                             # noqa: BLE001 — also SystemExit of wait(): the stack is down
            print(f"[csv-e2e] the stack could not be started: {exc}", file=sys.stderr)
            status, error = 2, f"{type(exc).__name__}: {exc}"[:2000]
        if status is None:
            work = stack.dir / "work"
            work.mkdir()
            try:
                detail = run(stack, work)
            except SystemExit as exc:                            # a service of the stack did not come up
                print(f"[csv-e2e] the stack could not be started: {exc}", file=sys.stderr)
                status, error = 2, str(exc)[:2000]
            except Exception as exc:                             # noqa: BLE001 — a check that could not even be made is a failure
                import traceback
                traceback.print_exc()
                check("the scenario ran to its end", False, f"{type(exc).__name__}: {exc}")
    finally:
        stack.stop()
    failed = [c for c in checks if c["result"] != "PASS"]
    if status is None:
        if len(checks) < MIN_CHECKS:
            print(f"[csv-e2e] only {len(checks)} of at least {MIN_CHECKS} checks were made: part of the suite did not run", file=sys.stderr)
        status = 0 if len(checks) >= MIN_CHECKS and not failed else 1
    doc = {"what": "M7 CSV contribution end to end: POST /v1/contributions on the real twin API with real Weespas sessions, the "
                   "contribution credential (twin_contributor), the worker process (twin_worker) and the production role model",
           "started_utc": dt.datetime.fromtimestamp(t0, dt.timezone.utc).isoformat(), "seconds": round(time.time() - t0, 1),
           "evidence_class": "synthetic (artificial_test_fixture run; engineering fixture CSV files; accounts and designations "
                             "created for the run — no production designation, account, key or policy choice; not accuracy evidence)",
           "checks": checks, "passed": len(checks) - len(failed), "failed": len(failed), "skipped": 0,
           "minimum_checks": MIN_CHECKS, "exit": status, "interpreters": interpreters(), **({"error": error} if error else {}), **detail}
    (out / "csv-contribution-e2e.json").write_text(json.dumps(doc, indent=1, default=str) + "\n")
    print(f"[csv-e2e] {len(checks) - len(failed)} / {len(checks)} checks passed in {doc['seconds']} s → {out / 'csv-contribution-e2e.json'}")
    return status


if __name__ == "__main__":
    sys.exit(main())
