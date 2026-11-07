"""Versioned dataset generations: candidate → validate → publish (one atomic pointer) → rollback.

    data/
      generations/<generation-id>/     immutable once finalized
          parquet/<table>/aoi=<code>/data.parquet, parquet/aoi_registry.parquet
          demo.duckdb                  views over THIS generation's parquet/ (absolute paths: a
                                       generation directory is never moved or renamed)
          manifest.json                layers, lineage, counts, checksums (docs/DATASETS.md)
      active.json                      THE publication boundary: {generation_id, manifest_sha256,
                                       previous_generation_id, published_at}
      publications.log                 append-only record of every activation
      .dataset.lock                    serializes publication (flock)

A candidate is built in its own generation directory (a `.candidate` marker says "unfinished").
`finalize` writes the registry, validates the Parquet, builds the DuckDB, writes the manifest
with SHA-256 checksums of every artifact, makes the files read-only, removes the marker, and
validates the WHOLE generation again from disk. Only `activate` changes what is served: under an
exclusive lock it re-validates (unless just validated), writes a temporary pointer, fsyncs it,
os.replace()s it over active.json (atomic on POSIX), and fsyncs the directory. Every reader
resolves exactly one generation from that one file, and the pointer pins the manifest's SHA-256,
so a database and a manifest of different generations can never be paired. Nothing is deleted:
the previous generation stays on disk and `rollback` re-activates it without rebuilding.

CLI (from backend/):
    python -m scripts.datasets status                    # active generation + validation
    python -m scripts.datasets list
    python -m scripts.datasets validate <generation-id>
    python -m scripts.datasets activate <generation-id>
    python -m scripts.datasets rollback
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
import secrets
import shutil
import sys
import time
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
MARK_CANDIDATE = ".candidate"
MARK_FAILED = ".failed"
# parquet table → the view that serves it
TABLES = {"buildings": "buildings", "subsidence": "subsidence_time_series",
          "env_index": "environmental_index", "coh_series": "coh_series"}


class DatasetError(RuntimeError):
    def __init__(self, msg: str, errors: Optional[list[str]] = None):
        self.errors = list(errors or [])
        super().__init__(msg + ("" if not self.errors else ": " + "; ".join(self.errors[:20])))


class PublishConflict(DatasetError):
    pass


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
    if "/" in generation_id or not generation_id.startswith("gen-"):
        raise DatasetError(f"invalid generation id {generation_id!r}")
    return data_dir / "generations" / generation_id


def active_generation_dir(data_dir: Optional[Path] = None) -> Optional[Path]:
    data_dir = data_dir or default_data_dir()
    ptr = read_pointer(data_dir)
    return None if ptr is None else generation_dir(data_dir, ptr["generation_id"])


def active_db_path(data_dir: Optional[Path] = None) -> Optional[Path]:
    g = active_generation_dir(data_dir)
    return None if g is None else g / "demo.duckdb"


def active_parquet_dir(data_dir: Optional[Path] = None) -> Optional[Path]:
    g = active_generation_dir(data_dir)
    return None if g is None else g / "parquet"


def load_manifest(gen_dir: Path) -> dict:
    try:
        return json.loads((gen_dir / "manifest.json").read_text())
    except (OSError, ValueError) as e:
        raise DatasetError(f"manifest of {gen_dir.name} unreadable") from e


def load_active_manifest(data_dir: Optional[Path] = None) -> Optional[dict]:
    """The active generation's manifest, checked against the pointer's SHA-256 (cheap: no
    artifact verification — validate_generation does that)."""
    data_dir = data_dir or default_data_dir()
    ptr = read_pointer(data_dir)
    if ptr is None:
        return None
    path = generation_dir(data_dir, ptr["generation_id"]) / "manifest.json"
    try:
        if sha256_file(path) != ptr["manifest_sha256"]:
            raise DatasetError(f"manifest of {ptr['generation_id']} does not match the active pointer")
    except OSError as e:
        raise DatasetError(f"manifest of {ptr['generation_id']} unreadable") from e
    return load_manifest(path.parent)


# ---- validation ----------------------------------------------------------------------------

def validate_parquet(parquet_dir: Path) -> tuple[list[str], set[str]]:
    """Schemas, partitions, identifiers. Returns (errors, AOI codes present)."""
    import pyarrow.parquet as pq
    errs: list[str] = []
    schemas = _schemas()
    present = {p.name.split("=", 1)[1] for p in (parquet_dir / "buildings").glob("aoi=*") if p.is_dir()}
    if not present:
        return [f"no buildings partitions under {parquet_dir}"], present
    known = {a.code for a in aoi_registry.REGISTRY}
    if present - known:
        errs.append(f"unknown AOI partition(s) {sorted(present - known)}")
    for table, schema in schemas.items():
        parts = {p.name.split("=", 1)[1] for p in (parquet_dir / table).glob("aoi=*") if p.is_dir()}
        if parts != present:
            errs.append(f"{table}: partitions {sorted(parts)} ≠ buildings partitions {sorted(present)}")
        for code in sorted(parts & present):
            files = sorted((parquet_dir / table / f"aoi={code}").glob("*.parquet"))
            if len(files) != 1:
                errs.append(f"{table}/aoi={code}: expected one data file, found {len(files)}")
                continue
            try:
                got = pq.read_schema(files[0])
                n = pq.ParquetFile(files[0]).metadata.num_rows
            except Exception as e:  # unreadable / truncated file
                errs.append(f"{table}/aoi={code}: unreadable ({type(e).__name__})")
                continue
            missing = [f.name for f in schema if f.name not in got.names]
            if missing:
                errs.append(f"{table}/aoi={code}: missing column(s) {missing}")
            wrong = [f.name for f in schema if f.name in got.names
                     and not got.field(f.name).type.equals(f.type)]
            if wrong:
                errs.append(f"{table}/aoi={code}: column type(s) differ from the schema: {wrong}")
            if n == 0:
                errs.append(f"{table}/aoi={code}: no rows")
    reg = parquet_dir / "aoi_registry.parquet"
    if not reg.exists():
        errs.append("aoi_registry.parquet missing")
    else:
        codes = set(pq.read_table(reg, columns=["aoi_code"]).column("aoi_code").to_pylist())
        if codes != present:
            errs.append(f"aoi_registry lists {sorted(codes)} but partitions are {sorted(present)}")
    return errs, present


def _db_checks(con, codes: Iterable[str]) -> tuple[list[str], dict]:
    """Views present, identifiers consistent, geometries valid; returns counts per AOI. One grouped
    query per check over all AOIs (per-AOI queries cost ~6× more on Parquet-backed views)."""
    errs: list[str] = []
    codes = sorted(codes)
    per: dict[str, dict] = {c: {} for c in codes}
    for table, view in TABLES.items():
        try:
            got = dict(con.execute(f"SELECT aoi_code, count(*) FROM {view} GROUP BY aoi_code").fetchall())  # nosec B608: constant view names
        except Exception as e:
            errs.append(f"view {view} unusable ({type(e).__name__})")
            got = {}
        for c in codes:
            per[c][table] = int(got.get(c, 0))
            if per[c][table] == 0:
                errs.append(f"{view} is empty for {c}")
    for c, dup, bad in con.execute("""
            SELECT aoi_code, count(*) - count(DISTINCT building_id),
                   count(*) FILTER (WHERE geom IS NULL OR ST_IsEmpty(geom) OR NOT ST_IsValid(geom))
              FROM buildings GROUP BY aoi_code""").fetchall():
        if dup:
            errs.append(f"{c}: {dup} duplicate building_id(s)")
        if bad:
            errs.append(f"{c}: {bad} missing, empty or invalid footprint geometr(y/ies)")
    for c, n in con.execute("""
            SELECT x.aoi_code, count(DISTINCT x.building_id) FROM (
                SELECT aoi_code, building_id FROM subsidence_time_series
                UNION ALL SELECT aoi_code, building_id FROM environmental_index) x
            ANTI JOIN buildings b ON b.aoi_code = x.aoi_code AND b.building_id = x.building_id
            GROUP BY x.aoi_code""").fetchall():
        if n:
            errs.append(f"{c}: {n} time-series / environmental building ids not in buildings")
    counts = {c: {"buildings": per[c]["buildings"], "time_series": per[c]["subsidence"],
                  "environmental": per[c]["env_index"], "coh_series": per[c]["coh_series"]} for c in codes}
    return errs, counts


def _evidence_checks(con, code: str, entry: dict) -> list[str]:
    """The rows must support what the manifest says about them."""
    errs: list[str] = []
    layers = entry["layers"]
    fp = layers["footprints"]
    sources = [r[0] for r in con.execute(
        "SELECT DISTINCT footprint_source FROM buildings WHERE aoi_code = ?", [code]).fetchall()]
    if fp["classification"] == "synthetic" and sources != ["synthetic"]:
        errs.append(f"{code}: footprints declared synthetic but rows say {sources}")
    if fp["classification"] == "external":
        src = fp.get("source_code")
        if sources != [src]:
            errs.append(f"{code}: footprints declared {src!r} but rows say {sources}")
        id_col = {"open_buildings": "open_buildings_id", "osm": "osm_id"}.get(src)
        if id_col is None:
            errs.append(f"{code}: unknown external footprint source {src!r}")
        else:
            n = con.execute(f"SELECT count(*) FROM buildings WHERE aoi_code = ? AND {id_col} IS NULL",  # nosec B608: constant column
                            [code]).fetchone()[0]
            if n:
                errs.append(f"{code}: {n} external footprints without a {id_col}")
    if layers["horizontal_drift"]["classification"] == "unavailable":
        n = con.execute("""SELECT count(*) FROM subsidence_time_series WHERE aoi_code = ?
                            AND isfinite(velocity_horizontal_ew_mm_yr)""", [code]).fetchone()[0]
        if n:
            errs.append(f"{code}: east-west drift declared unavailable but {n} rows carry a value")
    if layers["velocity"]["classification"] == "unavailable":
        n = con.execute("""SELECT count(*) FROM subsidence_time_series WHERE aoi_code = ?
                            AND isfinite(velocity_mm_yr)""", [code]).fetchone()[0]
        if n:
            errs.append(f"{code}: velocity declared unavailable but {n} rows carry a value")
    return errs


def _artifacts(gen_dir: Path) -> list[Path]:
    return sorted(p for p in gen_dir.rglob("*") if p.is_file() and p.name != "manifest.json"
                  and not p.name.startswith(".") and not p.name.endswith(".wal"))


def validate_generation(gen_dir: Path, *, verify_checksums: bool = True, con=None) -> dict:
    """Validate a finalized generation from disk. Returns its manifest; raises DatasetError with
    every problem found. `con`: an already-open read-only connection to THIS generation's
    database (the API's serving connection), reused instead of opening a second one."""
    import duckdb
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
    if m.get("schema_version") != SCHEMA_VERSION:
        errs.append(f"schema_version {m.get('schema_version')!r} unsupported")
    if m.get("generation_id") != gen_dir.name:
        errs.append(f"manifest generation_id {m.get('generation_id')!r} ≠ directory {gen_dir.name}")
    listed = {a["path"]: a for a in m.get("artifacts", []) if isinstance(a, dict) and "path" in a}
    on_disk = {str(p.relative_to(gen_dir)): p for p in _artifacts(gen_dir)}
    if set(listed) != set(on_disk):
        errs.append(f"artifacts differ from the manifest: missing {sorted(set(listed) - set(on_disk))}, "
                    f"unlisted {sorted(set(on_disk) - set(listed))}")
    if verify_checksums:
        for rel, p in sorted(on_disk.items()):
            a = listed.get(rel)
            if a is None:
                continue
            if p.stat().st_size != a.get("bytes") or sha256_file(p) != a.get("sha256"):
                errs.append(f"checksum mismatch: {rel}")
    aoi_entries = m.get("aois")
    if not isinstance(aoi_entries, dict) or not aoi_entries:
        errs.append("no AOI entries")
        aoi_entries = {}
    for code, entry in sorted(aoi_entries.items()):
        errs += prov.validate_aoi_entry(code, entry)
    if errs:
        raise DatasetError(f"generation {gen_dir.name} invalid", errs)
    p_errs, present = validate_parquet(gen_dir / "parquet")
    errs += p_errs
    if set(aoi_entries) != present:
        errs.append(f"manifest AOIs {sorted(aoi_entries)} ≠ parquet AOIs {sorted(present)}")
    own = con is None
    try:
        if own:
            con = duckdb.connect(str(gen_dir / "demo.duckdb"), read_only=True)
    except Exception as e:
        raise DatasetError(f"generation {gen_dir.name} invalid", errs + [f"database unopenable ({e})"]) from None
    try:
        con.execute("LOAD spatial;")
        row = con.execute("SELECT generation_id FROM dataset_generation").fetchall()
        if row != [(gen_dir.name,)]:
            errs.append(f"database generation {row} ≠ {gen_dir.name}")
        reg = {r[0] for r in con.execute("SELECT aoi_code FROM aoi_registry").fetchall()}
        if reg != present:
            errs.append(f"database aoi_registry {sorted(reg)} ≠ parquet AOIs {sorted(present)}")
        d_errs, counts = _db_checks(con, present)
        errs += d_errs
        for code in sorted(set(aoi_entries) & present):
            if aoi_entries[code].get("counts") != counts.get(code):
                errs.append(f"{code}: manifest counts {aoi_entries[code].get('counts')} ≠ database {counts.get(code)}")
            errs += _evidence_checks(con, code, aoi_entries[code])
    except Exception as e:
        errs.append(f"database checks failed ({type(e).__name__}: {e})")
    finally:
        if own:
            con.close()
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
        vals = pc.unique(pq.read_table(f, columns=["footprint_source"]).column("footprint_source")).to_pylist()
        out[code] = vals[0] if len(vals) == 1 else "mixed"
    return out


def write_registry(parquet_dir: Path) -> None:
    """aoi_registry.parquet for exactly the AOIs with a buildings partition. `footprint_source` is
    what the rows ARE (e.g. 'synthetic'), not what the AOI is configured to use eventually."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    present = {p.name.split("=", 1)[1] for p in (parquet_dir / "buildings").glob("aoi=*") if p.is_dir()}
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


def build_database(gen_dir: Path, generation_id: str, created_at: str) -> None:
    import duckdb
    db = gen_dir / "demo.duckdb"
    db.unlink(missing_ok=True)
    con = duckdb.connect(str(db))
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        con.execute(SQL_PATH.read_text().replace("${PARQUET_ROOT}", str((gen_dir / "parquet").resolve())))
        con.execute("CREATE TABLE dataset_generation AS SELECT ?::VARCHAR AS generation_id, "
                    "?::VARCHAR AS created_at", [generation_id, created_at])
        con.execute("CHECKPOINT")
    finally:
        con.close()


class Candidate:
    """A generation under construction. Writers put partitions in `parquet_dir`; `finalize` makes
    it an immutable, validated generation. Nothing here touches the active pointer."""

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
                shutil.copytree(src, c.parquet_dir / table / f"aoi={code}")
                for f in (c.parquet_dir / table / f"aoi={code}").rglob("*"):
                    if f.is_file():
                        f.chmod(0o644)
        c.carried = set(carry)
        print(f"[datasets] candidate {c.generation_id} created"
              + (f" (carrying {', '.join(carry)} from {base_manifest.get('generation_id')})" if carry else ""))
        return c

    carried: set = set()

    def write_partition(self, table: str, aoi_code: str, tbl) -> Path:
        import pyarrow.parquet as pq
        out = self.parquet_dir / table / f"aoi={aoi_code}"
        out.mkdir(parents=True, exist_ok=True)
        for stale in out.glob("*.parquet"):
            stale.unlink()
        pq.write_table(tbl, out / "data.parquet", compression="zstd")
        return out / "data.parquet"

    def fail(self, reason: str) -> None:
        if self.dir.exists():
            (self.dir / MARK_FAILED).write_text(reason[:4000] + "\n")

    def finalize(self, *, producer: dict, aoi_entries: Optional[dict] = None,
                 carry_manifest: Optional[dict] = None) -> "Path":
        self.finalize_timed(producer=producer, aoi_entries=aoi_entries, carry_manifest=carry_manifest)
        return self.dir

    def finalize_timed(self, *, producer: dict, aoi_entries: Optional[dict] = None,
                       carry_manifest: Optional[dict] = None) -> dict:
        """Registry → Parquet validation → DuckDB build → manifest + checksums → full validation
        from disk. Raises DatasetError (and marks the candidate failed) on any problem. Returns
        the phase timings in ms."""
        t: dict[str, float] = {}
        try:
            t0 = time.perf_counter()
            write_registry(self.parquet_dir)
            errs, present = validate_parquet(self.parquet_dir)
            t["parquet_validation_ms"] = (time.perf_counter() - t0) * 1000
            if errs:
                raise DatasetError(f"candidate {self.generation_id}: Parquet validation failed", errs)
            t0 = time.perf_counter()
            build_database(self.dir, self.generation_id, self.created_at)
            t["database_build_ms"] = (time.perf_counter() - t0) * 1000
            t0 = time.perf_counter()
            entries = {}
            source = carry_manifest if carry_manifest is not None else self.base_manifest
            for code in sorted(present):
                if aoi_entries and code in aoi_entries:
                    entries[code] = dict(aoi_entries[code])
                elif source and code in source.get("aois", {}):
                    entries[code] = dict(source["aois"][code])
                    entries[code]["carried_from"] = source.get("generation_id")
                else:
                    raise DatasetError(f"candidate {self.generation_id}: no provenance entry for {code} "
                                       "(an AOI without recorded provenance cannot be published)")
            import duckdb
            con = duckdb.connect(str(self.dir / "demo.duckdb"), read_only=True)
            try:
                con.execute("LOAD spatial;")
                d_errs, counts = _db_checks(con, present)
                if d_errs:
                    raise DatasetError(f"candidate {self.generation_id}: database validation failed", d_errs)
                for code in present:
                    entries[code]["counts"] = counts[code]
                    entries[code]["generation_id"] = self.generation_id
                    for lay in entries[code]["layers"].values():
                        lay["generation_id"] = self.generation_id
                    lay_count = {"footprints": counts[code]["buildings"],
                                 "building_heights": counts[code]["buildings"],
                                 "environment_static": counts[code]["buildings"],
                                 "environmental_index": counts[code]["environmental"],
                                 "velocity": counts[code]["time_series"],
                                 "displacement_time_series": counts[code]["time_series"],
                                 "coherence": counts[code]["coh_series"],
                                 "horizontal_drift": counts[code]["time_series"],
                                 "derived_indicators": counts[code]["buildings"]}
                    for name, lay in entries[code]["layers"].items():
                        lay["record_count"] = 0 if lay["classification"] == "unavailable" else lay_count.get(name, 0)
                    entries[code]["status"] = prov.derive_status(entries[code]["layers"])
            finally:
                con.close()
            for f in _artifacts(self.dir):
                f.chmod(0o444)
            manifest = {
                "schema_version": SCHEMA_VERSION,
                "generation_id": self.generation_id,
                "created_at": self.created_at,
                "finalized_at": _now(),
                "producer": producer,
                "aois": entries,
                "totals": {k: sum(e["counts"][k] for e in entries.values())
                           for k in ("buildings", "time_series", "environmental", "coh_series")},
                "artifacts": [{"path": str(p.relative_to(self.dir)), "sha256": sha256_file(p),
                               "bytes": p.stat().st_size} for p in _artifacts(self.dir)],
                "validation": {"parquet": "passed", "database": "passed", "provenance": "passed",
                               "checksums": "recorded"},
            }
            path = self.dir / "manifest.json"
            _write_durable(path, (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode())
            path.chmod(0o444)
            (self.dir / MARK_CANDIDATE).unlink()
            _fsync_dir(self.dir)
            t["manifest_ms"] = (time.perf_counter() - t0) * 1000
            t0 = time.perf_counter()
            validate_generation(self.dir)
            t["generation_validation_ms"] = (time.perf_counter() - t0) * 1000
            t["total_ms"] = sum(t.values())
        except Exception as e:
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


def activate(data_dir: Optional[Path], gen, *, validated: bool = False, reason: str = "activate") -> dict:
    """Make generation `gen` (a directory or an id) the active one. The ONLY function that writes
    the pointer. Idempotent: activating the active generation changes nothing."""
    data_dir = data_dir or default_data_dir()
    gen_dir = gen if isinstance(gen, Path) else generation_dir(data_dir, gen)
    gid = gen_dir.name
    with publication_lock(data_dir):
        current = read_pointer(data_dir)
        manifest_sha = sha256_file(gen_dir / "manifest.json") if (gen_dir / "manifest.json").exists() else ""
        if current and current["generation_id"] == gid and current["manifest_sha256"] == manifest_sha:
            print(f"[datasets] {gid} is already active — nothing to do")
            return current
        if not validated:
            validate_generation(gen_dir)
        if gen_dir.parent != data_dir / "generations":
            raise DatasetError(f"{gen_dir} is not a generation of {data_dir}")
        ptr = {"schema_version": SCHEMA_VERSION, "generation_id": gid, "manifest_sha256": manifest_sha,
               "previous_generation_id": current["generation_id"] if current else None,
               "published_at": _now()}
        for stale in data_dir.glob(POINTER + ".tmp-*"):
            stale.unlink(missing_ok=True)
        tmp = data_dir / f"{POINTER}.tmp-{os.getpid()}"
        _write_durable(tmp, (json.dumps(ptr, indent=1, sort_keys=True) + "\n").encode())
        os.replace(tmp, data_dir / POINTER)          # ← the publication boundary
        _fsync_dir(data_dir)
        with open(data_dir / LOG, "a") as log:
            log.write(json.dumps({**ptr, "action": reason}) + "\n")
            log.flush()
            os.fsync(log.fileno())
    print(f"[datasets] ACTIVE generation: {gid} (previous: {ptr['previous_generation_id']}). "
          "Restart the InSAR API to serve it (GET /health/dataset reports restart_required).")
    return ptr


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
                        "an absence of concerning observations is not evidence that a building is safe"]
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
        shutil.copytree(src / table, c.parquet_dir / table)
    present = sorted(p.name.split("=", 1)[1] for p in (c.parquet_dir / "buildings").glob("aoi=*"))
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
    ptr = read_pointer(data_dir)
    if ptr is None:
        return {"active": None, "valid": False, "errors": ["no active generation published"]}
    try:
        m = validate_generation(generation_dir(data_dir, ptr["generation_id"]))
        if sha256_file(generation_dir(data_dir, ptr["generation_id"]) / "manifest.json") != ptr["manifest_sha256"]:
            raise DatasetError("manifest does not match the active pointer")
        return {"active": ptr, "valid": True,
                "aois": {c: {"status": e["status"], "processed_mode": e["processing_mode"]["processed"],
                             "layers": {n: l["classification"] for n, l in e["layers"].items()},
                             "counts": e["counts"]} for c, e in m["aois"].items()}}
    except DatasetError as e:
        return {"active": ptr, "valid": False, "errors": e.errors or [str(e)]}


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
    ad = sub.add_parser("adopt-legacy")
    ad.add_argument("--activate", action="store_true")
    args = ap.parse_args(argv)
    d = args.data_dir or default_data_dir()
    try:
        if args.cmd == "status":
            s = status(d)
            print(json.dumps(s, indent=1))
            return 0 if s["valid"] else 1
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
        g = adopt_legacy(d, activate_it=args.activate)
        print(f"adopted legacy data as {g.name}" + (" (active)" if args.activate else " (not activated)"))
        return 0
    except DatasetError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
