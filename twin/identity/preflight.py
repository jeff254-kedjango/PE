"""Preflight of an evidence import: everything that can be known BEFORE a row is written, so that a multi-hour
import is not started into a condition that will stop it.

    python -m PE.twin.identity preflight RUN_DIR --evidence-class real_data --data-dir /path/of/the/cluster

Checks (each PASS / FAIL / NOT_VERIFIED, with the numbers behind it; nothing is written anywhere):

    manifest            complete, supported schema, usable run identity, every dataset known to the importer
    key_components      source ids and releases can be part of a source record key
    files               every dataset file is present with the manifest's size — and SHA-256 unless --skip-hashes
    columns             every file has the columns of the schema
    source_files        every raw file the occurrences name is a hashed input of the manifest
    memory              available memory covers the reader's limit plus the importer's own working set
    disk                free space where the database lives covers the estimated growth with a reserve
    database            (with a connection) readiness as the runtime role; the state of an earlier import of the run

The size estimates are extrapolations from the measured 120 000-candidate sample (performance-and-resources.md):
they are planning figures, labelled as such, never an acceptance result.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Optional

from . import datasets as D
from . import importer as I

# Measured on the real-data sample (2 288 771 rows → 1.68 GB database, 2.85 GB WAL written during the load).
EST_DB_BYTES_PER_ROW = 760
EST_WAL_BYTES_PER_ROW = 1300
DISK_RESERVE_BYTES = 8 * 1024 ** 3          # PROPOSED reserve beyond the estimate (WAL kept between checkpoints, staging bloat)
IMPORTER_WORKING_SET_BYTES = 768 * 1024 ** 2    # measured peak RSS of the importer process ≈ 0.47 GB on the sample


def _mem_available() -> Optional[int]:
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def _parse_bytes(text: str) -> int:
    t = text.strip().upper()
    for suffix, mult in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if t.endswith(suffix):
            return int(float(t[:-len(suffix)]) * mult)
    return int(t)


def _check(name: str, status: str, **detail) -> dict:
    return {"check": name, "status": status, **detail}


def preflight(run_dir: Path, *, evidence_class: Optional[str] = None, data_dir: Optional[Path] = None,
              skip_hashes: bool = False, engine=None, options: Optional[I.Options] = None) -> dict:
    options = options or I.Options()
    run_dir = Path(run_dir)
    checks: list[dict] = []
    out = {"run_dir": str(run_dir), "checks": checks, "batch_rows": options.batch_rows, "chunk_rows": options.chunk_rows}

    try:
        manifest, msha = I.read_manifest(run_dir)
        evidence_class = I.resolve_evidence_class(manifest, evidence_class)
        entries = I.plan(manifest)
    except I.Refused as exc:
        checks.append(_check("manifest", "FAIL", reason=str(exc)))
        out["status"] = "FAIL"
        return out
    load = [e for e in entries if e["disposition"] == "load"]
    rows = sum(e["rows"] for e in load)
    by_dataset: dict = {}
    for e in load:
        by_dataset[e["dataset"]] = by_dataset.get(e["dataset"], 0) + e["rows"]
    out.update(processing_run_id=manifest["processing_run_id"], execution_id=manifest["execution_id"], manifest_sha256=msha,
               evidence_class=evidence_class)
    checks.append(_check("manifest", "PASS", datasets=len(entries), datasets_to_load=len(load), rows_to_load=rows,
                         rows_by_dataset=dict(sorted(by_dataset.items())),
                         registered_only=[e["path"] for e in entries if e["disposition"] != "load"]))
    try:
        I.check_key_components(manifest)
        checks.append(_check("key_components", "PASS"))
    except I.Refused as exc:
        checks.append(_check("key_components", "FAIL", reason=str(exc)))

    if skip_hashes:
        problems = [f"{e['path']}: missing" for e in entries if not (run_dir / e["path"]).is_file()]
        problems += [f"{e['path']}: {(run_dir / e['path']).stat().st_size} bytes, manifest says {e['bytes']}"
                     for e in entries if (run_dir / e["path"]).is_file() and (run_dir / e["path"]).stat().st_size != e["bytes"]]
        checks.append(_check("files", "FAIL" if problems else "NOT_VERIFIED", problems=problems[:20], files=len(entries),
                             reason=None if problems else "sizes equal the manifest; SHA-256 not recomputed (--skip-hashes): "
                                                          "the importer recomputes it before it writes anything"))
    else:
        problems = I.check_run_files(run_dir, entries)
        checks.append(_check("files", "FAIL" if problems else "PASS", problems=problems[:20], files=len(entries),
                             bytes=sum(e["bytes"] for e in entries)))
    files_ok = not problems

    if files_ok:
        con = I.open_duck(options.memory_limit, options.threads)
        try:
            try:
                I.check_columns(con, run_dir, entries)
                checks.append(_check("columns", "PASS"))
            except I.Refused as exc:
                checks.append(_check("columns", "FAIL", reason=str(exc)))
            inputs = {i["path"]: i for i in manifest.get("inputs", [])}
            files = I.source_files(con, run_dir, entries)
            bad = [f["path"] for f in files if f["path"] not in inputs or inputs[f["path"]]["sha256"] != f["sha256"]
                   or f["source_key"] not in manifest["sources"]]
            checks.append(_check("source_files", "FAIL" if bad else "PASS", source_files=len(files), not_hashed_inputs=bad[:20],
                                 occurrences_by_source={k: sum(f["occurrences"] for f in files if f["source_key"] == k)
                                                        for k in sorted({f["source_key"] for f in files})}))
        finally:
            con.close()
    else:
        checks.append(_check("columns", "NOT_VERIFIED", reason="the files do not match the manifest"))
        checks.append(_check("source_files", "NOT_VERIFIED", reason="the files do not match the manifest"))

    need_mem = _parse_bytes(options.memory_limit) + IMPORTER_WORKING_SET_BYTES
    avail = _mem_available()
    checks.append(_check("memory", "NOT_VERIFIED" if avail is None else ("PASS" if avail >= need_mem else "FAIL"),
                         available_bytes=avail, required_bytes=need_mem,
                         basis=f"DuckDB reader limit {options.memory_limit} + importer working set "
                               f"{IMPORTER_WORKING_SET_BYTES // 1024 ** 2} MB; the database server's memory is not included"))

    est_db, est_wal = rows * EST_DB_BYTES_PER_ROW, rows * EST_WAL_BYTES_PER_ROW
    estimate = {"database_growth_bytes": est_db, "wal_written_bytes": est_wal,
                "basis": f"{EST_DB_BYTES_PER_ROW} B and {EST_WAL_BYTES_PER_ROW} B per loaded row, measured on the 120k real-data "
                         "sample — an extrapolation, not a measurement of this run",
                "note": "WAL written is not WAL kept: the server recycles it at checkpoints (max_wal_size); with WAL "
                        "archiving or a replication slot it is kept and must fit as well"}
    if data_dir is None:
        checks.append(_check("disk", "NOT_VERIFIED", estimate=estimate,
                             reason="no --data-dir: the free space of the database's filesystem was not read"))
    else:
        try:
            free = shutil.disk_usage(Path(data_dir)).free
            need = est_db + DISK_RESERVE_BYTES
            checks.append(_check("disk", "PASS" if free >= need else "FAIL", data_dir=str(data_dir), free_bytes=free,
                                 required_bytes=need, reserve_bytes=DISK_RESERVE_BYTES, estimate=estimate))
        except OSError as exc:
            checks.append(_check("disk", "FAIL", data_dir=str(data_dir), reason=str(exc)))

    if engine is None:
        checks.append(_check("database", "NOT_VERIFIED", reason="no database connection (TWIN_DATABASE_URL not used: --no-database)"))
    else:
        with engine.connect() as conn:
            cur = conn.connection.cursor()
            cur.execute("""SELECT v.status, v.import_kind, v.rows_checkpointed, v.rows_expected, v.manifest_sha256, v.evidence_class
                             FROM v_m4_import_status v WHERE v.processing_run_id = %s ORDER BY v.started_at""",
                        (manifest["processing_run_id"],))
            imports = [dict(zip(("status", "import_kind", "rows_checkpointed", "rows_expected", "manifest_sha256",
                                 "evidence_class"), r)) for r in cur.fetchall()]
            cur.execute("SELECT count(*) FROM identity_policy")
            policies = cur.fetchone()[0]
            conn.rollback()
        load_imp = next((i for i in imports if i["import_kind"] == "evidence_load"), None)
        if load_imp is None:
            state, status = "not imported: the import will start from the first row", "PASS"
        elif load_imp["manifest_sha256"] != msha:
            state, status = "the run is registered with ANOTHER manifest: the import will be refused", "FAIL"
        elif load_imp["evidence_class"] != evidence_class:
            state, status = f"the run is recorded as {load_imp['evidence_class']}: the import will be refused", "FAIL"
        elif load_imp["status"] == "complete":
            state, status = "already complete: the import will change nothing", "PASS"
        else:
            state, status = (f"incomplete: {load_imp['rows_checkpointed']} of {load_imp['rows_expected']} rows are "
                             "checkpointed; the import will resume after the last checkpoint"), "PASS"
        checks.append(_check("database", status, state=state, imports=imports, admission_policies_installed=int(policies),
                             readiness="passed (the engine is created through the readiness gate)"))

    statuses = [c["status"] for c in checks]
    out["status"] = "FAIL" if "FAIL" in statuses else ("NOT_VERIFIED" if "NOT_VERIFIED" in statuses else "PASS")
    out["datasets_known_to_the_importer"] = sorted(D.DATASETS)
    out["free_bytes_of_run_dir_filesystem"] = shutil.disk_usage(run_dir).free
    out["pid"] = os.getpid()
    return out
