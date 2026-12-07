"""DuckDB session, deterministic Parquet export and small shared helpers."""
from __future__ import annotations

import hashlib
import json
import os
import resource
import time
from pathlib import Path

import duckdb


class InventoryError(RuntimeError):
    """A condition the pipeline refuses to continue past (never a silent skip)."""


def connect(db_path: Path | str, tmp_dir: Path, memory_limit: str = "3GB", threads: int = 4):
    """A DuckDB connection with the spatial and H3 extensions loaded and bounded resources.

    The extensions are DuckDB extension binaries (spatial: core; h3: community), installed once
    from DuckDB's extension repository and cached per user; their versions are recorded per run.
    """
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(db_path))
    try:
        load_extensions(con)
    except duckdb.Error as exc:
        con.close()
        raise InventoryError(
            "DuckDB extensions 'spatial' and 'h3' (community) are required and could not be installed/loaded "
            f"(first use needs network access to extensions.duckdb.org): {exc}") from exc
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute(f"SET threads={int(threads)}")
    con.execute(f"SET temp_directory='{tmp_dir}'")
    con.execute("SET preserve_insertion_order=false")
    con.execute("SET TimeZone='UTC'")
    # Discrete (vertex) Hausdorff distance between polygon boundaries; DuckDB spatial has no built-in.
    con.execute("""
        CREATE OR REPLACE TEMP MACRO m4_hd_directed(a, b) AS
            list_max(list_transform(ST_Dump(ST_Points(a)), x -> ST_Distance(x.geom, ST_Boundary(b))))""")
    con.execute("""
        CREATE OR REPLACE TEMP MACRO m4_hausdorff(a, b) AS greatest(m4_hd_directed(a, b), m4_hd_directed(b, a))""")
    return con


def load_extensions(con) -> None:
    """LOAD the two extensions; INSTALL only when one is not in the per-user cache yet. Once installed, a session
    therefore never asks the extension repository for anything: no network is needed (or waited for), which is
    what a machine on a weak or absent connection can rely on."""
    try:
        con.execute("LOAD spatial")
        con.execute("LOAD h3")
    except duckdb.Error:
        con.execute("INSTALL spatial")
        con.execute("INSTALL h3 FROM community")
        con.execute("LOAD spatial")
        con.execute("LOAD h3")


# `--memory-limit auto` / `--threads auto` (PROPOSED defaults; they bound resources, never change a row):
AUTO_MEMORY_LIMIT_MB = 3072          # the limit the pipeline has always used where the machine allows it
AUTO_MEMORY_FRACTION = 0.5           # … but never more than this share of physical RAM (the rest: OS, Python, GEOS)
AUTO_MEMORY_FLOOR_MB = 512
AUTO_THREADS = 4


def physical_memory_mb() -> int | None:
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1048576)
    except (ValueError, OSError, AttributeError):
        return None


def auto_resources(memory_limit: str | None = "auto", threads: int | str | None = "auto",
                   physical_mb: int | None = None, cpus: int | None = None) -> tuple[str, int]:
    """(DuckDB memory limit, threads). An explicit value is returned as given; 'auto' fits the machine:
    min(3 GB, half of physical RAM) but at least 512 MB, and min(4, logical CPUs) threads — so the same command
    runs on a 2–4 GB device without asking DuckDB for more memory than there is."""
    if memory_limit in (None, "auto"):
        physical_mb = physical_memory_mb() if physical_mb is None else physical_mb
        mb = AUTO_MEMORY_LIMIT_MB if not physical_mb else min(AUTO_MEMORY_LIMIT_MB, int(physical_mb * AUTO_MEMORY_FRACTION))
        memory_limit = f"{max(AUTO_MEMORY_FLOOR_MB, mb)}MB"
    if threads in (None, "auto"):
        threads = max(1, min(AUTO_THREADS, cpus if cpus is not None else (os.cpu_count() or 1)))
    return str(memory_limit), int(threads)


def engine_versions(con) -> dict:
    ext = con.execute(
        "SELECT extension_name, extension_version, installed_from FROM duckdb_extensions() "
        "WHERE extension_name IN ('spatial', 'h3') ORDER BY 1").fetchall()
    return {"duckdb": duckdb.__version__,
            "extensions": {n: {"version": v, "installed_from": f} for n, v, f in ext}}


def sha256_file(path: Path, chunk: int = 1 << 22) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def sha256_json(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def write_json(path: Path, obj, durable: bool = False) -> None:
    """Atomic JSON write (temp file + rename); never leaves a half-written report. `durable` also flushes the
    file and its directory entry to the device before returning — for the files a resume depends on (state.json,
    the manifest): after a power cut the rename may otherwise have survived without the bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as fh:
        fh.write(json.dumps(obj, indent=2, sort_keys=False, default=str) + "\n")
        if durable:
            fh.flush()
            os.fsync(fh.fileno())
    os.replace(tmp, path)
    if durable:
        try:
            fd = os.open(path.parent, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass                         # a file system that cannot sync a directory still has the atomic rename
        finally:
            os.close(fd)


def sql_str(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def rows(con, sql: str, params=None) -> list[dict]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def export_parquet(con, select_sql: str, order_by: str, path: Path) -> dict:
    """Write `select_sql` ordered by `order_by` to Parquet atomically; returns rows, file hash and an
    order-independent content digest (so two runs can be compared even if file bytes differed)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    con.execute(f"COPY (SELECT * FROM ({select_sql}) ORDER BY {order_by}) TO {sql_str(tmp)} "
                "(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)")  # nosec B608  # select_sql/order_by are SQL text by contract (the caller's own statement, e.g. pipeline._export: literals + sql_str values); the path is quoted by sql_str
    os.replace(tmp, path)
    n, digest = content_digest(con, path)
    return {"path": str(path), "rows": n, "bytes": path.stat().st_size, "sha256": sha256_file(path),
            "content_digest": digest}


def content_digest(con, path: Path, exclude: tuple = ()) -> tuple[int, str]:
    """(rows, order-independent digest of the rows) of a Parquet file; `exclude` leaves columns out of the digest
    (compare_runs: the pipeline_version column, when two executions of different releases are compared)."""
    src = f"read_parquet({sql_str(path)})"
    if exclude:
        src = f"(SELECT * EXCLUDE ({', '.join(exclude)}) FROM {src})"  # nosec B608  # exclude holds column names from the only caller, pipeline.compare_runs, which passes the constant VERSION_COLUMN
    n, digest = con.execute(
        f"SELECT count(*), coalesce(bit_xor(md5_number_lower(t::VARCHAR)), 0)::VARCHAR FROM {src} t").fetchone()  # nosec B608  # src is read_parquet(sql_str(path)) built above, optionally wrapped with the constant EXCLUDE column list
    return n, f"xor-md5-lower64:{digest}"


def peak_rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


class Timer:
    def __enter__(self):
        self.t0 = time.monotonic()
        return self

    def __exit__(self, *exc):
        self.seconds = round(time.monotonic() - self.t0, 3)
        return False
