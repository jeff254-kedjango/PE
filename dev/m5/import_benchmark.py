"""M5.1 import acceptance and benchmark (assignment §12.3, §13.2) on one M4 run directory — the real-data sample,
or the full run with --full.

  warm-up                 one import into a database that is then dropped
  initial imports         `--repetitions` measured imports, each into a fresh database (the importer runs as a
                          separate process, as twin_worker, through the readiness gate: `python -m PE.twin.identity import`)
  repeat imports          the same command twice more on the last database: nothing may change
  replay                  `--replay` three times: every row re-staged, none may be stored
  interruption            a fresh database; the importer process is KILLED (SIGKILL) mid-load; the import must be
                          incomplete and consistent; the same command must finish it
  verification            deep verification (every row read back and compared with the files) of the resumed
                          database and of one uninterrupted database; referential-integrity counts

With --full there is no warm-up, one import, one replay and no interruption run (hours, not minutes). A full run
keeps its cluster whatever happens (a partial multi-hour import is never thrown away); if it stops, the SAME import
is continued with `--attach CLUSTER_DIR:PORT` (M5.1b) — the importer resumes after the last checkpoint.
Procedure for the one full-scale acceptance run: docs/insar-city-digital-twin/m5-1/full-scale-runbook.md.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess  # nosec B404  # starts only this interpreter on dev/m5/_child_bootstrap.py (the importer child, cli_import); list argv, no shell
import sys
import time
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402
import host_lock as HL  # noqa: E402
import source_identity as SI  # noqa: E402

from PE.ops.db import privileges as P  # noqa: E402
from PE.twin.identity import importer as I  # noqa: E402
from PE.twin.tests import conftest as C  # noqa: E402
from PE.twin.tests.identity_support import (EVIDENCE_TABLES, IDENTITY_TABLES, STAGING_TABLES, table_counts,  # noqa: E402
                                            wait_for_backends_gone)

PY = sys.executable


ORIGIN_CHECKS: list = []


def cli_import(db, run_dir: Path, log: Path, *extra: str, wait: bool = True):
    """The importer as a child process of THIS checkout: started through dev/m5/_child_bootstrap.py from the log's
    directory (never from a directory beside another checkout), with an absolute PYTHONPATH; the files it imported
    are checked afterwards (M5.1c). A child that is killed leaves no report: that case is not checked."""
    origins = log.parent / f".origins-{os.getpid()}-{len(ORIGIN_CHECKS)}-{time.time_ns()}.json"
    env = X.child_env(TWIN_DATABASE_URL=db.url("twin_worker"), PE_IMPORT_ORIGINS_OUT=str(origins))
    cmd = [PY, str(Path(__file__).resolve().parent / "_child_bootstrap.py"), "PE.twin.identity", "import", str(run_dir), *extra]
    with open(log, "a") as err:
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=err, text=True, cwd=str(log.parent))  # nosec B603  # cmd (two lines above) is a list, no shell: sys.executable, _child_bootstrap.py beside this file, literal module and command, --run-dir and the importer options main() builds from its own arguments
    if not wait:
        return proc
    out, _ = proc.communicate()
    if proc.returncode != 0:
        raise SystemExit(f"import failed (exit {proc.returncode}); see {log}")
    ORIGIN_CHECKS.append(SI.check_origins(json.loads(origins.read_text()), Path(env["PYTHONPATH"]), [], f"importer {' '.join(extra)}"))
    origins.unlink(missing_ok=True)
    return json.loads(out)


def wal_lsn(db) -> int:
    with db.superuser().connect() as c:
        return int(c.execute(text("SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')")).scalar())


def db_stats(db) -> dict:
    with db.superuser().connect() as c:
        r = c.execute(text("""SELECT xact_commit, xact_rollback, blks_read, blks_hit, tup_inserted, tup_deleted, temp_files, temp_bytes
                                FROM pg_stat_database WHERE datname = current_database()""")).one()
    return dict(zip(("xact_commit", "xact_rollback", "blks_read", "blks_hit", "tup_inserted", "tup_deleted", "temp_files",
                     "temp_bytes"), r))


def rates(rep: dict) -> dict:
    """Rows per second per kind of record, from the per-dataset load times of one import."""
    kinds = {"source_occurrences": "source_records", "source_footprints": "source_footprints", "building_candidates": "candidate_groups",
             "candidate_members": "candidate_members", "match_pairs": "pair_evidence_records"}
    out = {}
    for ds, label in kinds.items():
        rows_ = sum(d["rows_read"] for d in rep["datasets"] if d["dataset"] == ds)
        secs = sum(d["seconds"] for d in rep["datasets"] if d["dataset"] == ds)
        out[label] = {"rows": rows_, "seconds": round(secs, 2), "rows_per_second": round(rows_ / secs, 1) if secs else None}
    total = sum(d["rows_read"] for d in rep["datasets"])
    out["all_rows"] = {"rows": total, "seconds": rep["seconds"]["total"], "rows_per_second": round(total / rep["seconds"]["total"], 1)}
    return out


def state_at_attach(db) -> dict:
    """What the attached database holds BEFORE this invocation writes anything: the schema versions applied, the
    import's own record (started, completed?), and per dataset file the rows its committed checkpoints account for.
    Read from the base tables of migration 0006, so it works on a database that is behind this release."""
    with db.superuser().connect() as c:
        versions = [r[0] for r in c.execute(text("SELECT version FROM twin_schema_migrations ORDER BY 1"))]
        imports = [dict(r._mapping) for r in c.execute(text(
            "SELECT import_uid::text, import_kind, execution_id, manifest_sha256, importer, started_at::text, "
            "completed_at::text FROM m4_import ORDER BY started_at"))]
        datasets = [dict(r._mapping) for r in c.execute(text("""
            SELECT d.path, d.dataset, d.disposition, d.rows_expected,
                   coalesce(sum(b.rows_read), 0)::bigint AS rows_checkpointed, count(b.batch_no) AS batches,
                   max(b.committed_at)::text AS last_commit
              FROM m4_import_dataset d LEFT JOIN m4_import_batch b USING (import_uid, path)
             GROUP BY d.import_uid, d.path, d.dataset, d.disposition, d.rows_expected ORDER BY min(b.committed_at) NULLS LAST, d.path"""))]
    load = [d for d in datasets if d["disposition"] == "load"]
    return {"schema_versions": versions, "imports": imports, "datasets": datasets,
            "files_to_load": len(load), "files_fully_checkpointed": sum(d["rows_checkpointed"] == d["rows_expected"] for d in load),
            "files_partly_checkpointed": [d["path"] for d in load if 0 < d["rows_checkpointed"] < d["rows_expected"]],
            "rows_expected": sum(d["rows_expected"] for d in load), "rows_checkpointed": sum(d["rows_checkpointed"] for d in load),
            "rows_outstanding": sum(d["rows_expected"] - d["rows_checkpointed"] for d in load)}


def upgrade_attached(db) -> dict:
    """Bring an attached database to this release before its import is continued, exactly as a deployment would:
    re-provision the role model as the superuser (idempotent; creates roles a later release added), then apply the
    pending migrations through the migration credential. The readiness gate of the importer refuses a database that
    is behind (that is what stopped the resume of 2026-12-01: schema 7, this release expects 12). The tested path:
    test_an_m5_1a_database_with_evidence_an_admission_and_an_interrupted_import_upgrades_and_resumes.
    Every table that existed before is counted before and after: the upgrade may not add, move or remove a row."""
    from PE.twin import migrate as MG
    with db.superuser().connect() as c:
        before_versions = [r[0] for r in c.execute(text("SELECT version FROM twin_schema_migrations ORDER BY 1"))]
        present = set(MG.own_tables(c))
    want = list(range(0, MG.latest_version() + 1))
    if before_versions == want:
        return {"needed": False, "schema_versions": before_versions}
    counted = tuple(t for t in EVIDENCE_TABLES + IDENTITY_TABLES + STAGING_TABLES if t in present)
    before = table_counts(db.superuser(), counted)
    t0 = time.time()
    su = db.superuser()
    try:
        notes: list = []
        with su.begin() as c:
            P.provision(c, db.model, log=notes.append)
    finally:
        su.dispose()
    applied = db.migrate()
    after = table_counts(db.superuser(), counted)
    with db.superuser().connect() as c:
        after_versions = [r[0] for r in c.execute(text("SELECT version FROM twin_schema_migrations ORDER BY 1"))]
        audit = P.audit(c, db.model)
    changed = sorted(t for t in counted if before[t] != after[t])
    rec = {"needed": True, "schema_versions_before": before_versions, "migrations_applied": applied,
           "schema_versions_after": after_versions, "provisioning": notes, "seconds": round(time.time() - t0, 1),
           "row_counts_before": before, "row_counts_after": after, "tables_whose_row_count_changed": changed,
           "privilege_audit_findings_after": audit}
    if after_versions != want or changed or audit:
        raise SystemExit(f"the attached database was not brought to this release cleanly: {json.dumps(rec, default=str)[:1500]}")
    return rec


def measured_import(cluster, name: str, run_dir: Path, log: Path, args: list[str], existing: bool = False) -> tuple:
    db = C.TwinDB(cluster, name, P.TWIN) if existing else X.new_database(cluster, name)
    lsn0, s0, t0 = wal_lsn(db), db_stats(db), time.time()
    rep = cli_import(db, run_dir, log, *args)
    if rep["outcome"] == "already_complete":
        # --attach to an import an EARLIER invocation completed: the importer loads nothing and returns no
        # reconciliation (it reconciles only an import it finishes itself). The record of this step is then the
        # database as it is NOW, reconciled read-only against the manifest and the files (record=False: no event is
        # written, nothing changes). Without this the harness stopped here with KeyError('reconciliation') and never
        # reached the repeat imports, the replay and the deep verification (CONFIRMED 2026-12-02 on the full-scale
        # cluster: full-scale-verify-20261202T065034Z/run.out).
        eng = db.worker()
        try:
            v = I.verify(eng, rep["processing_run_id"], run_dir=run_dir, record=False,
                         options=I.Options(statement_timeout_s=7200))
        finally:
            eng.dispose()
        rep["reconciliation"] = v["reconciliation"]
        rep["status"] = v["status"]          # PASS only if complete, reconciled and every file matches the manifest
        rep["files_at_attach"] = v["files"]
    s1 = db_stats(db)
    rec = {"database": name, "outcome": rep["outcome"], "status": rep["status"], "wall_seconds": round(time.time() - t0, 2),
           "importer_seconds": rep["seconds"], "importer_peak_rss_mb": rep["peak_rss_mb"], "rates": rates(rep),
           "resumed": rep["resumed"], "rows_already_checkpointed": sum(d["rows_already_checkpointed"] for d in rep["datasets"]),
           "rows_read": sum(d["rows_read"] for d in rep["datasets"]), "rows_inserted": sum(d["rows_inserted"] for d in rep["datasets"]),
           "batches": sum(d["batches"] for d in rep["datasets"]), "wal_bytes": wal_lsn(db) - lsn0,
           "database_delta": {k: s1[k] - s0[k] for k in s0}, "reconciliation_status": rep["reconciliation"]["status"],
           "integrity": rep["reconciliation"]["integrity"], "tables": rep["reconciliation"]["tables"],
           "load_average": list(os.getloadavg())}
    if rep["outcome"] == "already_complete":
        rec["files_at_attach"] = rep["files_at_attach"]
        rec["note_already_complete"] = ("nothing was loaded: the import was already complete; reconciliation and "
                                        "tables are the read-only reconciliation of the database at this step")
    return db, rec, rep


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--work", type=Path, default=None, help="where the disposable clusters live (default: OUT/pg)")
    ap.add_argument("--evidence-class", default=None)
    ap.add_argument("--batch-rows", type=int, default=500_000)
    ap.add_argument("--repetitions", type=int, default=3)
    ap.add_argument("--full", action="store_true", help="a full run: one import, one replay, no warm-up, no kill test")
    ap.add_argument("--keep", action="store_true", help="leave the cluster (stopped) for further inspection")
    ap.add_argument("--skip-replay", action="store_true", help="do not re-stage every row (a full run: tens of minutes)")
    ap.add_argument("--label", default="sample")
    ap.add_argument("--statement-timeout-s", type=int, default=None,
                    help="passed to the importer (default: the importer's own 900 s)")
    ap.add_argument("--attach", default=None, metavar="CLUSTER_DIR:PORT",
                    help="continue in the cluster an earlier --full run left (its import is resumed, not started again)")
    a = ap.parse_args()
    X.require_own_checkout()
    if a.attach and not a.full:
        raise SystemExit("--attach continues a --full run")
    # The one full-scale run holds the host lock from before it creates its cluster until it ends: no second
    # full-scale import and no Stage II comparison, in this or another session, and no disk-heavy suite of this
    # session (host_lock.py; full-scale-runbook.md §3). Sample runs of the test tools take none.
    held = HL.acquire(f"M5.1 full-scale evidence import, label {a.label} (import_benchmark.py --full)") if a.full else None
    out = X.guard_out(a.out)
    work = X.guard_out(a.work or out / "pg")
    # Disk first: a full run needs the database (≈ 25 GB estimated), its WAL between checkpoints and staging bloat;
    # the sample needs one 1.7 GB database at a time plus WAL.
    X.require_free(work, (60 if a.full else 12) * 1024 ** 3, "evidence import benchmark")
    log = out / f"import-benchmark-{a.label}.log"
    manifest, msha = I.read_manifest(a.run_dir)
    args = ["--batch-rows", str(a.batch_rows)] + (["--evidence-class", a.evidence_class] if a.evidence_class else []) \
        + (["--statement-timeout-s", str(a.statement_timeout_s)] if a.statement_timeout_s else [])
    if a.attach:
        cdir, _, port = a.attach.rpartition(":")
        cluster = X.BenchCluster.attach(Path(cdir), int(port)).restart()
    else:
        cluster = X.BenchCluster(work).start()
    if a.full:
        a.keep = True                    # never delete a multi-hour import, complete or not
        print(f"cluster: {cluster.dir} port {cluster.port} (kept; continue with --attach {cluster.dir}:{cluster.port})", file=sys.stderr)
    doc = {"what": "M5.1 evidence import: accounting, repeatability, recovery and performance", "label": a.label,
           "run_dir": str(a.run_dir), "processing_run_id": manifest["processing_run_id"], "manifest_sha256": msha,
           "sample": {k: v for k, v in (manifest.get("sample") or {}).items() if k != "strata"} or None,
           "expected_rows": {}, "batch_rows": a.batch_rows,
           "transaction_strategy": "one transaction per batch of file rows (COPY to staging in 50 000-row chunks, checks, INSERT … "
                                   "ORDER BY the primary key … ON CONFLICT DO NOTHING, checkpoint row, staging emptied); "
                                   "registration and completion one transaction each",
           "environment": X.environment(cluster)}
    if held is not None:
        doc["environment"]["host_lock"] = {k: v for k, v in held.record.items() if k != "token"}
    for o in manifest["outputs"]:
        doc["expected_rows"][o["dataset"]] = doc["expected_rows"].get(o["dataset"], 0) + o["rows"]
    ok = True
    try:
        if a.attach:
            # Before the import is continued: what the database holds, and its upgrade to this release. Both are
            # written to the partial report at once, so they survive whatever happens next.
            adb = C.TwinDB(cluster, "twin_import_1", P.TWIN)
            doc["attach"] = {"cluster": str(cluster.dir), "port": cluster.port, "state_before_this_invocation": state_at_attach(adb)}
            X.write_json(out / f"import-benchmark-{a.label}.partial.json", doc)
            st = doc["attach"]["state_before_this_invocation"]
            print(f"attached: schema {st['schema_versions'][-1]}; {st['files_fully_checkpointed']} of {st['files_to_load']} files fully "
                  f"checkpointed, {st['rows_checkpointed']:,} of {st['rows_expected']:,} rows; {st['rows_outstanding']:,} outstanding", file=sys.stderr)
            doc["attach"]["schema_upgrade"] = upgrade_attached(adb)
            X.write_json(out / f"import-benchmark-{a.label}.partial.json", doc)
            up = doc["attach"]["schema_upgrade"]
            print("schema upgrade: " + (f"applied {up['migrations_applied']} in {up['seconds']} s; no row count changed" if up["needed"]
                                        else "not needed"), file=sys.stderr)
        if not a.full:
            warm = X.new_database(cluster, "twin_warmup")
            doc["environment"].update(X.postgis_versions(warm))
            t0 = time.time()
            cli_import(warm, a.run_dir, log, *args)
            doc["warm_up"] = {"wall_seconds": round(time.time() - t0, 2), "note": "not measured; database dropped"}
            cluster.admin('DROP DATABASE "twin_warmup" WITH (FORCE)')
        runs, db, last = [], None, None
        for i in range(1, (1 if a.full else a.repetitions) + 1):
            db, rec, last = measured_import(cluster, f"twin_import_{i}", a.run_dir, log, args, existing=bool(a.attach))
            runs.append(rec)
            ok = ok and rec["status"] == "PASS" and rec["rows_inserted"] == rec["rows_read"]
            if a.attach:
                rec["note"] = ("continued in an existing cluster: wall time, WAL and rates are those of THIS invocation only — "
                               "a resumed run is not one continuous measurement")
            print(f"initial import {i}: {rec['wall_seconds']} s, {rec['rates']['all_rows']['rows_per_second']} rows/s, "
                  f"peak RSS {rec['importer_peak_rss_mb']} MB", file=sys.stderr)
        doc["initial_imports"] = runs
        if a.full:
            doc["environment"].update(X.postgis_versions(db))
        with db.superuser().connect() as c:            # the full reconciliation is stored with the import
            stored = c.execute(text("SELECT reconciliation FROM m4_import WHERE import_kind = 'evidence_load'")).scalar()
        doc["accounting"] = {"m4_source_accounting": stored["m4_source_accounting"], "by_category": stored["accounting"],
                             "source_records_first_stored_by_this_run": stored["source_records_first_stored_by_this_run"]}
        X.write_json(out / f"import-benchmark-{a.label}.partial.json", doc)

        # ---- the same import twice more: nothing changes ----
        before = table_counts(db.superuser(), EVIDENCE_TABLES + IDENTITY_TABLES)
        repeats = []
        for i in (2, 3):
            t0 = time.time()
            rep = cli_import(db, a.run_dir, log, *args)
            repeats.append({"import": i, "outcome": rep["outcome"], "wall_seconds": round(time.time() - t0, 2),
                            "file_checksum_seconds": rep["seconds"]["file_checksums"]})
        after = table_counts(db.superuser(), EVIDENCE_TABLES + IDENTITY_TABLES)
        doc["repeat_imports"] = {"runs": repeats, "row_counts_before": before, "row_counts_after": after,
                                 "tables_changed": sorted(k for k in before if before[k] != after[k])}
        ok = ok and not doc["repeat_imports"]["tables_changed"] and all(r["outcome"] == "already_complete" for r in repeats)

        # ---- replay: every row through staging again ----
        replays = []
        for i in range(1, (0 if a.skip_replay else 1 if a.full else 3) + 1):
            lsn0, t0 = wal_lsn(db), time.time()
            rep = cli_import(db, a.run_dir, log, *args, "--replay")
            replays.append({"replay": i, "outcome": rep["outcome"], "rows_read": rep["replay"]["rows_read"],
                            "rows_inserted": rep["replay"]["rows_inserted"], "wall_seconds": round(time.time() - t0, 2),
                            "importer_seconds": rep["seconds"], "importer_peak_rss_mb": rep["peak_rss_mb"], "rates": rates(rep),
                            "wal_bytes": wal_lsn(db) - lsn0})
            ok = ok and rep["replay"]["rows_inserted"] == 0
        after_replay = table_counts(db.superuser(), EVIDENCE_TABLES + IDENTITY_TABLES)
        doc["replays"] = {"runs": replays, "skipped": bool(a.skip_replay), "tables_changed": sorted(k for k in after if k != "m4_import_event" and after[k] != after_replay[k])}
        ok = ok and not doc["replays"]["tables_changed"]
        dup_sql = {"m4_run": "processing_run_id", "source_record": "file_no, source_locator", "m4_source_occurrence": "run_no, source_record_key",
                   "m4_source_footprint": "run_no, footprint_id", "m4_candidate": "run_no, candidate_id",
                   "m4_candidate_member": "run_no, footprint_id", "m4_match_pair": "run_no, a_footprint_id, b_footprint_id",
                   "asset_xref": "source_id, external_id", "asset": "wsp_id"}
        with db.superuser().connect() as c:
            c.execute(text("SET statement_timeout = 0"))
            doc["duplicate_logical_records"] = {t: c.execute(text(
                f"SELECT count(*) FROM (SELECT 1 FROM {t} GROUP BY {k} HAVING count(*) > 1) x")).scalar() for t, k in dup_sql.items()}  # nosec B608  # t and k are the keys and values of the literal dict dup_sql defined a few lines above (table names and column lists)
            doc["staging_rows_left"] = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in STAGING_TABLES}  # nosec B608  # t iterates STAGING_TABLES, the literal tuple of staging table names in twin/tests/identity_support.py
            doc["admitted_assets_and_xrefs"] = {t: after_replay[t] for t in ("asset", "asset_xref", "identity_admission", "wsp_identity_ledger")}
        ok = ok and not any(doc["duplicate_logical_records"].values()) and not any(doc["staging_rows_left"].values())
        X.write_json(out / f"import-benchmark-{a.label}.partial.json", doc)
        doc["database_after_load"] = X.relation_sizes(db)
        doc["database_after_load"]["staging"] = X.relation_sizes(db, like=("m4_stage_%",))["tables"]

        # ---- deep verification of an uninterrupted import ----
        eng = db.worker()
        t0 = time.time()
        v = I.verify(eng, manifest["processing_run_id"], run_dir=a.run_dir, deep=True, tmp_dir=out,
                     options=I.Options(statement_timeout_s=7200, memory_limit="2GB", threads=4))
        eng.dispose()
        doc["deep_verification"] = {"status": v["status"], "seconds": round(time.time() - t0, 1), "files": v["files"],
                                    "datasets": len(v["deep"]), "rows_compared": sum(d["rows_file"] for d in v["deep"]),
                                    "datasets_failed": [d for d in v["deep"] if d["status"] != "PASS"],
                                    "integrity": v["reconciliation"]["integrity"]}
        ok = ok and v["status"] == "PASS"
        X.write_json(out / f"import-benchmark-{a.label}.partial.json", doc)

        # ---- interruption: SIGKILL the importer mid-load, then run the same command again ----
        if not a.full:
            kdb = X.new_database(cluster, "twin_killed")
            proc = cli_import(kdb, a.run_dir, log, *args, wait=False)
            target, seen, t0 = 12, 0, time.time()
            while proc.poll() is None and time.time() - t0 < 600:
                with kdb.superuser().connect() as c:
                    seen = c.execute(text("SELECT count(*) FROM m4_import_batch")).scalar()
                if seen >= target:
                    break
                time.sleep(0.05)
            killed = proc.poll() is None
            if killed:
                os.kill(proc.pid, signal.SIGKILL)
            proc.wait()
            # the killed client's server backend ends, and rolls its batch back, when it notices the closed socket
            waited = wait_for_backends_gone(kdb.superuser(), timeout=900)
            with kdb.superuser().connect() as c:
                state = {"importer_killed_with_sigkill": killed, "importer_exit_status": proc.returncode,
                         "seconds_until_the_server_backend_ended": round(waited, 1),
                         "batches_committed_when_killed": c.execute(text("SELECT count(*) FROM m4_import_batch")).scalar(),
                         "rows_checkpointed_when_killed": int(c.execute(text("SELECT coalesce(sum(rows_read), 0) FROM m4_import_batch")).scalar()),
                         "import_status": c.execute(text("SELECT status FROM v_m4_import_status")).scalar(),
                         "staging_rows_left": sum(c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in STAGING_TABLES)}  # nosec B608  # t iterates STAGING_TABLES, the literal tuple of staging table names in twin/tests/identity_support.py
                stored = sum(c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in (  # nosec B608  # t iterates the literal tuple of evidence table names that follows in this statement
                    "m4_source_occurrence", "m4_source_footprint", "m4_rejected_record", "m4_candidate", "m4_candidate_member",
                    "m4_match_pair", "m4_shared_origin_pair", "m4_coverage_flag", "m4_diagnostic_record"))
                state["evidence_rows_stored_when_killed"] = stored
                state["stored_equals_checkpointed"] = stored == state["rows_checkpointed_when_killed"]
            t0 = time.time()
            rep = cli_import(kdb, a.run_dir, log, *args, "--wait-for-lock-s", "900")
            state.update(resume_outcome=rep["outcome"], resumed=rep["resumed"], resume_wall_seconds=round(time.time() - t0, 2),
                         rows_read_on_resume=sum(d["rows_read"] for d in rep["datasets"]),
                         rows_skipped_as_checkpointed=sum(d["rows_already_checkpointed"] for d in rep["datasets"]),
                         rows_found_already_stored_on_resume=sum(d["rows_existing"] for d in rep["datasets"]),
                         reconciliation_status=rep["reconciliation"]["status"])
            with kdb.superuser().connect() as c:
                state["events"] = [r[0] for r in c.execute(text("SELECT event_type FROM m4_import_event ORDER BY at"))]
            state["row_counts_equal_uninterrupted_import"] = {
                t: n for t, n in table_counts(kdb.superuser(), EVIDENCE_TABLES).items() if n != after[t]
                and t not in ("m4_import_batch",)} == {}
            eng = kdb.worker()
            kv = I.verify(eng, manifest["processing_run_id"], run_dir=a.run_dir, deep=True, tmp_dir=out,
                          options=I.Options(statement_timeout_s=7200, memory_limit="2GB", threads=4))
            eng.dispose()
            state["deep_verification_after_resume"] = {"status": kv["status"], "datasets": len(kv["deep"]),
                                                       "datasets_failed": [d for d in kv["deep"] if d["status"] != "PASS"]}
            doc["interruption_and_recovery"] = state
            ok = ok and killed and state["import_status"] == "incomplete" and state["stored_equals_checkpointed"] \
                and state["staging_rows_left"] == 0 and rep["outcome"] == "completed" and rep["resumed"] \
                and state["row_counts_equal_uninterrupted_import"] and kv["status"] == "PASS" \
                and state["rows_read_on_resume"] + state["rows_skipped_as_checkpointed"] == sum(
                    n for k, n in doc["expected_rows"].items() if k != "county_boundaries")
        doc["environment"]["load_average_at_end"] = list(os.getloadavg())
        doc["source_identity"] = {"this_process": X.package_origin(), "importer_children_checked": len(ORIGIN_CHECKS),
                                  "all_children_imported_this_checkout": True, "checks": ORIGIN_CHECKS[:3]}
        doc["status"] = "PASS" if ok else "FAIL"
    except BaseException as exc:
        doc["status"] = "ERROR"
        doc["error"] = repr(exc)[:2000]
        X.write_json(out / f"import-benchmark-{a.label}.partial.json", doc)
        raise
    finally:
        cluster.stop(keep=a.keep)
        if a.keep:
            doc["cluster_kept"] = {"dir": str(cluster.dir), "port": cluster.port,
                                   "start": f"{cluster.bin}/pg_ctl -D {cluster.dir}/data -o '-p {cluster.port} -k {cluster.dir}' start"}
    X.write_json(out / f"import-benchmark-{a.label}.json", doc)
    (out / f"import-benchmark-{a.label}.partial.json").unlink(missing_ok=True)
    print(f"import benchmark ({a.label}): {doc.get('status', 'ERROR')}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
