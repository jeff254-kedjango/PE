#!/usr/bin/env python3
"""Celery workers, beat and broker behaviour on REAL processes (M7 assignment §12).

Everything here is a real process: a private redis-server (>= 6.2 — Kombu 5.7 restores unacknowledged
messages with `ZRANGE … BYSCORE REV`), a throwaway PostgreSQL cluster provisioned with the production role
model (ops/db/privileges.py, installed by the migration credential like weespas/tests/postgres does), the
Celery CLI workers started by the project's own launchers (dev/weespas-celery.sh → scripts/run_workers.sh,
scripts/run_beat.sh, dev/insar-celery.sh) and tasks published through the broker. No eager mode, no mocks.

    .ci-work/venvs/weespas/bin/python dev/e2e/celery_worker_check.py \
        --redis-server ~/.local/share/pe-redis/7.2.17/bin/redis-server \
        --evidence ~/.local/share/pe-evidence/<run>/celery [--only weespas|insar] [--skip-slow]

What it proves, per service:
  Weespas  worker start-up through the launcher (schema/role verification at worker_init); every task
           registered on the workers; every task (and every beat entry) routed to a queue some worker
           consumes; representative tasks executed on the worker of their queue (auth, analytics, feeds,
           default); idempotency (property-view dedupe, verify_listing double-submit dedupe); retry policy
           to final FAILURE; rollback on failure (nothing half-written); the worker connects as
           weespas_worker and refuses to start as the superuser or the migrator; beat ticks enqueue
           (monitoring.heartbeat → Redis), the beat leader lease excludes a second beat; the launcher's
           SIGTERM handling; warm shutdown (in-flight task finishes, prefetched messages requeued);
           a lost child process (task_reject_on_worker_lost → redelivered); a hard kill of the whole worker
           (acks_late message redelivered by `restore_visible` once the visibility timeout has elapsed —
           the elapsed hour is simulated by ageing the message's unacked-index score).
           documents.retention_sweep is checked for registration / routing / schedule only, never run.
  InSAR    worker start-up through dev/insar-celery.sh; registration and the `insar` queue; a non-retried
           failure (mintpy_gate), a refused activation (join publish=True); the debounced rebuild (three
           requests → one rebuild of a synthetic AOI in a THROWAWAY INSAR_DATA_DIR); beat enqueue of
           refresh_aoi (nothing consumes it: the chain would call ASF); warm shutdown with a rebuild in
           flight; hard kill + redelivery; retry to final FAILURE (gacos_submit on an unknown AOI: fails
           before any network access) unless --skip-slow.

Exit status 0 only when every check passed. A JSON summary and every process log go to --evidence (a new
run-<timestamp> directory below it; nothing existing is overwritten). Every server and cluster it starts is
stopped and removed at the end, whatever happened.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shelve
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pgbin import pg_bin  # noqa: E402

HOST = socket.gethostname()
PROCS: list["Proc"] = []
RESULTS: list[dict] = []
EVID: Path = Path()


# ---- small helpers --------------------------------------------------------------------------------------------

def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def until(fn, timeout: float, interval: float = 0.25):
    end = time.time() + timeout
    while True:
        try:
            v = fn()
        except Exception:  # noqa: BLE001 — polling: an exception is "not yet"
            v = None
        if v:
            return v
        if time.time() >= end:
            return v
        time.sleep(interval)


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(EVID / "run.log", "a") as f:
        f.write(line + "\n")


def record(item: str, service: str, tasks, command: str, exit_code, observed: str, ok: bool | None,
           evidence: list[str] | str, label: str | None = None) -> bool:
    label = label or ("PASS" if ok else "FAIL")
    r = {"item": item, "service": service, "tasks": tasks, "command": command, "exit_code": exit_code,
         "observed": observed, "label": label,
         "evidence": [str(e) for e in (evidence if isinstance(evidence, list) else [evidence])]}
    RESULTS.append(r)
    log(f"{label:13s} {service:8s} {item}: {observed}")
    with open(EVID / "results.jsonl", "a") as f:
        f.write(json.dumps(r) + "\n")
    return bool(ok)


def group_pids(pgid: int) -> list[int]:
    out = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            stat = (d / "stat").read_text()
            fields = stat[stat.rindex(")") + 2:].split()
            if int(fields[2]) == pgid and fields[0] != "Z":
                out.append(int(d.name))
        except (OSError, ValueError):
            continue
    return out


class Proc:
    def __init__(self, name: str, cmd: list, env: dict, cwd: Path):
        self.name = name
        n, path = 0, EVID / f"{name}.log"
        while path.exists():
            n += 1
            path = EVID / f"{name}.{n}.log"
        self.log = path
        self.cmd = [str(c) for c in cmd]
        with open(path, "ab") as fh:
            fh.write(f"$ (cwd={cwd}) {' '.join(self.cmd)}\n".encode())
            self.p = subprocess.Popen(self.cmd, env=env, cwd=str(cwd), stdout=fh, stderr=subprocess.STDOUT,
                                      start_new_session=True)
        self.pid = self.pgid = self.p.pid
        PROCS.append(self)

    def text(self) -> str:
        return self.log.read_text(errors="replace")

    def alive(self) -> bool:
        return self.p.poll() is None

    def signal(self, sig) -> None:
        if self.alive():
            os.kill(self.pid, sig)

    def wait(self, timeout: float):
        try:
            return self.p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def kill_group(self) -> None:
        try:
            os.killpg(self.pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.wait(10)


def run(name: str, cmd: list, env: dict, cwd: Path, timeout: float = 120) -> tuple[int, str, Path]:
    n, path = 0, EVID / f"{name}.log"
    while path.exists():
        n += 1
        path = EVID / f"{name}.{n}.log"
    p = subprocess.run([str(c) for c in cmd], env=env, cwd=str(cwd), capture_output=True, text=True,
                       timeout=timeout)
    path.write_text(f"$ (cwd={cwd}) {' '.join(str(c) for c in cmd)}\nexit={p.returncode}\n--- stdout\n{p.stdout}"
                    f"\n--- stderr\n{p.stderr}")
    return p.returncode, p.stdout, path


class RedisServer:
    def __init__(self, binary: Path, name: str):
        self.dir = Path(tempfile.mkdtemp(prefix=f"pe-celery-{name}-"))
        self.port = free_port()
        self.name = name
        self.proc = Proc(f"redis-{name}", [binary, "--port", self.port, "--bind", "127.0.0.1", "--save", "",
                                           "--appendonly", "no", "--dir", self.dir, "--protected-mode", "yes"],
                         dict(os.environ), self.dir)
        import redis
        self.redis = redis
        assert until(lambda: self.client().ping(), 15), f"redis {name} did not start"

    def client(self, db: int = 0):
        return self.redis.Redis(host="127.0.0.1", port=self.port, db=db, decode_responses=True,
                                socket_connect_timeout=2, socket_timeout=5)

    def url(self, db: int) -> str:
        return f"redis://127.0.0.1:{self.port}/{db}"

    def version(self) -> str:
        return self.client().info("server")["redis_version"]

    def cmdstat(self, cmd: str) -> int:
        return int((self.client().info("commandstats").get(f"cmdstat_{cmd}") or {}).get("calls", 0))

    def stop(self):
        try:
            self.client().shutdown(nosave=True)
        except Exception:  # noqa: BLE001 — shutdown closes the connection
            pass
        if self.proc.wait(10) is None:
            self.proc.kill_group()
        shutil.rmtree(self.dir, ignore_errors=True)


class PgCluster:
    SUPER = "pgsuper"

    def __init__(self):
        self.bin = pg_bin()
        self.dir = Path(tempfile.mkdtemp(prefix="pecel"))     # short: unix socket path limit
        self.port = free_port()
        subprocess.run([self.bin / "initdb", "-D", self.dir / "data", "-U", self.SUPER, "--auth=trust", "-E", "UTF8",
                        "--locale=C"], check=True, capture_output=True)
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-w", "-l", EVID / "postgres.log", "-o",
                        f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.dir} -c fsync=off "
                        f"-c max_connections=200", "start"], check=True, capture_output=True)
        self.version = subprocess.run([self.bin / "postgres", "--version"], capture_output=True, text=True).stdout.strip()

    def url(self, role: str, db: str = "postgres") -> str:
        return f"postgresql+psycopg2://{role}@127.0.0.1:{self.port}/{db}"

    def stop(self):
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-m", "immediate", "stop"], capture_output=True)
        shutil.rmtree(self.dir, ignore_errors=True)


class Events:
    """Celery task events (task-received/started/succeeded/failed/retried) with the executing hostname."""

    def __init__(self, app, name: str):
        self.app = app
        self.by_uuid: dict[str, list[dict]] = defaultdict(list)
        self.lock = threading.Lock()
        self.f = open(EVID / f"events-{name}.jsonl", "a")
        self.recv = None
        self.ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        self.ready.wait(10)

    def _run(self):
        while True:
            try:
                with self.app.connection_for_read() as conn:
                    self.recv = self.app.events.Receiver(conn, handlers={"*": self._on})
                    self.ready.set()
                    self.recv.capture(limit=None, timeout=None, wakeup=False)
            except Exception as exc:  # noqa: BLE001
                self.f.write(json.dumps({"receiver_error": repr(exc)}) + "\n")
                time.sleep(0.5)

    def _on(self, ev):
        if not str(ev.get("type", "")).startswith("task-"):
            return
        keep = {k: ev.get(k) for k in ("type", "uuid", "hostname", "name", "pid", "result", "exception",
                                       "retries", "timestamp") if ev.get(k) is not None}
        with self.lock:
            self.by_uuid[ev["uuid"]].append(keep)
            self.f.write(json.dumps(keep, default=str) + "\n")
            self.f.flush()

    def of(self, uuid: str) -> list[dict]:
        with self.lock:
            return list(self.by_uuid.get(uuid, []))

    def types(self, uuid: str) -> list[str]:
        return [e["type"] for e in self.of(uuid)]

    def wait(self, uuid: str, types: tuple[str, ...], timeout: float, count: int = 1):
        return until(lambda: [e for e in self.of(uuid) if e["type"] in types][count - 1:] or None, timeout)

    def uuids_named(self, name: str) -> list[str]:
        with self.lock:
            return [u for u, evs in self.by_uuid.items()
                    if any(e.get("name") == name and e["type"] == "task-received" for e in evs)]


def unacked(r) -> dict:
    return r.hgetall("unacked")


def age_unacked(r, seconds: int) -> int:
    """Simulate the visibility timeout elapsing: move every unacked-index score back by `seconds`."""
    n = 0
    for tag, score in r.zrange("unacked_index", 0, -1, withscores=True):
        r.zadd("unacked_index", {tag: score - seconds}, xx=True)
        n += 1
    return n


def queued_task_names(r, queue: str) -> list[str]:
    out = []
    for raw in r.lrange(queue, 0, -1):
        try:
            out.append(json.loads(raw)["headers"]["task"])
        except Exception:  # noqa: BLE001
            out.append("?")
    return out


# ================================================================================================================
# Weespas
# ================================================================================================================

def weespas(a, tree: Path, rds: RedisServer, pg: PgCluster) -> None:
    from sqlalchemy import create_engine, text
    from sqlalchemy.orm import sessionmaker

    wdir = tree / "weespas"
    venv = Path(a.weespas_venv)
    redis_bin = Path(a.redis_server).parent
    base_env = {"PATH": f"{venv}:{redis_bin}:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"),
                "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(tree.parent),
                "APP_ENV": "production", "SECRET_KEY": secrets.token_urlsafe(48), "COOKIE_SECURE": "false",
                "LEGACY_STORE_FENCE_ON_STARTUP": "false",
                "REDIS_URL": rds.url(0), "CELERY_BROKER_URL": rds.url(1), "CELERY_RESULT_BACKEND": rds.url(1),
                "WEESPAS_VENV": str(venv), "LOGLEVEL": "info"}
    db = "weespas"

    def env_as(role: str, **extra) -> dict:
        return {**base_env, "DATABASE_URL": pg.url(role, db), **extra}

    # ---- the production role model, installed by the migration credential -----------------------------------
    from PE.ops.db import privileges as P
    APP, WORKER = P.WEESPAS.readwrite          # ("weespas_app", "weespas_worker")
    admin = create_engine(pg.url(PgCluster.SUPER), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {db}"))
    admin.dispose()
    sup = create_engine(pg.url(PgCluster.SUPER, db))
    with sup.begin() as c:
        P.provision(c, P.WEESPAS, log=lambda *m: log("provision: " + " ".join(str(x) for x in m)))
    rc, out, ev = run("weespas-db-migrate-install", [venv / "python", "-m", "PE.weespas.scripts.db_migrate", "install"],
                      {**env_as(APP), "ALEMBIC_DATABASE_URL": pg.url(P.WEESPAS.migrator, db)}, wdir, 600)
    if rc != 0:
        record("database install (db_migrate install as weespas_migrator)", "weespas", "-", "db_migrate install", rc,
               "install failed — Weespas checks not run", False, ev)
        return
    with sup.connect() as c:
        findings = P.audit(c, P.WEESPAS)
    record("production role model provisioned + installed", "weespas", "-",
           "privileges.provision + db_migrate install (weespas_migrator)", rc,
           f"PostgreSQL {pg.version}; audit findings: {findings or 'none'}", not findings, ev)

    # ---- database identity assertion keys, as an operator provisions them ----------------------------------
    # (docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md §4): one RS256 pair per issuer, the public half
    # registered for its profile by the superuser; the worker processes sign with the worker key (issuer
    # weespas-worker). The private keys live in a temporary directory removed at the end; the public halves and
    # every command's output go to the evidence.
    keydir = Path(tempfile.mkdtemp(prefix="pe-celery-keys-"))
    (EVID / "keys").mkdir(exist_ok=True)
    kids = {"worker": f"weespas-worker-{secrets.token_hex(3)}", "api": f"weespas-api-{secrets.token_hex(3)}"}
    key_env = {"PATH": base_env["PATH"], "HOME": base_env["HOME"], "LANG": "C.UTF-8",
               "PYTHONPATH": str(tree.parent), "PYTHONDONTWRITEBYTECODE": "1"}
    key_ok, key_ev = True, []
    for who, profile in (("worker", "weespas-worker"), ("api", "weespas-api")):
        priv, pub = keydir / f"weespas-{who}.pem", keydir / f"weespas-{who}.pub.pem"
        rc1, out1, e1 = run(f"weespas-assertion-key-generate-{who}",
                            [venv / "python", "-m", "PE.ops.db.assertion_keys", "generate", "--private", priv,
                             "--public", pub, "--bits", "2048"], key_env, wdir, 120)
        rc2, out2, e2 = run(f"weespas-assertion-key-register-{who}",
                            [venv / "python", "-m", "PE.ops.db", "assertion-key-register", "--service", "weespas",
                             "--database", db, "--profile", profile, "--kid", kids[who], "--public-key", pub],
                            {**key_env, "PE_DB_ADMIN_URL": pg.url(PgCluster.SUPER, db)}, wdir, 120)
        if pub.exists():
            shutil.copy(pub, EVID / "keys" / pub.name)
        key_ok &= rc1 == 0 and rc2 == 0
        key_ev += [e1, e2]
    with sup.connect() as c:
        registered = c.execute(text("SELECT kid, issuer, purposes, presenters FROM pe_auth.issuer_key ORDER BY kid")).all() \
            if c.execute(text("SELECT to_regclass('pe_auth.issuer_key')")).scalar() else "pe_auth.issuer_key absent"
    record("assertion keys generated (2048-bit) and registered (profiles weespas-worker, weespas-api)", "weespas", "-",
           "python -m PE.ops.db.assertion_keys generate; PE_DB_ADMIN_URL=… python -m PE.ops.db assertion-key-register",
           0 if key_ok else 1, f"kids={kids}; registered={registered if isinstance(registered, str) else [tuple(r) for r in registered]}",
           key_ok, key_ev)
    worker_keys = {"DB_ASSERTION_KEY_PATH": str(keydir / "weespas-worker.pem"), "DB_ASSERTION_KID": kids["worker"],
                   "DB_ASSERTION_ISSUER": "weespas-worker"}
    api_keys = {"DB_ASSERTION_KEY_PATH": str(keydir / "weespas-api.pem"), "DB_ASSERTION_KID": kids["api"],
                "DB_ASSERTION_ISSUER": "weespas-api"}
    docdir = Path(tempfile.mkdtemp(prefix="pe-celery-docs-"))
    (docdir / "private").mkdir()
    (docdir / "uploads").mkdir()
    base_env.update(worker_keys)
    base_env.update({"PRIVATE_DOCUMENT_DIR": str(docdir / "private"), "UPLOAD_DIR": str(docdir / "uploads")})

    # negative controls: the start-up check refuses a worker without the worker key
    for label, extra in (("no assertion key", {"DB_ASSERTION_KEY_PATH": "", "DB_ASSERTION_KID": ""}),
                         ("the API key and issuer", api_keys),
                         ("the API key presented as issuer weespas-worker", {**api_keys,
                                                                             "DB_ASSERTION_ISSUER": "weespas-worker"})):
        tagn = label.split()[1] if label != "no assertion key" else "nokey"
        neg = Proc(f"weespas-worker-key-negative-{secrets.token_hex(2)}",
                   [venv / "celery", "-A", "PE.weespas.core.celery_app", "worker", "-Q", f"neg_key_{tagn}", "-c", "1",
                    "-n", f"negkey-{secrets.token_hex(2)}@%h", "--loglevel=info"], env_as(WORKER, **extra), wdir)
        rc = neg.wait(90)
        if rc is None:
            neg.kill_group()
        txt = neg.text()
        why = [ln for ln in txt.splitlines() if "refusing to start" in ln][:1]
        record(f"worker refuses to start with {label} (DATABASE_URL=weespas_worker)", "weespas", "-",
               "celery worker", rc, f"exit={rc}; {why[0][:300] if why else 'no refusal line'}",
               rc not in (None, 0) and bool(why), neg.log)

    # ---- seed (as the owner, through the migrator — like weespas/tests/postgres/test_privilege_separation) ----
    os.environ.update(env_as(APP))          # the publisher side = the API's settings
    import PE.weespas.main  # noqa: F401  (every model on the metadata)
    from PE.weespas.models.analytics import UserSession
    from PE.weespas.models.property import Property, PropertyCategory, PropertyListingType
    from PE.weespas.models.user import User
    tag = secrets.token_hex(4)
    ids = {k: f"{k}-{tag}" for k in ("user", "cat", "sess", "p_docs", "p_view", "p_view_bad", "p_fail", "p_dedupe",
                                    "p_block", "p_res1", "p_res2", "p_lost", "p_kill")}
    mig = create_engine(pg.url(P.WEESPAS.migrator, db))
    with sessionmaker(bind=mig)() as s:
        s.execute(text(f"SET ROLE {P.WEESPAS.owner}"))
        s.add(User(id=ids["user"], name="Celery Check", email=f"{tag}@example.invalid", phone=f"+2547{secrets.randbelow(10**8):08d}",
                   hashed_password="x"))
        s.add(PropertyCategory(id=ids["cat"], name=f"House {tag}", slug=f"house-{tag}"))
        s.flush()
        s.add(UserSession(id=ids["sess"], user_id=ids["user"], session_token=secrets.token_hex(16)))
        for k in ("p_view", "p_view_bad", "p_fail", "p_dedupe", "p_block", "p_res1", "p_res2", "p_lost", "p_kill"):
            s.add(Property(id=ids[k], title=f"Listing {k}", price=1000, listing_type=PropertyListingType.SALE,
                           category_id=ids["cat"], view_count=0))
        s.commit()
    mig.dispose()

    def q(sql: str, **kw):
        with sup.connect() as c:
            return c.execute(text(sql), kw).all()

    def prop(pid: str):
        return q("SELECT verification_status, verified_at, view_count FROM properties WHERE id=:i", i=pid)[0]

    # ---- the publisher (the API's Celery app object) + an event receiver ------------------------------------
    from PE.weespas.core.celery_app import celery_app as app
    app.loader.import_default_modules()
    expected = sorted(n for n in app.tasks if not n.startswith("celery."))
    events = Events(app, "weespas")
    broker = rds.client(1)
    cache = rds.client(0)

    def route(name: str) -> str:
        t = app.tasks.get(name)
        if t is not None and getattr(t, "queue", None):
            return t.queue
        return app.amqp.router.route({}, name)["queue"].name

    def send(name, *args, **kwargs):
        return app.send_task(name, args=list(args), kwargs=kwargs).id

    def celery_cli(name: str, *argv, timeout=60):
        return run(name, [venv / "celery", "-A", "PE.weespas.core.celery_app", *argv],
                   env_as(WORKER), wdir, timeout)

    # =========================================================================================================
    # 1. the launcher: dev/weespas-celery.sh → scripts/run_workers.sh (four pools)
    # =========================================================================================================
    if "pools" in a.steps:
        nodes = {f"{n}@{HOST}" for n in ("auth", "analytics", "feeds", "media")}
        launcher = Proc("weespas-workers", ["bash", tree / "dev/weespas-celery.sh"], env_as(WORKER), tree)
        up = until(lambda: nodes <= {k for r in app.control.ping(timeout=1.0) for k in r}, 120, 1)
        record("worker start-up (dev/weespas-celery.sh → run_workers.sh, DATABASE_SCHEMA_STARTUP=verify as weespas_worker)",
               "weespas", "-", "dev/weespas-celery.sh", None if launcher.alive() else launcher.p.returncode,
               f"ping answered by {sorted(k for r in app.control.ping(timeout=1.0) for k in r)}", bool(up), launcher.log)
        if not up:
            return
        app.control.enable_events()

        # ---- registration + queues, through the Celery CLI ------------------------------------------------------
        rc1, out1, ev1 = celery_cli("weespas-inspect-registered", "inspect", "registered", "--json", "-t", "5")
        rc2, out2, ev2 = celery_cli("weespas-inspect-active_queues", "inspect", "active_queues", "--json", "-t", "5")
        reg = json.loads(out1.strip().splitlines()[-1])
        qs = {n: sorted(q_["name"] for q_ in v) for n, v in json.loads(out2.strip().splitlines()[-1]).items()}
        missing = {n: sorted(set(expected) - set(reg.get(n, []))) for n in nodes}
        record("task registration on every worker", "weespas", f"{len(expected)} tasks incl. documents.retention_sweep",
               "celery inspect registered --json", rc1,
               f"each of {sorted(nodes)} registers all {len(expected)} app tasks; missing: "
               f"{ {k: v for k, v in missing.items() if v} or 'none'}", rc1 == 0 and not any(missing.values()), ev1)
        want_q = {f"auth@{HOST}": ["auth"], f"analytics@{HOST}": ["analytics"], f"feeds@{HOST}": ["feeds"],
                  f"media@{HOST}": ["default", "media"]}
        record("queues consumed per worker", "weespas", "-", "celery inspect active_queues --json", rc2,
               f"{qs}", rc2 == 0 and qs == want_q, ev2)
        consumed = {qn for v in qs.values() for qn in v}
        routes = {n: route(n) for n in expected}
        orphan = {n: qn for n, qn in routes.items() if qn not in consumed}
        beat_orphan = {k: v["task"] for k, v in app.conf.beat_schedule.items()
                       if v["task"] not in expected or routes.get(v["task"]) not in consumed}
        (EVID / "weespas-routing.json").write_text(json.dumps({"routes": routes, "consumed": sorted(consumed),
                                                               "beat_schedule": {k: str(v) for k, v in app.conf.beat_schedule.items()}},
                                                              indent=1, default=str))
        record("routing: every task and every beat entry lands on a consumed queue", "weespas", "all",
               "celery_app.amqp.router.route vs active_queues", 0,
               f"{len(routes)} tasks → {sorted(set(routes.values()))}; unconsumed: {orphan or 'none'}; "
               f"beat entries unregistered/unconsumed: {beat_orphan or 'none'}", not orphan and not beat_orphan,
               EVID / "weespas-routing.json")
        doc = app.conf.beat_schedule.get("documents-retention-sweep", {})
        record("documents.retention_sweep: registration / routing / beat entry (NOT executed)", "weespas",
               "documents.retention_sweep", "inspect registered + router + beat_schedule", 0,
               f"registered on {sorted(n for n in nodes if 'documents.retention_sweep' in reg.get(n, []))}; "
               f"queue={routes.get('documents.retention_sweep')} (consumed by media@); schedule={doc.get('schedule')}; "
               f"acks_late={app.tasks['documents.retention_sweep'].acks_late}",
               "documents.retention_sweep" in reg.get(f"media@{HOST}", []) and routes.get("documents.retention_sweep") == "default"
               and doc.get("task") == "documents.retention_sweep", [ev1, EVID / "weespas-routing.json"])

        # ---- execution on the worker of each queue --------------------------------------------------------------
        runs = [
            ("auth.touch_last_seen", (ids["user"],), {}, "auth"),
            ("analytics.aggregate_summary", ("30d",), {}, "analytics"),
            ("feeds.warm_trending_counts", (), {}, "feeds"),
            ("billing.reconcile_pending", (), {}, "media"),
            ("metering.record_event", ("reveal",), {"user_id": ids["user"], "target_ref": ids["p_view"]}, "media"),
            ("policy.recompute_usage_profiles", (), {}, "media"),
            ("monitoring.heartbeat", (), {}, "media"),
        ]
        sent = [(n, send(n, *ar, **kw), node) for n, ar, kw, node in runs]
        obs, allok = [], True
        for n, tid, node in sent:
            e = events.wait(tid, ("task-succeeded", "task-failed"), 60)
            ok = bool(e) and e[0]["type"] == "task-succeeded" and e[0]["hostname"] == f"{node}@{HOST}"
            allok &= ok
            obs.append(f"{n}→{(e[0]['hostname'] if e else 'no event')}:{e[0]['type'] if e else 'timeout'}"
                       f"{'=' + str(e[0].get('result'))[:60] if e else ''}")
        last_seen = q("SELECT last_seen_at FROM users WHERE id=:i", i=ids["user"])[0][0]
        metered = q("SELECT count(*) FROM metering_event WHERE user_id=:i", i=ids["user"])[0][0]
        (EVID / "weespas-metering-rows.txt").write_text(repr(q("SELECT * FROM metering_event")))
        summary = cache.get("analytics:summary:30d")
        allok &= last_seen is not None and metered == 1 and summary is not None and cache.get("pe:monitor:celery_heartbeat") is not None
        record("task execution on the routed worker (+ DB writes as weespas_worker)", "weespas", [n for n, *_ in runs],
               "celery_app.send_task → workers", 0,
               "; ".join(obs) + f" | users.last_seen_at set={last_seen is not None}, metering_event rows={metered}, "
               f"analytics:summary:30d cached={summary is not None}", allok, [launcher.log, EVID / "events-weespas.jsonl"])

        # ---- concurrent database tasks on one prefork worker (media@: -c 2, queues default + media) ------------
        # worker_init verifies the database in the MAIN process, before the pool forks; a connection left in the
        # pool there is inherited by every child, and two processes then talk over ONE PostgreSQL session
        # (interleaved protocol: wrong results, "PGRES_TUPLES_OK and no message", hangs, lost commits).
        n0 = q("SELECT count(*) FROM metering_event")[0][0]
        burst = [send("metering.record_event", "map_open", user_id=ids["user"], target_ref=f"burst-{i}")
                 for i in range(40)] + [send("policy.recompute_usage_profiles") for _ in range(10)]
        fins = [events.wait(t, ("task-succeeded", "task-failed"), 150) for t in burst]
        failed = [f[0].get("exception", "")[:80] for f in fins if f and f[0]["type"] == "task-failed"]
        missing = sum(1 for f in fins if not f)
        rows = q("SELECT count(*) FROM metering_event")[0][0] - n0
        warn = launcher.text().count("record_metering_event_async(map_open) failed")
        record("concurrent DB tasks on one prefork worker (pool children must not share a DB connection)",
               "weespas", "metering.record_event ×40 + policy.recompute_usage_profiles ×10",
               "send_task burst → media@ (-c 2)", 0,
               f"finished={len(burst) - missing}/{len(burst)}; failed={len(failed)} {sorted(set(failed))[:3]}; "
               f"metering rows written={rows}/40; swallowed metering failures in log={warn}",
               not missing and not failed and rows == 40 and warn == 0, [launcher.log, EVID / "events-weespas.jsonl"])

        # ---- idempotency: the property-view dedupe ---------------------------------------------------------------
        ts = datetime.now(timezone.utc).isoformat()
        t1 = send("analytics.record_property_view", ids["p_view"], ids["user"], ids["sess"], ts)
        events.wait(t1, ("task-succeeded", "task-failed"), 30)
        t2 = send("analytics.record_property_view", ids["p_view"], ids["user"], ids["sess"], ts)
        events.wait(t2, ("task-succeeded", "task-failed"), 30)
        vc = prop(ids["p_view"])[2]
        nev = q("SELECT count(*) FROM property_view_events WHERE property_id=:i", i=ids["p_view"])[0][0]
        record("idempotency: analytics.record_property_view twice (same property/session/day)", "weespas",
               "analytics.record_property_view", "send_task ×2", 0,
               f"both {events.types(t1)[-1]}/{events.types(t2)[-1]}; view_count={vc}, property_view_events={nev}",
               vc == 1 and nev == 1, EVID / "events-weespas.jsonl")

        # ---- rollback: a failing write leaves nothing half-written --------------------------------------------------
        t3 = send("analytics.record_property_view", ids["p_view_bad"], None, f"no-such-session-{tag}", ts)
        events.wait(t3, ("task-succeeded", "task-failed"), 30)
        vc = prop(ids["p_view_bad"])[2]
        nev = q("SELECT count(*) FROM property_view_events WHERE property_id=:i", i=ids["p_view_bad"])[0][0]
        record("transaction on failure: view bump + event insert, insert violates FK", "weespas",
               "analytics.record_property_view", "send_task", 0,
               f"task {events.types(t3)[-1:]}, worker log 'record_property_view(...) failed'="
               f"{'record_property_view(' + ids['p_view_bad'] in launcher.text()}; view_count={vc} (unchanged), events={nev}",
               vc == 0 and nev == 0, [launcher.log])

        # ---- retry policy → final failure, with rollback each attempt ---------------------------------------------
        t4 = send("insar.verify_listing", ids["p_fail"], f"no-such-user-{tag}", True)
        fin = events.wait(t4, ("task-failed", "task-succeeded"), 120)
        retries = [e for e in events.of(t4) if e["type"] == "task-retried"]
        starts = [e for e in events.of(t4) if e["type"] == "task-started"]
        res = app.AsyncResult(t4)
        st = prop(ids["p_fail"])
        notes = q("SELECT count(*) FROM notifications WHERE user_id=:u", u=f"no-such-user-{tag}")[0][0]
        record("retry policy → final failure (autoretry_for=Exception, max_retries=3, backoff)", "weespas",
               "insar.verify_listing", "send_task(listing, unknown recipient → FK violation)", 0,
               f"attempts started={len(starts)}, task-retried={len(retries)}, final event="
               f"{fin[0]['type'] if fin else 'timeout'} {str(fin[0].get('exception') or fin[0].get('result'))[:90] if fin else ''}; "
               f"result backend state={res.state}; listing status={st[0]}, verified_at={st[1]}, notifications={notes}",
               bool(fin) and fin[0]["type"] == "task-failed" and len(retries) == 3 and len(starts) == 4
               and res.state == "FAILURE" and st[0] == "pending" and st[1] is None and notes == 0,
               [launcher.log, EVID / "events-weespas.jsonl"])

        # ---- idempotency: verify_listing double-submit dedupe -------------------------------------------------------
        d1 = send("insar.verify_listing", ids["p_dedupe"], ids["user"], True)
        d2 = send("insar.verify_listing", ids["p_dedupe"], ids["user"], True)
        r1, r2 = (events.wait(t, ("task-succeeded", "task-failed"), 60) for t in (d1, d2))
        outs = sorted(str((r or [{}])[0].get("result")) for r in (r1, r2))
        notes = q("SELECT count(*) FROM notifications WHERE user_id=:u", u=ids["user"])[0][0]
        record("idempotency: insar.verify_listing double-submit (SETNX lock)", "weespas", "insar.verify_listing",
               "send_task ×2 (distinct task ids, same listing)", 0,
               f"results={outs}; notifications for uploader={notes}; status={prop(ids['p_dedupe'])[0]}",
               sorted(outs) == sorted(["'deduped'", "'not_monitored'"]) and notes == 1, EVID / "events-weespas.jsonl")

        # ---- worker ↔ database role separation -------------------------------------------------------------------
        roles = q("SELECT usename, count(*) FROM pg_stat_activity WHERE datname=:d AND backend_type='client backend' "
                  "GROUP BY usename ORDER BY 1", d=db)
        worker_eng = create_engine(pg.url(WORKER, db))
        denied = []
        for stmt in ("CREATE TABLE celery_probe(x int)", "ALTER TABLE properties DISABLE TRIGGER ALL",
                     f"SET ROLE {P.WEESPAS.owner}", "TRUNCATE notification_audit"):
            try:
                with worker_eng.begin() as c:
                    c.execute(text(stmt))
                denied.append(f"{stmt}: ALLOWED")
            except Exception as exc:  # noqa: BLE001
                denied.append(f"{stmt}: refused ({getattr(getattr(exc, 'orig', None), 'pgcode', '?')})")
        worker_eng.dispose()
        others = [r for r in roles if r[0] not in (WORKER, PgCluster.SUPER)]
        record("worker uses its own DB credential (weespas_worker), no owner/DDL powers", "weespas", "all executed tasks",
               "pg_stat_activity + statements as weespas_worker", 0,
               f"client sessions by role: {[tuple(r) for r in roles]}; {denied}",
               any(r[0] == WORKER for r in roles) and not others and all("refused" in d for d in denied),
               EVID / "postgres.log")
        for role in (PgCluster.SUPER, P.WEESPAS.migrator):
            neg = Proc(f"weespas-worker-as-{role}", [venv / "celery", "-A", "PE.weespas.core.celery_app", "worker", "-Q",
                                                    f"neg_{role}", "-c", "1", "-n", f"neg-{role}@%h", "--loglevel=info"],
                       env_as(role), wdir)
            rc = neg.wait(90)
            if rc is None:
                neg.kill_group()
            txt = neg.text()
            record(f"worker refuses to start with the {role} credential", "weespas", "-",
                   f"celery worker (DATABASE_URL={role})", rc,
                   f"exit={rc}; 'refusing to start' in log={'refusing to start' in txt}",
                   rc not in (None, 0) and "refusing to start" in txt, neg.log)

        # ---- beat: a tick enqueues; the leader lease ----------------------------------------------------------------
        nairobi = datetime.now(timezone(timedelta(hours=3)))
        if "beat" not in a.steps:
            pass
        elif nairobi.hour == 3 and 30 <= nairobi.minute <= 50:
            record("beat", "weespas", "-", "run_beat.sh", None, "skipped: within 03:30–03:50 Africa/Nairobi, when beat "
                   "would fire documents.retention_sweep (not to be executed)", None, [], "NOT RUN")
        else:
            bdir = Path(tempfile.mkdtemp(prefix="pe-beat-"))
            cache.delete("pe:monitor:celery_heartbeat")
            beat_a = Proc("weespas-beat-A", ["bash", wdir / "scripts/run_beat.sh"],
                          env_as(WORKER, BEAT_SCHEDULE_FILE=str(bdir / "a/schedule"),
                                 BEAT_PIDFILE=str(bdir / "a.pid")), wdir)
            hb = until(lambda: cache.get("pe:monitor:celery_heartbeat"), 100, 1)
            tick = "Sending due task monitoring-heartbeat" in beat_a.text()
            hb_uuids = events.uuids_named("monitoring.heartbeat")
            hb_hosts = sorted({e["hostname"] for u in hb_uuids for e in events.of(u) if e["type"] == "task-succeeded"})
            record("beat tick enqueues → worker runs it (monitoring.heartbeat every 60 s)", "weespas",
                   "monitoring.heartbeat", "scripts/run_beat.sh", None if beat_a.alive() else beat_a.p.returncode,
                   f"beat log 'Sending due task monitoring-heartbeat'={tick}; Redis heartbeat stamp={hb}; executed on {hb_hosts}",
                   bool(hb) and tick, [beat_a.log, launcher.log])
            # second replica: must NOT become leader while A runs
            beat_b = Proc("weespas-beat-B", ["bash", wdir / "scripts/run_beat.sh"],
                          env_as(WORKER, BEAT_SCHEDULE_FILE=str(bdir / "b/schedule"),
                                 BEAT_PIDFILE=str(bdir / "b.pid")), wdir)
            time.sleep(a.lease_wait)
            b_leader = "leadership acquired" in beat_b.text()
            b_sending = "Sending due task" in beat_b.text()
            a_alive = beat_a.alive()
            record("beat leader lease: a second replica stays standby while the leader runs", "weespas", "-",
                   f"two run_beat.sh, observed {a.lease_wait}s (lease TTL 60 s)", None,
                   f"leader A alive={a_alive}; replica B acquired leadership={b_leader}, B sending tasks={b_sending}; "
                   f"lease holder={cache.get('celery:beat:leader')} ttl={cache.ttl('celery:beat:leader')}",
                   a_alive and not b_leader, [beat_a.log, beat_b.log])
            # failover: A stops → B takes over
            beat_a.signal(signal.SIGTERM)
            rc_a = beat_a.wait(30)
            took = until(lambda: "leadership acquired" in beat_b.text(), 100, 1)
            record("beat leader lease: failover after the leader stops", "weespas", "-", "SIGTERM leader A", rc_a,
                   f"A exit={rc_a}; B acquired leadership={bool(took)}", bool(took) and rc_a == 0, [beat_a.log, beat_b.log])
            beat_b.signal(signal.SIGTERM)
            beat_b.wait(30)
            for p_ in (beat_a, beat_b):
                if p_.alive():
                    p_.kill_group()
            try:
                with shelve.open(str(bdir / "a/schedule"), flag="r") as sh:
                    stored = sorted(sh.get("entries", {}).keys())
            except Exception as exc:  # noqa: BLE001
                stored = [f"unreadable: {exc!r}"]
            want = sorted(app.conf.beat_schedule)
            (EVID / "weespas-beat-schedule-entries.json").write_text(json.dumps({"stored": stored, "configured": want}, indent=1))
            record("beat schedule entries loaded (persisted schedule == configured, incl. documents-retention-sweep)",
                   "weespas", f"{len(want)} entries", "shelve of run_beat.sh -s", 0,
                   f"{len(stored)} stored; documents-retention-sweep present={'documents-retention-sweep' in stored}; "
                   f"documents.retention_sweep executed={bool(events.uuids_named('documents.retention_sweep'))}",
                   stored == want and not events.uuids_named("documents.retention_sweep"),
                   EVID / "weespas-beat-schedule-entries.json")
            shutil.rmtree(bdir, ignore_errors=True)

        # ---- the launcher on SIGTERM ------------------------------------------------------------------------------
        before = group_pids(launcher.pgid)
        launcher.signal(signal.SIGTERM)
        rc = launcher.wait(60)
        left = until(lambda: not group_pids(launcher.pgid), 60, 1)
        remaining = group_pids(launcher.pgid)
        record("launcher SIGTERM (as a supervisor stops it): all four pools shut down warm", "weespas", "-",
               "kill -TERM <run_workers.sh pid>", rc,
               f"processes before={len(before)}; launcher exit={rc}; orphaned celery processes after 60 s={len(remaining)}",
               rc == 0 and bool(left) and not remaining, launcher.log)
        if remaining:
            launcher.kill_group()

    # =========================================================================================================
    # 2. shutdown / restart semantics on one default-queue worker (concurrency 1, the run_workers.sh command line)
    # =========================================================================================================
    if "shutdown" in a.steps:
        def worker(name: str) -> Proc:
            p_ = Proc(name, [venv / "celery", "-A", "PE.weespas.core.celery_app", "worker", "-Q", "default", "-c", "1",
                             "-n", f"shut@{HOST}", "-E", "--loglevel=info"], env_as(WORKER), wdir)
            assert until(lambda: any(f"shut@{HOST}" in r for r in app.control.ping(timeout=1.0)), 90, 1), name
            return p_

        def lock_row(pid: str):
            c = sup.connect()
            tx = c.begin()
            c.execute(text("SELECT 1 FROM properties WHERE id=:i FOR UPDATE"), {"i": pid})
            return c, tx

        # warm shutdown: in-flight finishes, prefetched messages go back to the queue
        w = worker("weespas-worker-warm")
        c, tx = lock_row(ids["p_block"])
        tb = send("insar.verify_listing", ids["p_block"], None, False)
        assert events.wait(tb, ("task-started",), 30)
        tr = [send("insar.verify_listing", ids[k], None, False) for k in ("p_res1", "p_res2")]
        time.sleep(2)
        w.signal(signal.SIGTERM)
        time.sleep(5)
        waiting = w.alive()
        tx.rollback(); c.close()
        rc = w.wait(60)
        done = events.wait(tb, ("task-succeeded", "task-failed"), 5)
        back = queued_task_names(broker, "default")
        ran = [t for t in tr if "task-started" in events.types(t)]
        record("warm shutdown (SIGTERM): in-flight task completes, prefetched messages are requeued", "weespas",
               "insar.verify_listing (acks_late)", "kill -TERM <worker>", rc,
               f"worker still waiting 5 s after SIGTERM={waiting}; in-flight={done[0]['type'] if done else 'none'}, "
               f"status={prop(ids['p_block'])[0]}; prefetched executed={len(ran)}; back on 'default'={back}; "
               f"unacked left={len(unacked(broker))}",
               waiting and rc == 0 and bool(done) and done[0]["type"] == "task-succeeded"
               and prop(ids["p_block"])[0] == "not_monitored" and not ran and len(back) == 2 and not unacked(broker), w.log)
        w = worker("weespas-worker-restart")
        ok = all(events.wait(t, ("task-succeeded",), 30) for t in tr)
        record("restart: requeued messages run after the restart", "weespas", "insar.verify_listing", "celery worker", None,
               f"both requeued tasks succeeded={bool(ok)}; statuses={[prop(ids[k])[0] for k in ('p_res1', 'p_res2')]}",
               bool(ok) and all(prop(ids[k])[0] == "not_monitored" for k in ("p_res1", "p_res2")), w.log)

        # a lost child process: task_reject_on_worker_lost → requeued and run again
        c, tx = lock_row(ids["p_lost"])
        tl = send("insar.verify_listing", ids["p_lost"], None, False)
        st_ = events.wait(tl, ("task-started",), 30)
        # the pool child executing it (-c 1: the worker main process has exactly one child); the event's pid is
        # the main process's
        kids = [int(x) for x in Path(f"/proc/{w.pid}/task/{w.pid}/children").read_text().split()]
        child = kids[0] if st_ and len(kids) == 1 else None
        tree_before = subprocess.run(["ps", "-o", "pid,ppid,stat,args", "--forest", "-g", str(w.pgid)],
                                     capture_output=True, text=True).stdout
        if child:
            os.kill(int(child), signal.SIGKILL)
        second = events.wait(tl, ("task-started",), 30, count=2)
        tree_after = subprocess.run(["ps", "-o", "pid,ppid,stat,args", "--forest", "-g", str(w.pgid)],
                                    capture_output=True, text=True).stdout
        (EVID / "weespas-lost-child-ps.txt").write_text(
            f"main pid={w.pid} killed child={child}\n--- before\n{tree_before}\n--- after 30 s\n{tree_after}\n"
            f"--- broker: default={queued_task_names(broker, 'default')} unacked={list(unacked(broker))}\n")
        tx.rollback(); c.close()
        done = events.wait(tl, ("task-succeeded", "task-failed"), 30)
        record("child process lost mid-task (SIGKILL pool child): task requeued and re-executed", "weespas",
               "insar.verify_listing", f"kill -KILL {child}", None,
               f"events={events.types(tl)}; WorkerLostError in log={'WorkerLostError' in w.text()}; status={prop(ids['p_lost'])[0]}",
               bool(second) and bool(done) and done[0]["type"] == "task-succeeded" and prop(ids["p_lost"])[0] == "not_monitored",
               [w.log, EVID / "events-weespas.jsonl"])

        # hard kill of the whole worker: the unacked message waits for the visibility timeout, then is redelivered
        c, tx = lock_row(ids["p_kill"])
        tk = send("insar.verify_listing", ids["p_kill"], None, False)
        assert events.wait(tk, ("task-started",), 30)
        w.kill_group()
        tx.rollback(); c.close()
        held = unacked(broker)
        w = worker("weespas-worker-after-kill")
        time.sleep(8)
        early = bool(events.wait(tk, ("task-succeeded",), 1))
        w.signal(signal.SIGTERM); w.wait(60)
        aged = age_unacked(broker, 3700)
        z0 = rds.cmdstat("zrange")
        w = worker("weespas-worker-redelivery")
        done = events.wait(tk, ("task-succeeded", "task-failed"), 60)
        z1 = rds.cmdstat("zrange")
        record("hard kill (SIGKILL whole worker) → unacked message redelivered after the visibility timeout "
               "(Redis ZRANGE … BYSCORE REV path)", "weespas", "insar.verify_listing (acks_late)",
               "kill -KILL -<pgid>; restart; restart after ageing the unacked index by 3700 s", None,
               f"unacked after kill={len(held)}; redelivered before the timeout={early} (expected False); aged {aged} "
               f"index entries; ZRANGE calls on Redis {rds.version()} during the restart={z1 - z0}; "
               f"after restart: {done[0]['type'] if done else 'not redelivered'}; status={prop(ids['p_kill'])[0]}; "
               f"unacked left={len(unacked(broker))}",
               len(held) == 1 and not early and z1 > z0 and bool(done) and done[0]["type"] == "task-succeeded"
               and prop(ids["p_kill"])[0] == "not_monitored", [w.log, EVID / "events-weespas.jsonl"])
        w.signal(signal.SIGTERM)
        rc = w.wait(60)
        if rc is None:
            w.kill_group()
        sup.dispose()

    # =========================================================================================================
    # 3. documents.retention_sweep on the real worker (the six-month floor-plan rule, by the database clock)
    # =========================================================================================================
    if "retention" in a.steps:
        owner = P.WEESPAS.owner
        mig = create_engine(pg.url(P.WEESPAS.migrator, db))
        private = docdir / "private"

        def seed_doc(months_ago: float, history: list, kind: str = "floor_plan") -> str:
            """Written as the OWNER role (migrator + SET LOCAL ROLE owner): the row with its upload time back-dated
            on the DATABASE clock, and its event history (days after upload, visibility, listing active) — the
            shape of tests/postgres/test_property_document_row_security.py::_seed_floor_plan."""
            doc_id, key = str(__import__("uuid").uuid4()), secrets.token_hex(16) + ".pdf"
            with mig.begin() as c:
                c.exec_driver_sql(f"SET LOCAL ROLE {owner}")
                up = c.execute(text("SELECT now() - make_interval(days => :d)"), {"d": int(months_ago * 30.5)}).scalar()
                c.execute(text(
                    "INSERT INTO property_documents (id, property_id, kind, mime_type, file_size, sha256, storage_key, "
                    "visibility, uploaded_by_user_id, uploaded_at) VALUES (:i, :p, :k, 'application/pdf', 1, "
                    "repeat('0', 64), :s, :v, :u, :at)"),
                    {"i": doc_id, "p": ids["p_docs"], "k": kind, "s": key, "v": history[0][1], "u": ids["user"], "at": up})
                for days, vis, active in history:
                    c.execute(text("UPDATE property_documents SET visibility = :v WHERE id = :i"), {"v": vis, "i": doc_id})
                    c.execute(text(
                        "INSERT INTO property_document_events (id, document_id, event_type, visibility, listing_active, "
                        "effective_at, actor_user_id, acknowledged_consequences) VALUES (:e, :i, :t, :v, :a, :at, :u, true)"),
                        {"e": str(__import__("uuid").uuid4()), "i": doc_id,
                         "t": "uploaded" if days == 0 else "visibility_changed", "v": vis, "a": active,
                         "at": up + timedelta(days=days), "u": ids["user"]})
            (private / key).write_bytes(b"%PDF-1.4 celery check\n")
            return doc_id

        with mig.begin() as c:
            c.exec_driver_sql(f"SET LOCAL ROLE {owner}")
            c.execute(text("INSERT INTO properties (id, title, price, listing_type, category_id, is_active, view_count, "
                           "verification_status) VALUES (:i, 'Retention listing', 1000, 'SALE', :c, true, 0, 'pending')"),
                      {"i": ids["p_docs"], "c": ids["cat"]})
        docs = {
            "a_never_available_7m": seed_doc(7, [(0, "private", True)]),
            "b_interested_1_day_7m": seed_doc(7, [(0, "private", True), (30, "interested", True), (31, "private", True)]),
            "c_never_available_5_9m": seed_doc(5.9, [(0, "private", True)]),
            "d_building_plan_7m": seed_doc(7, [(0, "private", True)], kind="building_plan"),
        }
        cols = ("kind, visibility, deleted_at, deletion_reason, storage_key, availability_warning_sent_at, "
                "deletion_warning_sent_at, expectation_unmet_notified_at")

        def row(d):
            return tuple(q(f"SELECT {cols} FROM property_documents WHERE id=:i", i=d)[0])

        before = {k: row(d) for k, d in docs.items()}
        keys_before = {k: r[4] for k, r in before.items()}

        # direct SQL on the weespas_worker credential: the old setting-based principal opens nothing
        weng = create_engine(pg.url(WORKER, db))
        with weng.connect() as c, c.begin():
            sc = c.execute(text("SELECT set_config('weespas.doc_principal','retention',true)")).scalar()
            seen_docs = c.execute(text("SELECT count(*) FROM property_documents")).scalar()
            seen_events = c.execute(text("SELECT count(*) FROM property_document_events")).scalar()
            upd = c.execute(text("UPDATE property_documents SET deleted_at = now() WHERE id = :i"),
                            {"i": docs["a_never_available_7m"]}).rowcount
        weng.dispose()
        total = q("SELECT count(*) FROM property_documents")[0][0]
        record("negative control: set_config('weespas.doc_principal','retention',true) as weespas_worker opens no row",
               "weespas", "-", "direct SQL on the weespas_worker credential", 0,
               f"set_config returned {sc!r}; property_documents visible={seen_docs} (of {total}), events visible="
               f"{seen_events}, UPDATE rowcount={upd}", seen_docs == 0 and seen_events == 0 and upd == 0 and total >= 4,
               EVID / "postgres.log")

        w = Proc("weespas-worker-retention", [venv / "celery", "-A", "PE.weespas.core.celery_app", "worker", "-Q",
                                              "default", "-c", "1", "-n", f"retention@{HOST}", "-E", "--loglevel=info"],
                 env_as(WORKER), wdir)
        assert until(lambda: any(f"retention@{HOST}" in r for r in app.control.ping(timeout=1.0)), 90, 1)

        def sweep(name):
            rc_, out_, ev_ = run(name, [venv / "celery", "-A", "PE.weespas.core.celery_app", "call",
                                        "documents.retention_sweep"], env_as(WORKER), wdir, 60)
            tid = out_.strip().splitlines()[-1] if rc_ == 0 else None
            fin = events.wait(tid, ("task-succeeded", "task-failed"), 120) if tid else None
            res = app.AsyncResult(tid) if tid else None
            return rc_, tid, fin, (res.result if res is not None and res.state == "SUCCESS" else
                                   (res.state if res is not None else None)), ev_

        rc_s, tid, fin, counts, ev_s = sweep("weespas-call-retention_sweep")
        after = {k: row(d) for k, d in docs.items()}
        a_id = docs["a_never_available_7m"]
        log_a = [tuple(r) for r in q("SELECT principal, action, outcome, detail FROM property_document_access_log "
                                     "WHERE document_id = :d", d=a_id)]
        ev_a = [tuple(r) for r in q("SELECT event_type, detail, actor_user_id FROM property_document_events "
                                    "WHERE document_id = :d ORDER BY effective_at", d=a_id)]
        files = {k: (private / keys_before[k]).exists() for k in docs}
        (EVID / "weespas-retention-rows.json").write_text(json.dumps(
            {"documents": docs, "before": before, "after": after, "access_log_a": log_a, "events_a": ev_a,
             "files_exist_after": files, "sweep_result": counts, "task_id": tid}, indent=1, default=str))
        ok_run = rc_s == 0 and bool(fin) and fin[0]["type"] == "task-succeeded"
        record("documents.retention_sweep executed on the worker (celery call)", "weespas", "documents.retention_sweep",
               "celery call documents.retention_sweep", rc_s,
               f"event={fin[0]['type'] if fin else 'none'} on {fin[0].get('hostname') if fin else '-'}; result={counts}",
               ok_run and isinstance(counts, dict) and counts.get("errors") == 0, [w.log, ev_s])
        ra = after["a_never_available_7m"]
        record("(a) floor plan, 7 months, only ever private (listing active) → DELETED", "weespas",
               "documents.retention_sweep", "-", None,
               f"deletion_reason={ra[3]}, deleted_at set={ra[2] is not None}, storage_key={ra[4]}, file exists={files['a_never_available_7m']}; "
               f"access_log={log_a}; events={ev_a}",
               ra[2] is not None and ra[3] == "never_available_6_months" and ra[4] is None
               and not files["a_never_available_7m"]
               and ("retention", "retention_deleted", "allowed", "never_available_6_months") in log_a
               and ev_a[-1][:2] == ("deleted", "never_available_6_months"), EVID / "weespas-retention-rows.json")
        for k, label in (("b_interested_1_day_7m", "(b) floor plan, 7 months, interested for 1 day → NOT deleted"),
                         ("c_never_available_5_9m", "(c) floor plan, 5.9 months, never available → NOT deleted (not due)"),
                         ("d_building_plan_7m", "(d) building_plan, 7 months, never available → untouched")):
            r0, r1 = before[k], after[k]
            logs = [tuple(x) for x in q("SELECT principal, action, detail FROM property_document_access_log "
                                        "WHERE document_id = :d", d=docs[k])]
            ok = r1[2] is None and r1[3] is None and r1[4] == r0[4] and files[k]
            if k.startswith("d_"):
                ok = ok and r1 == r0 and not logs
            record(label, "weespas", "documents.retention_sweep", "-", None,
                   f"deleted_at={r1[2]}, deletion_reason={r1[3]}, storage_key kept={r1[4] == r0[4]}, file exists={files[k]}, "
                   f"row unchanged={r1 == r0}, access_log={logs}", ok, EVID / "weespas-retention-rows.json")
        rc2, tid2, fin2, counts2, ev2_ = sweep("weespas-call-retention_sweep-again")
        after2 = {k: row(d) for k, d in docs.items()}
        record("retention sweep is idempotent (second run deletes nothing, changes nothing)", "weespas",
               "documents.retention_sweep", "celery call documents.retention_sweep (again)", rc2,
               f"result={counts2}; rows unchanged={after2 == after}",
               isinstance(counts2, dict) and counts2.get("deleted") == 0 and counts2.get("errors") == 0 and after2 == after,
               [w.log, ev2_])
        w.signal(signal.SIGTERM)
        if w.wait(60) is None:
            w.kill_group()
        mig.dispose()
    subprocess.run(["chmod", "-R", "u+w", str(keydir), str(docdir)], capture_output=True)
    shutil.rmtree(keydir, ignore_errors=True)
    shutil.rmtree(docdir, ignore_errors=True)
    sup.dispose()


# ================================================================================================================
# InSAR
# ================================================================================================================

def insar(a, tree: Path, rds: RedisServer, skip_slow: bool) -> None:
    from celery import Celery

    bdir = tree / "InSAR-Final-main/backend"
    venv = Path(a.insar_venv)
    data = Path(tempfile.mkdtemp(prefix="pe-insar-data-"))
    tmp = Path(tempfile.mkdtemp(prefix="pe-insar-tmp-"))
    redis_bin = Path(a.redis_server).parent
    env = {"PATH": f"{venv}:{redis_bin}:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"), "LANG": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1", "REDIS_URL": rds.url(2), "INSAR_DATA_DIR": str(data),
           "INSAR_ADMISSION_DIR": str(tmp / "admission"), "INSAR_DUCKDB_TEMP_DIR": str(tmp / "duck"),
           "INSAR_REBUILD_DEBOUNCE_SECONDS": "10", "INSAR_VENV": str(venv), "LOGLEVEL": "info"}
    client = Celery("insar-check", broker=rds.url(2), backend=rds.url(2))
    events = Events(client, "insar")
    broker = rds.client(2)
    try:
        rc, _, ev = run("insar-seed-huruma", [venv / "python", "-m", "scripts.seed_synthetic", "--aoi", "huruma",
                                              "--publish"], env, bdir, 300)
        if rc != 0:
            record("synthetic dataset seed (throwaway INSAR_DATA_DIR)", "insar", "-", "seed_synthetic", rc,
                   "seed failed — InSAR checks not run", False, ev)
            return

        def gens() -> list[str]:
            return sorted(p.name for p in (data / "generations").iterdir() if p.is_dir())

        def active() -> str:
            return json.loads((data / "active.json").read_text())["generation_id"]

        def call(name: str, *args) -> str:
            rc_, out_, _ = run(f"insar-call-{name}", [venv / "celery", "-A", "scripts.pipeline.celery_app:app", "call",
                                                     name, "--args", json.dumps(list(args))], env, bdir, 60)
            assert rc_ == 0, out_
            return out_.strip().splitlines()[-1]

        def start_worker(name: str) -> Proc:
            p_ = Proc(name, ["bash", tree / "dev/insar-celery.sh"], env, tree)
            assert until(lambda: any(f"insar@{HOST}" in r for r in client.control.ping(timeout=1.0)), 90, 1), name
            client.control.enable_events()
            return p_

        w = start_worker("insar-worker")
        record("worker start-up (dev/insar-celery.sh)", "insar", "-", "dev/insar-celery.sh", None,
               f"insar@{HOST} answers ping", True, w.log)
        rc1, out1, ev1 = run("insar-inspect-registered", [venv / "celery", "-A", "scripts.pipeline.celery_app:app",
                                                          "inspect", "registered", "--json", "-t", "5"], env, bdir)
        rc2, out2, ev2 = run("insar-inspect-active_queues", [venv / "celery", "-A", "scripts.pipeline.celery_app:app",
                                                             "inspect", "active_queues", "--json", "-t", "5"], env, bdir)
        reg = json.loads(out1.strip().splitlines()[-1]).get(f"insar@{HOST}", [])
        qs = [q_["name"] for q_ in json.loads(out2.strip().splitlines()[-1]).get(f"insar@{HOST}", [])]
        want = sorted(["insar.hyp3_submit_watch", "insar.gacos_submit", "insar.clip", "insar.reproject",
                       "insar.mintpy_gate", "insar.join", "insar.refresh_aoi", "insar.rebuild_from_sbas",
                       "insar.request_rebuild", "insar._debounced_rebuild", "insar.rebuild_aoi"])
        record("task registration + queue", "insar", f"{len(want)} tasks", "celery inspect registered/active_queues",
               rc1 or rc2, f"registered={sorted(reg)}; queues={qs}", sorted(reg) == want and qs == ["insar"], [ev1, ev2])

        # non-retried failures
        t = call("insar.mintpy_gate", "huruma")
        fin = events.wait(t, ("task-failed", "task-succeeded"), 60)
        res = client.AsyncResult(t)
        record("deterministic gate failure is final, not retried", "insar", "insar.mintpy_gate",
               "celery call insar.mintpy_gate [huruma]", 0,
               f"events={events.types(t)}; state={res.state}; exc={str(res.result)[:100]}",
               res.state == "FAILURE" and "AwaitingOpenSARLab" in str(fin and fin[0].get("exception"))
               and "task-retried" not in events.types(t), [w.log, EVID / "events-insar.jsonl"])
        before = (gens(), active())
        t = call("insar.join", "huruma", None, True, True)
        events.wait(t, ("task-failed", "task-succeeded"), 60)
        res = client.AsyncResult(t)
        record("join(publish=True) refused, nothing written", "insar", "insar.join", "celery call insar.join", 0,
               f"state={res.state}; exc={str(res.result)[:90]}; generations/active unchanged={(gens(), active()) == before}",
               res.state == "FAILURE" and (gens(), active()) == before, w.log)

        # debounced rebuild: three requests → one rebuild
        g0, a0 = gens(), active()
        reqs = [call("insar.request_rebuild", "huruma") for _ in range(3)]
        until(lambda: len(events.uuids_named("insar._debounced_rebuild")) >= 3 and all(
            events.wait(u, ("task-succeeded", "task-failed"), 0.1) for u in events.uuids_named("insar._debounced_rebuild")), 120, 1)
        deb = events.uuids_named("insar._debounced_rebuild")
        outs = [str((events.wait(u, ("task-succeeded", "task-failed"), 1) or [{}])[0].get("result"))[:70] for u in deb]
        g1, a1 = gens(), active()
        record("idempotency: debounced flag rebuild (3 requests in the window → 1 rebuild)", "insar",
               "insar.request_rebuild → insar._debounced_rebuild → rebuild_aoi (synthetic huruma)",
               "celery call insar.request_rebuild ×3", 0,
               f"request results={[client.AsyncResult(r).result for r in reqs]}; debounced={outs}; "
               f"generations {len(g0)}→{len(g1)}; active changed={a0 != a1}",
               len(deb) == 3 and sum("superseded" in o for o in outs) == 2 and len(g1) == len(g0) + 1 and a0 != a1,
               [w.log, EVID / "events-insar.jsonl"])

        # warm shutdown with a rebuild in flight
        g0 = gens()
        t = call("insar.rebuild_aoi", "huruma")
        assert events.wait(t, ("task-started",), 30)
        w.signal(signal.SIGTERM)
        rc = w.wait(180)
        res = client.AsyncResult(t)
        record("warm shutdown (SIGTERM) with a rebuild in flight: it completes, worker exits 0", "insar",
               "insar.rebuild_aoi", "kill -TERM <worker>", rc,
               f"exit={rc}; state={res.state}; generations {len(g0)}→{len(gens())}; 'Warm shutdown' in log="
               f"{'arm shutdown' in w.text()}",
               rc == 0 and res.state == "SUCCESS" and len(gens()) == len(g0) + 1, w.log)

        # hard kill with a rebuild in flight → redelivered after the visibility timeout
        w = start_worker("insar-worker-2")
        a0 = active()
        t = call("insar.rebuild_aoi", "huruma")
        assert events.wait(t, ("task-started",), 30)
        w.kill_group()
        held = unacked(broker)
        aged = age_unacked(broker, 3700)
        z0 = rds.cmdstat("zrange")
        w = start_worker("insar-worker-3")
        done = events.wait(t, ("task-succeeded", "task-failed"), 180, count=1)
        z1 = rds.cmdstat("zrange")
        res = client.AsyncResult(t)
        record("hard kill (SIGKILL worker + stage subprocess) → redelivered after the visibility timeout", "insar",
               "insar.rebuild_aoi (acks_late, reject_on_worker_lost)", "kill -KILL -<pgid>; age unacked index 3700 s; restart",
               None, f"unacked after kill={len(held)}, aged={aged}; ZRANGE calls={z1 - z0}; final={res.state}; "
               f"active changed={active() != a0}",
               len(held) == 1 and z1 > z0 and res.state == "SUCCESS" and active() != a0, [w.log, EVID / "events-insar.jsonl"])

        # retry → final failure (slow: retry_backoff=30 s, max_retries=5, jitter)
        if skip_slow:
            record("retry policy → final failure", "insar", "insar.gacos_submit", "-", None,
                   "skipped (--skip-slow): up to ~15 min of back-off", None, [], "NOT RUN")
        else:
            t = call("insar.gacos_submit", "zz_celery_check_unknown", "nobody@example.invalid")
            fin = events.wait(t, ("task-failed",), 1000, count=1)
            res = client.AsyncResult(t)
            rts = [e for e in events.of(t) if e["type"] == "task-retried"]
            record("retry policy → final failure (autoretry StageError, max_retries=5, backoff 30 s)", "insar",
                   "insar.gacos_submit (unknown AOI: fails before any network access)", "celery call insar.gacos_submit",
                   0, f"task-retried={len(rts)}; final={fin[0]['type'] if fin else 'timeout'}; state={res.state}; "
                   f"exc={str(res.result)[:80]}",
                   bool(fin) and len(rts) == 5 and res.state == "FAILURE", [w.log, EVID / "events-insar.jsonl"])
        w.signal(signal.SIGTERM)
        if w.wait(120) is None:
            w.kill_group()

        # beat: refresh_aoi is enqueued (no worker consumes it: the chain would call ASF HyP3)
        benv = {**env, "INSAR_BEAT_ENABLED": "1", "INSAR_BEAT_AOIS": "huruma"}
        sched = tmp / "beat-schedule"
        b = Proc("insar-beat-1", [venv / "celery", "-A", "scripts.pipeline.celery_app:app", "beat", "-s", sched,
                                  "--loglevel=debug", "--pidfile", tmp / "beat.pid"], benv, bdir)
        time.sleep(6)
        b.signal(signal.SIGTERM); b.wait(30)
        rc, out, ev = run("insar-beat-age-entry", [venv / "python", "-c", (
            "import shelve,sys,datetime as d\n"
            "s=shelve.open(sys.argv[1],writeback=True)\n"
            "e=s['entries']['refresh-huruma']\n"
            "e.last_run_at=e.last_run_at-d.timedelta(days=13)\n"
            "s.sync();print(sorted(s['entries']), e.last_run_at)\n"), sched], benv, bdir)
        broker.delete("insar")
        b = Proc("insar-beat-2", [venv / "celery", "-A", "scripts.pipeline.celery_app:app", "beat", "-s", sched,
                                  "--loglevel=debug", "--pidfile", tmp / "beat.pid"], benv, bdir)
        got = until(lambda: queued_task_names(broker, "insar"), 30, 0.5)
        b.signal(signal.SIGTERM); b.wait(30)
        record("beat (INSAR_BEAT_ENABLED=1): schedule loads; a due entry is enqueued on 'insar'", "insar",
               "insar.refresh_aoi", "celery beat (persisted last_run_at moved back 13 days = one 12-day period elapsed)",
               rc, f"stored entries/last_run_at: {out.strip()}; queued on 'insar'={got}; "
               f"'Sending due task refresh-huruma' in log={'Sending due task refresh-huruma' in b.text()}",
               got == ["insar.refresh_aoi"], [b.log, ev])
        broker.delete("insar")
    finally:
        for d in (data, tmp):       # finalized dataset generations are made read-only: writable first
            subprocess.run(["chmod", "-R", "u+w", str(d)], capture_output=True)
            shutil.rmtree(d, ignore_errors=True)


# ================================================================================================================
# Negative control: the Redis the workers were blocked on (< 6.2)
# ================================================================================================================

def old_redis_control(a, tree: Path) -> None:
    rds = RedisServer(Path(a.old_redis), "old")
    try:
        ver = rds.version()
        venv = Path(a.insar_venv)
        tmp = Path(tempfile.mkdtemp(prefix="pe-insar-old-"))
        env = {"PATH": f"{venv}:{Path(a.old_redis).parent}:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"),
               "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "REDIS_URL": rds.url(2), "INSAR_VENV": str(venv),
               "INSAR_DATA_DIR": str(tmp)}
        guard = Proc("old-redis-insar-launcher", ["bash", tree / "dev/insar-celery.sh"], env, tree)
        rc1 = guard.wait(60)
        if rc1 is None:
            guard.kill_group()
        forced = Proc("old-redis-insar-worker-forced", ["bash", tree / "dev/insar-celery.sh"],
                      {**env, "PE_SKIP_REDIS_VERSION_CHECK": "1"}, tree)
        rc2 = forced.wait(90)
        if rc2 is None:
            forced.kill_group()
        t1, t2 = guard.text(), forced.text()
        record(f"negative control: Redis {ver} (< 6.2)", "insar", "-",
               "dev/insar-celery.sh; again with PE_SKIP_REDIS_VERSION_CHECK=1", f"{rc1}; {rc2}",
               f"launcher refuses ('too old' in output={'too old' in t1}); forced worker exit={rc2}, "
               f"'value is not an integer or out of range' in log={'value is not an integer or out of range' in t2}",
               rc1 not in (None, 0) and "too old" in t1 and rc2 not in (None, 0)
               and "value is not an integer or out of range" in t2, [guard.log, forced.log])
        subprocess.run(["chmod", "-R", "u+w", str(tmp)], capture_output=True)
        shutil.rmtree(tmp, ignore_errors=True)
    finally:
        rds.stop()


# ================================================================================================================

def main() -> int:
    global EVID
    here = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tree", default=str(here))
    ap.add_argument("--redis-server", required=True, help="a redis-server >= 6.2 (dev/scripts/install-redis-local.sh)")
    ap.add_argument("--evidence", required=True, help="directory; a new run-<timestamp> subdirectory is created")
    ap.add_argument("--weespas-venv", default=str(here / ".ci-work/venvs/weespas/bin"))
    ap.add_argument("--insar-venv", default=str(here / ".ci-work/venvs/insar/bin"))
    ap.add_argument("--only", choices=("weespas", "insar"))
    ap.add_argument("--old-redis", help="optional: a redis-server < 6.2 (e.g. /usr/bin/redis-server 6.0) for the "
                                        "negative control (launcher refusal; a forced worker dies)")
    ap.add_argument("--skip-slow", action="store_true", help="skip the InSAR retry-to-final-failure check (~15 min)")
    ap.add_argument("--lease-wait", type=int, default=90, help="seconds to watch a second beat replica")
    ap.add_argument("--steps", default="pools,beat,shutdown,retention",
                    help="weespas phases: pools (launcher, registration, routing, execution, retry, roles, beat, "
                         "launcher SIGTERM), beat (inside pools: tick, lease, schedule), shutdown (warm shutdown, lost child, hard kill + redelivery), retention (documents.retention_sweep "
                         "executed on seeded floor plans)")
    a = ap.parse_args()
    a.steps = set(a.steps.split(','))
    if a.only is None:
        # One process per service: the two apps' Celery/kombu state must not meet in one interpreter (the InSAR
        # client's control replies were not received after the Weespas phase ran in the same process).
        rcs = []
        for svc in ("weespas", "insar"):
            argv = [sys.executable, __file__, *[x for x in sys.argv[1:]], "--only", svc]
            rcs.append(subprocess.run(argv).returncode)
        return max(rcs)
    tree = Path(a.tree).resolve()
    if tree.name != "PE":
        raise SystemExit("--tree must be the PE checkout (the package is imported as PE.*)")
    sys.path.insert(0, str(tree.parent))
    EVID = Path(a.evidence).expanduser() / f"run-{datetime.now().strftime('%Y%m%dT%H%M%S')}"
    EVID.mkdir(parents=True, exist_ok=False)
    log(f"evidence: {EVID}")
    servers = []
    try:
        if a.only in (None, "weespas"):
            rw = RedisServer(Path(a.redis_server), "weespas")
            servers.append(rw)
            pg = PgCluster()
            servers.append(pg)
            log(f"weespas: redis {rw.version()} on 127.0.0.1:{rw.port}; {pg.version} on 127.0.0.1:{pg.port}")
            try:
                weespas(a, tree, rw, pg)
            except Exception:  # noqa: BLE001
                record("weespas run", "weespas", "-", "-", None, "aborted: " + traceback.format_exc()[-600:], False, EVID / "run.log")
                (EVID / "weespas-traceback.txt").write_text(traceback.format_exc())
        if a.only in (None, "insar"):
            ri = RedisServer(Path(a.redis_server), "insar")
            servers.append(ri)
            log(f"insar: redis {ri.version()} on 127.0.0.1:{ri.port}")
            try:
                insar(a, tree, ri, a.skip_slow)
            except Exception:  # noqa: BLE001
                record("insar run", "insar", "-", "-", None, "aborted: " + traceback.format_exc()[-600:], False, EVID / "run.log")
                (EVID / "insar-traceback.txt").write_text(traceback.format_exc())
        if a.old_redis and a.only in (None, "insar"):
            try:
                old_redis_control(a, tree)
            except Exception:  # noqa: BLE001
                record("negative control", "insar", "-", "-", None, "aborted: " + traceback.format_exc()[-600:], False,
                       EVID / "run.log")
    finally:
        for p_ in PROCS:
            if p_.name.startswith("redis-"):
                continue
            if group_pids(p_.pgid):
                p_.kill_group()
        for s in reversed(servers):
            s.stop()
        stray = [p_.name for p_ in PROCS if group_pids(p_.pgid)]
        log(f"cleanup: servers stopped, clusters removed; processes still alive: {stray or 'none'}")
    (EVID / "summary.json").write_text(json.dumps(RESULTS, indent=1, default=str))
    bad = [r for r in RESULTS if r["label"] not in ("PASS", "NOT RUN")]
    log(f"{sum(r['label'] == 'PASS' for r in RESULTS)} PASS, {len(bad)} FAIL, "
        f"{sum(r['label'] == 'NOT RUN' for r in RESULTS)} NOT RUN")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
