"""Real PostgreSQL + PostGIS for the twin suite — never a developer's or a live database.

  * one throwaway PostgreSQL 14+ cluster per session (initdb into a private temp dir, TCP on a free
    localhost port, trust authentication for the loopback only, fsync off);
  * `twin` factory: a fresh database provisioned with the TWIN role model (ops/db/privileges.py) and
    migrated with PE.twin.migrate — exactly the production procedure, as the production roles;
  * `insar_fixtures`: dataset generations built by the InSAR system's own seeder and helpers, in the
    InSAR virtualenv (tests/insar_fixture_builder.py).

Missing binaries skip the suite — unless TWIN_REQUIRE_PG_TESTS=1 (ci/test-backend.sh twin sets it),
which turns every such skip into a failure. The suite holds the shared host-wide benchmark lock (it
initdb's clusters and writes dumps), like weespas/tests/postgres.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import socket
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from PE.ops.db import privileges as P
from PE.twin import migrate as M

REPO = Path(__file__).resolve().parents[2]


def require_or_skip(reason: str):
    if os.environ.get("TWIN_REQUIRE_PG_TESTS", "").strip().lower() in {"1", "true", "yes"}:
        pytest.fail(f"{reason} (TWIN_REQUIRE_PG_TESTS is set: a failure, not a skip)")
    pytest.skip(reason)


def pg_bin():
    env = os.environ.get("PE_PG_BIN")
    if env and Path(env, "initdb").exists():
        return Path(env)
    for d in sorted(glob.glob("/usr/lib/postgresql/*/bin"), reverse=True):
        m = Path(d).parent.name
        if Path(d, "initdb").exists() and Path(f"/usr/share/postgresql/{m}/extension/postgis.control").exists():
            return Path(d)
    return None


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Cluster:
    def __init__(self, superuser: str = "pgtest"):
        self.bin = pg_bin()
        self.dir = Path(tempfile.mkdtemp(prefix="tpg"))    # short: unix-socket path limit
        self.port = free_port()
        self.superuser = superuser

    def start(self):
        subprocess.run([self.bin / "initdb", "-D", self.dir / "data", "-U", self.superuser, "--auth=trust",
                        "-E", "UTF8", "--locale=C"], check=True, capture_output=True)
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-w", "-l", self.dir / "log",
                        "-o", f"-p {self.port} -c listen_addresses=127.0.0.1 -k {self.dir} -c fsync=off "
                              "-c max_connections=200 -c password_encryption=scram-sha-256", "start"],
                       check=True, capture_output=True)
        return self

    def stop(self):
        subprocess.run([self.bin / "pg_ctl", "-D", self.dir / "data", "-m", "immediate", "stop"], capture_output=True)
        if os.environ.get("TWIN_PG_KEEP_LOG"):
            shutil.copy(self.dir / "log", os.environ["TWIN_PG_KEEP_LOG"])
        shutil.rmtree(self.dir, ignore_errors=True)

    def url(self, db: str = "postgres", user: str | None = None) -> str:
        return f"postgresql+psycopg2://{user or self.superuser}@127.0.0.1:{self.port}/{db}"

    def admin(self, sql: str, db: str = "postgres"):
        eng = create_engine(self.url(db), isolation_level="AUTOCOMMIT", poolclass=NullPool)
        try:
            with eng.connect() as c:
                return c.execute(text(sql)).fetchall() if sql.lstrip().upper().startswith("SELECT") else c.execute(text(sql))
        finally:
            eng.dispose()

    def system_identifier(self) -> str:
        return self.admin("SELECT system_identifier::text FROM pg_control_system()")[0][0]


@pytest.fixture(scope="session", autouse=True)
def _shared_benchmark_lock():
    from PE.ops.backup.benchmarks import bench_lock
    try:
        lock = bench_lock.acquire_benchmark_lock("twin/tests")
    except bench_lock.LockHeld as exc:
        pytest.exit(str(exc), returncode=bench_lock.EXIT_LOCK_HELD)
    except bench_lock.LockError as exc:
        pytest.exit(f"benchmark lock unavailable (fail closed): {exc}", returncode=bench_lock.EXIT_LOCK_UNAVAILABLE)
    yield lock
    lock.release()


@pytest.fixture(scope="session")
def cluster(_shared_benchmark_lock):
    if pg_bin() is None:
        require_or_skip("PostgreSQL server binaries with PostGIS not installed")
    c = Cluster()
    try:
        c.start()
    except subprocess.CalledProcessError as exc:
        require_or_skip(f"could not start a throwaway PostgreSQL: {exc.stderr[-300:]!r}")
    if os.environ.get("TWIN_CLUSTER_RECORD"):
        _record_cluster(c, Path(os.environ["TWIN_CLUSTER_RECORD"]))
    yield c
    c.stop()


def _record_cluster(c: Cluster, path: Path) -> None:
    """What this session's disposable cluster IS, for an acceptance record (dev/m5/identity_db_acceptance.py): its
    system identifier (unique per initdb — two sessions with different identifiers used different clusters), the
    server and PostGIS versions, and every setting that is not a built-in default."""
    import json
    c.admin('CREATE DATABASE "cluster_record_probe"')
    try:
        eng = create_engine(c.url("cluster_record_probe"), isolation_level="AUTOCOMMIT", poolclass=NullPool)
        with eng.connect() as conn:
            conn.execute(text("CREATE EXTENSION postgis"))
            one = lambda sql: conn.execute(text(sql)).scalar()   # noqa: E731
            doc = {"system_identifier": c.system_identifier(), "server_version": one("SHOW server_version"),
                   "server_version_num": int(one("SHOW server_version_num")), "postgis_full_version": one("SELECT postgis_full_version()"),
                   "postgis_lib_version": one("SELECT postgis_lib_version()"), "geos": one("SELECT postgis_geos_version()"),
                   "proj": one("SELECT postgis_proj_version()"), "data_directory": one("SHOW data_directory"), "port": c.port,
                   "superuser": c.superuser, "initdb": "--auth=trust -E UTF8 --locale=C (twin/tests/conftest.py)",
                   "cluster_started_at": str(one("SELECT pg_postmaster_start_time()")),
                   "databases_at_start": [r[0] for r in conn.execute(text("SELECT datname FROM pg_database ORDER BY 1"))],
                   "settings_not_default": {r[0]: r[1] for r in conn.execute(text(
                       "SELECT name, setting || coalesce(' ' || unit, '') FROM pg_settings WHERE source NOT IN ('default', 'override') ORDER BY 1"))},
                   "disposable": "created by initdb for this test session under the system temp directory; stopped and removed at its end"}
        eng.dispose()
    finally:
        c.admin('DROP DATABASE "cluster_record_probe" WITH (FORCE)')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")


@dataclass
class TwinDB:
    cluster: Cluster
    name: str
    model: P.RoleModel

    def url(self, role: str | None = None) -> str:
        return self.cluster.url(self.name, role)

    def engine(self, role: str | None = None, **kw):
        return create_engine(self.url(role), poolclass=NullPool, **kw)

    def migration_engine(self):
        return M._engine(self.url(self.model.migrator), self.model.owner)

    def worker(self):
        return self.engine(self.model.readwrite[0])

    def api(self):
        return self.engine(self.model.readonly[0])

    def superuser(self):
        return self.engine()

    def migrate(self, target=None):
        eng = self.migration_engine()
        try:
            done = M.apply(eng.begin, self.model, database=self.name, target=target, log=lambda *_: None)
            with eng.begin() as c:
                P.apply_grants(c, self.model)
            return done
        finally:
            eng.dispose()


def provision(cluster: Cluster, name: str, model: P.RoleModel = P.TWIN) -> None:
    cluster.admin(f'CREATE DATABASE "{name}"')
    eng = create_engine(cluster.url(name), poolclass=NullPool)
    with eng.begin() as c:
        P.provision(c, model, log=lambda *_: None)
    eng.dispose()


@pytest.fixture
def new_twin(cluster):
    """Factory: a fresh, provisioned (and by default migrated) twin database."""
    made = []

    def make(*, migrate: bool = True, target=None) -> TwinDB:
        name = "twin_" + uuid.uuid4().hex[:10]
        provision(cluster, name)
        db = TwinDB(cluster, name, P.TWIN)
        if migrate:
            db.migrate(target)
        made.append(name)
        return db
    yield make
    for name in made:
        cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def twin(new_twin) -> TwinDB:
    return new_twin()


def insar_python() -> Path | None:
    p = os.environ.get("TWIN_INSAR_PYTHON") or str(REPO / ".ci-work" / "venvs" / "insar" / "bin" / "python")
    return Path(p) if Path(p).exists() else None


@pytest.fixture(scope="session")
def insar_fixtures(tmp_path_factory):
    py = insar_python()
    if py is None:
        require_or_skip("no InSAR virtualenv (TWIN_INSAR_PYTHON) to build dataset generations with")
    out = tmp_path_factory.mktemp("insar-generations")
    env = {k: v for k, v in os.environ.items() if not k.startswith("INSAR_")}
    r = subprocess.run([str(py), str(REPO / "twin" / "tests" / "insar_fixture_builder.py"), str(out)],
                       cwd=str(REPO / "InSAR-Final-main" / "backend"), env=env, capture_output=True, text=True,
                       timeout=900)
    if r.returncode != 0:
        pytest.fail(f"InSAR fixture builder failed:\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}")
    doc = json.loads((out / "fixtures.json").read_text())
    yield doc
    subprocess.run(["chmod", "-R", "u+w", str(out)], check=False)   # sealed generations are read-only


def m3_python() -> Path | None:
    """A Python with the GDAL bindings (the M3 validator's runtime; the twin virtualenv has no GDAL)."""
    p = Path(os.environ.get("TWIN_M3_PYTHON", "/usr/bin/python3"))
    if not p.exists():
        return None
    ok = subprocess.run([str(p), "-c", "from osgeo import gdal, ogr"], capture_output=True).returncode == 0
    return p if ok else None


def build_m3_bundle(out: Path, *args: str) -> dict:
    py = m3_python()
    if py is None:
        require_or_skip("no Python with GDAL bindings (TWIN_M3_PYTHON) to build the synthetic M3 bundle")
    env = {**os.environ, "PYTHONPATH": str(REPO / "dev")}
    r = subprocess.run([str(py), str(REPO / "dev/m3qa/tests/make_bundle.py"), str(out), *args],
                       cwd=str(REPO), env=env, capture_output=True, text=True, timeout=900)
    bundle = out / "qa" / "ingest-bundle.json"
    if not bundle.is_file():
        pytest.fail(f"synthetic M3 bundle not built:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    return json.loads(bundle.read_text())


@pytest.fixture(scope="session")
def m3_bundle(tmp_path_factory):
    """SYNTHETIC M3 ingest bundle after the remediation path, with a SYNTHETIC approve-all owner-decisions file:
    every gate is PASS or an approved PASS_WITH_LIMITATIONS."""
    return build_m3_bundle(tmp_path_factory.mktemp("m3-bundle"), "--approve", "all")


@pytest.fixture(scope="session")
def m3_bundle_unapproved(tmp_path_factory):
    """The same data without owner approvals (the real project's state): limitation gates are NOT_VERIFIED."""
    return build_m3_bundle(tmp_path_factory.mktemp("m3-bundle-unapproved"), "--approve", "none")


@pytest.fixture(scope="session")
def m3_bundle_failing_extents(tmp_path_factory):
    """Approve-all, but the derived extents are an EPSG:6933 buffer: the extent gate FAILS (and slope depends on it)."""
    return build_m3_bundle(tmp_path_factory.mktemp("m3-bundle-6933"), "--approve", "all", "--break-extents")


def writable_copy(src_data_dir: str | Path, dst: Path) -> Path:
    """A writable copy of an InSAR data directory (sealed generations are 0444 / 0555)."""
    shutil.copytree(src_data_dir, dst)
    subprocess.run(["chmod", "-R", "u+w", str(dst)], check=True)
    return dst


# ---- M7 security hardening: the verified reviewer / contributor (twin 0021, ops/db/assertions.py) -------------------
# The database takes WHO reads a restricted record, files a decision or submits a contribution from an assertion of the
# Weespas session authority, and requires the account to be DESIGNATED by the Owner. The suite stands in for both, in
# its disposable databases only: one authority key per session (registered by every provisioning below, as an operator
# registers the real one: profile twin-session), and designations of the suite's synthetic accounts written with the
# migration credential after the schema reaches 0021 — "TEST FIXTURE" in every row. No real account is designated.
TEST_REVIEWERS = (("weespas-user-0042", "identity_review"), ("weespas-admin-0001", "identity_review"),
                  ("weespas-eng-0100", "data_contribution"), ("weespas-surveyor-0200", "data_contribution"))
TWIN_TEST_AUTHORITY: dict = {}


def twin_assertion(subject: str, role: str, *, sid: str | None = "sess-1", **kw) -> str:
    """What the session authority returns to the twin API for (subject, role): pe-db:twin, purpose session."""
    from PE.ops.db import assertions as A
    extra = {"rol": role, **({"sid": sid} if sid else {})}
    return TWIN_TEST_AUTHORITY["signer"].mint(audience=A.AUD_TWIN, purpose="session", subject=subject, extra=extra,
                                              cnf=A.process_presenter().jwk(), **kw)


def register_twin_test_key(conn, model) -> None:
    from PE.ops.db import assertions as A
    prof = A.PROFILES["twin-session"]
    prefix = model.owner[: -len("twin_owner")]
    if conn.execute(text("SELECT 1 FROM pe_auth.issuer_key WHERE kid = :k"),
                    {"k": TWIN_TEST_AUTHORITY["signer"].kid}).first():
        return
    A.register_key(conn, kid=TWIN_TEST_AUTHORITY["signer"].kid, issuer=prof["issuer"], audience=prof["audience"],
                   public_pem=TWIN_TEST_AUTHORITY["public"], purposes=prof["purposes"],
                   presenters=[prefix + r for r in prof["presenters"]], max_lifetime_s=300)


def designate_test_operators(db) -> None:
    """Synthetic designations in a disposable database (the migration credential; the table is migration-only)."""
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            if not c.execute(text("SELECT to_regclass('twin_operator_designation')")).scalar():
                return
            have = {(r[0], r[1]) for r in c.execute(text("SELECT subject, capability FROM twin_operator_designation"))}
            for subject, cap in TEST_REVIEWERS:
                if (subject, cap) not in have:
                    c.execute(text("INSERT INTO twin_operator_designation (subject, capability, action, designated_by, "
                                   "approval_reference) VALUES (:s, :c, 'designate', 'TEST FIXTURE: stands in for the "
                                   "Project Owner (synthetic account)', 'TEST-ONLY')"), {"s": subject, "c": cap})
    finally:
        eng.dispose()


@pytest.fixture(scope="session", autouse=True)
def _twin_database_assertions():
    from PE.ops.db import assertions as A
    from PE.twin.api import auth as twin_auth
    from PE.twin.contributions import service as contribution_service
    from PE.twin.identity import adjudication
    signer, public = A.generate_signer("test-twin-authority", A.ISSUER_AUTHORITY)
    TWIN_TEST_AUTHORITY.update(signer=signer, public=public)
    original_provision, original_migrate = P.provision, TwinDB.migrate

    def provision_(conn, model, **kw):
        original_provision(conn, model, **kw)
        if model.service == "twin" and model.verifier and kw.get("install_verifier", True):
            register_twin_test_key(conn, model)

    def migrate_(self, target=None):
        done = original_migrate(self, target)
        designate_test_operators(self)
        return done

    P.provision, TwinDB.migrate = provision_, migrate_
    adjudication.TEST_ASSERTION_SOURCE = lambda sub, role: twin_assertion(sub, role)
    contribution_service.TEST_ASSERTION_SOURCE = lambda sub, role: twin_assertion(sub, role)
    twin_auth.set_test_assertion_source(lambda answer, payload: twin_assertion(answer["sub"], answer["role"],
                                                                               sid=answer.get("sid")))
    try:
        yield
    finally:
        P.provision, TwinDB.migrate = original_provision, original_migrate
        adjudication.TEST_ASSERTION_SOURCE = None
        contribution_service.TEST_ASSERTION_SOURCE = None
        twin_auth.set_test_assertion_source(None)
