"""Versioned dataset generations: candidate → validate → publish (one atomic pointer) → rollback.

    data/
      generations/<generation-id>/     sealed once finalized (files 0444, directories 0555)
          parquet/<table>/aoi=<code>/data.parquet, parquet/aoi_registry.parquet
          demo.duckdb                  views over THIS generation's parquet/ (absolute paths: a
                                       generation directory is never moved or renamed)
          manifest.json                layers, lineage, counts, checksums (docs/DATASETS.md)
      active.json                      THE publication boundary: {generation_id, manifest_sha256,
                                       previous_generation_id, published_at, txn}
      publications.log                 append-only audit: one `commit` per activation, plus
                                       `aborted` / `rejected` records for publications that failed
      .publication.intent              write-ahead record of the ONE publication in progress
      .dataset.lock                    serializes publication and recovery (flock)

A candidate is built in its own generation directory (a `.candidate` marker says "unfinished").
`finalize` writes the registry, validates the Parquet, builds the DuckDB, validates the database
and the row-level evidence from a fresh read-only attachment of the file it just wrote, records
SHA-256 checksums of every artifact in the manifest, verifies the whole generation again from disk,
and seals it. One DuckDB engine with the spatial extension serves the whole finalize (loading the
extension is its largest fixed cost; docs/DATASETS.md §9).

Only `activate` changes what is served — a recoverable, four-step protocol under an exclusive lock
(docs/DATASETS.md §10):
  1. intent   .publication.intent written and fsynced (txn id, target, previous pointer)
  2. pointer  temporary pointer fsynced, os.replace()d over active.json (atomic on POSIX), dir fsynced
  3. commit   `commit` record appended to publications.log and fsynced
  4. clear    intent removed
An audit-write failure after step 2 restores the previous pointer and records the abort. A crash at
any step leaves the intent behind; `recover` (run first by every activation, and by the CLI) decides
from the pointer's txn whether the publication happened and records exactly one outcome for it.
Every reader resolves exactly one generation from active.json, and the pointer pins the manifest's
SHA-256, so a database and a manifest of different generations can never be paired. Nothing is
deleted: the previous generation stays on disk and `rollback` re-activates it without rebuilding.

CLI (from backend/):
    python -m scripts.datasets status                    # active generation + validation + audit
    python -m scripts.datasets list
    python -m scripts.datasets validate <generation-id>
    python -m scripts.datasets activate <generation-id>
    python -m scripts.datasets rollback
    python -m scripts.datasets recover                   # resolve an interrupted publication
    python -m scripts.datasets audit                     # pointer ↔ publications.log consistency
    python -m scripts.datasets seal <generation-id>      # tighten permissions of an older generation
    python -m scripts.datasets adopt-legacy [--activate] # wrap data/parquet into a generation
Exit status: 0 success, 1 validation / publication failure, 2 usage error.
"""
from __future__ import annotations

import argparse
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

from scripts import aois as aoi_registry
from scripts import provenance as prov

BACKEND_DIR = Path(__file__).resolve().parents[1]
SQL_PATH = Path(__file__).resolve().parent / "init_db.sql"
SCHEMA_VERSION = 1
POINTER = "active.json"
LOCK = ".dataset.lock"
LOG = "publications.log"
INTENT = ".publication.intent"
MARK_CANDIDATE = ".candidate"
MARK_FAILED = ".failed"
MANIFEST = "manifest.json"
DB_FILE = "demo.duckdb"
# parquet table → the view that serves it
TABLES = {"buildings": "buildings", "subsidence": "subsidence_time_series",
          "env_index": "environmental_index", "coh_series": "coh_series"}
CLASS_STABLE_ANCHOR = 3          # scripts/postprocess.py: a "stable" reading — needs a measurement
FILE_MODE, DIR_MODE = 0o444, 0o555
# Worker threads of validation (concurrent check queries, hashing). More threads finish sooner but
# hold more memory at once (per-thread allocator arenas, concurrent DuckDB hash tables); the API
# caps it lower (app/main.py) where peak RSS matters more than startup time.
VALIDATION_THREADS = max(1, int(os.environ.get("INSAR_VALIDATION_THREADS") or min(8, os.cpu_count() or 1)))
HASH_WORKERS = VALIDATION_THREADS


class DatasetError(RuntimeError):
    def __init__(self, msg: str, errors: Optional[list[str]] = None):
        self.errors = list(errors or [])
        super().__init__(msg + ("" if not self.errors else ": " + "; ".join(self.errors[:20])))


class PublishConflict(DatasetError):
    pass


class PublicationFailed(DatasetError):
    """The publication did not happen; the previous active generation is (again) active and the
    audit log says so (or `recover` will)."""


class PublicationIncomplete(DatasetError):
    """The pointer names the new generation but its audit record could not be made durable and the
    previous pointer could not be restored. The intent stays; `recover` completes the record."""


def _checkpoint(stage: str) -> None:
    """Failure-injection point (tests replace this function). A no-op in production."""


def default_data_dir() -> Path:
    return Path(os.environ.get("INSAR_DATA_DIR") or (BACKEND_DIR / "data"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_generation_id() -> str:
    return f"gen-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}-{secrets.token_hex(3)}"


def _schemas() -> dict:
    from scripts.postprocess import BUILDINGS_SCHEMA, COH_SERIES_SCHEMA, ENV_SCHEMA, SUBSIDENCE_SCHEMA
    return {"buildings": BUILDINGS_SCHEMA, "subsidence": SUBSIDENCE_SCHEMA,
            "env_index": ENV_SCHEMA, "coh_series": COH_SERIES_SCHEMA}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_files(paths: Iterable[Path], workers: Optional[int] = None) -> dict[Path, str]:
    """SHA-256 of many files on a thread pool (hashlib releases the GIL on large buffers), largest
    first so one big file does not finish last on a single thread."""
    workers = workers or HASH_WORKERS
    paths = sorted(paths, key=lambda p: -p.stat().st_size)
    if len(paths) <= 1 or workers == 1:
        return {p: sha256_file(p) for p in paths}
    with ThreadPoolExecutor(max_workers=min(workers, len(paths))) as ex:
        return dict(zip(paths, ex.map(sha256_file, paths)))


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError as e:          # some filesystems (e.g. certain network mounts) refuse dir fsync
        if e.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EBADF):
            raise
    finally:
        os.close(fd)


def _write_durable(path: Path, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


# ---- DuckDB engine ---------------------------------------------------------------------------
#
# Building and validating a generation needs NO DuckDB extension: since DuckDB 1.5 the GEOMETRY
# type, ST_GeomFromWKB and ST_AsWKB are core, and geometry validity is checked with shapely (GEOS)
# from the WKB the views return. Loading `spatial` costs ~130 ms per DuckDB instance — more than all
# checks of the representative fixture together — so it is loaded only where it is needed: the
# API's serving connection (ST_AsGeoJSON, ST_Intersects). Older DuckDB versions fall back to it.

_SPATIAL_STMT = re.compile(r"^\s*(INSTALL|LOAD)\s+spatial\s*;\s*$", re.I | re.M)


def duckdb_temp_dir() -> str:
    """Where DuckDB may spill. Never inside a generation (sealed directories are read-only)."""
    d = os.environ.get("INSAR_DUCKDB_TEMP_DIR") or os.path.join(tempfile.gettempdir(),
                                                                f"insar-duckdb-{os.getuid()}")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def connect_generation_db(db_path: Path, *, read_only: bool = True, threads: Optional[int] = None):
    """A direct connection to one generation's database (the API's serving connection)."""
    import duckdb
    config = {"temp_directory": duckdb_temp_dir()}
    if threads:
        config["threads"] = int(threads)
    return duckdb.connect(str(db_path), read_only=read_only, config=config)


def _load_spatial(con) -> None:
    try:
        con.execute("LOAD spatial;")
    except Exception:
        con.execute("INSTALL spatial; LOAD spatial;")


load_spatial = _load_spatial      # the API's serving connection needs it (ST_AsGeoJSON, ST_Intersects)


def _ensure_geometry_functions(con) -> None:
    try:                                     # binds only: no data, ~1 ms
        con.execute("SELECT ST_AsWKB(ST_GeomFromWKB(NULL::BLOB))").fetchall()
    except Exception:                        # DuckDB < 1.5: only the extension provides them
        _load_spatial(con)


@contextmanager
def _engine(engine=None):
    """An in-memory DuckDB into which generation databases are ATTACHed (build: read-write;
    validation: read-only, i.e. a fresh read of the persisted file). Extensions are never
    autoloaded: a check that needed one would fail loudly instead of paying for it silently."""
    if engine is not None:
        yield engine
        return
    import duckdb
    con = duckdb.connect(":memory:", config={"temp_directory": duckdb_temp_dir(),
                                             "autoload_known_extensions": False})
    try:
        _ensure_geometry_functions(con)
        yield con
    finally:
        con.close()


@contextmanager
def _attached(engine, db_path: Path, *, read_only: bool):
    """`db_path` attached as catalog `g` and made the default, so unqualified names (views, the
    dataset_generation table) resolve exactly as on a direct connection. Detaching closes the file
    (and, read-write, checkpoints it). Cursors of the engine must `USE g` themselves."""
    engine.execute(f"ATTACH {_sql_str(str(db_path))} AS g" + (" (READ_ONLY)" if read_only else ""))
    try:
        engine.execute("USE g")
        yield engine
    finally:
        engine.execute("USE memory")
        engine.execute("DETACH g")


def arrow_table(result):
    """A query result as an Arrow table (DuckDB ≥ 1.5 renamed fetch_arrow_table)."""
    return result.to_arrow_table() if hasattr(result, "to_arrow_table") else result.fetch_arrow_table()


def arrow_batches(result, rows: int):
    """A query result as a stream of Arrow record batches of ≤ `rows` rows."""
    if hasattr(result, "to_arrow_reader"):
        return result.to_arrow_reader(rows)
    return result.fetch_record_batch(rows)


def _cursor(con, catalog: Optional[str]):
    cur = con.cursor()
    if catalog:
        cur.execute(f"USE {catalog}")
    return cur


# ---- permissions -----------------------------------------------------------------------------

def seal(gen_dir: Path, *, top: bool = True) -> None:
    """Files read-only (0444), directories read-only (0555), deepest first. Protects a finalized
    generation from ACCIDENTAL modification by non-root processes; it is not tamper-proofing (the
    owner can chmod back) — the manifest checksums detect deliberate modification."""
    for root, dirs, files in os.walk(gen_dir, topdown=False):
        for f in files:
            os.chmod(os.path.join(root, f), FILE_MODE)
        if top or Path(root) != gen_dir:
            os.chmod(root, DIR_MODE)


def unseal_copy(path: Path) -> None:
    """Make a COPY of sealed partitions (carried into a candidate) writable again."""
    for root, dirs, files in os.walk(path):
        os.chmod(root, 0o755)  # nosec B103: a candidate's own copy, writable again (the default directory mode)
        for f in files:
            os.chmod(os.path.join(root, f), 0o644)


def protection_state(gen_dir: Path) -> dict:
    """Which artifacts/directories of a generation are still writable by permission bits."""
    w_files, w_dirs = [], []
    for root, dirs, files in os.walk(gen_dir):
        if os.stat(root).st_mode & 0o222:
            w_dirs.append(os.path.relpath(root, gen_dir))
        for f in files:
            if os.stat(os.path.join(root, f)).st_mode & 0o222:
                w_files.append(os.path.relpath(os.path.join(root, f), gen_dir))
    return {"sealed": not w_files and not w_dirs, "writable_files": sorted(w_files)[:20],
            "writable_dirs": sorted(w_dirs)[:20], "effective_root": os.geteuid() == 0}


def _copytree_writable(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, copy_function=shutil.copyfile)
    unseal_copy(dst)


# ---- the pointer ---------------------------------------------------------------------------

def read_pointer(data_dir: Optional[Path] = None) -> Optional[dict]:
    """The active pointer, or None when no generation was ever published. A pointer that exists
    but cannot be read is an error, never 'no data'."""
    p = (data_dir or default_data_dir()) / POINTER
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        return None
    try:
        ptr = json.loads(raw)
    except ValueError as e:
        raise DatasetError(f"{p} is not valid JSON") from e
    if not isinstance(ptr, dict) or not str(ptr.get("generation_id", "")).startswith("gen-") \
            or len(str(ptr.get("manifest_sha256", ""))) != 64:
        raise DatasetError(f"{p} is malformed")
    return ptr


def generation_dir(data_dir: Path, generation_id: str) -> Path:
    if "/" in generation_id or not generation_id.startswith("gen-") or generation_id in ("gen-", "."):
        raise DatasetError(f"invalid generation id {generation_id!r}")
    return data_dir / "generations" / generation_id


def active_generation_dir(data_dir: Optional[Path] = None) -> Optional[Path]:
    data_dir = data_dir or default_data_dir()
    ptr = read_pointer(data_dir)
    return None if ptr is None else generation_dir(data_dir, ptr["generation_id"])


def active_db_path(data_dir: Optional[Path] = None) -> Optional[Path]:
    g = active_generation_dir(data_dir)
    return None if g is None else g / DB_FILE


def active_parquet_dir(data_dir: Optional[Path] = None) -> Optional[Path]:
    g = active_generation_dir(data_dir)
    return None if g is None else g / "parquet"


def load_manifest(gen_dir: Path) -> dict:
    try:
        m = json.loads((gen_dir / MANIFEST).read_text())
    except (OSError, ValueError) as e:
        raise DatasetError(f"manifest of {gen_dir.name} unreadable") from e
    if not isinstance(m, dict):
        raise DatasetError(f"manifest of {gen_dir.name} is not an object")
    return m


def load_active_manifest(data_dir: Optional[Path] = None) -> Optional[dict]:
    """The active generation's manifest, checked against the pointer's SHA-256 (cheap: no
    artifact verification — validate_generation does that)."""
    data_dir = data_dir or default_data_dir()
    ptr = read_pointer(data_dir)
    if ptr is None:
        return None
    path = generation_dir(data_dir, ptr["generation_id"]) / MANIFEST
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise DatasetError(f"manifest of {ptr['generation_id']} unreadable") from e
    if hashlib.sha256(raw).hexdigest() != ptr["manifest_sha256"]:
        raise DatasetError(f"manifest of {ptr['generation_id']} does not match the active pointer")
    try:
        return json.loads(raw)
    except ValueError as e:
        raise DatasetError(f"manifest of {ptr['generation_id']} unreadable") from e


# ---- validation: Parquet -------------------------------------------------------------------

def _partitions(parquet_dir: Path, table: str) -> set[str]:
    return {p.name.split("=", 1)[1] for p in (parquet_dir / table).glob("aoi=*") if p.is_dir()}


def validate_parquet(parquet_dir: Path, *, row_counts: Optional[dict] = None) -> tuple[list[str], set[str]]:
    """Schemas, partitions, identifiers — Parquet metadata only (no data pages are read). Returns
    (errors, AOI codes present); fills `row_counts[(table, aoi)]` from the file footers."""
    import pyarrow.parquet as pq
    errs: list[str] = []
    schemas = _schemas()
    present = _partitions(parquet_dir, "buildings")
    if not present:
        return [f"no buildings partitions under {parquet_dir}"], present
    known = {a.code for a in aoi_registry.REGISTRY}
    if present - known:
        errs.append(f"unknown AOI partition(s) {sorted(present - known)}")
    for table, schema in schemas.items():
        parts = _partitions(parquet_dir, table)
        if parts != present:
            errs.append(f"{table}: partitions {sorted(parts)} ≠ buildings partitions {sorted(present)}")
        stray = [p.name for p in (parquet_dir / table).iterdir() if not p.name.startswith("aoi=")] \
            if (parquet_dir / table).is_dir() else []
        if stray:
            errs.append(f"{table}: unexpected entries outside aoi= partitions {sorted(stray)}")
        for code in sorted(parts & present):
            part = parquet_dir / table / f"aoi={code}"
            entries = sorted(part.iterdir())
            files = [p for p in entries if p.name.endswith(".parquet")]
            if len(files) != 1 or len(entries) != 1:
                errs.append(f"{table}/aoi={code}: expected one data file, found "
                            f"{len(files)} (entries {[p.name for p in entries]})")
                continue
            try:
                pf = pq.ParquetFile(files[0])
                got, n = pf.schema_arrow, pf.metadata.num_rows
            except Exception as e:  # unreadable / truncated / empty file
                errs.append(f"{table}/aoi={code}: unreadable ({type(e).__name__})")
                continue
            missing = [f.name for f in schema if f.name not in got.names]
            if missing:
                errs.append(f"{table}/aoi={code}: missing column(s) {missing}")
            wrong = [f.name for f in schema if f.name in got.names
                     and not got.field(f.name).type.equals(f.type)]
            if wrong:
                errs.append(f"{table}/aoi={code}: column type(s) differ from the schema: {wrong}")
            if "aoi_code" in got.names and got.field("aoi_code").type.equals(schema.field("aoi_code").type):
                # The hive partition overrides the column on read; a file whose own rows name another
                # AOI was written into the wrong partition.
                ci = pf.metadata.schema.names.index("aoi_code") if "aoi_code" in pf.metadata.schema.names else None
                for rg in range(pf.metadata.num_row_groups if ci is not None else 0):
                    st = pf.metadata.row_group(rg).column(ci).statistics
                    if st is not None and st.has_min_max and (st.min != code or st.max != code):
                        errs.append(f"{table}/aoi={code}: rows name AOI {st.min!r}…{st.max!r}")
                        break
            if n == 0:
                errs.append(f"{table}/aoi={code}: no rows")
            if row_counts is not None:
                row_counts[(table, code)] = n
    reg = parquet_dir / "aoi_registry.parquet"
    if not reg.exists():
        errs.append("aoi_registry.parquet missing")
    else:
        try:
            codes_list = pq.ParquetFile(reg).read(columns=["aoi_code"]).column("aoi_code").to_pylist()
        except Exception as e:
            errs.append(f"aoi_registry.parquet unreadable ({type(e).__name__})")
        else:
            if len(codes_list) != len(set(codes_list)):
                errs.append("aoi_registry lists an AOI more than once")
            if set(codes_list) != present:
                errs.append(f"aoi_registry lists {sorted(set(codes_list))} but partitions are {sorted(present)}")
    return errs, present


# ---- validation: database ------------------------------------------------------------------
#
# Every row-level rule is computed by a handful of grouped scans (one per relation) that run
# concurrently on cursors of the same database (DuckDB releases the GIL while executing), plus a
# shapely pass over the footprints and a numpy pass over the packed per-epoch coherence.

_B_STATS = """
SELECT aoi_code, count(*), count(*) - count(DISTINCT building_id),
       count(*) FILTER (WHERE isfinite(velocity_sigma_mm_yr)),
       count(*) FILTER (WHERE isfinite(velocity_ew_sigma_mm_yr)),
       count(*) FILTER (WHERE decomposition_mode = 'decomposed_2look'),
       count(*) FILTER (WHERE (velocity_sigma_mm_yr IS NULL OR NOT isfinite(velocity_sigma_mm_yr))
                          AND classification = {stable}),
       list(DISTINCT footprint_source ORDER BY footprint_source),
       count(*) FILTER (WHERE open_buildings_id IS NULL),
       count(*) FILTER (WHERE osm_id IS NULL)
  FROM (SELECT aoi_code, building_id, velocity_sigma_mm_yr, velocity_ew_sigma_mm_yr, decomposition_mode,
               classification, footprint_source, open_buildings_id, osm_id FROM buildings)
 GROUP BY aoi_code""".format(stable=CLASS_STABLE_ANCHOR)  # nosec B608: a constant integer
_B_KEYS = ("buildings", "building_duplicates", "sigma_finite", "ew_sigma_finite", "decomposed_2look",
           "unmeasured_stable", "footprint_sources", "open_buildings_id_null", "osm_id_null")

_TS_GRID = """
WITH dates AS (SELECT aoi_code, count(*) AS n_dates, sum(hash(observation_date)) AS h_dates
                 FROM (SELECT DISTINCT aoi_code, observation_date FROM subsidence_time_series)
                GROUP BY aoi_code),
pb AS (SELECT aoi_code, building_id, count(*) AS n, sum(hash(observation_date)) AS h,
              bool_or(isfinite(velocity_mm_yr)) AS any_v
         FROM subsidence_time_series GROUP BY aoi_code, building_id)
SELECT pb.aoi_code, any_value(dates.n_dates), count(*), sum(n),
       count(*) FILTER (WHERE n > dates.n_dates OR (n = dates.n_dates AND h <> dates.h_dates)),
       count(*) FILTER (WHERE n < dates.n_dates),
       count(*) FILTER (WHERE b.building_id IS NOT NULL
                          AND (b.velocity_sigma_mm_yr IS NULL OR NOT isfinite(b.velocity_sigma_mm_yr)) AND any_v),
       count(*) FILTER (WHERE isfinite(b.velocity_sigma_mm_yr) AND NOT any_v),
       count(*) FILTER (WHERE b.building_id IS NULL)
  FROM pb JOIN dates USING (aoi_code)
  LEFT JOIN (SELECT aoi_code, building_id, velocity_sigma_mm_yr FROM buildings) b
         ON b.aoi_code = pb.aoi_code AND b.building_id = pb.building_id
 GROUP BY pb.aoi_code"""
# The dense grid without a per-building DISTINCT (which cost ~0.6 GB at 50×): every row's date is one
# of the AOI's dates D, so a building with more than |D| rows — or exactly |D| whose sum of 64-bit
# date hashes differs from D's — repeats a date (pigeonhole); fewer than |D| misses one. (A repeated
# AND a missing date summing to D's hashes needs a 64-bit hash collision.)
_TS_GRID_KEYS = ("n_dates", "ts_buildings", "ts_rows", "ts_duplicate_buildings", "ts_ragged",
                 "unmeasured_with_velocity", "measured_without_velocity", "ts_orphans")

_TS_VALUES = """
SELECT aoi_code,
       sum(isfinite(velocity_mm_yr)::INT), sum(isfinite(displacement_mm)::INT),
       sum(isfinite(trend_displacement_mm)::INT), sum(isfinite(coherence)::INT),
       sum(isfinite(velocity_horizontal_ew_mm_yr)::INT),
       sum((isinf(velocity_mm_yr) OR isinf(displacement_mm) OR isinf(trend_displacement_mm)
            OR isinf(coherence) OR isinf(velocity_horizontal_ew_mm_yr))::INT),
       sum((isfinite(coherence) AND (coherence < 0 OR coherence > 1))::INT),
       sum((isfinite(velocity_mm_yr) AND NOT isfinite(coherence))::INT),
       sum((observation_date IS NULL)::INT)
  FROM subsidence_time_series GROUP BY aoi_code"""
_TS_VALUES_KEYS = ("vel_finite", "disp_finite", "trend_finite", "coh_finite", "ew_finite", "ts_inf",
                   "coh_out_of_range", "vel_without_coh", "null_dates")

_ENV_STATS = """
SELECT e.aoi_code, count(*), count(*) - count(DISTINCT (e.building_id, e.period_start)),
       count(DISTINCT e.building_id) FILTER (WHERE b.building_id IS NULL)
  FROM environmental_index e
  LEFT JOIN (SELECT aoi_code, building_id FROM buildings) b
         ON b.aoi_code = e.aoi_code AND b.building_id = e.building_id
 GROUP BY e.aoi_code"""
_ENV_KEYS = ("environmental", "env_duplicates", "env_orphans")

_COH_STATS = """
SELECT c.aoi_code, count(*), count(*) - count(DISTINCT c.building_id),
       count(*) FILTER (WHERE c.coh_series IS NULL),
       min(octet_length(c.coh_series)), max(octet_length(c.coh_series)),
       count(DISTINCT c.building_id) FILTER (WHERE b.building_id IS NULL)
  FROM coh_series c
  LEFT JOIN (SELECT aoi_code, building_id FROM buildings) b
         ON b.aoi_code = c.aoi_code AND b.building_id = c.building_id
 GROUP BY c.aoi_code"""
_COH_KEYS = ("coh_series", "coh_duplicates", "coh_null_blobs", "coh_min_len", "coh_max_len", "coh_orphans")
_NULLABLE_STATS = {"n_dates", "coh_min_len", "coh_max_len", "footprint_sources"}
_RELATION = {"buildings": "buildings", "ts": "subsidence_time_series", "ts_values": "subsidence_time_series",
             "env": "environmental_index",
             "coh": "coh_series", "geometry": "buildings"}


def _geometry_stats(cur, workers: int = 1) -> dict[str, dict]:
    """Missing / empty / invalid footprints, checked with shapely (GEOS) on the WKB the `buildings`
    view yields — the one geometry-validity implementation of every validation path. Streamed in
    batches (memory stays bounded at any scale); each batch split over `workers` threads (shapely's
    vectorized functions release the GIL)."""
    import numpy as np
    import shapely

    def check(wkb):
        geoms = shapely.from_wkb(wkb, on_invalid="ignore")
        missing = shapely.is_missing(geoms)
        empty = ~missing & shapely.is_empty(geoms)
        invalid = ~missing & ~empty & ~shapely.is_valid(geoms)
        return missing, empty, invalid
    out: dict[str, dict] = {}
    pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
    try:
        reader = arrow_batches(cur.execute("SELECT aoi_code, ST_AsWKB(geom) AS wkb FROM buildings"), 100_000)
        for batch in reader:
            codes = batch.column(0).to_numpy(zero_copy_only=False)
            wkb = batch.column(1).to_numpy(zero_copy_only=False)
            if pool is not None and len(wkb) > 20_000:
                parts = np.array_split(np.arange(len(wkb)), workers)
                res = list(pool.map(lambda ix: check(wkb[ix]), parts))
                missing, empty, invalid = (np.concatenate([r[i] for r in res]) for i in range(3))
            else:
                missing, empty, invalid = check(wkb)
            for code in np.unique(codes):
                sel = codes == code
                s = out.setdefault(str(code), {"geometry_missing": 0, "geometry_empty": 0, "geometry_invalid": 0})
                s["geometry_missing"] += int((missing & sel).sum())
                s["geometry_empty"] += int((empty & sel).sum())
                s["geometry_invalid"] += int((invalid & sel).sum())
    finally:
        if pool is not None:
            pool.shutdown()
    return out


def _packed_coherence_stats(parquet_file: Path) -> dict:
    """Decode the packed per-epoch coherence (little-endian float32 blobs) of one partition with
    numpy, straight from the generation's Parquet (artifact bytes covered by the manifest)."""
    import numpy as np
    import pyarrow as pa
    import pyarrow.parquet as pq
    pf = pq.ParquetFile(parquet_file)
    meta = (pf.schema_arrow.metadata or {}).get(b"n_epochs")
    col = pf.read(columns=["coh_series"]).column("coh_series").combine_chunks()
    out = {"meta_n_epochs": None if meta is None else meta.decode(errors="replace"),
           "packed_inf": 0, "packed_out_of_range": 0, "packed_samples": 0, "packed_misaligned": 0}
    if len(col) == 0 or col.null_count == len(col):
        return out
    off_t = np.int64 if pa.types.is_large_binary(col.type) else np.int32
    offsets = np.frombuffer(col.buffers()[1], dtype=off_t)[col.offset:col.offset + len(col) + 1]
    start, end = int(offsets[0]), int(offsets[-1])
    if (end - start) % 4 or np.any(np.diff(offsets) % 4):
        out["packed_misaligned"] = 1
        return out
    vals = np.frombuffer(col.buffers()[2], dtype="<f4", count=(end - start) // 4, offset=start)
    fin = np.isfinite(vals)
    out["packed_inf"] = int(np.isinf(vals).sum())
    out["packed_out_of_range"] = int((fin & ((vals < 0) | (vals > 1))).sum())
    out["packed_samples"] = int((fin & (vals > 0)).sum())        # 0 is the "no sample" sentinel
    return out


def _row_checks(con, codes: Iterable[str], parquet_dir: Optional[Path] = None, *,
                catalog: Optional[str] = None, pool: Optional[ThreadPoolExecutor] = None,
                workers: Optional[int] = None) -> tuple[list[str], dict, dict]:
    """(errors, counts per AOI, evidence statistics per AOI) for the relations behind `con`:
    views present and non-empty, identifiers unique, footprints valid, every time-series /
    environmental / coherence row tied to a building, plus every statistic the evidence rules need.
    `catalog`: the attached catalog the cursors must USE (None for a direct connection)."""
    codes = sorted(codes)
    stats: dict[str, dict] = {c: {} for c in codes}
    errs: list[str] = []
    workers = max(1, workers or VALIDATION_THREADS)

    def run(keys, sql):
        cur = _cursor(con, catalog)
        try:
            return [(row[0], dict(zip(keys, row[1:]))) for row in cur.execute(sql).fetchall()]
        finally:
            cur.close()

    def geometry():
        cur = _cursor(con, catalog)
        try:
            return list(_geometry_stats(cur, workers).items())
        finally:
            cur.close()

    jobs = {"buildings": lambda: run(_B_KEYS, _B_STATS), "ts": lambda: run(_TS_GRID_KEYS, _TS_GRID),
            "ts_values": lambda: run(_TS_VALUES_KEYS, _TS_VALUES),
            "env": lambda: run(_ENV_KEYS, _ENV_STATS), "coh": lambda: run(_COH_KEYS, _COH_STATS),
            "geometry": geometry}
    if parquet_dir is not None:
        def packed():
            out = []
            for c in codes:
                f = next((parquet_dir / "coh_series" / f"aoi={c}").glob("*.parquet"), None)
                if f is not None:
                    out.append((c, _packed_coherence_stats(f)))
            return out
        jobs["packed"] = packed
    own = pool is None
    pool = pool or ThreadPoolExecutor(max_workers=min(len(jobs), VALIDATION_THREADS))
    try:
        futures = {name: pool.submit(fn) for name, fn in jobs.items()}
        for name, fut in futures.items():
            try:
                rows = fut.result()
            except Exception as e:
                rel = _RELATION.get(name)
                errs.append(f"view {rel} unusable ({type(e).__name__}: {str(e)[:200]})" if rel
                            else f"packed coherence unreadable ({type(e).__name__})")
                continue
            extra = sorted({c for c, _ in rows} - set(codes))
            if extra:
                errs.append(f"{_RELATION.get(name, name)} has rows for AOI(s) {extra} outside the generation")
            for c, vals in rows:
                if c in stats:
                    stats[c].update({k: (0 if v is None and k not in _NULLABLE_STATS else v)
                                     for k, v in vals.items()})
    finally:
        if own:
            pool.shutdown(wait=True)
    counts = {}
    for c in codes:
        s = stats[c]
        counts[c] = {"buildings": int(s.get("buildings") or 0), "time_series": int(s.get("ts_rows") or 0),
                     "environmental": int(s.get("environmental") or 0),
                     "coh_series": int(s.get("coh_series") or 0)}
        for key, view in (("buildings", "buildings"), ("time_series", "subsidence_time_series"),
                          ("environmental", "environmental_index"), ("coh_series", "coh_series")):
            if counts[c][key] == 0:
                errs.append(f"{view} is empty for {c}")
        if s.get("building_duplicates"):
            errs.append(f"{c}: {s['building_duplicates']} duplicate building_id(s)")
        bad = sum(s.get(k, 0) for k in ("geometry_missing", "geometry_empty", "geometry_invalid"))
        if bad:
            errs.append(f"{c}: {bad} missing, empty or invalid footprint geometr(y/ies) "
                        f"({s.get('geometry_missing', 0)} missing, {s.get('geometry_empty', 0)} empty, "
                        f"{s.get('geometry_invalid', 0)} invalid)")
        orphans = sum(s.get(k, 0) for k in ("ts_orphans", "env_orphans", "coh_orphans"))
        if orphans:
            errs.append(f"{c}: time-series / environmental / coherence building ids not in buildings "
                        f"({s.get('ts_orphans', 0)} / {s.get('env_orphans', 0)} / {s.get('coh_orphans', 0)})")
    return errs, counts, stats


def _db_checks(con, codes: Iterable[str]) -> tuple[list[str], dict]:
    """Views present, identifiers consistent, geometries valid; returns counts per AOI."""
    errs, counts, _ = _row_checks(con, codes)
    return errs, counts


def _evidence_stats(con, codes: Iterable[str], parquet_dir: Optional[Path] = None) -> dict[str, dict]:
    return _row_checks(con, codes, parquet_dir)[2]


def _evidence_checks(con, code: str, entry: dict, stats: Optional[dict] = None) -> list[str]:
    """The rows must support what the manifest says about them — and contradict nothing it says.
    `stats`: this AOI's _row_checks statistics (computed here when not given)."""
    errs: list[str] = []
    layers = entry["layers"]
    cls = {n: (layers.get(n) or {}).get("classification") for n in prov.LAYERS}
    s = stats if stats is not None else _evidence_stats(con, [code])[code]
    fp = layers["footprints"]
    sources = list(s.get("footprint_sources") or [])
    if fp["classification"] == "synthetic" and sources != ["synthetic"]:
        errs.append(f"{code}: footprints declared synthetic but rows say {sources}")
    if fp["classification"] == "external":
        src = fp.get("source_code")
        if sources != [src]:
            errs.append(f"{code}: footprints declared {src!r} but rows say {sources}")
        id_col = {"open_buildings": "open_buildings_id", "osm": "osm_id"}.get(src)
        if id_col is None:
            errs.append(f"{code}: unknown external footprint source {src!r}")
        elif s.get(f"{id_col}_null"):
            errs.append(f"{code}: {s[f'{id_col}_null']} external footprints without a {id_col}")
    if not s.get("ts_rows"):
        return errs + [f"{code}: no time-series rows to support the deformation layers"]

    # -- the time-series grid: one row per (building, date), every building on every date ---------
    if s["ts_duplicate_buildings"]:
        errs.append(f"{code}: {s['ts_duplicate_buildings']} building(s) with duplicate (building_id, observation_date) "
                    "time-series rows")
    if s["null_dates"]:
        errs.append(f"{code}: {s['null_dates']} time-series row(s) without an observation date")
    if s["ts_ragged"] or s["ts_buildings"] != s.get("buildings") \
            or s["ts_rows"] != (s.get("buildings") or 0) * (s["n_dates"] or 0):
        errs.append(f"{code}: time series is not one row per building per date ({s['ts_rows']} rows, "
                    f"{s['ts_buildings']} of {s.get('buildings')} buildings × {s['n_dates']} dates, "
                    f"{s['ts_ragged']} building(s) on a different set of dates)")
    if s["env_duplicates"]:
        errs.append(f"{code}: {s['env_duplicates']} duplicate (building_id, period_start) environmental row(s)")
    if s["ts_inf"]:
        errs.append(f"{code}: {s['ts_inf']} time-series row(s) carry an infinite value "
                    "(a missing observation is NaN, never ±inf)")

    # -- displacement time series -------------------------------------------------------------------
    if cls["displacement_time_series"] == "unavailable":
        if s["disp_finite"] or s["trend_finite"]:
            errs.append(f"{code}: displacement time series declared unavailable but "
                        f"{s['disp_finite']} displacement / {s['trend_finite']} trend row(s) carry a value")
    elif not s["disp_finite"]:
        errs.append(f"{code}: displacement time series declared {cls['displacement_time_series']} "
                    "but no row carries a displacement value")

    # -- velocity -------------------------------------------------------------------------------------
    if cls["velocity"] == "unavailable":
        if s["vel_finite"]:
            errs.append(f"{code}: velocity declared unavailable but {s['vel_finite']} rows carry a value")
        if s["sigma_finite"]:
            errs.append(f"{code}: velocity declared unavailable but {s['sigma_finite']} building(s) "
                        "carry a velocity uncertainty")
    else:
        if not s["vel_finite"]:
            errs.append(f"{code}: velocity declared {cls['velocity']} but no row carries a value")
        if s["unmeasured_with_velocity"]:
            errs.append(f"{code}: {s['unmeasured_with_velocity']} building(s) without a velocity "
                        "uncertainty (unmeasured) carry velocity values")
        if s["measured_without_velocity"]:
            errs.append(f"{code}: {s['measured_without_velocity']} building(s) carry a velocity "
                        "uncertainty but no velocity value")

    # -- horizontal drift -----------------------------------------------------------------------------
    if cls["horizontal_drift"] == "unavailable":
        if s["ew_finite"]:
            errs.append(f"{code}: east-west drift declared unavailable but {s['ew_finite']} rows carry a value")
        if s["ew_sigma_finite"]:
            errs.append(f"{code}: east-west drift declared unavailable but {s['ew_sigma_finite']} "
                        "building(s) carry a drift uncertainty")
    elif cls["horizontal_drift"] == "measured" and not s["ew_finite"]:
        errs.append(f"{code}: east-west drift declared measured but no row carries a value")
    if cls["horizontal_drift"] != "measured" and s["decomposed_2look"]:
        errs.append(f"{code}: {s['decomposed_2look']} building(s) claim an ASC+DESC decomposition but "
                    f"east-west drift is {cls['horizontal_drift']!r}")

    # -- coherence (mean, in the time series) -----------------------------------------------------------
    if s["coh_out_of_range"]:
        errs.append(f"{code}: {s['coh_out_of_range']} time-series coherence value(s) outside [0, 1]")
    if cls["coherence"] == "unavailable":
        if s["coh_finite"]:
            errs.append(f"{code}: coherence declared unavailable but {s['coh_finite']} rows carry a value")
    elif not s["coh_finite"]:
        errs.append(f"{code}: coherence declared {cls['coherence']} but no row carries a value")
    if cls["velocity"] == "measured" and cls["coherence"] == "measured" and s["vel_without_coh"]:
        errs.append(f"{code}: {s['vel_without_coh']} measured velocity value(s) without coherence "
                    "evidence (a velocity is only measured on a coherent pixel)")

    # -- packed per-epoch coherence -------------------------------------------------------------------
    if s["coh_duplicates"]:
        errs.append(f"{code}: {s['coh_duplicates']} building(s) with more than one packed coherence series")
    if s["coh_null_blobs"]:
        errs.append(f"{code}: {s['coh_null_blobs']} packed coherence series are NULL")
    lo, hi = s.get("coh_min_len"), s.get("coh_max_len")
    if lo is not None and lo != hi:
        errs.append(f"{code}: packed coherence series have different lengths ({lo}…{hi} bytes)")
    elif lo is not None:
        if lo % 4 or lo == 0:
            errs.append(f"{code}: packed coherence series of {lo} bytes is not a whole number of float32 epochs")
        elif s["n_dates"] and lo // 4 != s["n_dates"]:
            errs.append(f"{code}: packed coherence has {lo // 4} epochs but the time series has "
                        f"{s['n_dates']} observation dates")
        meta = s.get("meta_n_epochs")
        if meta is not None and str(meta) != str(lo // 4):
            errs.append(f"{code}: packed coherence metadata n_epochs={meta} ≠ {lo // 4} epochs per series")
    if s.get("packed_misaligned"):
        errs.append(f"{code}: packed coherence buffer is not float32-aligned")
    if s.get("packed_inf"):
        errs.append(f"{code}: {s['packed_inf']} packed coherence value(s) are infinite")
    if s.get("packed_out_of_range"):
        errs.append(f"{code}: {s['packed_out_of_range']} packed coherence value(s) outside [0, 1]")
    if cls["coherence"] == "unavailable" and s.get("packed_samples"):
        errs.append(f"{code}: coherence declared unavailable but {s['packed_samples']} packed per-epoch "
                    "coherence sample(s) carry a value")

    # -- no measurement is never "stable" ---------------------------------------------------------------
    if s["unmeasured_stable"]:
        errs.append(f"{code}: {s['unmeasured_stable']} unmeasured building(s) classified STABLE — an "
                    "absence of observations is not evidence that a building is stable or safe")
    return errs


def _manifest_errors(gen_dir: Path, m: dict, on_disk: dict[str, Path]) -> list[str]:
    """Self-consistency of a manifest against its directory (no artifact bytes are read)."""
    errs: list[str] = []
    if m.get("schema_version") != SCHEMA_VERSION:
        errs.append(f"schema_version {m.get('schema_version')!r} unsupported")
    if m.get("generation_id") != gen_dir.name:
        errs.append(f"manifest generation_id {m.get('generation_id')!r} ≠ directory {gen_dir.name}")
    arts = m.get("artifacts")
    if not isinstance(arts, list):
        return errs + ["manifest has no artifact list"]
    paths = [a.get("path") for a in arts if isinstance(a, dict)]
    if len(paths) != len(arts) or len(set(paths)) != len(paths):
        errs.append("manifest artifact list has malformed or duplicate entries")
    for a in arts:
        if isinstance(a, dict) and (not isinstance(a.get("sha256"), str) or len(a["sha256"]) != 64
                                    or not isinstance(a.get("bytes"), int)):
            errs.append(f"manifest artifact {a.get('path')!r} lacks a SHA-256 / size")
    listed = set(p for p in paths if isinstance(p, str))
    if listed != set(on_disk):
        errs.append(f"artifacts differ from the manifest: missing {sorted(listed - set(on_disk))}, "
                    f"unlisted {sorted(set(on_disk) - listed)}")
    aoi_entries = m.get("aois")
    if not isinstance(aoi_entries, dict) or not aoi_entries:
        return errs + ["no AOI entries"]
    for code, entry in sorted(aoi_entries.items()):
        errs += prov.validate_aoi_entry(code, entry)
        if isinstance(entry, dict):
            if entry.get("generation_id") not in (None, gen_dir.name):
                errs.append(f"{code}: entry names generation {entry.get('generation_id')!r}")
            for name, lay in (entry.get("layers") or {}).items():
                if isinstance(lay, dict) and lay.get("classification") == "unavailable" \
                        and lay.get("record_count", 0) != 0:
                    errs.append(f"{code}: unavailable layer {name} claims {lay.get('record_count')} records")
    totals = m.get("totals")
    try:
        want = {k: sum(e["counts"][k] for e in aoi_entries.values())
                for k in ("buildings", "time_series", "environmental", "coh_series")}
        if totals != want:
            errs.append(f"manifest totals {totals} ≠ sum of AOI counts {want}")
    except (KeyError, TypeError):
        errs.append("manifest AOI counts missing or malformed")
    return errs


def _artifacts(gen_dir: Path) -> list[Path]:
    """Every file of a generation except its manifest and the two state markers (which are checked
    on their own). Hidden files and DuckDB WAL files ARE artifacts: anything a reader could load
    must be accounted for by the manifest."""
    return sorted(p for p in gen_dir.rglob("*") if p.is_file() and p.relative_to(gen_dir).as_posix()
                  not in (MANIFEST, MARK_CANDIDATE, MARK_FAILED))


def _verify_artifacts(gen_dir: Path, m: dict, on_disk: dict[str, Path], workers: Optional[int] = None) -> list[str]:
    listed = {a["path"]: a for a in m.get("artifacts", []) if isinstance(a, dict) and "path" in a}
    errs = []
    todo = []
    for rel, p in sorted(on_disk.items()):
        a = listed.get(rel)
        if a is None:
            continue
        if p.stat().st_size != a.get("bytes"):
            errs.append(f"checksum mismatch: {rel} (size)")
        else:
            todo.append((rel, p))
    sums = sha256_files([p for _, p in todo], workers)
    errs += [f"checksum mismatch: {rel}" for rel, p in todo if sums[p] != listed[rel].get("sha256")]
    return errs


def _identity_errors(con, gen_dir: Path, present: set[str]) -> list[str]:
    """The database names this generation, lists exactly its AOIs, and reads its own parquet/."""
    errs: list[str] = []
    row = con.execute("SELECT generation_id FROM dataset_generation").fetchall()
    if row != [(gen_dir.name,)]:
        errs.append(f"database generation {row} ≠ {gen_dir.name}")
    errs += _catalog_errors(con, gen_dir)
    reg = [r[0] for r in con.execute("SELECT aoi_code FROM aoi_registry").fetchall()]
    if set(reg) != present or len(reg) != len(set(reg)):
        errs.append(f"database aoi_registry {sorted(reg)} ≠ parquet AOIs {sorted(present)}")
    return errs


def serving_identity_errors(con, gen_dir: Path, manifest: dict) -> list[str]:
    """Cheap checks that an open connection serves exactly this (validated) generation."""
    return _identity_errors(con, gen_dir, set(manifest.get("aois") or {}))


def _database_checks(con, gen_dir: Path, m: dict, present: set[str],
                     parquet_counts: Optional[dict] = None, *, catalog: Optional[str] = None,
                     pool: Optional[ThreadPoolExecutor] = None, workers: Optional[int] = None) -> list[str]:
    aoi_entries = m.get("aois") or {}
    errs = _identity_errors(con, gen_dir, present)
    r_errs, counts, stats = _row_checks(con, present, gen_dir / "parquet", catalog=catalog, pool=pool,
                                        workers=workers)
    errs += r_errs
    errs += _counts_vs_parquet(counts, parquet_counts)
    for code in sorted(set(aoi_entries) & present):
        if aoi_entries[code].get("counts") != counts.get(code):
            errs.append(f"{code}: manifest counts {aoi_entries[code].get('counts')} ≠ database {counts.get(code)}")
        errs += _evidence_checks(con, code, aoi_entries[code], stats.get(code))
    return errs


def _catalog_errors(con, gen_dir: Path) -> list[str]:
    """Every view must read THIS generation's parquet/ (a database copied from another generation
    would otherwise serve that generation's rows under this one's manifest)."""
    root = str((gen_dir / "parquet").resolve())
    views = dict(con.execute("SELECT view_name, sql FROM duckdb_views() WHERE NOT internal "
                             "AND database_name = current_database()").fetchall())
    errs = []
    missing = sorted((set(TABLES.values()) | {"aoi_registry"}) - set(views))
    if missing:
        errs.append(f"database lacks view(s) {missing}")
    for name, sql in views.items():
        if "read_parquet" in (sql or "") and root + "/" not in sql:
            errs.append(f"database view {name} does not read this generation's parquet/")
    return errs


def _counts_vs_parquet(counts: dict, parquet_counts: Optional[dict]) -> list[str]:
    """Database counts against the Parquet footers — two independent sources of the same number."""
    if not parquet_counts:
        return []
    key = {"buildings": "buildings", "time_series": "subsidence", "environmental": "env_index",
           "coh_series": "coh_series"}
    return [f"{code}: database {k}={v} ≠ Parquet footer {parquet_counts.get((key[k], code))}"
            for code, c in sorted(counts.items()) for k, v in c.items()
            if parquet_counts.get((key[k], code)) not in (None, v)]


def validate_generation(gen_dir: Path, *, verify_checksums: bool = True, con=None, engine=None,
                        threads: Optional[int] = None) -> dict:
    """Validate a finalized generation from disk. Returns its manifest; raises DatasetError with
    every problem found. `con`: an already-open read-only connection to THIS generation's
    database (the API's serving connection), reused instead of opening a second one; otherwise the
    file is attached read-only to an engine (`engine`, or a new one). Checksum verification runs
    concurrently with the Parquet and database checks; every error of both is reported. `threads`:
    worker threads (default INSAR_VALIDATION_THREADS) — fewer use less memory at once."""
    threads = max(1, threads or VALIDATION_THREADS)
    errs: list[str] = []
    if not gen_dir.is_dir():
        raise DatasetError(f"generation {gen_dir.name} does not exist")
    for marker in (MARK_CANDIDATE, MARK_FAILED):
        if (gen_dir / marker).exists():
            errs.append(f"marked {marker[1:]} (not a finalized generation)")
    try:
        m = load_manifest(gen_dir)
    except DatasetError as e:
        raise DatasetError(f"generation {gen_dir.name} invalid", errs + [str(e)]) from None
    on_disk = {p.relative_to(gen_dir).as_posix(): p for p in _artifacts(gen_dir)}
    errs += _manifest_errors(gen_dir, m, on_disk)
    if errs:
        raise DatasetError(f"generation {gen_dir.name} invalid", errs)
    with ThreadPoolExecutor(max_workers=max(2, threads)) as pool:
        sums = pool.submit(_verify_artifacts, gen_dir, m, on_disk, threads) if verify_checksums else None
        try:
            aoi_entries = m["aois"]
            pq_counts: dict = {}
            p_errs, present = validate_parquet(gen_dir / "parquet", row_counts=pq_counts)
            errs += p_errs
            if set(aoi_entries) != present:
                errs.append(f"manifest AOIs {sorted(aoi_entries)} ≠ parquet AOIs {sorted(present)}")
            if not p_errs:
                try:
                    if con is not None:
                        errs += _database_checks(con, gen_dir, m, present, pq_counts, pool=pool, workers=threads)
                    else:
                        with _engine(engine) as eng, _attached(eng, gen_dir / DB_FILE, read_only=True) as c:
                            errs += _database_checks(c, gen_dir, m, present, pq_counts, catalog="g", pool=pool,
                                                     workers=threads)
                except Exception as e:
                    errs.append(f"database checks failed ({type(e).__name__}: {e})")
        finally:
            if sums is not None:
                errs = sums.result() + errs              # checksum findings first
    if errs:
        raise DatasetError(f"generation {gen_dir.name} invalid", errs)
    return m


# ---- candidates ----------------------------------------------------------------------------

def _actual_footprint_sources(parquet_dir: Path, codes: Iterable[str]) -> dict[str, str]:
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    out = {}
    for code in codes:
        f = next((parquet_dir / "buildings" / f"aoi={code}").glob("*.parquet"))
        vals = pc.unique(pq.ParquetFile(f).read(columns=["footprint_source"]).column("footprint_source")).to_pylist()
        out[code] = vals[0] if len(vals) == 1 else "mixed"
    return out


def write_registry(parquet_dir: Path) -> None:
    """aoi_registry.parquet for exactly the AOIs with a buildings partition. `footprint_source` is
    what the rows ARE (e.g. 'synthetic'), not what the AOI is configured to use eventually."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    present = _partitions(parquet_dir, "buildings")
    actual = _actual_footprint_sources(parquet_dir, present)
    rows = []
    for a in aoi_registry.REGISTRY:
        if a.code not in present:
            continue
        b = aoi_registry.bbox(a)
        rows.append({"aoi_code": a.code, "name": a.name, "center_lon": a.center_lon,
                     "center_lat": a.center_lat, "side_m": a.side_m, "phenomenon": a.phenomenon,
                     "footprint_source": actual[a.code], "narrative": a.narrative,
                     "bbox_minlon": b[0], "bbox_minlat": b[1], "bbox_maxlon": b[2], "bbox_maxlat": b[3],
                     "reference_lon": a.reference_lon, "reference_lat": a.reference_lat,
                     "reference_note": a.reference_note})
    pq.write_table(pa.Table.from_pylist(rows), parquet_dir / "aoi_registry.parquet")


def build_database(gen_dir: Path, generation_id: str, created_at: str, *, engine=None) -> None:
    """The generation's DuckDB: views over its own parquet/ and its identity row, built through an
    ATTACH of the caller's engine. The view SQL is init_db.sql verbatim minus its INSTALL / LOAD
    spatial statements (the views bind with core functions; the API loads spatial to serve)."""
    db = gen_dir / DB_FILE
    db.unlink(missing_ok=True)
    (gen_dir / (DB_FILE + ".wal")).unlink(missing_ok=True)
    sql = _SPATIAL_STMT.sub("", SQL_PATH.read_text()).replace(
        "${PARQUET_ROOT}", str((gen_dir / "parquet").resolve()))
    with _engine(engine) as eng, _attached(eng, db, read_only=False) as con:
        con.execute(sql)
        con.execute("CREATE TABLE dataset_generation AS SELECT ?::VARCHAR AS generation_id, "
                    "?::VARCHAR AS created_at", [generation_id, created_at])
        con.execute("CHECKPOINT g")
    if (gen_dir / (DB_FILE + ".wal")).exists():
        raise DatasetError(f"{generation_id}: database left a write-ahead log after checkpoint")


class Candidate:
    """A generation under construction. Writers put partitions in `parquet_dir`; `finalize` makes
    it a sealed, validated generation. Nothing here touches the active pointer."""

    def __init__(self, data_dir: Path, generation_id: str, base_manifest: Optional[dict]):
        self.data_dir = data_dir
        self.generation_id = generation_id
        self.dir = generation_dir(data_dir, generation_id)
        self.parquet_dir = self.dir / "parquet"
        self.base_manifest = base_manifest
        self.created_at = _now()

    @classmethod
    def create(cls, data_dir: Optional[Path] = None, *, base: Optional[str] = "active",
               carry_aois: Iterable[str] = ()) -> "Candidate":
        """A new candidate. `base='active'` carries the listed AOIs' partitions (and their manifest
        entries) over from the active generation, byte for byte; `base=None` starts empty."""
        data_dir = data_dir or default_data_dir()
        base_dir, base_manifest = None, None
        if base == "active":
            base_dir = active_generation_dir(data_dir)
            base_manifest = load_active_manifest(data_dir) if base_dir else None
        c = cls(data_dir, new_generation_id(), base_manifest)
        c.parquet_dir.mkdir(parents=True)
        (c.dir / MARK_CANDIDATE).write_text(c.created_at + "\n")
        carry = sorted(set(carry_aois))
        if carry and base_dir is None:
            raise DatasetError("cannot carry AOIs over: no active generation")
        for code in carry:
            for table in TABLES:
                src = base_dir / "parquet" / table / f"aoi={code}"
                if not src.is_dir():
                    raise DatasetError(f"active generation has no {table} partition for {code}")
                (c.parquet_dir / table).mkdir(exist_ok=True)
                _copytree_writable(src, c.parquet_dir / table / f"aoi={code}")
        c.carried = set(carry)
        print(f"[datasets] candidate {c.generation_id} created"
              + (f" (carrying {', '.join(carry)} from {base_manifest.get('generation_id')})" if carry else ""))
        return c

    carried: set = set()

    def _require_candidate(self) -> None:
        if not (self.dir / MARK_CANDIDATE).exists():
            raise DatasetError(f"{self.generation_id} is not a candidate (finalized generations are "
                               "never modified; create a new candidate)")

    def write_partition(self, table: str, aoi_code: str, tbl) -> Path:
        import pyarrow.parquet as pq
        self._require_candidate()
        out = self.parquet_dir / table / f"aoi={aoi_code}"
        out.mkdir(parents=True, exist_ok=True)
        for stale in out.glob("*.parquet"):
            stale.unlink()
        pq.write_table(tbl, out / "data.parquet", compression="zstd")
        return out / "data.parquet"

    def fail(self, reason: str) -> None:
        """Mark an UNFINISHED candidate failed. Never touches a finalized generation (one may be
        active: marking it would take the served dataset down)."""
        if self.dir.exists() and ((self.dir / MARK_CANDIDATE).exists() or (self.dir / MARK_FAILED).exists()):
            if not os.access(self.dir, os.W_OK):
                os.chmod(self.dir, 0o755)  # nosec B103: an unfinished candidate, to record its failure
            (self.dir / MARK_FAILED).write_text(reason[:4000] + "\n")

    def finalize(self, *, producer: dict, aoi_entries: Optional[dict] = None,
                 carry_manifest: Optional[dict] = None) -> "Path":
        self.finalize_timed(producer=producer, aoi_entries=aoi_entries, carry_manifest=carry_manifest)
        return self.dir

    def _entries(self, present: set[str], aoi_entries: Optional[dict], carry_manifest: Optional[dict]) -> dict:
        entries = {}
        source = carry_manifest if carry_manifest is not None else self.base_manifest
        for code in sorted(present):
            if aoi_entries and code in aoi_entries:
                entries[code] = json.loads(json.dumps(aoi_entries[code]))
            elif source and code in source.get("aois", {}):
                entries[code] = json.loads(json.dumps(source["aois"][code]))
                entries[code]["carried_from"] = source.get("generation_id")
            else:
                raise DatasetError(f"candidate {self.generation_id}: no provenance entry for {code} "
                                   "(an AOI without recorded provenance cannot be published)")
        return entries

    def _stamp(self, entries: dict, counts: dict) -> None:
        for code, e in entries.items():
            c = counts[code]
            e["counts"] = c
            e["generation_id"] = self.generation_id
            lay_count = {"footprints": c["buildings"], "building_heights": c["buildings"],
                         "environment_static": c["buildings"], "environmental_index": c["environmental"],
                         "velocity": c["time_series"], "displacement_time_series": c["time_series"],
                         "coherence": c["coh_series"], "horizontal_drift": c["time_series"],
                         "derived_indicators": c["buildings"]}
            for name, lay in e["layers"].items():
                lay["generation_id"] = self.generation_id
                lay["record_count"] = 0 if lay["classification"] == "unavailable" else lay_count.get(name, 0)
            e["status"] = prov.derive_status(e["layers"])

    def finalize_timed(self, *, producer: dict, aoi_entries: Optional[dict] = None,
                       carry_manifest: Optional[dict] = None) -> dict:
        """Registry + Parquet validation → DuckDB build → database, footprint and evidence validation
        through a fresh read-only attachment of the persisted file → manifest with the SHA-256 of
        every artifact → verification from disk (manifest as written, every checksum re-computed,
        artifact listing, Parquet footers) → seal. Raises DatasetError (and marks the candidate
        failed) on any problem.

        Returns timings in ms. The `*_ms` stage keys are consecutive wall-clock intervals summing to
        `total_ms`; hashing runs on worker threads during the database build and validation, and its
        own duration is reported separately as `checksum_busy_ms` (not part of the sum)."""
        t: dict[str, float] = {}
        busy = {"checksum_busy_ms": 0.0}
        clock = time.perf_counter

        def lap(key: str, t0: float) -> float:
            now = clock()
            t[key] = t.get(key, 0.0) + (now - t0) * 1000
            return now

        def hash_job(paths: list[Path]) -> dict[Path, str]:
            h0 = clock()
            try:
                return sha256_files(paths)
            finally:
                busy["checksum_busy_ms"] += (clock() - h0) * 1000
        entries: dict = {}
        try:
            self._require_candidate()
            t0 = clock()
            write_registry(self.parquet_dir)
            pq_counts: dict = {}
            errs, present = validate_parquet(self.parquet_dir, row_counts=pq_counts)
            if errs:
                raise DatasetError(f"candidate {self.generation_id}: Parquet validation failed", errs)
            entries = self._entries(present, aoi_entries, carry_manifest)
            t0 = lap("parquet_validation_ms", t0)
            with ThreadPoolExecutor(max_workers=max(2, VALIDATION_THREADS)) as pool, _engine() as eng:
                # The Parquet is complete: read-only from here on (also to DuckDB), hashed while the
                # database is built.
                seal(self.parquet_dir)
                parquet_arts = [p for p in _artifacts(self.dir) if self.parquet_dir in p.parents]
                h_parquet = pool.submit(hash_job, parquet_arts)
                t0 = lap("engine_ms", t0)
                build_database(self.dir, self.generation_id, self.created_at, engine=eng)
                t0 = lap("database_build_ms", t0)
                arts = _artifacts(self.dir)
                h_rest = pool.submit(hash_job, [p for p in arts if p not in set(parquet_arts)])
                with _attached(eng, self.dir / DB_FILE, read_only=True) as con:
                    d_errs = _identity_errors(con, self.dir, present)
                    r_errs, counts, stats = _row_checks(con, present, self.parquet_dir, catalog="g", pool=pool)
                    d_errs += r_errs + _counts_vs_parquet(counts, pq_counts)
                    if d_errs:
                        raise DatasetError(f"candidate {self.generation_id}: database validation failed", d_errs)
                    self._stamp(entries, counts)
                    ev_errs = [e for code in sorted(present)
                               for e in _evidence_checks(con, code, entries[code], stats[code])]
                    if ev_errs:
                        raise DatasetError(f"candidate {self.generation_id}: evidence validation failed", ev_errs)
                t0 = lap("database_validation_ms", t0)
                sums = {**h_parquet.result(), **h_rest.result()}
                t0 = lap("checksum_wait_ms", t0)
            # Manifest: provenance entries validated before anything is recorded.
            p_errs = [e for code, entry in sorted(entries.items()) for e in prov.validate_aoi_entry(code, entry)]
            if p_errs:
                raise DatasetError(f"candidate {self.generation_id}: provenance validation failed", p_errs)
            os.chmod(self.dir / DB_FILE, FILE_MODE)
            manifest = {
                "schema_version": SCHEMA_VERSION,
                "generation_id": self.generation_id,
                "created_at": self.created_at,
                "finalized_at": _now(),
                "producer": producer,
                "aois": entries,
                "totals": {k: sum(e["counts"][k] for e in entries.values())
                           for k in ("buildings", "time_series", "environmental", "coh_series")},
                "artifacts": [{"path": p.relative_to(self.dir).as_posix(), "sha256": sums[p],
                               "bytes": p.stat().st_size} for p in arts],
                "validation": {"parquet": "passed", "database": "passed", "provenance": "passed",
                               "evidence": "passed", "checksums": "recorded"},
            }
            path = self.dir / MANIFEST
            _write_durable(path, (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode())
            path.chmod(FILE_MODE)
            t0 = lap("manifest_ms", t0)
            # Verification from disk: the manifest as written, every artifact against its checksum
            # (re-hashed: the database checks ran between the two hashes, so they ran on exactly
            # these bytes), the artifact listing and the Parquet footers.
            m = load_manifest(self.dir)
            on_disk = {p.relative_to(self.dir).as_posix(): p for p in _artifacts(self.dir)}
            v_errs = _manifest_errors(self.dir, m, on_disk)
            h0 = clock()
            v_errs += _verify_artifacts(self.dir, m, on_disk)
            busy["verification_checksum_ms"] = (clock() - h0) * 1000
            v_errs += validate_parquet(self.dir / "parquet")[0]
            if v_errs:
                raise DatasetError(f"candidate {self.generation_id}: verification from disk failed", v_errs)
            t0 = lap("verification_ms", t0)
            seal(self.dir, top=False)
            (self.dir / MARK_CANDIDATE).unlink()
            try:
                os.chmod(self.dir, DIR_MODE)
            except OSError as e:            # protection only — the generation is valid without it
                print(f"[datasets] WARNING: {self.generation_id} not sealed ({e})", file=sys.stderr)
            _fsync_dir(self.dir)
            lap("finalization_ms", t0)
            t["total_ms"] = sum(t.values())
            t.update(busy)
        except BaseException as e:
            self.fail(f"{type(e).__name__}: {e}")
            print(f"[datasets] candidate {self.generation_id} FAILED: {e}", file=sys.stderr)
            raise
        print(f"[datasets] candidate {self.generation_id} finalized and validated "
              f"({', '.join(f'{c}={s}' for c, s in sorted((c, e['status']) for c, e in entries.items()))})")
        return t


# ---- publication ---------------------------------------------------------------------------

@contextmanager
def publication_lock(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(data_dir / LOCK), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PublishConflict("another publication is in progress (lock held); retry") from None
        yield
    finally:
        os.close(fd)


def _pointer_bytes(ptr: dict) -> bytes:
    return (json.dumps(ptr, indent=1, sort_keys=True) + "\n").encode()


def _replace_pointer(data_dir: Path, ptr: Optional[dict], stage: str) -> None:
    """Atomically make active.json `ptr` (None: remove it), durably."""
    target = data_dir / POINTER
    if ptr is None:
        target.unlink(missing_ok=True)
    else:
        for stale in data_dir.glob(POINTER + ".tmp-*"):
            stale.unlink(missing_ok=True)
        tmp = data_dir / f"{POINTER}.tmp-{os.getpid()}"
        _write_durable(tmp, _pointer_bytes(ptr))
        _checkpoint(f"{stage}:before-replace")
        os.replace(tmp, target)          # ← the publication boundary
    _checkpoint(f"{stage}:after-replace")
    _fsync_dir(data_dir)


def read_audit_log(data_dir: Optional[Path] = None) -> tuple[list[dict], int]:
    """(records, torn_lines). A torn line is a partial append cut by a crash; it is never a
    record: intent records are fsynced before the pointer changes, so it cannot be the only trace
    of a publication."""
    p = (data_dir or default_data_dir()) / LOG
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        return [], 0
    records, torn = [], 0
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            r = json.loads(line)
            if not isinstance(r, dict):
                raise ValueError
            records.append(r)
        except ValueError:
            torn += 1
    return records, torn


def _append_log(data_dir: Path, record: dict) -> None:
    """Append one JSON line and fsync it. A torn previous line (crash mid-append) is terminated
    first so it can never swallow this record."""
    path = data_dir / LOG
    new = not path.exists()
    fd = os.open(str(path), os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        size = os.fstat(fd).st_size
        prefix = b"\n" if size and os.pread(fd, 1, size - 1) != b"\n" else b""
        data = prefix + json.dumps(record, sort_keys=True).encode() + b"\n"
        _checkpoint("audit:write")
        written = os.write(fd, data)
        if written != len(data):
            raise OSError(errno.EIO, f"short write to {path} ({written}/{len(data)} bytes)")
        _checkpoint("audit:fsync")
        os.fsync(fd)
    finally:
        os.close(fd)
    if new:
        _fsync_dir(data_dir)


def _resolutions(records: list[dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in records:
        if r.get("txn") and r.get("event", "commit") in ("commit", "aborted"):
            out.setdefault(r["txn"], []).append(r.get("event", "commit"))
    return out


def _write_intent(data_dir: Path, intent: dict) -> None:
    p = data_dir / INTENT
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        data = json.dumps(intent, sort_keys=True).encode() + b"\n"
        _checkpoint("intent:write")
        if os.write(fd, data) != len(data):
            raise OSError(errno.EIO, f"short write to {p}")
        os.fsync(fd)
    finally:
        os.close(fd)
    _fsync_dir(data_dir)


def _clear_intent(data_dir: Path) -> None:
    (data_dir / INTENT).unlink(missing_ok=True)
    _fsync_dir(data_dir)


def recover(data_dir: Optional[Path] = None) -> dict:
    """Resolve an interrupted publication (idempotent; safe to run any time)."""
    data_dir = data_dir or default_data_dir()
    with publication_lock(data_dir):
        return _recover_locked(data_dir)


def _recover_locked(data_dir: Path) -> dict:
    """The pointer decides: it names the intent's txn → the publication happened (record its
    commit); otherwise it did not, or was undone (record it aborted). At most one resolution is
    ever recorded per txn, however often this runs or wherever it is interrupted."""
    p = data_dir / INTENT
    try:
        raw = p.read_bytes()
    except FileNotFoundError:
        return {"pending": False}
    try:
        intent = json.loads(raw)
        txn = str(intent["txn"])
    except (ValueError, KeyError, TypeError):
        # Cut while being written → never fsynced → the pointer was never replaced for it.
        intent, txn = {"action": "unknown", "generation_id": None}, "torn-" + hashlib.sha256(raw).hexdigest()[:16]
    ptr = read_pointer(data_dir)
    records, _ = read_audit_log(data_dir)
    done = _resolutions(records).get(txn, [])
    if ptr is not None and ptr.get("txn") == txn:
        outcome = "committed"
        if not done:
            _append_log(data_dir, {**ptr, "event": "commit", "action": intent.get("action", "activate"),
                                   "recovered": True, "recovered_at": _now()})
    else:
        outcome = "aborted"
        if not done:
            _append_log(data_dir, {"event": "aborted", "txn": txn, "generation_id": intent.get("generation_id"),
                                   "action": intent.get("action"), "recovered": True, "at": _now(),
                                   "active_generation_id": ptr["generation_id"] if ptr else None,
                                   "reason": "interrupted before the pointer was replaced, or the previous "
                                             "pointer was restored"})
    _checkpoint("recover:before-clear")
    _clear_intent(data_dir)
    print(f"[datasets] recovered interrupted publication {txn} of {intent.get('generation_id')}: {outcome}")
    return {"pending": True, "txn": txn, "outcome": outcome, "generation_id": intent.get("generation_id")}


def verify_audit(data_dir: Optional[Path] = None) -> dict:
    """Is the active pointer accounted for by the audit log, and is the log self-consistent?
    Read-only (the API calls it at startup)."""
    data_dir = data_dir or default_data_dir()
    problems: list[str] = []
    records, torn = read_audit_log(data_dir)
    pending = (data_dir / INTENT).exists()
    for txn, res in _resolutions(records).items():
        if len(res) > 1:
            problems.append(f"txn {txn} has {len(res)} resolutions {res}")
    try:
        ptr = read_pointer(data_dir)
    except DatasetError as e:
        return {"consistent": False, "problems": [str(e)], "pending_intent": pending, "torn_lines": torn,
                "records": len(records)}
    commits = [r for r in records if r.get("event", "commit") == "commit"]
    if ptr is not None:
        intent_txn = None
        if pending:
            try:
                intent_txn = json.loads((data_dir / INTENT).read_bytes()).get("txn")
            except (OSError, ValueError, AttributeError):
                intent_txn = None
        if ptr.get("txn") and ptr["txn"] == intent_txn:
            pass                                             # in flight / awaiting recovery
        elif not commits:
            problems.append(f"active generation {ptr['generation_id']} has no publication record")
        else:
            last = commits[-1]
            if (last.get("generation_id"), last.get("manifest_sha256"), last.get("txn")) != \
                    (ptr["generation_id"], ptr["manifest_sha256"], ptr.get("txn")):
                problems.append(f"active pointer ({ptr['generation_id']}, txn {ptr.get('txn')}) ≠ last "
                                f"publication record ({last.get('generation_id')}, txn {last.get('txn')})")
    return {"consistent": not problems, "problems": problems, "pending_intent": pending,
            "torn_lines": torn, "records": len(records)}


def _record(data_dir: Path, record: dict) -> bool:
    try:
        _append_log(data_dir, record)
        return True
    except Exception as e:  # noqa: BLE001 — an audit failure must not mask the original error
        print(f"[datasets] WARNING: could not record {record.get('event')} in {LOG}: {e}", file=sys.stderr)
        return False


def activate(data_dir: Optional[Path], gen, *, validated: bool = False, reason: str = "activate") -> dict:
    """Make generation `gen` (a directory or an id) the active one. The ONLY function that writes
    the pointer. Idempotent: activating the active generation changes nothing."""
    data_dir = data_dir or default_data_dir()
    gen_dir = gen if isinstance(gen, Path) else generation_dir(data_dir, gen)
    gid = gen_dir.name
    with publication_lock(data_dir):
        _recover_locked(data_dir)
        current = read_pointer(data_dir)
        manifest_sha = sha256_file(gen_dir / MANIFEST) if (gen_dir / MANIFEST).exists() else ""
        if current and current["generation_id"] == gid and current["manifest_sha256"] == manifest_sha:
            print(f"[datasets] {gid} is already active — nothing to do")
            return current
        if gen_dir.parent != data_dir / "generations":
            raise DatasetError(f"{gen_dir} is not a generation of {data_dir}")
        if not validated:
            try:
                validate_generation(gen_dir)
            except DatasetError as e:
                _record(data_dir, {"event": "rejected", "generation_id": gid, "action": reason, "at": _now(),
                                   "errors": (e.errors or [str(e)])[:20]})
                raise
        try:
            seal(gen_dir)                         # tighten generations finalized before sealing existed
        except OSError as e:
            print(f"[datasets] WARNING: could not seal {gid} ({e})", file=sys.stderr)
        txn = secrets.token_hex(8)
        ptr = {"schema_version": SCHEMA_VERSION, "generation_id": gid, "manifest_sha256": manifest_sha,
               "previous_generation_id": current["generation_id"] if current else None,
               "published_at": _now(), "txn": txn}
        intent = {"txn": txn, "action": reason, "generation_id": gid, "manifest_sha256": manifest_sha,
                  "previous_pointer": current, "started_at": _now(), "pid": os.getpid()}
        # 1. intent ------------------------------------------------------------------------------
        try:
            _checkpoint("intent:before")
            _write_intent(data_dir, intent)
        except Exception as e:
            (data_dir / INTENT).unlink(missing_ok=True)           # never durable → never acted on
            raise PublicationFailed(f"{gid} not published: the publication intent could not be "
                                    f"recorded ({e}); {current and current['generation_id']} stays active") from e
        # 2. pointer -----------------------------------------------------------------------------
        try:
            _replace_pointer(data_dir, ptr, "pointer")
        except Exception as e:
            try:
                now = read_pointer(data_dir)
            except DatasetError:
                now = None
            if now is not None and now.get("txn") == txn and not _undo(data_dir, intent, e):
                # Replaced, the durability step failed, and the old pointer could not be put back:
                # the intent stays and recovery records this publication as committed.
                raise PublicationIncomplete(
                    f"{gid} is active but publishing it did not complete ({type(e).__name__}: {e}); "
                    "run `python -m scripts.datasets recover`") from e
            if _record(data_dir, {"event": "aborted", "txn": txn, "generation_id": gid, "action": reason,
                                  "at": _now(), "reason": f"pointer not replaced: {type(e).__name__}: {e}",
                                  "active_generation_id": current["generation_id"] if current else None}):
                _clear_intent(data_dir)
            raise PublicationFailed(f"{gid} not published ({type(e).__name__}: {e}); "
                                    f"{current and current['generation_id']} stays active") from e
        # 3. commit ------------------------------------------------------------------------------
        try:
            _checkpoint("commit:before")
            _append_log(data_dir, {**ptr, "event": "commit", "action": reason})
        except Exception as e:
            _commit_failed(data_dir, intent, ptr, e)
        # 4. clear -------------------------------------------------------------------------------
        try:
            _checkpoint("clear:before")
            _clear_intent(data_dir)
        except Exception as e:  # noqa: BLE001 — committed; the leftover intent resolves to a no-op
            print(f"[datasets] WARNING: publication {txn} committed; intent not cleared ({e}). "
                  "`python -m scripts.datasets recover` removes it.", file=sys.stderr)
    print(f"[datasets] ACTIVE generation: {gid} (previous: {ptr['previous_generation_id']}). "
          "Restart the InSAR API to serve it (GET /health/dataset reports restart_required).")
    return ptr


def _undo(data_dir: Path, intent: dict, err: BaseException) -> bool:
    """Restore the pointer that was active before `intent`. True when restored durably."""
    try:
        _replace_pointer(data_dir, intent.get("previous_pointer"), "restore")
        return True
    except Exception as e2:  # noqa: BLE001
        print(f"[datasets] ERROR: could not restore the previous pointer after {err}: {e2}", file=sys.stderr)
        return False


def _commit_failed(data_dir: Path, intent: dict, ptr: dict, err: BaseException) -> None:
    txn, gid = intent["txn"], intent["generation_id"]
    prev = intent.get("previous_pointer")
    prev_id = prev["generation_id"] if prev else None
    records, _ = read_audit_log(data_dir)
    if txn in _resolutions(records):
        # The record reached the log but its fsync failed: durability unknown. Keep the new pointer
        # and the intent; recovery will either find the commit or write it — never a second one.
        raise PublicationIncomplete(
            f"{gid} is active; its publication record was written but not confirmed durable ({err}). "
            "Run `python -m scripts.datasets recover`.") from err
    if _undo(data_dir, intent, err):
        if _record(data_dir, {"event": "aborted", "txn": txn, "generation_id": gid, "action": intent["action"],
                              "at": _now(), "reason": f"audit record could not be written: {type(err).__name__}: {err}",
                              "active_generation_id": prev_id}):
            _clear_intent(data_dir)
        raise PublicationFailed(f"{gid} not published: its audit record could not be written ({err}); "
                                f"the previous active generation {prev_id} was restored") from err
    raise PublicationIncomplete(
        f"{gid} is active but its audit record could not be written ({err}) and the previous pointer "
        "could not be restored. The intent is kept: `python -m scripts.datasets recover` records the "
        "publication once the log is writable.") from err


def rollback(data_dir: Optional[Path] = None) -> dict:
    data_dir = data_dir or default_data_dir()
    ptr = read_pointer(data_dir)
    if not ptr or not ptr.get("previous_generation_id"):
        raise DatasetError("no previous generation recorded to roll back to")
    return activate(data_dir, ptr["previous_generation_id"], reason="rollback")


def list_generations(data_dir: Optional[Path] = None) -> list[dict]:
    data_dir = data_dir or default_data_dir()
    ptr = read_pointer(data_dir) or {}
    out = []
    for d in sorted((data_dir / "generations").glob("gen-*")):
        state = ("failed" if (d / MARK_FAILED).exists() else "candidate" if (d / MARK_CANDIDATE).exists()
                 else "finalized")
        out.append({"generation_id": d.name, "state": state, "active": d.name == ptr.get("generation_id"),
                    "previous": d.name == ptr.get("previous_generation_id")})
    return out


# ---- manifest entries for the two producers ------------------------------------------------

def _layer(classification: str, source: str, method: str, *, source_id: str = "", limitations=(),
           **extra) -> dict:
    return {"classification": classification, "source": source, "source_id": source_id,
            "method": method, "limitations": list(limitations), **extra}


def seeded_entry(aoi, footprint_source: str, *, producer_note: str = "") -> dict:
    """Manifest entry for an AOI produced by scripts/seed_synthetic.py: deformation is ALWAYS
    synthetic; footprints are external only when the rows carry an external source."""
    real_fp = footprint_source in ("open_buildings", "osm")
    fp_name = {"open_buildings": "Google Open Buildings", "osm": "OpenStreetMap"}.get(footprint_source, "")
    synth_note = "generated demonstration data (scripts/phenomena.py); NOT a satellite measurement"
    layers = {
        "footprints": _layer("external", fp_name, "ingested footprint polygons",
                             source_id=f"data/footprints/{aoi.code}.parquet", source_code=footprint_source,
                             limitations=["footprint source not independently verified in this repository"])
        if real_fp else _layer("synthetic", "phenomena.py", "generated building polygons",
                               source_code="synthetic", limitations=[synth_note]),
        "building_heights": _layer("derived", fp_name, "floor count × 3 m, imputed where absent",
                                   limitations=["heights imputed where the source has none"])
        if real_fp else _layer("synthetic", "phenomena.py", "generated", limitations=[synth_note]),
        "environment_static": _layer("external", "SoilGrids WRB; OpenStreetMap coastline/waterways",
                                     "per-building lookup (scripts/fetch_env_context.py)",
                                     source_id="data/raw/env",
                                     limitations=["cached source data not independently verified"])
        if real_fp else _layer("synthetic", "phenomena.py", "generated", limitations=[synth_note]),
        "environmental_index": _layer("synthetic", "phenomena.py", "generated anomaly series",
                                      limitations=[synth_note]),
        "velocity": _layer("synthetic", "phenomena.py", "generated", limitations=[synth_note]),
        "displacement_time_series": _layer("synthetic", "phenomena.py", "generated", limitations=[synth_note]),
        "coherence": _layer("synthetic", "phenomena.py", "generated", limitations=[synth_note]),
        "horizontal_drift": _layer("synthetic", "phenomena.py", "generated", limitations=[synth_note]),
        "derived_indicators": _layer("derived", "scripts/postprocess.py",
                                     "risk scores and block aggregates from the layers above",
                                     limitations=["derived from synthetic deformation: demonstration only"]),
    }
    entry = {
        "aoi_code": aoi.code,
        "producer": "seed_synthetic",
        "processing_mode": {"configured": aoi.processing_mode, "processed": "none"},
        "flight_directions": [],
        "acquisition_range": None,
        "reference": {"lon": aoi.reference_lon, "lat": aoi.reference_lat,
                      "method": "registry anchor (not used: no InSAR processed)", "note": aoi.reference_note},
        "footprint_source_configured": aoi.footprint_source,
        "limitations": [synth_note + " for velocity, displacement, coherence and drift",
                        prov.NO_SAFETY_CLAIM]
        + ([producer_note] if producer_note else []),
        "layers": layers,
    }
    entry["status"] = prov.derive_status(layers)
    return entry


# ---- legacy adoption -----------------------------------------------------------------------

def adopt_legacy(data_dir: Optional[Path] = None, *, activate_it: bool = False) -> Path:
    """Wrap the unversioned data/parquet (read, never modified) into a validated generation.
    Classification comes from the ROWS: the legacy sidecar is recorded as a claim, not trusted."""
    data_dir = data_dir or default_data_dir()
    src = data_dir / "parquet"
    if not (src / "buildings").is_dir():
        raise DatasetError(f"no legacy parquet at {src}")
    try:
        sidecar = json.loads((data_dir / "provenance.json").read_text())
    except (OSError, ValueError):
        sidecar = {}
    if any(v == "insar" for v in sidecar.values()):
        raise DatasetError("the legacy sidecar claims real InSAR for "
                           f"{sorted(k for k, v in sidecar.items() if v == 'insar')}; its lineage cannot "
                           "be verified from the legacy files — re-run scripts.join_insar to produce a "
                           "generation with recorded lineage")
    c = Candidate.create(data_dir, base=None)
    for table in TABLES:
        _copytree_writable(src / table, c.parquet_dir / table)
    present = sorted(_partitions(c.parquet_dir, "buildings"))
    actual = _actual_footprint_sources(c.parquet_dir, present)
    entries = {}
    for code in present:
        claim = sidecar.get(code, "unrecorded")
        note = (f"adopted from the unversioned legacy data; the legacy sidecar claimed {claim!r}"
                + (f", contradicted by row-level footprint_source={actual[code]!r}"
                   if claim == "partial" and actual[code] == "synthetic" else ""))
        entries[code] = seeded_entry(aoi_registry.by_code(code), actual[code], producer_note=note)
        entries[code]["producer"] = "legacy-adopt"
    c.finalize(producer={"tool": "datasets.adopt_legacy", "source": str(src)}, aoi_entries=entries)
    if activate_it:
        activate(data_dir, c.dir, validated=True, reason="adopt-legacy")
    return c.dir


# ---- CLI -----------------------------------------------------------------------------------

def status(data_dir: Optional[Path] = None) -> dict:
    data_dir = data_dir or default_data_dir()
    audit = verify_audit(data_dir)
    ptr = read_pointer(data_dir)
    if ptr is None:
        return {"active": None, "valid": False, "errors": ["no active generation published"], "audit": audit}
    gen = generation_dir(data_dir, ptr["generation_id"])
    try:
        m = validate_generation(gen)
        if sha256_file(gen / MANIFEST) != ptr["manifest_sha256"]:
            raise DatasetError("manifest does not match the active pointer")
        return {"active": ptr, "valid": True, "audit": audit, "protection": protection_state(gen),
                "aois": {c: {"status": e["status"], "processed_mode": e["processing_mode"]["processed"],
                             "layers": {n: l["classification"] for n, l in e["layers"].items()},
                             "counts": e["counts"]} for c, e in m["aois"].items()}}
    except DatasetError as e:
        return {"active": ptr, "valid": False, "errors": e.errors or [str(e)], "audit": audit}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scripts.datasets", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", type=Path, default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("list")
    v = sub.add_parser("validate")
    v.add_argument("generation_id")
    a = sub.add_parser("activate")
    a.add_argument("generation_id")
    sub.add_parser("rollback")
    sub.add_parser("recover")
    sub.add_parser("audit")
    s = sub.add_parser("seal")
    s.add_argument("generation_id")
    ad = sub.add_parser("adopt-legacy")
    ad.add_argument("--activate", action="store_true")
    args = ap.parse_args(argv)
    d = args.data_dir or default_data_dir()
    try:
        if args.cmd == "status":
            st = status(d)
            print(json.dumps(st, indent=1))
            return 0 if st["valid"] and st["audit"]["consistent"] else 1
        if args.cmd == "list":
            print(json.dumps(list_generations(d), indent=1))
            return 0
        if args.cmd == "validate":
            validate_generation(generation_dir(d, args.generation_id))
            print(f"{args.generation_id}: valid")
            return 0
        if args.cmd == "activate":
            activate(d, args.generation_id)
            return 0
        if args.cmd == "rollback":
            rollback(d)
            return 0
        if args.cmd == "recover":
            print(json.dumps(recover(d), indent=1))
            return 0
        if args.cmd == "audit":
            r = verify_audit(d)
            print(json.dumps(r, indent=1))
            return 0 if r["consistent"] else 1
        if args.cmd == "seal":
            g = generation_dir(d, args.generation_id)
            validate_generation(g)
            seal(g)
            print(json.dumps(protection_state(g), indent=1))
            return 0
        g = adopt_legacy(d, activate_it=args.activate)
        print(f"adopted legacy data as {g.name}" + (" (active)" if args.activate else " (not activated)"))
        return 0
    except DatasetError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
