"""Shared helpers of the M5.1 identity tests and acceptance scripts (dev/m5): artificial M4 runs built by the M4
pipeline itself, explicitly approved TEST policies, and a line-by-line description of the schema catalog.

Everything created here is artificial and labelled so: runs are imported as `artificial_test_fixture`, policies
have scope `test_fixture` (the database refuses to use them on real evidence) and an approval reference that says
what they are. Nothing here is an owner policy, a threshold or a validation result.
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from PE.ops.db import privileges as P
from PE.twin.inventory import pipeline
from PE.twin.inventory.config import Params, RunConfig

from . import inventory_fixture as F

TEST_APPROVAL = "TEST FIXTURE — approved for automated tests only; not an owner policy"

CATALOG_SQL = """
  SELECT 'col ' || c.relname || '.' || a.attname || ' ' || format_type(a.atttypid, a.atttypmod) || ' ' || a.attnotnull
           || ' ' || coalesce(pg_get_expr(d.adbin, d.adrelid), '') AS x
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
    LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
   WHERE n.nspname = 'public' AND a.attnum > 0 AND NOT a.attisdropped AND c.relkind IN ('r','v')
     AND NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.objid = c.oid AND e.deptype = 'e')
  UNION ALL SELECT 'con ' || conrelid::regclass::text || ' ' || conname || ' ' || pg_get_constraintdef(oid)
    FROM pg_constraint WHERE connamespace = 'public'::regnamespace
  UNION ALL SELECT 'idx ' || indexdef FROM pg_indexes WHERE schemaname = 'public'
  UNION ALL SELECT 'trg ' || tgrelid::regclass::text || ' ' || tgenabled || ' ' || pg_get_triggerdef(oid)
    FROM pg_trigger WHERE NOT tgisinternal
  UNION ALL SELECT 'fn ' || p.proname || ' ' || md5(p.prosrc) || ' secdef=' || p.prosecdef FROM pg_proc p
   WHERE p.pronamespace = 'public'::regnamespace
     AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
  UNION ALL SELECT 'acl ' || c.relname || ' ' || coalesce(c.relacl::text, '')
    FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','v','S')
     AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')
  UNION ALL SELECT 'own ' || c.relname || ' ' || pg_get_userbyid(c.relowner)
    FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','v','S')
     AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype = 'e')
"""


def catalog_lines(engine) -> set[str]:
    """One line per column, constraint, index, trigger, function, grant and owner of the public schema."""
    with engine.connect() as c:
        return {r[0] for r in c.execute(text(CATALOG_SQL))}


def build_m4_run(base: Path, *, out: str = "out", params: Params | None = None, raw: Path | None = None, info: dict | None = None):
    """An M4 run over the artificial acquisition fixture (with the remediation records: duplicates, variants,
    rejected records, an ambiguous group, a within-source duplicate). Returns (run_dir, raw_root, info)."""
    if raw is None:
        raw = base / "raw"
        info = F.build_raw(raw, F.remediation_extra())
    kw = {"params": params} if params is not None else {}
    run_dir = pipeline.Run(RunConfig(raw_root=raw, out_root=base / out, crosscheck_boundary=info["crosscheck"],
                                     memory_limit="1GB", threads=2, **kw)).execute()
    return run_dir, raw, info


def provision_existing(cluster, name: str, model: P.RoleModel = P.TWIN) -> None:
    eng = create_engine(cluster.url(name), poolclass=NullPool)
    with eng.begin() as c:
        P.provision(c, model, log=lambda *_: None)
    eng.dispose()


def add_validation(db, validation_id: str = "test.validation", *, scope: str = "test_fixture") -> None:
    eng = db.migration_engine()
    with eng.begin() as c:
        c.execute(text("""
            INSERT INTO match_validation (validation_id, scope, match_ruleset_id, label_set_id, metrics, criteria,
                                          independent_reference, approval_ref, approved_at, notes)
            VALUES (:v, :s, 'm4-rule-baseline/1', 'test.labels', '{"fixture": true}', '{"fixture": true}', :ind, :a, now(),
                    'ARTIFICIAL: exists only so that the tests can exercise the cross-source mechanism')"""),
                  {"v": validation_id, "s": scope, "ind": scope == "production", "a": TEST_APPROVAL})
    eng.dispose()


def add_policy(db, policy_id: str = "test.single-source", version: int = 1, *, scope: str = "test_fixture",
               actor_kinds=("system",), statuses=("single_source",), max_sources: int = 1, source_ids=None,
               allow_review_required: bool = False, min_detection_confidence=None, validation_id=None,
               effective: str = "now() - interval '1 minute'", withdrawn: str | None = None) -> tuple[str, int]:
    """Insert an admission policy as the migration credential (the only one that can). For tests."""
    eng = db.migration_engine()
    with eng.begin() as c:
        c.execute(text(f"""
            INSERT INTO identity_policy (policy_id, policy_version, scope, title, asset_kind, actor_kinds, candidate_statuses,
                                         max_sources, source_ids, allow_review_required, min_detection_confidence,
                                         cross_source_validation_id, geometry_basis, approval_ref, approved_at, effective_from,
                                         withdrawn_at)
            VALUES (:p, :v, :scope, 'test policy', 'building', :actors, :statuses, :maxs, CAST(:sources AS text[]), :review,
                    :conf, :val, 'm4_representative_member_geometry', :appr, now() - interval '1 hour', {effective},
                    {withdrawn or 'NULL'})"""),
                  {"p": policy_id, "v": version, "scope": scope, "actors": list(actor_kinds), "statuses": list(statuses),
                   "maxs": max_sources, "sources": None if source_ids is None else list(source_ids),
                   "review": allow_review_required, "conf": min_detection_confidence, "val": validation_id, "appr": TEST_APPROVAL})
    eng.dispose()
    return policy_id, version


def add_operation_authority(db, operations=("split", "physical_merge"), *, scope: str = "test_fixture") -> None:
    """An authority for destructive identity operations (twin 0017), written as the migration credential — the only
    one that can. For tests: the Owner has given NO such authority (OD-6 / OD-16 are open) and migration 0017 installs
    none; a test that exercises the split / merge MECHANISM on artificial fixtures states its own, in the test scope.
    Does nothing on a database that is not yet at 0017 (the upgrade tests install policies at earlier versions)."""
    eng = db.migration_engine()
    with eng.begin() as c:
        if c.execute(text("SELECT to_regclass('identity_operation_authority')")).scalar() is not None:
            for op in operations:
                c.execute(text("""
                    INSERT INTO identity_operation_authority (operation, scope, authority_version, conditions, approval_ref,
                                                              approved_at, effective_from)
                    VALUES (:op, :scope, 1, 'ARTIFICIAL test authority: exercises the mechanism on fixture evidence only',
                            :appr, now() - interval '1 hour', now() - interval '1 minute')
                    ON CONFLICT DO NOTHING"""), {"op": op, "scope": scope, "appr": TEST_APPROVAL})
    eng.dispose()


def scalar(engine, sql: str, **kw):
    with engine.connect() as c:
        return c.execute(text(sql), kw).scalar()


def rows(engine, sql: str, **kw) -> list:
    with engine.connect() as c:
        return [tuple(r) for r in c.execute(text(sql), kw)]


EVIDENCE_TABLES = ("m4_run", "m4_import", "m4_import_dataset", "m4_import_batch", "source_release", "source_file",
                   "source_record", "m4_source_occurrence", "m4_source_footprint", "m4_footprint_key", "m4_rejected_record",
                   "m4_candidate",
                   "m4_candidate_member", "m4_match_pair", "m4_shared_origin_pair", "m4_coverage_flag", "m4_diagnostic_record",
                   "dataset_generation", "processing_run", "processing_input", "provenance")
IDENTITY_TABLES = ("asset", "asset_geometry_version", "asset_xref", "asset_lineage", "wsp_identity_ledger", "identity_decision",
                   "identity_admission", "identity_admission_member")
STAGING_TABLES = ("m4_stage_occurrence", "m4_stage_footprint", "m4_stage_rejected", "m4_stage_candidate", "m4_stage_member",
                  "m4_stage_pair", "m4_stage_shared_origin", "m4_stage_coverage_flag", "m4_stage_diagnostic")


def table_counts(engine, tables=EVIDENCE_TABLES + IDENTITY_TABLES) -> dict:
    with engine.connect() as c:
        return {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in tables}


# ---- fixtures (imported by the identity test modules) ------------------------------------------------------------
import uuid  # noqa: E402

import pytest  # noqa: E402


@pytest.fixture(scope="module")
def m4runs(tmp_path_factory):
    """Two M4 runs over ONE artificial acquisition: A with the default parameters, B with another matching
    parameter — the same source records, another processing run, other candidate ids."""
    base = tmp_path_factory.mktemp("m5-m4")
    run_a, raw, info = build_m4_run(base)
    run_b, _, _ = build_m4_run(base, out="out-b", params=Params(match_centroid_m=1.0), raw=raw, info=info)
    import json
    return {"base": base, "raw": raw, "a": run_a, "b": run_b,
            "manifest_a": json.loads((run_a / "run-manifest.json").read_text()),
            "manifest_b": json.loads((run_b / "run-manifest.json").read_text())}


@pytest.fixture(scope="module")
def template(cluster, m4runs):
    """A migrated twin database with run A imported as an artificial fixture — cloned per test."""
    from PE.twin.identity import importer as I
    from .conftest import TwinDB, provision
    name = "twin_tmpl_" + uuid.uuid4().hex[:10]
    provision(cluster, name)
    db = TwinDB(cluster, name, P.TWIN)
    db.migrate()
    eng = db.worker()
    rep = I.import_run(eng, m4runs["a"], evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None))
    eng.dispose()
    assert rep["status"] == "PASS" and rep["outcome"] == "completed"
    yield db
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def idb(cluster, template):
    """A private copy of the template database (run A imported, nothing admitted)."""
    from .conftest import TwinDB
    name = "twin_" + uuid.uuid4().hex[:10]
    cluster.admin(f'CREATE DATABASE "{name}" TEMPLATE "{template.name}"')
    provision_existing(cluster, name)
    yield TwinDB(cluster, name, P.TWIN)
    cluster.admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def pick(db, where: str, n: int = 1, run: str | None = None) -> list[str]:
    """Candidate ids of a run (default: the only / first run) matching a predicate on m4_candidate c."""
    eng = db.worker()
    try:
        out = [r[0] for r in rows(eng, f"""
            SELECT c.candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no)
             WHERE ({where}) AND r.processing_run_id = coalesce(:run, (SELECT processing_run_id FROM m4_run ORDER BY run_no LIMIT 1))
             ORDER BY c.candidate_id LIMIT :n""", run=run, n=n)]
    finally:
        eng.dispose()
    assert len(out) == n, f"the fixture has {len(out)} candidates where {where}; {n} needed"
    return out


CLEAN_SINGLE = "c.candidate_status = 'single_source' AND NOT c.review_required"


def bulk_extra(n: int) -> dict:
    """The remediation fixture plus `n` isolated artificial Google footprints (3 m squares, 6 m apart, Nairobi test
    box): n clean single-source candidates for the admission benchmarks. All geometry is invented."""
    extra = F.remediation_extra()
    rows_, cols = [], 200
    for i in range(n):
        x, y = 400 + 6 * (i % cols), 1380 + 6 * (i // cols)
        if y > 1630:
            raise ValueError(f"the artificial test box holds at most {cols * 42} bulk footprints")
        rows_.append((f"BULK{i}", f"6GCRPR00+B{i:05d}", 0.90, F.wkt(F.rect("nairobi", x, y, 3, 3))))
    extra["google_183"] = list(extra.get("google_183", [])) + rows_
    return extra


def build_bulk_run(base: Path, n: int):
    raw = base / "raw"
    info = F.build_raw(raw, bulk_extra(n))
    run_dir = pipeline.Run(RunConfig(raw_root=raw, out_root=base / "out", crosscheck_boundary=info["crosscheck"],
                                     memory_limit="1GB", threads=2)).execute()
    return run_dir


# ---- the importer as a real child process (M5.1b) ----------------------------------------------------------------
import contextlib  # noqa: E402
import os  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


@contextlib.contextmanager
def package_alias():
    """A directory in which this checkout is importable as the package `PE`, whatever the checkout directory is
    called and wherever it is mounted: a TEMPORARY directory holding one symlink `PE` → the checkout. Nothing is
    created in the checkout's parent, and the directory is removed on exit (also when the body raises)."""
    tmp = tempfile.mkdtemp(prefix="pe-alias-")
    try:
        os.symlink(REPO_ROOT, os.path.join(tmp, "PE"), target_is_directory=True)
        yield Path(tmp)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(tmp, "PE"))
        with contextlib.suppress(OSError):
            os.rmdir(tmp)


def importer_env(alias: Path, database_url: str) -> dict:
    """The environment of an importer child process: the package path is set EXPLICITLY to the alias directory —
    nothing is inherited from the parent's PYTHONPATH — and only the twin runtime URL names a database."""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "DATABASE_URL", "TWIN_MIGRATION_DATABASE_URL")}
    env.update(PYTHONPATH=str(alias), TWIN_DATABASE_URL=database_url, PYTHONUNBUFFERED="1")
    return env


class ImporterProcess:
    """`python -m PE.twin.identity import …` as a child process with its stdout and stderr captured to files."""

    def __init__(self, alias: Path, database_url: str, run_dir: Path, work: Path, *args: str, name: str = "importer"):
        self.out_path, self.err_path = work / f"{name}.stdout", work / f"{name}.stderr"
        self._out, self._err = open(self.out_path, "wb"), open(self.err_path, "wb")
        self.cmd = [sys.executable, "-m", "PE.twin.identity", "import", str(run_dir), *args]
        # cwd is NOT the checkout: the child finds the package through the alias only
        self.proc = subprocess.Popen(self.cmd, env=importer_env(alias, database_url), cwd=str(work), stdout=self._out,
                                     stderr=self._err, stdin=subprocess.DEVNULL)

    def output(self) -> str:
        self._out.flush()
        self._err.flush()
        return (f"--- stdout ---\n{self.out_path.read_text(errors='replace')[-4000:]}\n"
                f"--- stderr ---\n{self.err_path.read_text(errors='replace')[-4000:]}")

    def wait(self, timeout: float = 600) -> int:
        try:
            rc = self.proc.wait(timeout=timeout)
        finally:
            self._out.close()
            self._err.close()
        return rc

    def kill(self) -> int:
        import signal
        self.proc.send_signal(signal.SIGKILL)
        return self.wait(60)


class ChildExitedEarly(AssertionError):
    """The child process ended before the awaited condition: its exit status and captured output are in the message."""


def wait_for_checkpoints(child: ImporterProcess, engine, minimum: int, timeout: float = 120.0, poll: float = 0.05) -> int:
    """Wait until `minimum` batches of the child's import are committed. If the child process ends first — it
    crashed, was refused, or simply finished — raise AT ONCE with its exit status and output (never a silent wait
    for the timeout). Returns the number of committed batches seen."""
    deadline = time.monotonic() + timeout
    seen = 0
    while True:
        rc = child.proc.poll()
        with engine.connect() as c:
            seen = c.execute(text("SELECT count(*) FROM m4_import_batch")).scalar()
        if seen >= minimum and rc is None:
            return seen
        if rc is not None:
            raise ChildExitedEarly(f"the importer process exited with status {rc} after {seen} committed batch(es), before "
                                   f"{minimum} were reached\ncommand: {' '.join(child.cmd)}\n{child.output()}")
        if time.monotonic() > deadline:
            child.kill()
            raise AssertionError(f"{seen} batch(es) committed after {timeout:.0f} s ({minimum} awaited); the importer was "
                                 f"alive and has been killed\n{child.output()}")
        time.sleep(poll)


def wait_for_backends_gone(engine, application: str = "twin-identity-import", timeout: float = 60.0) -> float:
    """After a client is killed its server backend ends (and rolls back) as soon as it notices the closed socket.
    Returns the seconds waited; fails if a backend of the application is still there after `timeout`."""
    t0 = time.monotonic()
    while True:
        with engine.connect() as c:
            n = c.execute(text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                               "AND application_name = :a"), {"a": application}).scalar()
        if n == 0:
            return time.monotonic() - t0
        if time.monotonic() - t0 > timeout:
            raise AssertionError(f"{n} backend(s) of {application} are still connected {timeout:.0f} s after the kill")
        time.sleep(0.1)
