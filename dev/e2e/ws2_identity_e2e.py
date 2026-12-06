#!/usr/bin/env python3
"""End-to-end, M5.2 Workstream 2: Weespas listings and Commerce shops are tied to the twin's permanent building
identity (`wsp_id`), and Weespas' service lookup answers through that identity — over REAL processes and HTTP.

A THROWAWAY stack on private ports (nothing here touches a developer database, Redis or provider):

  * PostgreSQL (initdb)   three databases: `twin` (PostGIS; provisioned with the production role model and migrated
                          exactly as production — ops/db + twin/migrate), `weespas`, `commerce` (PostGIS)
  * redis-server          Weespas' OTP / rate-limit store
  * Weespas  (uvicorn)    APP_ENV=test (codes to a test outbox); the SESSION AUTHORITY of Commerce and of the twin API
  * Commerce (uvicorn)    introspects every token at Weespas
  * twin API (python -m PE.twin.api)   read credential twin_api, reviewer credential twin_reviewer; introspects at the
                          REAL Weespas with its own caller secret — no test authority
  * an RS256 key pair generated for the run (Weespas signs; Commerce and the twin verify)

The twin holds SYNTHETIC buildings only (the M4 fixture of twin/tests/operations_support.py, imported as
`artificial_test_fixture` and admitted under `test_fixture` policies); listings and shops are created through the
Weespas and Commerce HTTP APIs. Nothing here is evidence about real buildings.

The path under test is the one the applications run (13-m5-2-ws2-application-integration.md §2):
  Weespas export → twin `link-references` (twin_worker) → Weespas apply;  the same for Commerce;  then
  Weespas GET /api/v1/insar/shops/by-building (wsp_id | listing_id | shop_id) → Commerce POST /shops/by-building,
  and the twin API (/v1/xrefs/resolve, /v1/assets/{wsp_id}/xrefs) with real Weespas sessions.
It also drives the owner-controlled document visibility of a listing (public / private / interested users only —
privacy policy §2.3) through the same Weespas process: confirmation before anything is stored, enforcement on the
list and on the download for every kind of caller, and the uniform refusal.

M7 / WP-C7 (Commerce identity foundation; 15-commerce-development-plan §5) — on the same stack:
  * building, business and shop are three identities: one building with three shops of two businesses of two owners,
    one business with shops in two buildings, a business with no shop, a shop with no point — every eligible shop is
    listed separately with its own `business_id` and `shop_id`, and nothing private to a business leaves Commerce;
  * a shop's building reference and an InSAR building record's reference resolve, through the SAME reference-bundle
    mechanism, to the SAME registry building (`wsp_id`) — proven in the registry; no InSAR data reaches Commerce;
  * a physical MERGE and a RETIREMENT of buildings in the registry (twin/identity/lifecycle.py) move no shop and
    change no business: Commerce reports them for review, and only a named person's `accept` re-points one shop.

Usage (from the repository root; twin, weespas and commerce virtualenvs; PostgreSQL 14 + PostGIS; redis-server):

    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
    .ci-work/venvs/twin/bin/python dev/e2e/ws2_identity_e2e.py --out EVIDENCE_DIR

WEESPAS_PYTHON / COMMERCE_PYTHON override the service interpreters (default .ci-work/venvs/<service>/bin/python).
--out (outside the repository) receives ws2-identity-e2e.json (every check, PASS / FAIL) and the service logs.
Exit 0 when every check passes, 1 otherwise, 2 when the stack could not be started.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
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
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "dev" / "m5"))
sys.path.insert(0, str(REPO / "dev" / "e2e"))

from PE.ops.db import privileges as P  # noqa: E402
from PE.twin.identity import hierarchy as H  # noqa: E402
from PE.twin.identity import lifecycle as LC  # noqa: E402
from PE.twin.identity import references as R  # noqa: E402
from PE.twin.tests import conftest as C  # noqa: E402
from PE.twin.tests import inventory_fixture as F  # noqa: E402
from PE.twin.tests.identity_support import build_m4_run  # noqa: E402
from PE.twin.tests.operations_support import SCENARIO, Ops, install_policies, point, simulated_provenance, ws1_extra  # noqa: E402

SCOPE = "insar_telemetry"                       # the twin API accepts the token of the twin web client (= InSAR client)
AUTHORITY_KID = "ws2-e2e-authority"             # the stand-in authority's database-assertion key id (review id: + ".review")
MIN_CHECKS = 92 + 32 + 4 + 2                    # a run that made fewer checks skipped something: it fails (raise when adding checks)
#                                                 (92: M5.2 WS2 and documents; + 32: M7 / WP-C7 Commerce identity foundation;
#                                                  + 4: M7 security hardening — the twin database verifies the REAL authority;
#                                                  + 2: M7 release-gate closure — both Commerce key bindings registered, kept apart)
PASSWORD = f"Ws2-{secrets.token_urlsafe(12)}-9a"      # generated for the run: no credential, not even a test one, is written in this file
checks: list[dict] = []


def check(name: str, ok: bool, detail="") -> bool:
    checks.append({"check": name, "result": "PASS" if ok else "FAIL", **({"detail": str(detail)[:600]} if not ok else {})})
    print(f"  {'✓' if ok else '✗'} {name}{'' if ok else '  — ' + str(detail)[:300]}", flush=True)
    return ok


def venv_python(service: str) -> str:
    return os.environ.get(f"{service.upper()}_PYTHON") or str(REPO / ".ci-work" / "venvs" / service / "bin" / "python")


def interpreters() -> dict:
    """The Python each service of the stack actually ran on (evidence: one environment, one interpreter)."""
    out = {"twin": sys.version.split()[0]}
    for service in ("weespas", "commerce"):
        try:
            out[service] = subprocess.run([venv_python(service), "-c", "import sys; print(sys.version.split()[0])"],
                                          capture_output=True, text=True, timeout=30).stdout.strip()
        except OSError as exc:
            out[service] = f"unavailable ({type(exc).__name__})"
    return out


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def claims(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


# ---- the stack -------------------------------------------------------------------------------------------------------
class Stack:
    def __init__(self, out: Path):
        self.out = out
        self.dir = Path(tempfile.mkdtemp(prefix="pe-ws2-e2e-"))
        self.root = self.dir / "root"
        self.root.mkdir()
        (self.root / "PE").symlink_to(REPO)
        self.procs: dict[str, subprocess.Popen] = {}
        self.specs: dict[str, tuple] = {}
        self.cluster = C.Cluster(superuser="e2e")
        self.ports = {k: C.free_port() for k in ("redis", "weespas", "commerce", "twin")}
        self.urls = {"weespas": f"http://127.0.0.1:{self.ports['weespas']}", "commerce": f"http://127.0.0.1:{self.ports['commerce']}",
                     "twin": f"http://127.0.0.1:{self.ports['twin']}"}
        self.secrets = {k: secrets.token_urlsafe(32) for k in ("commerce", "insar", "twin")}
        self.outbox = self.dir / "sms-outbox.jsonl"

    # processes
    def spawn(self, name: str, argv, env: dict, cwd: Path) -> None:
        self.specs[name] = (argv, env, cwd)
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

    def start_service(self, name: str, health: str) -> None:
        self.spawn(name, *self.specs[name])
        self.wait(name, health)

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
        raise SystemExit(f"{name} did not come up at {url}:\n{(self.dir / (name + '.log')).read_text()[-3000:]}")

    def keys(self) -> None:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.private_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption())
        self.private_key = self.dir / "jwt-private.pem"
        self.public_key = self.dir / "jwt-public.pem"
        self.private_key.write_bytes(self.private_pem)
        os.chmod(self.private_key, 0o600)
        self.public_key.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                                  serialization.PublicFormat.SubjectPublicKeyInfo))
        # M7 security hardening: the session authority's DATABASE-assertion key (ops/db/assertions.py) — its private
        # half for the Weespas process (which serves /internal/auth here), its public half registered in the twin
        # database (build_twin), which then verifies the reviewer the twin API presents.
        from PE.ops.db import assertions as A
        signer, self.authority_public_pem = A.generate_signer(AUTHORITY_KID, A.ISSUER_AUTHORITY)
        self.authority_key = self.dir / "authority-db-assertion.pem"
        self.authority_key.write_text(signer.private_pem)
        os.chmod(self.authority_key, 0o600)

    def start(self) -> None:
        self.keys()
        self.cluster.start()
        self.cluster.admin('CREATE DATABASE "weespas"')
        self.cluster.admin('CREATE DATABASE "commerce"')
        self.cluster.admin("CREATE EXTENSION IF NOT EXISTS postgis", db="commerce")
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
            "AUTHORITY_DB_ASSERTION_KEY_PATH": str(self.authority_key), "AUTHORITY_DB_ASSERTION_KID": AUTHORITY_KID,
            "COMMERCE_PUBLIC_URL": self.urls["commerce"], "SHOPS_ON_MAP_RATE_MAX": "10000",
        }
        wcwd = self.dir / "wcwd"
        wcwd.mkdir()
        subprocess.run([venv_python("weespas"), "-c",
                        "import PE.weespas.main; from PE.weespas.core.database import create_tables; create_tables()"],
                       env={**os.environ, **self.wenv}, cwd=wcwd, check=True, capture_output=True)
        self.spawn("weespas", [venv_python("weespas"), "-m", "uvicorn", "PE.weespas.main:app", "--host", "127.0.0.1",
                               "--port", self.ports["weespas"]], self.wenv, wcwd)
        self.cenv = {
            "PYTHONPATH": str(self.root), "COMMERCE_ENV": "development", "DATABASE_URL": self.cluster.url("commerce"),
            "COMMERCE_JWT_PUBLIC_KEY_PATH": str(self.public_key), "REDIS_URL": f"{redis_url}/3",
            "WEESPAS_URL": self.urls["weespas"], "WEESPAS_INTROSPECTION_SECRET": self.secrets["commerce"],
        }
        ccwd = self.dir / "ccwd"
        ccwd.mkdir()
        self.spawn("commerce", [venv_python("commerce"), "-m", "uvicorn", "PE.commerce.main:app", "--host", "127.0.0.1",
                                "--port", self.ports["commerce"]], self.cenv, ccwd)
        self.wait("weespas", f"{self.urls['weespas']}/health")
        self.wait("commerce", f"{self.urls['commerce']}/health")
        # The Commerce database verifies the session authority's assertions (ops/db/assertions.py). Commerce's start-up
        # installed the schema (and, on this single-role development database, the verifier); register the authority's
        # public key as an operator does — under BOTH of its Commerce bindings (dev/e2e/assertion_keys.py):
        #   ws2-e2e-authority          profile commerce-tenant   every tenant-scoped request (the first shop creation
        #                              failed with "unknown key" while only the review id was registered)
        #   ws2-e2e-authority.review   profile commerce-review   OD-30 acceptances
        # The presenter is this stack's one database role — a production stack names commerce_app / commerce_references.
        from sqlalchemy import create_engine
        from PE.ops.db import assertions as A
        from assertion_keys import commerce_registrations, register, registered
        eng = create_engine(self.cluster.url("commerce"))
        try:
            with eng.begin() as c:
                role = c.execute(text("SELECT session_user::text")).scalar()
                self.commerce_key_plan = commerce_registrations(AUTHORITY_KID, presenter=role)
                register(c, self.authority_public_pem, self.commerce_key_plan)
                self.commerce_keys = registered(c, A.AUD_COMMERCE)
        finally:
            eng.dispose()

    def start_twin_api(self, db) -> None:
        env = {"PYTHONPATH": str(self.root), "TWIN_ENV": "development", "TWIN_STATEMENT_TIMEOUT_MS": "30000",
               "TWIN_DATABASE_URL": db.url(db.model.readonly[0]), "TWIN_REVIEW_DATABASE_URL": db.url(db.model.submitter_roles[0]),
               "TWIN_JWT_PUBLIC_KEY_PATH": str(self.public_key), "TWIN_JWT_SCOPE": SCOPE,
               "TWIN_WEESPAS_URL": self.urls["weespas"], "TWIN_WEESPAS_INTROSPECTION_SECRET": self.secrets["twin"]}
        self.spawn("twin", [sys.executable, "-m", "PE.twin.api", "--port", self.ports["twin"]], env, self.dir)
        self.wait("twin", f"{self.urls['twin']}/readyz")

    def stop(self) -> None:
        for name in list(self.procs):
            try:
                self.stop_service(name)
            except Exception:                                    # noqa: BLE001 — best effort at teardown
                pass
        for f in self.dir.glob("*.log"):
            shutil.copy(f, self.out / f.name)
        self.cluster.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    # helpers that run a service's own tool, as the operator does
    def tool(self, service: str, *args: str) -> subprocess.CompletedProcess:
        env = {"weespas": self.wenv, "commerce": self.cenv}[service]
        return subprocess.run([venv_python(service), "-m", f"PE.{service}.scripts.building_references", *args],
                              env={**os.environ, **env}, cwd=self.dir, capture_output=True, text=True, timeout=300)

    def link(self, db, bundle: Path, result: Path, *, replace: bool = False) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONPATH": str(self.root), "TWIN_DATABASE_URL": db.url(db.model.readwrite[0])}
        env.pop("DATABASE_URL", None)
        return subprocess.run([sys.executable, "-m", "PE.twin.identity", "link-references", str(bundle), "--out", str(result),
                               *(["--replace"] if replace else [])],
                              env=env, cwd=self.dir, capture_output=True, text=True, timeout=300)

    def weespas_sql(self, code: str) -> str:
        """A test-environment seed step in the Weespas interpreter (roles and agent profiles: no API grants them)."""
        r = subprocess.run([venv_python("weespas"), "-c", code], env={**os.environ, **self.wenv}, cwd=self.dir,
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise SystemExit(f"weespas seed failed: {r.stderr[-2000:]}")
        return r.stdout.strip()


# ---- accounts --------------------------------------------------------------------------------------------------------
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
    email = f"{tag}-{secrets.token_hex(4)}@ws2-e2e.example"
    r = httpx.post(f"{w}/auth/register", json={"name": f"WS2 {tag}", "email": email, "phone": phone, "password": PASSWORD})
    assert r.status_code == 202, r.text
    done = httpx.post(f"{w}/auth/register/verify", json={"registration_id": r.json()["registration_id"], "otp": code_for(stack, phone)})
    assert done.status_code == 201, done.text
    token = done.json()["token"]
    return {"tag": tag, "token": token, "sub": claims(token)["sub"], "email": email}


def telemetry(stack: Stack, user: dict) -> str:
    r = httpx.get(f"{stack.urls['weespas']}/api/v1/insar/session-token", headers=bearer(user["token"]))
    assert r.status_code == 200, r.text
    return r.json()["token"]


def commerce_token(stack: Stack, user: dict) -> str:
    r = httpx.get(f"{stack.urls['weespas']}/api/v1/commerce/session-token", headers=bearer(user["token"]))
    assert r.status_code == 200, r.text
    return r.json()["token"]


def grant(stack: Stack, user: dict, role: str, *, agent: bool = False) -> None:
    stack.weespas_sql(f"""
from PE.weespas.core.database import SessionLocal
from PE.weespas.models.user import User, UserRole, UserRoleRow
from PE.weespas.models.property import Agent
db = SessionLocal()
u = db.query(User).filter(User.id == {user['sub']!r}).one()
u.role = UserRole({role!r})
db.query(UserRoleRow).filter(UserRoleRow.user_id == u.id).delete()
db.add(UserRoleRow(user_id=u.id, role={role!r}))
if {agent!r}:
    a = Agent(agent_name=u.name, agent_phone_number=u.phone, email=u.email)
    db.add(a); db.flush(); u.agent_id = a.id
db.commit()
""")


# ---- the scenario ----------------------------------------------------------------------------------------------------
def build_twin(stack: Stack, work: Path):
    """A twin database as production makes one, with SYNTHETIC admitted buildings: FAR (alone), DUP-G and DUP-M (two
    identities whose footprints overlap: a point in both is ambiguous), and a dwelling registered under FAR."""
    info = F.build_raw(work / "raw", ws1_extra())
    run_a, _, _ = build_m4_run(work, raw=work / "raw", info=info)
    runs = {"a": run_a, "manifest_a": json.loads((Path(run_a) / "run-manifest.json").read_text())}
    C.provision(stack.cluster, "twin")
    db = C.TwinDB(stack.cluster, "twin", P.TWIN)
    from PE.ops.db import assertions as A
    su = db.superuser()
    try:
        with su.begin() as c:                              # as an operator registers the authority's public key
            prof = A.PROFILES["twin-session"]
            A.register_key(c, kid=AUTHORITY_KID, issuer=prof["issuer"], audience=prof["audience"],
                           public_pem=stack.authority_public_pem, purposes=prof["purposes"],
                           presenters=list(prof["presenters"]))
    finally:
        su.dispose()
    db.migrate()
    ops = Ops(db, runs)
    ops.import_run("a")
    install_policies(db)
    far = ops.admit(ops.candidate("FAR"))
    dup_g = ops.admit(ops.candidate("DUP"))
    dup_m = ops.admit(ops.candidate("DUP", "microsoft"))
    merge_a = ops.admit(ops.candidate("MERGE_A"))          # M7: a building that is later absorbed by a physical merge
    prov = simulated_provenance(db)
    w = db.worker()
    try:
        dwelling = H.register_unit(w, kind="dwelling", provenance_uid=prov, basis="synthetic", actor_subject="ws2-e2e",
                                   idempotency_key="ws2-e2e-dwelling", parent_wsp_id=far.wsp_id,
                                   attributes={"level": 1, "unit_label": "1A"},
                                   geometry="SRID=4326;POINT(%s %s)" % point(SCENARIO["FAR"]))["wsp_id"]
    finally:
        w.dispose()
    return db, ops, {"FAR": far.wsp_id, "DUP_G": dup_g.wsp_id, "DUP_M": dup_m.wsp_id, "MERGE_A": merge_a.wsp_id,
                     "DWELLING": dwelling}


def twin_audit(db) -> list:
    eng = db.superuser()
    try:
        with eng.connect() as c:
            return [tuple(r) for r in c.execute(text(
                "SELECT subject, role, action, reason FROM restricted_access_audit ORDER BY at"))]
    finally:
        eng.dispose()


def designate_twin_reviewer(db, subject: str) -> None:
    """The migration credential records a designation (twin_operator_designation is migration-only) — standing in for
    the Owner's decision, in this throwaway stack only."""
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("INSERT INTO twin_operator_designation (subject, capability, action, designated_by, "
                           "approval_reference) VALUES (:s, 'identity_review', 'designate', 'ws2-e2e TEST FIXTURE "
                           "(synthetic account)', 'TEST-ONLY')"), {"s": subject})
    finally:
        eng.dispose()


def twin_reviewer_cannot_write_audit(db) -> bool:
    eng = db.engine(db.model.submitter_roles[0])
    try:
        with eng.begin() as c:
            c.execute(text("INSERT INTO restricted_access_audit (subject, role, action, reason, request_id) VALUES "
                           "('someone-else', 'admin', 'asset.read_restricted', 'framing', 'req-ws2-forged')"))
        return False
    except Exception as exc:                                     # noqa: BLE001
        return "permission denied" in str(exc)
    finally:
        eng.dispose()


def twin_state(db) -> dict:
    eng = db.superuser()
    try:
        with eng.connect() as c:
            return {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar()  # nosec B608: literal table names below
                    for t in ("asset", "asset_geometry_version", "asset_xref", "asset_lineage", "identity_admission", "wsp_identity_ledger")}
    finally:
        eng.dispose()


def documents_checks(stack: Stack, W: str, listing_id: str, owner: dict, other_agent: dict, plain: dict, staff: dict) -> None:
    """Owner-controlled visibility of an uploaded floor plan, over the real Weespas process (privacy policy §2.3,
    owner clarification of 2026-12-02): nothing is stored without an informed choice; public, private and
    interested-users-only are each enforced on the list AND the download; a refusal never says the document exists."""
    pdf = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF ws2-e2e floor plan"
    base = f"{W}/properties/{listing_id}/documents"
    files = lambda: {"file": ("plan.pdf", pdf, "application/pdf")}  # noqa: E731
    fan = signup(stack, "interested")                               # an ordinary user who will save the listing

    def docs(user=None):
        return httpx.get(base, headers=bearer(user["token"]) if user else None, timeout=15)

    def download(doc_id, user=None):
        return httpx.get(f"{base}/{doc_id}/file", headers=bearer(user["token"]) if user else None, timeout=15)

    r = httpx.post(base, headers=bearer(owner["token"]), files=files(), data={"kind": "floor_plan"}, timeout=15)
    body = r.json() if r.status_code == 409 else {}
    detail = body.get("detail") or {}
    check("documents: an upload without a choice stores nothing and answers with the three choices explained (private pre-selected)",
          r.status_code == 409 and detail.get("code") == "confirmation_required" and detail.get("default_visibility") == "private"
          and sorted(o["visibility"] for o in detail.get("options", [])) == ["interested", "private", "public"]
          and docs(owner).json() == [], r.text[:400])
    private_option = next((o for o in detail.get("options", []) if o["visibility"] == "private"), {})
    interested_option = next((o for o in detail.get("options", []) if o["visibility"] == "interested"), {})
    text_private, text_interested = " ".join(private_option.get("consequences", [])), " ".join(interested_option.get("consequences", []))
    check("documents: the owner is told, before confirming, that private time does not count and when a never-available floor plan is deleted",
          "does not count" in text_private and "deleted on" in text_private and "4 months" in text_private, text_private)
    check("documents: the owner is told that interested-users-only is not public and counts as available",
          "not public" in " ".join([interested_option.get("who_can_see", ""), text_interested]) and "counts" in text_interested
          and interested_option.get("counts_towards_availability") is True, interested_option)
    r = httpx.post(base, headers=bearer(owner["token"]), files=files(),
                   data={"kind": "floor_plan", "visibility": "public"}, timeout=15)
    check("documents: a choice that was not confirmed stores nothing either", r.status_code == 409 and docs(owner).json() == [], r.status_code)
    for name, who in (("another agent", other_agent), ("an ordinary user", plain), ("staff", staff)):
        r = httpx.post(base, headers=bearer(who["token"]), files=files(),
                       data={"kind": "floor_plan", "visibility": "public", "acknowledged": "true"}, timeout=15)
        check(f"documents: {name} cannot upload to the owner's listing", r.status_code in (401, 403, 404) and docs(owner).json() == [], r.status_code)

    r = httpx.post(base, headers=bearer(owner["token"]), files=files(),
                   data={"kind": "floor_plan", "title": "Ground floor", "visibility": "private", "acknowledged": "true"}, timeout=15)
    check("documents: the owner uploads a floor plan as private after confirming", r.status_code == 201 and r.json().get("visibility") == "private", r.text[:300])
    doc_id = r.json().get("id")
    ghost = download("00000000-0000-4000-8000-000000000000", plain)

    def outsiders_refused(label: str, people) -> None:
        for name, who in people:
            listed, got = docs(who), download(doc_id, who)
            check(f"documents ({label}): {name} neither sees nor downloads it — the same answer as a document that does not exist",
                  listed.status_code == 200 and listed.json() == [] and got.status_code == 404 and got.text == ghost.text
                  and b"%PDF" not in got.content, (listed.text[:200], got.status_code, got.text[:200]))

    everyone = (("an anonymous visitor", None), ("an ordinary user", plain), ("another agent", other_agent), ("staff", staff),
                ("a user who has not shown interest", fan))
    outsiders_refused("private", everyone)
    mine = download(doc_id, owner)
    check("documents (private): the owner downloads exactly the bytes uploaded", mine.status_code == 200 and mine.content == pdf, mine.status_code)

    change = lambda **body: httpx.put(f"{base}/{doc_id}/visibility", headers=bearer(owner["token"]), json=body, timeout=15)  # noqa: E731
    r = change(visibility="interested")
    check("documents: changing the choice without confirming changes nothing (409, still private)",
          r.status_code == 409 and download(doc_id, plain).status_code == 404, r.status_code)
    r = httpx.put(f"{base}/{doc_id}/visibility", headers=bearer(other_agent["token"]), json={"visibility": "public", "acknowledged": True}, timeout=15)
    check("documents: another agent cannot change the owner's choice", r.status_code in (401, 403, 404) and download(doc_id, plain).status_code == 404, r.status_code)
    r = change(visibility="interested", acknowledged=True)
    check("documents: the owner switches to interested users only", r.status_code == 200, r.text[:300])
    outsiders_refused("interested users only", everyone)
    saved = httpx.post(f"{W}/favorites", headers=bearer(fan["token"]), json={"property_id": listing_id}, timeout=15)
    listed, got = docs(fan), download(doc_id, fan)
    check("documents (interested users only): a user who saved the listing sees and downloads it",
          saved.status_code == 201 and [d["id"] for d in listed.json()] == [doc_id] and got.status_code == 200 and got.content == pdf,
          (saved.status_code, listed.text[:200], got.status_code))
    leaked = json.dumps(listed.json())
    check("documents: what a user is shown carries no uploader, no file name from the owner's computer and no storage location",
          owner["sub"] not in leaked and "plan.pdf" not in leaked and "storage" not in leaked and "uploaded_by" not in leaked, leaked[:300])
    outsiders_refused("interested users only", everyone[:4])           # …and still nobody else
    gone = httpx.delete(f"{W}/favorites/{listing_id}", headers=bearer(fan["token"]), timeout=15)
    check("documents (interested users only): the interest withdrawn, the access ends",
          gone.status_code == 204 and download(doc_id, fan).status_code == 404, gone.status_code)

    r = change(visibility="public", acknowledged=True)
    anon, user = download(doc_id), download(doc_id, plain)
    check("documents: the owner makes it public — anyone can open it, signed in or not",
          r.status_code == 200 and anon.status_code == 200 and anon.content == pdf and user.status_code == 200
          and [d["id"] for d in docs().json()] == [doc_id], (r.status_code, anon.status_code, user.status_code))
    view = httpx.get(f"{base}/{doc_id}", headers=bearer(owner["token"]), timeout=15).json()
    history = [(e["event_type"], e["visibility"]) for e in view.get("events", [])]
    check("documents: the owner's record keeps the history of the choices (what availability is computed from)",
          history == [("uploaded", "private"), ("visibility_changed", "interested"), ("visibility_changed", "public")]
          and all(e["acknowledged_consequences"] for e in view["events"]), history)
    static = httpx.get(f"{stack.urls['weespas']}/uploads/private_documents/", timeout=15)
    check("documents: the public file mount does not serve the document store", static.status_code in (404, 405) and b"%PDF" not in static.content,
          static.status_code)
    r = change(visibility="private", acknowledged=True)
    check("documents: made private again, it is closed to everyone but the owner at once",
          r.status_code == 200 and download(doc_id).status_code == 404 and download(doc_id, plain).status_code == 404
          and download(doc_id, owner).status_code == 200 and docs().json() == [], r.status_code)
    detail_page = httpx.get(f"{W}/properties/{listing_id}", headers=bearer(plain["token"]), timeout=15)
    check("documents: the public listing page says nothing about the private document", detail_page.status_code == 200
          and doc_id not in detail_page.text and "Ground floor" not in detail_page.text, detail_page.status_code)


def run(stack: Stack, work: Path) -> dict:
    W, CM, T = (f"{stack.urls['weespas']}/api/v1", f"{stack.urls['commerce']}/api/v1", stack.urls["twin"])
    print("[ws2-e2e] twin: synthetic buildings", flush=True)
    db, ops, B = build_twin(stack, work)
    far, near_far = point(SCENARIO["FAR"]), point((SCENARIO["FAR"][0] + 60, SCENARIO["FAR"][1] + 60, 0, 0))
    overlap, g_only = point((704, 1450, 16, 10)), point((700, 1450, 3, 10))

    # M7 release-gate closure: the Commerce database holds the authority's key under BOTH bindings, each with its own
    # purpose — what the database itself reports (pe_auth.issuer_key), against the authoritative profiles.
    from PE.ops.db import assertions as DBA
    tenant, review = DBA.PROFILES["commerce-tenant"], DBA.PROFILES["commerce-review"]
    keys, role = stack.commerce_keys, stack.commerce_key_plan[0]["presenters"]
    check("commerce DB: the authority's key is registered for the tenant purpose and, separately, for the review purpose",
          keys == {AUTHORITY_KID: (tenant["issuer"], tenant["audience"], ("tenant",), role, True),
                   AUTHORITY_KID + ".review": (review["issuer"], review["audience"], ("building_review",), role, True)}, keys)
    check("commerce DB: neither registration carries the other's purpose (one key id = one purpose binding)",
          all(len(v[2]) == 1 for v in keys.values()) and keys[AUTHORITY_KID][2] != keys[AUTHORITY_KID + ".review"][2], keys)

    print("[ws2-e2e] accounts, listings and shops through the HTTP APIs", flush=True)
    agent_a, agent_b, plain, staff, seller = (signup(stack, t) for t in ("agent-a", "agent-b", "user", "staff", "seller"))
    seller2, owner3 = signup(stack, "seller-two"), signup(stack, "owner-no-shop")
    grant(stack, agent_a, "agent", agent=True)
    grant(stack, agent_b, "agent", agent=True)
    grant(stack, staff, "staff")
    stack.weespas_sql("""
from PE.weespas.core.database import SessionLocal
from PE.weespas.models.property import PropertyCategory
db = SessionLocal()
if db.query(PropertyCategory).filter(PropertyCategory.slug == 'house').first() is None:
    db.add(PropertyCategory(name='House', slug='house')); db.commit()
""")

    def listing(user: dict, title: str, lon: float, lat: float) -> str:
        r = httpx.post(f"{W}/properties", headers=bearer(user["token"]), json={
            "title": title, "price": 1_000_000, "listing_type": "sale", "category": "house", "location_name": "Nairobi (synthetic)",
            "latitude": lat, "longitude": lon})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    L = {"IN_FAR": listing(agent_a, "In FAR", *far), "NOWHERE": listing(agent_a, "Outside every footprint", *near_far),
         "OVERLAP": listing(agent_a, "In two footprints", *overlap), "B_IN_FAR": listing(agent_b, "Agent B, in FAR", *far)}
    ctok = commerce_token(stack, seller)

    def shop(name: str, lon: float, lat: float) -> str:
        r = httpx.post(f"{CM}/shops", headers=bearer(ctok), json={"name": name, "display_name": "WS2 seller", "lat": lat, "lng": lon})
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    S = {"FAR_1": shop("Duka one", *far), "FAR_2": shop("Duka two", *far), "G_ONLY": shop("Duka G", *g_only),
         "NOWHERE": shop("Duka nowhere", *near_far)}

    # M7 / WP-C7: a second, independent owner registers a business and opens shops under it — one in FAR (the building
    # the first seller's two shops are in), one in another building, one that has no point yet. A third account
    # registers a business and opens nothing.
    ctok2, ctok3 = commerce_token(stack, seller2), commerce_token(stack, owner3)
    registration = f"PVT-{secrets.token_hex(4).upper()}/2026"

    def business(tok: str, **body) -> dict:
        r = httpx.post(f"{CM}/businesses", headers=bearer(tok), json=body)
        assert r.status_code == 201, r.text
        return r.json()

    def shop_of(tok: str, business_id: str, name: str, lonlat=None, **details) -> str:
        body = {"name": name, "display_name": "WS2 second seller", "business_id": business_id, **details}
        if lonlat is not None:
            body.update(lng=lonlat[0], lat=lonlat[1])
        r = httpx.post(f"{CM}/shops", headers=bearer(tok), json=body)
        assert r.status_code == 201, r.text
        return str(r.json()["id"])

    def businesses_of(tok: str) -> dict:
        """business_id → {shop_id: wsp_id} of everything the owner has (the owner's own view)."""
        out = {}
        for b in httpx.get(f"{CM}/businesses", headers=bearer(tok)).json()["businesses"]:
            shops_ = httpx.get(f"{CM}/businesses/{b['business_id']}/shops", headers=bearer(tok)).json()["shops"]
            out[b["business_id"]] = {s_["shop_id"]: s_["wsp_id"] for s_ in shops_}
        return out

    biz2 = business(ctok2, trading_name="Second Seller Traders", legal_name="Second Seller Traders Limited",
                    registration_reference=registration)
    biz3 = business(ctok3, trading_name="Not open yet")
    merge_pt = point(SCENARIO["MERGE_A"])
    S.update({"FAR_3": shop_of(ctok2, biz2["business_id"], "Duka three", far, floor="1", unit="12", entrance="north gate"),
              "MERGE": shop_of(ctok2, biz2["business_id"], "Duka merge", merge_pt, floor="G", unit="2"),
              "UNMAPPED": shop_of(ctok2, biz2["business_id"], "Duka opening soon")})
    r = httpx.post(f"{CM}/businesses", headers=bearer(ctok2),
                   json={"trading_name": "Again", "registration_reference": registration.lower().replace("-", " ")})
    check("commerce (M7): the same owner registering the same registration reference again is refused (409) — "
          "a business is a duplicate by ITS key", r.status_code == 409, r.text[:200])
    r = httpx.post(f"{CM}/shops", headers=bearer(ctok), json={"name": "squat", "display_name": "x", "lat": far[1], "lng": far[0],
                                                             "business_id": biz2["business_id"]})
    check("commerce (M7): a seller cannot open a shop under another owner's business (404, as if it did not exist)",
          r.status_code == 404 and httpx.get(f"{CM}/businesses/{biz2['business_id']}", headers=bearer(ctok)).status_code == 404,
          r.status_code)

    print("[ws2-e2e] export → twin link-references → apply", flush=True)
    before_link = twin_state(db)
    results = {}
    for svc, source in (("weespas", "weespas.property"), ("commerce", "commerce.shop")):
        bundle, result = work / f"{svc}-bundle.json", work / f"{svc}-result.json"
        e = stack.tool(svc, "export", "--out", str(bundle))
        check(f"{svc}: export exits 0 and writes an owner-only bundle", e.returncode == 0 and (bundle.stat().st_mode & 0o777) == 0o600,
              e.stderr or e.stdout)
        k = stack.link(db, bundle, result)
        check(f"twin: link-references of the {svc} bundle exits 0 (twin_worker)", k.returncode == 0, k.stderr)
        res = json.loads(result.read_text())
        results[svc] = {r["external_id"]: r for r in res["results"]}
        a = stack.tool(svc, "apply", str(result))
        check(f"{svc}: apply exits 0", a.returncode == 0, a.stderr or a.stdout)
        if svc == "weespas":
            check("weespas: the apply summary names no wsp_id and no coordinate", "wsp:" not in a.stdout and str(far[0])[:7] not in a.stdout,
                  a.stdout)
    after_link = twin_state(db)
    wr, cr = results["weespas"], results["commerce"]
    check("twin: references link listings and shops to EXISTING buildings — no asset, admission or ledger row is created",
          all(after_link[t] == before_link[t] for t in ("asset", "asset_geometry_version", "identity_admission", "wsp_identity_ledger")),
          (before_link, after_link))
    check("twin: listing in FAR → FAR; agent B's listing in FAR → FAR",
          (wr[L["IN_FAR"]]["status"], wr[L["IN_FAR"]]["wsp_id"], wr[L["B_IN_FAR"]]["wsp_id"]) == ("linked", B["FAR"], B["FAR"]), wr)
    check("twin: listing outside every footprint → unresolved, no wsp_id", (wr[L["NOWHERE"]]["status"], wr[L["NOWHERE"]]["wsp_id"]) == ("unresolved", None))
    check("twin: listing in two footprints → ambiguous, no wsp_id, both candidates named",
          (wr[L["OVERLAP"]]["status"], wr[L["OVERLAP"]]["wsp_id"]) == ("ambiguous", None)
          and sorted(wr[L["OVERLAP"]]["candidates"]) == sorted([B["DUP_G"], B["DUP_M"]]), wr[L["OVERLAP"]])
    check("twin: two shops of one seller in FAR → FAR; shop in G only → DUP-G; shop outside → unresolved",
          [cr[S[k]]["wsp_id"] for k in ("FAR_1", "FAR_2", "G_ONLY", "NOWHERE")] == [B["FAR"], B["FAR"], B["DUP_G"], None], cr)
    check("twin: no reference names the dwelling", B["DWELLING"] not in json.dumps(results))

    # a second round changes nothing (idempotent end to end)
    for svc in ("weespas", "commerce"):
        bundle, result = work / f"{svc}-bundle-2.json", work / f"{svc}-result-2.json"
        stack.tool(svc, "export", "--out", str(bundle))
        stack.link(db, bundle, result)
        res2 = json.loads(result.read_text())
        a = stack.tool(svc, "apply", str(result))
        check(f"{svc}: a second export / link / apply round changes nothing (twin changed 0)", res2["changed"] == 0 and a.returncode == 0,
              (res2["counts"], a.stdout))
    check("twin: the second round added no reference row", twin_state(db)["asset_xref"] == after_link["asset_xref"])

    # ---- M7 / WP-C7: three identities ------------------------------------------------------------------------------
    print("[ws2-e2e] M7: building / business / shop identities", flush=True)
    check("twin (M7): the second owner's shop in FAR → FAR; its shop in MERGE-A → MERGE-A; its shop without a point is "
          "exported as unlink and is in no building",
          (cr[S["FAR_3"]]["wsp_id"], cr[S["MERGE"]]["wsp_id"], cr[S["UNMAPPED"]]["action"], cr[S["UNMAPPED"]]["status"],
           cr[S["UNMAPPED"]]["wsp_id"]) == (B["FAR"], B["MERGE_A"], "unlink", "not_linked", None), cr)
    mine1, mine2, mine3 = businesses_of(ctok), businesses_of(ctok2), businesses_of(ctok3)
    initial = next(iter(mine1))                                # the first seller's business (its shops named none)
    check("commerce (M7): ONE business operates shops in TWO buildings (the first seller's: FAR and DUP-G)",
          len(mine1) == 1 and {mine1[initial][S[k]] for k in ("FAR_1", "FAR_2", "G_ONLY")} == {B["FAR"], B["DUP_G"]}
          and mine1[initial][S["NOWHERE"]] is None, mine1)
    check("commerce (M7): the registered business also has shops in two buildings, and one shop in none",
          mine2 == {biz2["business_id"]: {S["FAR_3"]: B["FAR"], S["MERGE"]: B["MERGE_A"], S["UNMAPPED"]: None}}, mine2)
    check("commerce (M7): a business exists with no shop at all", mine3 == {biz3["business_id"]: {}}, mine3)
    raw = httpx.post(f"{CM}/shops/by-building", headers=bearer(commerce_token(stack, plain)), json={"wsp_ids": [B["FAR"]]})
    listed = {s_["shop_id"]: s_ for s_ in raw.json()["shops"]}
    check("commerce (M7): ONE building lists THREE shops of TWO businesses, each a separate item with its own shop_id "
          "and business_id",
          sorted(listed) == sorted(S[k] for k in ("FAR_1", "FAR_2", "FAR_3"))
          and listed[S["FAR_1"]]["business_id"] == listed[S["FAR_2"]]["business_id"] == initial
          and listed[S["FAR_3"]]["business_id"] == biz2["business_id"] != initial, raw.text[:600])
    check("commerce (M7): the published location details ride with the shop (floor, unit, entrance)",
          (listed[S["FAR_3"]]["floor"], listed[S["FAR_3"]]["unit"], listed[S["FAR_3"]]["entrance"]) == ("1", "12", "north gate"),
          listed.get(S["FAR_3"]))
    check("commerce (M7): building discovery discloses no private business record (registration reference, legal name, "
          "owner)", registration not in raw.text and "Limited" not in raw.text and seller2["sub"] not in raw.text
          and seller["sub"] not in raw.text and "registration" not in raw.text and "owner" not in raw.text, raw.text[:400])
    everywhere = httpx.post(f"{CM}/shops/by-building", headers=bearer(commerce_token(stack, plain)),
                            json={"wsp_ids": [B[k] for k in ("FAR", "DUP_G", "DUP_M", "MERGE_A")]}).json()["shops"]
    check("commerce (M7): the shop without a point and the shop outside every footprint are in no building's list",
          not {S["UNMAPPED"], S["NOWHERE"]} & {s_["shop_id"] for s_ in everywhere} and len(everywhere) == 5, everywhere)
    own = httpx.get(f"{CM}/businesses/{biz2['business_id']}", headers=bearer(ctok2)).json()
    check("commerce (M7): the owner — and only the owner — reads the private business record",
          own.get("registration_reference") == registration and own.get("owner_user_uuid") == seller2["sub"]
          and httpx.get(f"{CM}/businesses/{biz2['business_id']}", headers=bearer(commerce_token(stack, plain))).status_code in (403, 404),
          own)

    # ---- M7: a shop and an InSAR building record resolve to the SAME registry building --------------------------------
    # M7's InSAR summaries are keyed by the registry `wsp_id` that an InSAR building record resolves to through its
    # native reference (`insar.building_id`). The reference below is registered through the same bundle mechanism the
    # applications use; the bundle is written here as the InSAR producer writes one (twin/identity/references.py).
    # It carries a record key and a point — no measurement — and nothing of it goes to Commerce.
    insar_doc = {"format": R.BUNDLE_FORMAT, "source_id": "insar.building_id", "producer": "insar",
                 "source_version": "gen-ws2-e2e-synthetic", "actor": "ws2-e2e (as the InSAR producer)",
                 "references": [{"external_id": "insar:ws2e2e:building:1", "action": "link", "lon": far[0], "lat": far[1]},
                                {"external_id": "insar:ws2e2e:building:2", "action": "link", "lon": g_only[0], "lat": g_only[1]}]}
    insar_doc["bundle_sha256"] = R.body_sha256(insar_doc)
    insar_bundle, insar_result = work / "insar-bundle.json", work / "insar-result.json"
    R.write_private(insar_bundle, insar_doc)
    k = stack.link(db, insar_bundle, insar_result)
    ir = {x["external_id"]: x for x in json.loads(insar_result.read_text())["results"]} if k.returncode == 0 else {}
    check("twin (M7): an InSAR building record is registered through the same reference bundle and links to the building "
          "its point is in", k.returncode == 0 and [ir.get(f"insar:ws2e2e:building:{n}", {}).get("status") for n in (1, 2)] == ["linked"] * 2,
          k.stderr or ir)
    eng = db.worker()
    try:
        with eng.connect() as c:
            registry = {name: R.resolve(c, src, ext) for name, src, ext in (
                ("insar_1", "insar.building_id", "insar:ws2e2e:building:1"), ("insar_2", "insar.building_id", "insar:ws2e2e:building:2"),
                ("shop_far_1", "commerce.shop", S["FAR_1"]), ("shop_far_3", "commerce.shop", S["FAR_3"]),
                ("shop_g", "commerce.shop", S["G_ONLY"]), ("shop_unmapped", "commerce.shop", S["UNMAPPED"]))}
    finally:
        eng.dispose()
    stored = {key: httpx.get(f"{CM}/shops/{S[key]}/building", headers=bearer(commerce_token(stack, plain))).json()
              for key in ("FAR_1", "FAR_3", "G_ONLY")}
    check("M7 integration: a Commerce shop's building reference and the InSAR record of that building resolve to the SAME "
          "registry wsp_id (shops of two businesses in FAR; the shop in DUP-G)",
          registry["insar_1"] == registry["shop_far_1"] == registry["shop_far_3"] == B["FAR"]
          == ir.get("insar:ws2e2e:building:1", {}).get("wsp_id")
          and registry["insar_2"] == registry["shop_g"] == B["DUP_G"] and registry["shop_unmapped"] is None, registry)
    check("M7 integration: what Commerce STORED for each shop is that same registry building",
          all(stored[key]["status"] == "linked" for key in stored)
          and (stored["FAR_1"]["wsp_id"], stored["FAR_3"]["wsp_id"], stored["G_ONLY"]["wsp_id"])
          == (registry["insar_1"], registry["insar_1"], registry["insar_2"]), stored)
    commerce_bundle_text = (work / "commerce-bundle.json").read_text() + (work / "commerce-result.json").read_text()
    check("M7 integration: nothing of InSAR reaches Commerce — its bundle, the result it applied and its discovery answer "
          "name no InSAR record", "insar" not in commerce_bundle_text and "insar" not in raw.text.lower(),
          "an InSAR identifier appeared in a Commerce document")
    forged = dict(insar_doc, producer="commerce", references=[{"external_id": "insar:ws2e2e:building:1", "action": "unlink"}])
    forged["bundle_sha256"] = R.body_sha256(forged)
    R.write_private(work / "forged-bundle.json", forged)
    k = stack.link(db, work / "forged-bundle.json", work / "forged-result.json")
    eng = db.worker()
    try:
        with eng.connect() as c:
            still = R.resolve(c, "insar.building_id", "insar:ws2e2e:building:1")
    finally:
        eng.dispose()
    check("twin (M7): a bundle in which Commerce names an InSAR reference is refused whole — an application exports "
          "references of its own identifiers only", k.returncode != 0 and still == B["FAR"], (k.returncode, k.stderr[-200:]))

    print("[ws2-e2e] service lookup through Weespas (real Commerce behind it)", flush=True)
    ta, tb, tu, ts = (telemetry(stack, u) for u in (agent_a, agent_b, plain, staff))

    def lookup(tok: str, **q) -> httpx.Response:
        return httpx.get(f"{W}/insar/shops/by-building", headers=bearer(tok), params=q, timeout=15)

    two = sorted([S["FAR_1"], S["FAR_2"], S["FAR_3"]])     # M7: every shop of FAR — two of one business, one of another
    by_listing = lookup(ta, listing_id=L["IN_FAR"]).json()
    by_wsp = lookup(tu, wsp_id=B["FAR"]).json()
    by_shop = lookup(tu, shop_id=S["FAR_1"]).json()
    check("lookup by the owner's listing → resolved FAR, both shops of the building",
          (by_listing["resolution"], by_listing["wsp_id"], sorted(s["shop_id"] for s in by_listing["shops"])) == ("resolved", B["FAR"], two),
          by_listing)
    check("lookup by wsp_id and by a shop of the building give exactly the same shops",
          [s["shop_id"] for s in by_wsp["shops"]] == [s["shop_id"] for s in by_shop["shops"]] == [s["shop_id"] for s in by_listing["shops"]]
          and by_shop["wsp_id"] == B["FAR"], (by_wsp, by_shop))
    check("every returned shop carries the canonical building it is in", all(s["wsp_id"] == B["FAR"] for s in by_wsp["shops"]), by_wsp)
    via_weespas = {s["shop_id"]: s for s in by_wsp["shops"]}
    check("Weespas lookup (M7): every shop of the building is a separate item with its own shop_id and business_id — "
          "two businesses in one building",
          len(via_weespas) == 3 and via_weespas[S["FAR_1"]]["business_id"] == via_weespas[S["FAR_2"]]["business_id"] == initial
          and via_weespas[S["FAR_3"]]["business_id"] == biz2["business_id"]
          and (via_weespas[S["FAR_3"]]["floor"], via_weespas[S["FAR_3"]]["unit"]) == ("1", "12"), by_wsp)
    text_wsp = json.dumps(by_wsp)
    check("Weespas lookup (M7): no private business record crosses (registration reference, legal name, owner id)",
          registration not in text_wsp and "Limited" not in text_wsp and seller2["sub"] not in text_wsp
          and seller["sub"] not in text_wsp, text_wsp[:400])
    r = lookup(tu, shop_id=S["UNMAPPED"]).json()
    check("Weespas lookup (M7): a shop without a point resolves to no building and no shops",
          (r["resolution"], r["shops"], r["wsp_id"]) == ("unchecked", [], None), r)
    g = lookup(tu, wsp_id=B["DUP_G"]).json()
    m = lookup(tu, wsp_id=B["DUP_M"]).json()
    check("the overlapping neighbours stay apart: DUP-G → its one shop; DUP-M → none",
          ([s["shop_id"] for s in g["shops"]], m["shops"]) == ([S["G_ONLY"]], []), (g, m))
    for name, q, expect in (("an unresolved listing", {"listing_id": L["NOWHERE"]}, "unresolved"),
                            ("an ambiguous listing", {"listing_id": L["OVERLAP"]}, "ambiguous"),
                            ("an unresolved shop", {"shop_id": S["NOWHERE"]}, "unresolved"),
                            ("an unknown shop", {"shop_id": "999999"}, "unresolved")):
        r = lookup(ta, **q).json()
        check(f"{name} → {expect}, no shops, no building (no fallback)", (r["resolution"], r["shops"], r["wsp_id"]) == (expect, [], None), r)
    ghost = "wsp:building:01M8HR6FWM27TH6T93MWHCHKDC"
    r = lookup(tu, wsp_id=ghost).json()
    check("a well-formed wsp_id that names no building → resolved by form, no shops", r["shops"] == [], r)
    check("a malformed wsp_id → 422", lookup(tu, wsp_id="building-17").status_code == 422)
    check("two references at once → 422", lookup(tu, wsp_id=B["FAR"], shop_id=S["FAR_1"]).status_code == 422)
    other, unknown = lookup(tb, listing_id=L["IN_FAR"]), lookup(tb, listing_id="00000000-0000-4000-8000-000000000000")
    check("another agent's listing is answered exactly as an unknown listing (no oracle)",
          other.status_code == unknown.status_code == 200 and {**other.json(), "reference": None} == {**unknown.json(), "reference": None}
          and other.json()["shops"] == [] and B["FAR"] not in other.text, (other.text, unknown.text))
    check("lookup without a session → 401/403", httpx.get(f"{W}/insar/shops/by-building", params={"wsp_id": B["FAR"]}).status_code in (401, 403))

    print("[ws2-e2e] the listing's building is the owner's to read", flush=True)
    ident = lambda u: httpx.get(f"{W}/properties/{L['IN_FAR']}/building-identity", headers=bearer(u["token"]))  # noqa: E731
    mine = ident(agent_a)
    check("owner reads the listing's building identity", mine.status_code == 200 and mine.json()["wsp_id"] == B["FAR"], mine.text)
    for name, u in (("another agent", agent_b), ("an ordinary user", plain), ("staff", staff)):
        r = ident(u)
        check(f"{name} cannot read it", r.status_code in (403, 404) and "wsp:" not in r.text, r.text)
    detail = httpx.get(f"{W}/properties/{L['IN_FAR']}", headers=bearer(plain["token"]))
    check("the public listing detail carries no wsp_id", detail.status_code == 200 and "wsp:" not in detail.text, detail.status_code)

    print("[ws2-e2e] documents the owner shares: public / private / interested users only", flush=True)
    documents_checks(stack, W, L["IN_FAR"], agent_a, agent_b, plain, staff)

    print("[ws2-e2e] the twin API with REAL Weespas sessions", flush=True)
    stack.start_twin_api(db)
    tget = lambda path, tok=None, **q: httpx.get(f"{T}{path}", params=q or None, headers=bearer(tok) if tok else None, timeout=15)  # noqa: E731
    before_reads = twin_state(db)
    r = tget("/v1/xrefs/resolve", tu, source_id="commerce.shop", external_id=S["FAR_1"])
    check("twin API: a shop id resolves to its building for a signed-in user (Weespas introspection)",
          r.status_code == 200 and [a["wsp_id"] for a in r.json()["assets"]] == [B["FAR"]], r.text)
    r = tget("/v1/xrefs/resolve", tu, source_id="weespas.property", external_id=L["IN_FAR"])
    nothing = tget("/v1/xrefs/resolve", tu, source_id="weespas.property", external_id="00000000-0000-4000-8000-000000000000")
    check("twin API: a listing id resolves to nothing for an ordinary user — the same answer as an unknown listing",
          r.status_code == 200 and r.json()["assets"] == [] == nothing.json()["assets"], r.text)
    r = tget("/v1/xrefs/resolve", ts, source_id="weespas.property", external_id=L["IN_FAR"])
    check("twin API: an identity reviewer (Weespas staff, role grant in development) resolves the listing",
          r.status_code == 200 and [a["wsp_id"] for a in r.json()["assets"]] == [B["FAR"]], r.text)
    xu, xs = tget(f"/v1/assets/{B['FAR']}/xrefs", tu), tget(f"/v1/assets/{B['FAR']}/xrefs", ts)
    check("twin API: the building's references show the shops to a user, the listing only to a reviewer",
          "commerce.shop" in xu.text and "weespas.property" not in xu.text and L["IN_FAR"] not in xu.text
          and "weespas.property" in xs.text, (xu.text[:300], xs.status_code))
    lin = tget(f"/v1/assets/{B['FAR']}/lineage", tu)
    check("twin API: the building's lineage does not say a listing refers to it (user)", lin.status_code == 200 and L["IN_FAR"] not in lin.text
          and "weespas.property" not in lin.text, lin.text[:300])
    dw = tget(f"/v1/assets/{B['DWELLING']}", tu)
    gh = tget(f"/v1/assets/{ghost}", tu)
    check("twin API: the dwelling is answered to a user exactly as an identifier that was never issued (404)",
          dw.status_code == gh.status_code == 404 and dw.json()["error"]["message"] == gh.json()["error"]["message"], dw.text)
    check("twin API: a reviewer must state a reason to read the dwelling (400 without one)", tget(f"/v1/assets/{B['DWELLING']}", ts).status_code == 400)
    # M7 security hardening: the twin DATABASE takes the reviewer from the REAL session authority's assertion and
    # requires an Owner designation (twin 0021). Nobody is designated: the database refuses the staff member's read.
    reason = {"X-Access-Reason": "ws2-e2e: verifying the unit register (synthetic)"}
    refused = httpx.get(f"{stack.urls['twin']}/v1/assets/{B['DWELLING']}", headers={**bearer(ts), **reason}, timeout=30)
    check("twin DB (M7): a staff reviewer the Owner did not designate is refused by the database (403), nothing recorded",
          refused.status_code == 403 and twin_audit(db) == [], (refused.status_code, refused.text[:200]))
    designate_twin_reviewer(db, staff["sub"])                     # the SYNTHETIC staff account of this throwaway stack
    read = httpx.get(f"{stack.urls['twin']}/v1/assets/{B['DWELLING']}", headers={**bearer(ts), **reason}, timeout=30)
    check("twin DB (M7): designated, the same reviewer reads the dwelling through the real Weespas authority's assertion",
          read.status_code == 200 and read.json().get("wsp_id") == B["DWELLING"], (read.status_code, read.text[:200]))
    rows = twin_audit(db)
    check("twin DB (M7): the request and the read are attributed to the subject Weespas verified, with the stated reason",
          [r[:3] for r in rows] == [(staff["sub"], "staff", "asset.read_requested"), (staff["sub"], "staff", "asset.read_restricted")]
          and all(r[3] == reason["X-Access-Reason"] for r in rows), rows)
    check("twin DB (M7): the reviewer credential cannot write the audit trail itself (permission denied)",
          twin_reviewer_cannot_write_audit(db), "")

    # authentication and authorisation at the twin API — enforced by the twin, decided with Weespas
    now = int(time.time())
    sub = plain["sub"]
    sid = claims(tu).get("sid")
    forged = lambda **c: jwt.encode({"sub": sub, "role": "user", "scope": SCOPE, "ae": 0, "exp": now + 300, **({"sid": sid} if sid else {}), **c},  # noqa: E731
                                    stack.private_pem, algorithm="RS256")
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = f"/v1/assets/{B['FAR']}"
    for name, tok, code in (("no credential", None, 401), ("a malformed token", "not-a-token", 401),
                            ("a token signed with another key", jwt.encode({"sub": sub, "scope": SCOPE, "exp": now + 300}, other_key, algorithm="RS256"), 401),
                            ("an expired token", forged(exp=now - 60), 401),
                            ("a token of another scope (the Commerce token Weespas issued)", commerce_token(stack, plain), 401),
                            ("a token addressed to another audience", forged(aud="commerce"), 401),
                            ("a token naming another issuer", forged(iss="someone-else"), 401)):
        r = tget(path, tok)
        check(f"twin API refuses {name} ({code})", r.status_code == code and "wsp_id" not in r.text, (r.status_code, r.text[:200]))
    r = tget("/v1/review-queue", tu)
    check("twin API: an ordinary user's valid session is refused on a reviewer route (403)", r.status_code == 403, r.status_code)
    check("twin API: a reviewer's session reaches the reviewer route (200)", tget("/v1/review-queue", ts).status_code == 200)
    # a session ended at Weespas is refused by the twin at once (the role and the session come from Weespas, not the token)
    sess = claims(tu).get("sid")
    rev = httpx.delete(f"{W}/me/sessions/{sess}", headers=bearer(plain["token"]))
    after = tget(path, tu)
    check("twin API: a Weespas session that was signed out is refused (401) — the twin asks Weespas on every request",
          rev.status_code in (200, 202, 204) and after.status_code == 401, (rev.status_code, rev.text[:200], after.status_code))
    # read-only: nothing the API answered changed the registry
    check("twin API: every read above left the registry unchanged (read-only)", twin_state(db) == before_reads, (before_reads, twin_state(db)))
    eng = db.api()
    try:
        with eng.begin() as c:
            c.execute(text("UPDATE asset_xref SET valid_to = now()"))
        wrote = True
    except Exception:                                            # noqa: BLE001 — the refusal is the point
        wrote = False
    finally:
        eng.dispose()
    check("twin API credential (twin_api) cannot write a reference", not wrote)

    print("[ws2-e2e] failures: twin API down, Commerce down", flush=True)
    stack.stop_service("twin")
    r = httpx.post(f"{W}/auth/login", json={"email": plain["email"], "password": PASSWORD})
    assert r.status_code == 200, r.text
    tu2 = telemetry(stack, {**plain, "token": r.json()["token"]})    # a new sign-in: the earlier session was ended above
    r = lookup(tu2, wsp_id=B["FAR"]).json()
    r2 = lookup(ta, listing_id=L["IN_FAR"]).json()
    check("twin API down: Weespas service lookup gives the same, correct answer (the twin is not on the request path)",
          [s["shop_id"] for s in r["shops"]] == two and r2["wsp_id"] == B["FAR"] and r["partial"] is False, (r, r2))
    stack.stop_service("commerce")
    for name, q, tok in (("by wsp_id", {"wsp_id": B["FAR"]}, tu2), ("by listing", {"listing_id": L["IN_FAR"]}, ta),
                         ("by shop", {"shop_id": S["FAR_1"]}, tu2)):
        r = lookup(tok, **q)
        body = r.json() if r.status_code == 200 else {}
        check(f"Commerce down: lookup {name} answers partial with NO shops (never shops of another building)",
              r.status_code == 200 and body.get("shops") == [] and body.get("partial") is True, (r.status_code, r.text[:300]))
    stack.start_service("commerce", f"{stack.urls['commerce']}/health")
    r = lookup(tu2, wsp_id=B["FAR"]).json()
    check("Commerce back: the same shops again", [s["shop_id"] for s in r["shops"]] == two, r)

    # ---- M7 / WP-C7 (AC-C7-6): building lifecycle events in the registry move no shop and touch no business ---------
    print("[ws2-e2e] M7: a physical merge and a retirement in the registry", flush=True)
    identities_before = (businesses_of(ctok), businesses_of(ctok2), businesses_of(ctok3))
    reader = commerce_token(stack, agent_b)                 # an ordinary signed-in reader (`plain` signed out above)
    merged_into = ops.admit(ops.candidate("MERGE", "microsoft"))       # the structure MERGE-A became part of
    B["MERGE_M"] = merged_into.wsp_id
    eng = db.worker()
    try:
        LC.merge_into(eng, merged_wsp_ids=[B["MERGE_A"]], surviving_wsp_id=B["MERGE_M"], actor="ws2-e2e county officer",
                      reason="the two structures were joined into one (synthetic)", effective_date=dt.date.today())
        LC.retire(eng, B["DUP_G"], actor="ws2-e2e registrar", reason="admitted in error (synthetic)")
    finally:
        eng.dispose()

    def commerce_round(tag: str, *, replace: bool = False) -> tuple[dict, dict]:
        bundle, result = work / f"commerce-bundle-{tag}.json", work / f"commerce-result-{tag}.json"
        e = stack.tool("commerce", "export", "--out", str(bundle))
        k_ = stack.link(db, bundle, result, replace=replace)
        a_ = stack.tool("commerce", "apply", str(result))
        assert e.returncode == 0 and k_.returncode == 0 and a_.returncode == 0, (e.stderr, k_.stderr, a_.stderr)
        applied = json.loads(a_.stdout)
        # exit 0 means COMPLETE: no requested change of this round was left unapplied (a stale entry exits 3, `partial`)
        assert applied.get("status") == "complete" and applied.get("not_applied_stale", 0) == 0, applied
        return {x["external_id"]: x for x in json.loads(result.read_text())["results"]}, applied

    def building_of(shop_id: str) -> tuple:
        b_ = httpx.get(f"{CM}/shops/{shop_id}/building", headers=bearer(reader)).json()
        return b_["wsp_id"], b_["status"]

    def shops_in(wsp_id: str) -> list:
        return [s_["shop_id"] for s_ in lookup(tu2, wsp_id=wsp_id).json()["shops"]]

    twin_res, summary = commerce_round("merge")
    check("twin (M7): after the merge the registry still holds the shop's reference to the absorbed building and reports a "
          "conflict naming the surviving one; the retired building's shop is unresolved and its reference closed",
          (twin_res[S["MERGE"]]["status"], twin_res[S["MERGE"]].get("open_reference"), twin_res[S["MERGE"]].get("requested"))
          == ("conflict", B["MERGE_A"], B["MERGE_M"])
          and (twin_res[S["G_ONLY"]]["status"], twin_res[S["G_ONLY"]].get("closed_reference")) == ("unresolved", B["DUP_G"]),
          (twin_res[S["MERGE"]], twin_res[S["G_ONLY"]]))
    changes = {c_["shop_id"]: c_ for c_ in summary.get("building_changes", [])}
    check("commerce (M7): the apply REPORTS both changes for review — the merge as A → B, the retirement as A → none",
          summary.get("review_required") == 2 and set(changes) == {S["MERGE"], S["G_ONLY"]}
          and (changes[S["MERGE"]]["kind"], changes[S["MERGE"]]["previous_wsp_id"], changes[S["MERGE"]]["proposed_wsp_id"])
          == ("building_changed", B["MERGE_A"], B["MERGE_M"])
          and (changes[S["G_ONLY"]]["kind"], changes[S["G_ONLY"]]["previous_wsp_id"], changes[S["G_ONLY"]]["proposed_wsp_id"])
          == ("building_ended", B["DUP_G"], None)
          and changes[S["MERGE"]]["business_id"] == biz2["business_id"] and changes[S["G_ONLY"]]["business_id"] == initial, summary)
    check("commerce (M7): the shop of the merged building was moved NOWHERE — it holds the old building under 'conflict' and "
          "is listed in neither building", building_of(S["MERGE"]) == (B["MERGE_A"], "conflict")
          and shops_in(B["MERGE_M"]) == [] and shops_in(B["MERGE_A"]) == [], (building_of(S["MERGE"]), shops_in(B["MERGE_M"])))
    check("commerce (M7): the shop of the retired building is explicitly not linked — no neighbouring building was guessed",
          building_of(S["G_ONLY"]) == (None, "unresolved") and shops_in(B["DUP_M"]) == [], building_of(S["G_ONLY"]))
    check("commerce (M7): the merge and the retirement changed NO business and NO shop → business link (0 silent changes)",
          {b_: sorted(v) for o in identities_before for b_, v in o.items()}
          == {b_: sorted(v) for o in (businesses_of(ctok), businesses_of(ctok2), businesses_of(ctok3)) for b_, v in o.items()},
          identities_before)
    check("commerce (M7): the shops of FAR — untouched by either event — are exactly as before", shops_in(B["FAR"]) == two, shops_in(B["FAR"]))
    rv = stack.tool("commerce", "reviews")
    reviews = {x["shop_id"]: x for x in json.loads(rv.stdout)["reviews"]} if rv.returncode == 0 else {}
    check("commerce (M7): both changes are open reviews an operator can read", set(reviews) == {S["MERGE"], S["G_ONLY"]}
          and all(x["state"] == "open" for x in reviews.values()), rv.stdout[:400] or rv.stderr)
    # OD-30 (Owner direction of 2026-12-05): a review is decided only by a reviewer the Project Owner DESIGNATED,
    # identified by the subject Weespas verifies from the reviewer's own token — never by --actor, never by a role.
    reviewer = signup(stack, "reviewer")                      # a SYNTHETIC reviewer of this throwaway stack only
    tokens = stack.dir / "reviewer-tokens"
    tokens.mkdir(mode=0o700, exist_ok=True)

    def token_file(user: dict, name: str) -> str:
        f = tokens / name
        f.write_text(commerce_token(stack, user))
        f.chmod(0o600)
        return str(f)
    reviewer_token, staff_token = token_file(reviewer, "reviewer.token"), token_file(staff, "staff.token")
    merge_review = reviews[S["MERGE"]]["review_id"]
    unidentified = stack.tool("commerce", "accept", merge_review, "--actor", "ws2-e2e operator")
    as_staff = stack.tool("commerce", "accept", merge_review, "--actor", "ws2-e2e operator", "--token-file", staff_token)
    undesignated = stack.tool("commerce", "accept", merge_review, "--actor", "ws2-e2e operator", "--token-file", reviewer_token)
    check("commerce (OD-30): with nobody designated, an accept is refused — without a token, as staff, as an undesignated "
          "account — and nothing moves",
          [r.returncode for r in (unidentified, as_staff, undesignated)] == [2, 2, 2]
          and "none was presented" in unidentified.stderr and "designated" in as_staff.stderr and "designated" in undesignated.stderr
          and building_of(S["MERGE"]) == (B["MERGE_A"], "conflict"),
          [(r.returncode, r.stderr[-160:]) for r in (unidentified, as_staff, undesignated)])
    designated = stack.tool("commerce", "designate-reviewer", "--subject", reviewer["sub"], "--designated-by",
                            "ws2-e2e (synthetic, throwaway stack)", "--approval-reference", "ws2-e2e synthetic designation — test only")
    check("commerce (OD-30): a designation is recorded for the synthetic reviewer of this throwaway stack",
          designated.returncode == 0 and json.loads(designated.stdout).get("recorded") is True, designated.stderr[-300:])
    early = stack.tool("commerce", "accept", merge_review, "--actor", "ws2-e2e operator", "--token-file", reviewer_token)
    check("commerce (M7): a change the registry itself has not settled (conflict) cannot be accepted — nothing moves",
          early.returncode == 2 and "designated" not in early.stderr and building_of(S["MERGE"]) == (B["MERGE_A"], "conflict"),
          (early.returncode, early.stderr[-200:]))

    twin_res, summary = commerce_round("replace", replace=True)        # the registry settles it: link-references --replace
    check("twin (M7): with --replace the registry re-points the shop's reference to the surviving building",
          (twin_res[S["MERGE"]]["status"], twin_res[S["MERGE"]]["wsp_id"]) == ("relinked", B["MERGE_M"]), twin_res[S["MERGE"]])
    check("commerce (M7): even then the shop is NOT moved by the apply — it is held under review, the proposal on record",
          building_of(S["MERGE"]) == (B["MERGE_A"], "review") and shops_in(B["MERGE_M"]) == []
          and summary.get("review_required") == 2, (building_of(S["MERGE"]), summary.get("review_required")))
    rv = stack.tool("commerce", "reviews")
    reviews = {x["shop_id"]: x for x in json.loads(rv.stdout)["reviews"]}
    as_staff = stack.tool("commerce", "accept", reviews[S["MERGE"]]["review_id"], "--actor", "ws2-e2e operator",
                          "--token-file", staff_token)
    check("commerce (OD-30): a staff account that is not designated is refused even on a settled change — nothing moves",
          as_staff.returncode == 2 and building_of(S["MERGE"]) == (B["MERGE_A"], "review"), as_staff.stderr[-200:])
    accepted = stack.tool("commerce", "accept", reviews[S["MERGE"]]["review_id"], "--actor", "ws2-e2e operator",
                          "--token-file", reviewer_token)
    after = {s_["shop_id"]: s_ for s_ in lookup(tu2, wsp_id=B["MERGE_M"]).json()["shops"]}
    accepted_doc = json.loads(accepted.stdout) if accepted.returncode == 0 else {}
    check("commerce (M7): the designated reviewer's accept moves exactly that one shop — same shop_id, same business_id, new "
          "building; the verified reviewer is recorded beside the unverified label",
          accepted.returncode == 0 and accepted_doc.get("resolved_by") == "ws2-e2e operator"
          and accepted_doc.get("attribution", {}).get("reviewer_subject") == reviewer["sub"]
          and accepted_doc.get("attribution", {}).get("actor_label_verified") is False
          and building_of(S["MERGE"]) == (B["MERGE_M"], "linked") and list(after) == [S["MERGE"]]
          and after[S["MERGE"]]["business_id"] == biz2["business_id"], (accepted.stderr, after))
    check("commerce (M7): after the whole sequence every business has the shops it had (no merge, transfer or duplicate)",
          {b_: sorted(v) for o in identities_before for b_, v in o.items()}
          == {b_: sorted(v) for o in (businesses_of(ctok), businesses_of(ctok2), businesses_of(ctok3)) for b_, v in o.items()},
          identities_before)
    twin_res, summary = commerce_round("settled")
    check("commerce (M7): a further round changes nothing and reports only the retirement still awaiting acknowledgement",
          summary.get("changed") == 0 and summary.get("reviews_opened") == 0
          and [c_["shop_id"] for c_ in summary.get("building_changes", [])] == [S["G_ONLY"]], summary)
    return {"buildings": B, "listings": L, "shops": S, "businesses": {"first_seller_initial": initial, "registered": biz2["business_id"],
                                                                      "without_shop": biz3["business_id"]},
            "twin_counts_final": twin_state(db)}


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
    detail, status = {}, None
    try:
        try:
            stack.start()
        except Exception as exc:                                 # noqa: BLE001
            print(f"[ws2-e2e] the stack could not be started: {exc}", file=sys.stderr)
            status = 2
        if status is None:
            work = stack.dir / "work"
            work.mkdir()
            detail = run(stack, work)
    finally:
        stack.stop()
    failed = [c for c in checks if c["result"] != "PASS"]
    if status is None:
        if len(checks) < MIN_CHECKS:
            print(f"[ws2-e2e] only {len(checks)} of at least {MIN_CHECKS} checks were made: part of the suite did not run", file=sys.stderr)
        status = 0 if len(checks) >= MIN_CHECKS and not failed else 1
    doc = {"what": "M5.2 WS2 end to end: listings and shops → wsp_id → Weespas service lookup; the twin API with real Weespas sessions; "
                   "M7 / WP-C7: building / business / shop identities, the shared registry building of shops and InSAR records, "
                   "building merge and retirement reported for review",
           "started_utc": dt.datetime.fromtimestamp(t0, dt.timezone.utc).isoformat(), "seconds": round(time.time() - t0, 1),
           "evidence_class": "synthetic (artificial_test_fixture buildings; listings and shops created for the run)",
           "checks": checks, "passed": len(checks) - len(failed), "failed": len(failed), "skipped": 0,
           "minimum_checks": MIN_CHECKS, "exit": status, "interpreters": interpreters(), **detail}
    (out / "ws2-identity-e2e.json").write_text(json.dumps(doc, indent=1, default=str) + "\n")
    print(f"[ws2-e2e] {len(checks) - len(failed)} / {len(checks)} checks passed in {doc['seconds']} s → {out / 'ws2-identity-e2e.json'}")
    return status


if __name__ == "__main__":
    sys.exit(main())
