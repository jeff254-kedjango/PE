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
        con.execute("INSTALL spatial")
        con.execute("INSTALL h3 FROM community")
        con.execute("LOAD spatial")
        con.execute("LOAD h3")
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


def write_json(path: Path, obj) -> None:
    """Atomic JSON write (temp file + rename); never leaves a half-written report."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=False, default=str) + "\n")
    os.replace(tmp, path)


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
                "(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)")
    os.replace(tmp, path)
    n, digest = con.execute(
        f"SELECT count(*), coalesce(bit_xor(md5_number_lower(t::VARCHAR)), 0)::VARCHAR "
        f"FROM read_parquet({sql_str(path)}) t").fetchone()
    return {"path": str(path), "rows": n, "bytes": path.stat().st_size, "sha256": sha256_file(path),
            "content_digest": f"xor-md5-lower64:{digest}"}


def peak_rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


class Timer:
    def __enter__(self):
        self.t0 = time.monotonic()
        return self

    def __exit__(self, *exc):
        self.seconds = round(time.monotonic() - self.t0, 3)
        return False
