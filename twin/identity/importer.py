"""Import of one M4 run (`pe-m4-inventory/2`) into the twin database: evidence only, never an asset.

    registration   one transaction: the run manifest (verbatim) as a dataset_generation, the processing run and its
                   hashed raw inputs, one provenance record per source layer and one for the candidate layer, the
                   logical run (m4_run), the import record with every dataset it expects, source releases and files
    load           per dataset, in dependency order, in batches of `batch_rows` file rows. ONE transaction per
                   batch: COPY into the staging table in chunks of `chunk_rows` → checks → INSERT … ORDER BY the
                   primary key … ON CONFLICT DO NOTHING into the final table → checkpoint row → staging emptied.
                   A batch is either entirely stored with its checkpoint, or not at all. A batch is written in
                   key order so that the large indexes are extended sequentially, not at random
    completion     one transaction: every dataset's rows reconcile with the manifest and the integrity checks are
                   zero → the import is closed (completed_at, reconciliation). Until then it is INCOMPLETE and
                   nothing of the run can be admitted

Interrupted at any point, the same command continues after the last checkpoint. Run again on a complete import it
changes nothing; with `replay=True` it pushes every row through staging again and proves nothing new is stored.
Memory is bounded by one chunk (the Parquet files are streamed, never read whole). The run directory is only read.
"""
from __future__ import annotations

import hashlib
import io
import json
import resource
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import EVIDENCE_CLASSES, IMPORTER_NAME, IMPORTER_VERSION, SOURCE_SYSTEM, SUPPORTED_OUTPUT_SCHEMAS
from . import datasets as D
from .keys import PROCESSING_RUN_ID_RE

FIXTURE_LIMITATION = "ARTIFICIAL TEST FIXTURE: not an observation of the real world, not a real place or building"


class Refused(RuntimeError):
    """A gate failed before anything was written by the refused step."""


class ImportFailed(RuntimeError):
    """A batch or the reconciliation failed: the batch was rolled back and the import stays incomplete."""


@dataclass
class Options:
    batch_rows: int = 500_000          # file rows per transaction (the checkpoint granularity)
    chunk_rows: int = 50_000           # file rows held in memory and sent per COPY (a batch is several chunks)
    memory_limit: str = "1GB"          # DuckDB reader
    threads: int = 2
    statement_timeout_s: int = 900     # for the importer's own statements (set per transaction)
    work_mem_mb: int = 256             # for the importer's own transactions (one session: sorting a batch by key)
    replay: bool = False               # a complete import: re-stage every row and prove nothing is inserted
    progress: bool = True              # one log line per committed batch (rows, rate) — what an operator watches
    lock_wait_s: int = 0               # wait this long for the run's import lock (after a killed importer its server
                                       # backend may still be finishing — and rolling back — the batch it was in)
    log: Callable[[str], None] = print
    # Test hook: called with (point, context) at 'before_commit' (inside the batch transaction) and 'after_commit'.
    # Raising from it simulates a failure at that point.
    fault: Optional[Callable[[str, dict], None]] = None


@dataclass
class Timings:
    seconds: dict = field(default_factory=lambda: {k: 0.0 for k in (
        "file_checksums", "registration", "extraction", "staging", "validation", "insertion", "commit", "finalization")})

    def add(self, phase: str, t0: float) -> float:
        now = time.perf_counter()
        self.seconds[phase] += now - t0
        return now


def sha256_file(path: Path, chunk: int = 1 << 22) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def peak_rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


# ---- the run directory (read-only) ------------------------------------------------------------------------------
def open_duck(memory_limit: str = "1GB", threads: int = 2):
    import duckdb
    con = duckdb.connect(":memory:")
    con.execute(f"SET memory_limit = '{memory_limit}'")
    con.execute(f"SET threads = {int(threads)}")
    con.execute("SET preserve_insertion_order = true")
    con.execute("LOAD spatial")          # installed for the M4 pipeline; loaded from the local cache, no network
    con.execute(r"""CREATE MACRO pg_arr(l) AS CASE WHEN l IS NULL THEN NULL ELSE '{' || array_to_string(
        list_transform(l, x -> '"' || replace(replace(x, '\', '\\'), '"', '\"') || '"'), ',') || '}' END""")
    return con


def read_manifest(run_dir: Path) -> tuple[dict, str]:
    path = Path(run_dir) / "run-manifest.json"
    if not path.is_file():
        raise Refused(f"{run_dir} has no run-manifest.json: only a complete M4 run can be imported")
    raw = path.read_bytes()
    man = json.loads(raw)
    if man.get("status") != "complete":
        raise Refused(f"the M4 run in {run_dir} is {man.get('status')!r}, not complete")
    if man.get("schema") not in SUPPORTED_OUTPUT_SCHEMAS:
        raise Refused(f"output schema {man.get('schema')!r} is not supported (supported: {', '.join(SUPPORTED_OUTPUT_SCHEMAS)})")
    rid = man.get("processing_run_id", "")
    if not PROCESSING_RUN_ID_RE.match(rid) or not man.get("execution_id"):
        raise Refused(f"manifest has no usable run identity (processing_run_id {rid!r})")
    return man, hashlib.sha256(raw).hexdigest()


def check_key_components(manifest: dict) -> None:
    """A source record key hashes source id, release, file hash, locator and record hash JOINED BY NEWLINES
    (twin_source_record_key). A source id or release containing a line break could make two different records
    hash the same text: such a manifest is refused. (Locators are checked per batch; hashes are hexadecimal.)"""
    for key, src in sorted((manifest.get("sources") or {}).items()):
        for name in ("source_id", "source_release"):
            value = str(src.get(name) or "")
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
                raise Refused(f"source {key!r}: {name} contains a control character — it cannot be part of a "
                              "source record key")


def plan(manifest: dict) -> list[dict]:
    """Every output dataset of the manifest with what the importer does with it. An unknown dataset is refused:
    nothing of a run is skipped silently."""
    out = []
    for o in manifest["outputs"]:
        name = o["dataset"]
        if name in D.DATASETS:
            disp, why = "load", "identity evidence"
        elif name in D.REGISTER_ONLY:
            disp, why = "register_only", D.REGISTER_ONLY[name]
        else:
            raise Refused(f"dataset {name!r} ({o['path']}) is not known to this importer; refusing rather than skipping it")
        out.append({"path": o["path"], "dataset": name, "source_key": o.get("source_key"), "county_key": o.get("county_key"),
                    "rows": int(o["rows"]), "bytes": int(o["bytes"]), "sha256": o["sha256"],
                    "content_digest": o["content_digest"], "disposition": disp, "reason": why})
    out.sort(key=lambda e: (D.DATASETS[e["dataset"]].order if e["disposition"] == "load" else 999, e["path"]))
    return out


def check_run_files(run_dir: Path, entries: list[dict]) -> list[str]:
    """Every dataset file is present with the size and SHA-256 the manifest records."""
    problems = []
    for e in entries:
        p = Path(run_dir) / e["path"]
        if not p.is_file():
            problems.append(f"{e['path']}: missing")
        elif p.stat().st_size != e["bytes"]:
            problems.append(f"{e['path']}: {p.stat().st_size} bytes, manifest says {e['bytes']}")
        elif sha256_file(p) != e["sha256"]:
            problems.append(f"{e['path']}: SHA-256 differs from the manifest")
    return problems


def file_columns(con, path: Path) -> list[str]:
    return [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{_q(path)}')").fetchall()]   # nosec B608  # DuckDB statement; only the file path (run_dir / manifest path) is interpolated, as a string literal with quotes doubled by _q


def _q(value) -> str:
    return str(value).replace("'", "''")


def check_columns(con, run_dir: Path, entries: list[dict]) -> None:
    for e in entries:
        if e["disposition"] != "load":
            continue
        ds = D.DATASETS[e["dataset"]]
        if ds.json_row:
            # every column of such a file is rendered by name (D.load_select): the names must be plain identifiers
            bad = D.unsafe_file_columns(file_columns(con, Path(run_dir) / e["path"]))
            if bad:
                raise Refused(f"{e['path']} has column name(s) that are not plain identifiers: {bad!r}")
            continue
        have = set(file_columns(con, Path(run_dir) / e["path"]))
        missing = [c for c in ds.file_columns() if c not in have]
        if missing:
            raise Refused(f"{e['path']} lacks column(s) {', '.join(missing)} of schema {SUPPORTED_OUTPUT_SCHEMAS[0]}")


def source_files(con, run_dir: Path, entries: list[dict]) -> list[dict]:
    """The raw files the run's occurrences came from (read from the occurrence datasets themselves)."""
    paths = [str(Path(run_dir) / e["path"]) for e in entries if e["dataset"] == "source_occurrences"]
    if not paths:
        return []
    files = "[" + ", ".join(f"'{_q(p)}'" for p in paths) + "]"
    cur = con.execute(f"""SELECT source_key, source_file, source_file_sha256, any_value(source_tile_id), any_value(locator_kind),
                                 count(DISTINCT locator_kind), count(*)
                            FROM read_parquet({files}) GROUP BY 1, 2, 3 ORDER BY 1, 2""")   # nosec B608  # DuckDB statement; `files` is a list of string literals (run_dir / manifest paths), each with quotes doubled by _q
    out = []
    for key, path, sha, tile, kind, kinds, n in cur.fetchall():
        if kinds != 1:
            raise Refused(f"source file {path} has occurrences with {kinds} locator kinds")
        out.append({"source_key": key, "path": path, "sha256": sha, "tile_id": tile, "locator_kind": kind, "occurrences": n})
    return out


def stream(con, path: Path, select: str, start_row: int, batch_rows: int):
    """File rows from `start_row` on, in file order, as (first_row, pyarrow.Table) of at most `batch_rows` rows."""
    import pyarrow as pa
    import pyarrow.compute as pc
    res = con.execute(f"SELECT {select}, file_row_number AS _row FROM read_parquet('{_q(path)}', file_row_number = true) "   # nosec B608  # DuckDB statement; `select` is D.load_select (module column definitions; file column names only after the plain-identifier check there), path quoted by _q, start row int()
                      f"WHERE file_row_number >= {int(start_row)}")
    reader = res.to_arrow_reader(batch_rows) if hasattr(res, "to_arrow_reader") else res.fetch_record_batch(batch_rows)
    buf, n, first = [], 0, start_row

    def emit():
        nonlocal buf, n, first
        table = pa.Table.from_batches(buf)
        rows = table.column("_row")
        lo, hi = pc.min(rows).as_py(), pc.max(rows).as_py()
        if lo != first or hi != first + n - 1:
            raise ImportFailed(f"{path.name}: rows {lo}..{hi} were read where {first}..{first + n - 1} were expected "
                               "(file order was not preserved)")
        out = (first, table.drop_columns(["_row"]))
        first, buf, n = first + n, [], 0
        return out

    for rb in reader:
        while rb.num_rows:
            take = min(batch_rows - n, rb.num_rows)
            buf.append(rb.slice(0, take))
            n += take
            rb = rb.slice(take)
            if n == batch_rows:
                yield emit()
    if n:
        yield emit()


def to_csv(table) -> io.BytesIO:
    import pyarrow.csv as pacsv
    buf = io.BytesIO()
    pacsv.write_csv(table, buf, pacsv.WriteOptions(include_header=False))   # NULL → empty; strings always quoted
    buf.seek(0)
    return buf


# ---- registration -----------------------------------------------------------------------------------------------
def _one(cur, sql: str, params=None):
    cur.execute(sql, params or {})
    row = cur.fetchone()
    return None if row is None else row[0]


def _all(cur, sql: str, params=None) -> list:
    cur.execute(sql, params or {})
    return cur.fetchall()


def _row_run_id(manifest: dict) -> str:
    """The processing_run_id written in the rows: a sample keeps its parent run's rows unchanged."""
    return (manifest.get("sample") or {}).get("parent_processing_run_id") or manifest["processing_run_id"]


def resolve_evidence_class(manifest: dict, evidence_class: Optional[str]) -> str:
    sample = manifest.get("sample")
    if sample:
        if evidence_class not in (None, "real_data_sample"):
            raise Refused("this run directory is a sample of a real run: its evidence class is real_data_sample")
        return "real_data_sample"
    if evidence_class not in ("real_data", "artificial_test_fixture"):
        raise Refused("state what the run is: --evidence-class real_data | artificial_test_fixture "
                      "(an artificial fixture must never be stored as real evidence)")
    return evidence_class


def _manifest_release_nos(cur, manifest: dict) -> list[int]:
    """release_no of every (source_id, source_release) the manifest names, as registered."""
    pairs = sorted({(s["source_id"], str(s.get("source_release") or "UNKNOWN")) for s in manifest["sources"].values()})
    if not pairs:
        return []
    cur.execute("SELECT r.release_no FROM source_release r WHERE (r.source_id, r.source_release) IN %s ORDER BY 1", (tuple(pairs),))
    return [r[0] for r in cur.fetchall()]


def _existing(cur, manifest: dict, msha: str) -> Optional[dict]:
    cur.execute("SELECT generation_uid::text, manifest_sha256 FROM dataset_generation WHERE source_system = %s "
                "AND external_generation_id = %s", (SOURCE_SYSTEM, manifest["execution_id"]))
    row = cur.fetchone()
    if row is None:
        return None
    if row[1] != msha:
        raise Refused(f"execution {manifest['execution_id']} is already registered with another manifest "
                      f"(sha256 {row[1][:12]}…, this file {msha[:12]}…): a changed manifest is not a repeat of the run")
    cur.execute("""SELECT i.import_uid::text, i.run_no, i.import_kind, i.completed_at IS NOT NULL, r.evidence_class
                     FROM m4_import i JOIN m4_run r ON r.run_no = i.run_no WHERE i.generation_uid = %s""", (row[0],))
    imp = cur.fetchone()
    if imp is None:      # cannot happen: generation and import are registered in one transaction
        raise Refused(f"generation {row[0]} has no import record")
    return {"generation_uid": row[0], "import_uid": imp[0], "run_no": imp[1], "import_kind": imp[2], "complete": imp[3],
            "evidence_class": imp[4]}


def _provenance(cur, gen: str, scope: str, layer: str, origin: str, source_id: str, classification: str, source_ref: str,
                run_uid: str, run_kind: str, method: str, limitations: list[str], basis: Optional[str] = None) -> str:
    return _one(cur, """
        INSERT INTO provenance (generation_uid, scope, layer, origin_class, basis_origins, source_id, source_classification,
                                source_ref, run_uid, run_kind, method, limitations, crs, quality)
        VALUES (%s, %s, %s, %s::data_origin, ARRAY[%s]::data_origin[], %s, %s, %s, %s, %s, %s, %s, 'EPSG:4326',
                '{"status": "NOT ASSESSED"}')
        RETURNING provenance_uid::text""",
                (gen, scope, layer, origin, basis or origin, source_id, classification, source_ref, run_uid, run_kind, method,
                 limitations))


def _register_generation(cur, run_dir: Path, manifest: dict, msha: str, evidence_class: str) -> tuple[str, str, Optional[str]]:
    """dataset_generation + processing runs + hashed inputs. Returns (generation, derivation run, simulation run)."""
    fixture = evidence_class == "artificial_test_fixture"
    producer = {"pipeline": manifest["pipeline"], "pipeline_version": manifest["pipeline_version"],
                "build_fingerprint": manifest.get("build_fingerprint"), "code": manifest.get("code"),
                "environment": manifest.get("environment"), "evidence_class": evidence_class,
                "importer": {"name": IMPORTER_NAME, "version": IMPORTER_VERSION}}
    gen = _one(cur, """
        INSERT INTO dataset_generation (source_system, external_generation_id, manifest_sha256, manifest_schema_version,
                                        created_at, producer, origin_summary, manifest)
        VALUES (%s, %s, %s, %s, %s, %s, %s::data_origin[], %s) RETURNING generation_uid::text""",
               (SOURCE_SYSTEM, manifest["execution_id"], msha, int(manifest["schema"].rsplit("/", 1)[1]),
                manifest["finished_utc"], json.dumps(producer),
                ["simulated", "derived"] if fixture else ["external_reference", "derived"], json.dumps(manifest)))
    scope = "m4:" + manifest["processing_run_id"]
    cur.execute("INSERT INTO publication_event (generation_uid, source_system, scope, action, reason) "
                "VALUES (%s, %s, %s, 'registered', %s)",
                (gen, SOURCE_SYSTEM, scope, f"M4 run manifest {msha[:12]}… registered for evidence import ({evidence_class})"))
    params = {"parameters": manifest["parameters"], "match_ruleset_id": manifest["match_ruleset"]["id"],
              "engine": manifest["engine"], "run_identity": manifest["run_identity"], "builds": manifest.get("builds"),
              "sample": manifest.get("sample")}
    run = _one(cur, """
        INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, parameters)
        VALUES (%s, %s, 'derivation', %s, %s, %s, %s) RETURNING run_uid::text""",
               (gen, scope, manifest["pipeline"], manifest["pipeline_version"], manifest["config_sha256"], json.dumps(params)))
    inputs = [(run, i["path"], i["sha256"], i.get("bytes"), "raw_input") for i in manifest.get("inputs", [])]
    xb = (manifest.get("boundary") or {}).get("crosscheck") or {}
    if xb.get("sha256") and xb.get("file"):
        inputs.append((run, "crosscheck:" + xb["file"], xb["sha256"], None, "crosscheck_boundary"))
    inputs.append((run, "run-manifest.json", msha, (Path(run_dir) / "run-manifest.json").stat().st_size, "m4_run_manifest"))
    cur.executemany("INSERT INTO processing_input (run_uid, input_path, sha256, bytes, role) VALUES (%s, %s, %s, %s, %s)", inputs)
    sim = None
    if fixture:
        sim = _one(cur, """
            INSERT INTO processing_run (generation_uid, scope, run_kind, tool, tool_version, config_id, missing_metadata)
            VALUES (%s, %s, 'simulation', 'artificial M4 acquisition fixture', NULL, NULL, '{tool_version,config_id}')
            RETURNING run_uid::text""", (gen, scope))
        cur.execute("""
            INSERT INTO simulation_run (run_uid, generator, generator_version, random_seed, seed_derivation, scenario, parameters,
                                        crs, units, missing_metadata)
            VALUES (%s, 'artificial M4 acquisition fixture', NULL, NULL, NULL, 'hand-built footprints for tests', '{}', 'EPSG:4326',
                    NULL, '{generator_version,random_seed,seed_derivation,units}')""", (sim,))
    return gen, run, sim


def _register_provenance(cur, gen: str, run: str, sim: Optional[str], manifest: dict, evidence_class: str,
                         source_keys: list[str]) -> None:
    fixture = evidence_class == "artificial_test_fixture"
    scope = "m4:" + manifest["processing_run_id"]
    origin = "simulated" if fixture else "external_reference"
    common = ["match thresholds are PROVISIONAL and uncalibrated (04 §3.3); no reference sample has assessed this run",
              "county membership uses the operational baseline boundary, not a legal one (ADR-0012)"]
    if fixture:
        common.insert(0, FIXTURE_LIMITATION)
    if manifest.get("sample"):
        common.append("deterministic SAMPLE of a real run: not the inventory, never a basis for production admission")
    for key in source_keys:
        src = manifest["sources"][key]
        lim = [f"licence as recorded, not verified: {src.get('licence_statement', 'UNKNOWN')}",
               f"observed range: {src.get('observed_range', 'UNKNOWN')}", *common]
        _provenance(cur, gen, scope, f"source_footprints:{key}", origin, src["source_id"],
                    "artificial fixture" if fixture else "external dataset", str(src.get("source_release") or "UNKNOWN"),
                    sim if fixture else run, "simulation" if fixture else "derivation",
                    "M4 ingest: source geometry kept verbatim, normalised footprint beside it (twin/inventory/ingest.py)", lim)
    _provenance(cur, gen, scope, "building_candidates", "derived", "m4.building_candidates",
                "artificial fixture" if fixture else "run-scoped candidate grouping", manifest["match_ruleset"]["id"],
                run, "derivation",
                "connected components of 'likely_same' pairs; candidate geometry is the representative member's, unmodified",
                ["a candidate is a grouping, not a building identity and not a merge decision", *common], basis=origin)


def _register(cur, run_dir: Path, manifest: dict, msha: str, evidence_class: str, entries: list[dict],
              files: list[dict], options: Options) -> dict:
    rid = manifest["processing_run_id"]
    sample = manifest.get("sample") or {}
    gen, run, sim = _register_generation(cur, run_dir, manifest, msha, evidence_class)
    cur.execute("SELECT run_no, evidence_class FROM m4_run WHERE processing_run_id = %s", (rid,))
    row = cur.fetchone()
    if row is None:
        run_no = _one(cur, """
            INSERT INTO m4_run (processing_run_id, evidence_class, subset_of, pipeline, output_schema, run_identity, config_sha256,
                                match_ruleset_id, match_ruleset, parameters, engine, crs)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING run_no""",
                      (rid, evidence_class, sample.get("parent_processing_run_id"), manifest["pipeline"], manifest["schema"],
                       json.dumps(manifest["run_identity"]), manifest["config_sha256"], manifest["match_ruleset"]["id"],
                       json.dumps(manifest["match_ruleset"]), json.dumps(manifest["parameters"]), json.dumps(manifest["engine"]),
                       json.dumps(manifest["crs"])))
    else:
        run_no = row[0]
        if row[1] != evidence_class:
            raise Refused(f"run {rid} is recorded as {row[1]}; it cannot be imported as {evidence_class}")
    importer = {"name": IMPORTER_NAME, "version": IMPORTER_VERSION, "batch_rows": options.batch_rows,
                "chunk_rows": options.chunk_rows}
    imp = _one(cur, """
        INSERT INTO m4_import (run_no, generation_uid, import_kind, execution_id, manifest_sha256, pipeline_version, importer)
        VALUES (%s, %s, 'evidence_load', %s, %s, %s, %s) RETURNING import_uid::text""",
               (run_no, gen, manifest["execution_id"], msha, manifest["pipeline_version"], json.dumps(importer)))
    cur.executemany("""
        INSERT INTO m4_import_dataset (import_uid, path, dataset, source_key, county_key, rows_expected, bytes, sha256,
                                       content_digest, disposition, disposition_reason)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    [(imp, e["path"], e["dataset"], e["source_key"], e["county_key"], e["rows"], e["bytes"], e["sha256"],
                      e["content_digest"], e["disposition"], e["reason"]) for e in entries])
    # source releases and files: a file must be one of the hashed inputs of the run
    inputs = {i["path"]: i for i in manifest.get("inputs", [])}
    source_keys = sorted({e["source_key"] for e in entries
                          if e["dataset"] in ("source_footprints", "source_occurrences") and e["source_key"]})
    for key in source_keys:
        src = manifest["sources"][key]
        cur.execute("""INSERT INTO source_release (source_id, source_release, release_evidence) VALUES (%s, %s, %s)
                       ON CONFLICT (source_id, source_release) DO NOTHING""",
                    (src["source_id"], str(src.get("source_release") or "UNKNOWN"), json.dumps(src)))
    for f in files:
        src = manifest["sources"].get(f["source_key"])
        known = inputs.get(f["path"])
        if src is None or known is None or known["sha256"] != f["sha256"]:
            raise Refused(f"source file {f['path']} of the occurrences is not a hashed input of the run manifest")
        cur.execute("""
            INSERT INTO source_file (release_no, file_sha256, file_path, bytes, tile_id, locator_kind)
            SELECT release_no, %s, %s, %s, %s, %s FROM source_release WHERE source_id = %s AND source_release = %s
            ON CONFLICT (release_no, file_sha256) DO NOTHING""",
                    (f["sha256"], f["path"], known.get("bytes"), f["tile_id"], f["locator_kind"], src["source_id"],
                     str(src.get("source_release") or "UNKNOWN")))
    _register_provenance(cur, gen, run, sim, manifest, evidence_class, source_keys)
    cur.execute("INSERT INTO m4_import_event (import_uid, event_type, detail) VALUES (%s, 'started', %s)",
                (imp, json.dumps({"run_dir": str(run_dir), "datasets": len(entries),
                                  "rows_expected": sum(e["rows"] for e in entries if e["disposition"] == "load")})))
    return {"generation_uid": gen, "import_uid": imp, "run_no": run_no, "import_kind": "evidence_load", "complete": False,
            "evidence_class": evidence_class}


def _equivalent_execution(cur, run_dir: Path, manifest: dict, msha: str, evidence_class: str, entries: list[dict],
                          run_no: int, load: Optional[tuple]) -> dict:
    """Another execution of an already imported run. Its datasets must be content-identical (row count and
    content digest per path) to the loaded ones; then it is recorded and loads nothing. Otherwise it is refused."""
    rid = manifest["processing_run_id"]
    if load is None or not load[1]:
        raise Refused(f"run {rid} already has an evidence import that is not complete; finish that one "
                      "(same run directory) before registering another execution of the run")
    have = {p: (n, dg) for p, n, dg in _all(cur, "SELECT path, rows_expected, content_digest FROM m4_import_dataset "
                                                 "WHERE import_uid = %s", (load[0],))}
    want = {e["path"]: (e["rows"], e["content_digest"]) for e in entries}
    diff = sorted(p for p in set(have) | set(want) if have.get(p) != want.get(p))
    if diff:
        reason = (f"execution {manifest['execution_id']} of run {rid} differs from the imported execution in "
                  f"{len(diff)} dataset(s), e.g. {diff[0]}: it is not an equivalent execution")
        cur.execute("INSERT INTO publication_event (source_system, scope, action, reason) VALUES (%s, %s, 'refused', %s)",
                    (SOURCE_SYSTEM, "m4:" + rid, reason))
        return {"refused": reason}
    gen, _run, _sim = _register_generation(cur, run_dir, manifest, msha, evidence_class)
    imp = _one(cur, """
        INSERT INTO m4_import (run_no, generation_uid, import_kind, execution_id, manifest_sha256, pipeline_version, importer,
                               completed_at, reconciliation)
        VALUES (%s, %s, 'equivalent_execution', %s, %s, %s, %s, clock_timestamp(), %s) RETURNING import_uid::text""",
               (run_no, gen, manifest["execution_id"], msha, manifest["pipeline_version"],
                json.dumps({"name": IMPORTER_NAME, "version": IMPORTER_VERSION}),
                json.dumps({"status": "PASS", "equivalent_to_import": load[0], "datasets_compared": len(want),
                            "basis": "row count and content digest of every dataset equal the loaded execution's"})))
    cur.execute("INSERT INTO m4_import_event (import_uid, event_type, detail) VALUES (%s, 'completed', %s)",
                (imp, json.dumps({"equivalent_to_import": load[0]})))
    return {"generation_uid": gen, "import_uid": imp, "run_no": run_no, "import_kind": "equivalent_execution",
            "complete": True, "evidence_class": evidence_class}


# ---- reconciliation ---------------------------------------------------------------------------------------------
# name → SQL returning one number that must be 0 (run_no bound as %(run_no)s).
INTEGRITY_CHECKS = {
    "footprints_whose_primary_occurrence_disagrees": """
        SELECT count(*) FROM m4_source_footprint f
          JOIN m4_source_occurrence o ON o.run_no = f.run_no AND o.source_record_key = f.source_record_key
         WHERE f.run_no = %(run_no)s AND (o.footprint_id <> f.footprint_id OR o.occurrence_role <> 'primary'
               OR o.record_disposition <> CASE f.status WHEN 'included' THEN 'included' ELSE 'excluded:' || f.exclusion_reason END)""",
    "occurrences_classified_into_a_county_without_footprint": """
        SELECT count(*) FROM m4_source_occurrence o
         WHERE o.run_no = %(run_no)s AND o.county_key IS NOT NULL AND NOT EXISTS (
               SELECT 1 FROM m4_source_footprint f WHERE f.run_no = o.run_no AND f.footprint_id = o.footprint_id)""",
    "excluded_occurrences_neither_footprint_nor_rejected_record": """
        SELECT count(*) FROM m4_source_occurrence o
         WHERE o.run_no = %(run_no)s AND left(o.record_disposition, 9) = 'excluded:'
           AND NOT EXISTS (SELECT 1 FROM m4_source_footprint f WHERE f.run_no = o.run_no AND f.footprint_id = o.footprint_id)
           AND NOT EXISTS (SELECT 1 FROM m4_rejected_record r WHERE r.run_no = o.run_no AND r.record_key = o.footprint_id)""",
    "included_footprints_in_no_candidate": """
        SELECT count(*) FROM m4_source_footprint f
         WHERE f.run_no = %(run_no)s AND f.status = 'included' AND NOT EXISTS (
               SELECT 1 FROM m4_candidate_member m WHERE m.run_no = f.run_no AND m.footprint_id = f.footprint_id)""",
    "members_that_are_not_included_footprints": """
        SELECT count(*) FROM m4_candidate_member m
          JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
         WHERE m.run_no = %(run_no)s AND f.status <> 'included'""",
    "candidates_whose_member_count_or_representative_disagrees": """
        SELECT count(*) FROM m4_candidate c
          LEFT JOIN (SELECT candidate_id, count(*) AS n, count(*) FILTER (WHERE is_representative) AS reps,
                            max(footprint_id) FILTER (WHERE is_representative) AS rep
                       FROM m4_candidate_member WHERE run_no = %(run_no)s GROUP BY candidate_id) m USING (candidate_id)
         WHERE c.run_no = %(run_no)s AND (m.n IS DISTINCT FROM c.member_count OR m.reps IS DISTINCT FROM 1
               OR m.rep IS DISTINCT FROM c.representative_footprint_id)""",
    "likely_same_pairs_that_span_two_candidates": """
        SELECT count(*) FROM m4_match_pair p
          JOIN m4_candidate_member a ON a.run_no = p.run_no AND a.footprint_id = p.a_footprint_id
          JOIN m4_candidate_member b ON b.run_no = p.run_no AND b.footprint_id = p.b_footprint_id
         WHERE p.run_no = %(run_no)s AND p.match_band = 'likely_same' AND a.candidate_id <> b.candidate_id""",
    "grouped_candidates_not_connected_by_likely_same_pairs": """
        SELECT count(*) FROM m4_candidate c
          LEFT JOIN (SELECT a.candidate_id, count(*) AS n FROM m4_match_pair p
                       JOIN m4_candidate_member a ON a.run_no = p.run_no AND a.footprint_id = p.a_footprint_id
                       JOIN m4_candidate_member b ON b.run_no = p.run_no AND b.footprint_id = p.b_footprint_id
                                                 AND b.candidate_id = a.candidate_id
                      WHERE p.run_no = %(run_no)s AND p.match_band = 'likely_same' GROUP BY a.candidate_id) l USING (candidate_id)
         WHERE c.run_no = %(run_no)s AND c.member_count > 1 AND coalesce(l.n, 0) < c.member_count - 1""",
    "source_record_keys_that_do_not_recompute": """
        SELECT count(*) FROM m4_source_occurrence o
          JOIN source_record r ON r.source_record_key = o.source_record_key
          JOIN source_file f ON f.file_no = r.file_no JOIN source_release sr ON sr.release_no = f.release_no
         WHERE o.run_no = %(run_no)s AND o.source_record_key IS DISTINCT FROM
               twin_source_record_key(sr.source_id, sr.source_release, f.file_sha256, r.source_locator, r.record_sha256)""",
    "footprints_and_footprint_keys_that_do_not_correspond": """
        SELECT abs((SELECT count(*) FROM m4_source_footprint WHERE run_no = %(run_no)s)
                   - (SELECT count(*) FROM m4_footprint_key WHERE run_no = %(run_no)s))""",
    "source_records_sharing_one_file_locator": """
        SELECT count(*) FROM (SELECT 1 FROM m4_source_occurrence o JOIN source_record r ON r.source_record_key = o.source_record_key
                               WHERE o.run_no = %(run_no)s GROUP BY r.file_no, r.source_locator HAVING count(*) > 1) x""",
    "footprint_geometries_that_differ_from_their_recorded_hash": """
        SELECT count(*) FROM m4_source_footprint f
         WHERE f.run_no = %(run_no)s AND f.geometry_sha256 <>
               encode(sha256(convert_to(upper(encode(ST_AsBinary(f.geom), 'hex')), 'UTF8')), 'hex')""",
    "candidate_geometries_that_differ_from_their_recorded_hash": """
        SELECT count(*) FROM m4_candidate c
         WHERE c.run_no = %(run_no)s AND c.geometry_sha256 <>
               encode(sha256(convert_to(upper(encode(ST_AsBinary(c.geom), 'hex')), 'UTF8')), 'hex')""",
    "admissions_without_an_asset": """
        SELECT count(*) FROM identity_admission a
         WHERE a.run_no = %(run_no)s AND NOT EXISTS (SELECT 1 FROM asset s WHERE s.asset_uid = a.asset_uid)""",
    # ---- added by importer 1.1.0 (M5.1b) ----
    "footprints_without_a_footprint_key": """
        SELECT count(*) FROM m4_source_footprint f
         WHERE f.run_no = %(run_no)s AND NOT EXISTS (
               SELECT 1 FROM m4_footprint_key k WHERE k.run_no = f.run_no AND k.footprint_id = f.footprint_id)""",
    "rejected_records_without_their_excluded_occurrence": """
        SELECT count(*) FROM m4_rejected_record r
         WHERE r.run_no = %(run_no)s AND NOT EXISTS (
               SELECT 1 FROM m4_source_occurrence o WHERE o.run_no = r.run_no AND o.footprint_id = r.record_key
                  AND o.record_disposition = 'excluded:' || r.exclusion_reason)""",
    "footprints_whose_source_differs_from_their_source_record": """
        SELECT count(*) FROM m4_source_footprint f
          JOIN source_record r ON r.source_record_key = f.source_record_key
          JOIN source_file sf ON sf.file_no = r.file_no JOIN source_release sr ON sr.release_no = sf.release_no
         WHERE f.run_no = %(run_no)s AND sr.source_id <> f.source_id""",
    "members_whose_source_differs_from_their_footprint": """
        SELECT count(*) FROM m4_candidate_member m
          JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
         WHERE m.run_no = %(run_no)s AND m.source_key <> f.source_key""",
    "source_files_of_the_run_that_are_not_hashed_inputs_of_its_manifest": """
        SELECT count(*) FROM (SELECT DISTINCT r.file_no FROM m4_source_occurrence o
                                JOIN source_record r ON r.source_record_key = o.source_record_key
                               WHERE o.run_no = %(run_no)s) u
          JOIN source_file sf ON sf.file_no = u.file_no
         WHERE NOT EXISTS (SELECT 1 FROM m4_import i JOIN processing_run pr ON pr.generation_uid = i.generation_uid
                             JOIN processing_input pi ON pi.run_uid = pr.run_uid
                            WHERE i.run_no = %(run_no)s AND i.import_kind = 'evidence_load' AND pi.role = 'raw_input'
                              AND pi.sha256 = sf.file_sha256)""",
    "rows_left_in_staging_by_this_import": """
        SELECT (SELECT count(*) FROM m4_stage_occurrence s WHERE s.import_uid = i.import_uid)
             + (SELECT count(*) FROM m4_stage_footprint s WHERE s.import_uid = i.import_uid)
             + (SELECT count(*) FROM m4_stage_rejected s WHERE s.import_uid = i.import_uid)
             + (SELECT count(*) FROM m4_stage_candidate s WHERE s.import_uid = i.import_uid)
             + (SELECT count(*) FROM m4_stage_member s WHERE s.import_uid = i.import_uid)
             + (SELECT count(*) FROM m4_stage_pair s WHERE s.import_uid = i.import_uid)
             + (SELECT count(*) FROM m4_stage_shared_origin s WHERE s.import_uid = i.import_uid)
             + (SELECT count(*) FROM m4_stage_coverage_flag s WHERE s.import_uid = i.import_uid)
             + (SELECT count(*) FROM m4_stage_diagnostic s WHERE s.import_uid = i.import_uid)
          FROM m4_import i WHERE i.run_no = %(run_no)s AND i.import_kind = 'evidence_load'""",
}
ACCOUNTING = {
    "occurrences_by_source_and_disposition": """
        SELECT sr.source_id, o.record_disposition, o.occurrence_role, count(*) FROM m4_source_occurrence o
          JOIN source_record r ON r.source_record_key = o.source_record_key JOIN source_file f ON f.file_no = r.file_no
          JOIN source_release sr ON sr.release_no = f.release_no
         WHERE o.run_no = %(run_no)s GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""",
    "footprints_by_source_county_and_status": """
        SELECT source_id, county_key, status, coalesce(exclusion_reason, ''), count(*) FROM m4_source_footprint
         WHERE run_no = %(run_no)s GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4""",
    "rejected_records_by_reason": """
        SELECT source_key, exclusion_reason, count(*) FROM m4_rejected_record WHERE run_no = %(run_no)s GROUP BY 1, 2 ORDER BY 1, 2""",
    "candidates_by_county_and_status": """
        SELECT county_key, candidate_status, review_required, count(*), sum(member_count)::bigint FROM m4_candidate
         WHERE run_no = %(run_no)s GROUP BY 1, 2, 3 ORDER BY 1, 2, 3""",
    "pairs_by_relation_and_band": """
        SELECT relation, match_band, count(*) FROM m4_match_pair WHERE run_no = %(run_no)s GROUP BY 1, 2 ORDER BY 1, 2""",
}


def _table_counts(cur, run_no: int) -> dict:
    out = {}
    for t in ("m4_source_occurrence", "m4_source_footprint", "m4_rejected_record", "m4_candidate", "m4_candidate_member",
              "m4_match_pair", "m4_shared_origin_pair", "m4_coverage_flag"):
        out[t] = _one(cur, f"SELECT count(*) FROM {t} WHERE run_no = %s", (run_no,))   # nosec B608  # t is one of the literal table names of the tuple above; run_no is bound
    for name, n in _all(cur, "SELECT dataset, count(*) FROM m4_diagnostic_record WHERE run_no = %s GROUP BY 1", (run_no,)):
        out[f"m4_diagnostic_record:{name}"] = n
    return out


def _m4_report_accounting(run_dir: Optional[Path], footprints: list, rejected: list, occurrences: list, manifest: dict) -> dict:
    """M4's own per-source input accounting (reports/source-accounting.json), compared with what was stored.
    Records outside the bbox prefilter are counted per file by M4 and never listed: that difference is expected
    and is quantified here, not hidden."""
    path = None if run_dir is None else Path(run_dir) / "reports" / "source-accounting.json"
    if path is None or not path.is_file():
        return {"status": "NOT_APPLICABLE", "reason": "the run directory has no reports/source-accounting.json "
                                                      "(a sample carries its own counts in the manifest)"}
    rep = json.loads(path.read_text())
    sid = {k: v["source_id"] for k, v in manifest["sources"].items()}
    rows, ok = [], True
    for s in rep.get("by_source", []):
        src = sid.get(s["source_key"])
        included = sum(n for i, _c, st, _r, n in footprints if i == src and st == "included")
        excluded = sum(n for i, _c, st, _r, n in footprints if i == src and st == "excluded") \
            + sum(n for k, _r, n in rejected if k == s["source_key"])
        outside_listed = sum(n for i, d, _role, n in occurrences if i == src and d == "outside_processing_extent")
        row = {"source_key": s["source_key"], "m4_rows_read": s["rows_read"], "m4_included": s["included"],
               "stored_included_footprints": included, "m4_excluded_with_reason": s["excluded_with_reason"],
               "stored_excluded_footprints_and_rejected_records": excluded,
               "m4_outside_processing_extent": s["outside_processing_extent"],
               "stored_outside_processing_extent_occurrences": outside_listed,
               "outside_extent_counted_by_m4_but_never_listed": s["outside_processing_extent"] - outside_listed,
               "m4_exact_duplicates": s["exact_duplicate_in_source"], "m4_variants": s["variant_of_footprint_in_source"],
               "m4_unaccounted": s["unaccounted"]}
        row["status"] = "PASS" if (included == s["included"] and excluded == s["excluded_with_reason"]
                                   and s["unaccounted"] == 0 and row["outside_extent_counted_by_m4_but_never_listed"] >= 0) else "FAIL"
        ok = ok and row["status"] == "PASS"
        rows.append(row)
    return {"status": "PASS" if ok else "FAIL", "by_source": rows,
            "note": "M4 lists only records inside its bbox prefilter (R1 contract); the rest are counted per file"}


def reconcile(cur, import_uid: str, run_no: int, manifest: dict, run_dir: Optional[Path]) -> dict:
    """Everything that must hold before an import is complete. Reads only."""
    datasets = []
    for path, name, disp, expected in _all(cur, """SELECT d.path, d.dataset, d.disposition, d.rows_expected
                                                     FROM m4_import_dataset d WHERE d.import_uid = %s ORDER BY d.path""", (import_uid,)):
        cur.execute(CHECKPOINT_CHAIN_SQL, (import_uid, path))
        batches, read, chain_ok = cur.fetchone()
        cur.execute("SELECT coalesce(sum(rows_inserted), 0)::bigint, coalesce(sum(rows_existing), 0)::bigint FROM m4_import_batch "
                    "WHERE import_uid = %s AND path = %s", (import_uid, path))
        stored, existing = cur.fetchone()
        if disp == "register_only":
            status = "REGISTERED"
        else:
            # every row of the manifest is read, checkpointed in one unbroken chain, and stored by this import
            status = "PASS" if (int(read) == expected and chain_ok and int(stored) == expected and int(existing) == 0) else "FAIL"
        datasets.append({"path": path, "dataset": name, "rows_expected": expected, "rows_checkpointed": int(read),
                         "batches": int(batches), "checkpoint_chain": "PASS" if chain_ok else "FAIL",
                         # A batch is one transaction: its rows are read from the file, staged (the COPY count is
                         # compared with the rows sent), checked (every row, one pass) and stored, or none of it is.
                         # So for checkpointed rows: read = staged = checked; the importer rejects no single row —
                         # a row that fails a check fails its whole batch, which is then not stored.
                         "rows_read": int(read), "rows_staged": int(read), "rows_checked": int(read),
                         "rows_stored": int(stored), "rows_already_present": int(existing), "rows_rejected_by_the_importer": 0,
                         "rows_outstanding": 0 if disp == "register_only" else expected - int(read), "status": status})
    counts = _table_counts(cur, run_no)
    expected_by_target: dict = {}
    for d in datasets:
        if d["status"] == "REGISTERED":
            continue
        ds = D.DATASETS[d["dataset"]]
        key = f"{ds.target}:{ds.name}" if ds.json_row else ds.target
        expected_by_target[key] = expected_by_target.get(key, 0) + d["rows_expected"]
    tables = [{"table": t, "rows_expected": n, "rows_stored": counts.get(t, 0),
               "status": "PASS" if counts.get(t, 0) == n else "FAIL"} for t, n in sorted(expected_by_target.items())]
    integrity = {name: int(_one(cur, sql, {"run_no": run_no})) for name, sql in INTEGRITY_CHECKS.items()}
    accounting = {name: [list(r) for r in _all(cur, sql, {"run_no": run_no})] for name, sql in ACCOUNTING.items()}
    m4 = _m4_report_accounting(run_dir, accounting["footprints_by_source_county_and_status"],
                               accounting["rejected_records_by_reason"], accounting["occurrences_by_source_and_disposition"],
                               manifest)
    admitted = _one(cur, "SELECT count(*) FROM identity_admission WHERE run_no = %s", (run_no,))
    xrefs = _one(cur, """SELECT count(*) FROM identity_admission_member m JOIN asset_xref x
                           ON x.asset_uid = m.asset_uid AND x.source_id = m.source_id AND x.external_id = m.source_record_key
                          WHERE m.run_no = %s""", (run_no,))
    ok = (all(d["status"] != "FAIL" for d in datasets) and all(t["status"] == "PASS" for t in tables)
          and all(v == 0 for v in integrity.values()) and m4["status"] != "FAIL")
    loaded = [d for d in datasets if d["status"] != "REGISTERED"]
    totals = {k: sum(d[k] for d in loaded) for k in ("rows_expected", "rows_read", "rows_staged", "rows_checked", "rows_stored",
                                                     "rows_already_present", "rows_rejected_by_the_importer",
                                                     "rows_checkpointed", "rows_outstanding")}
    totals["rows_reconciled"] = sum(t["rows_stored"] for t in tables if t["status"] == "PASS")
    totals["m4_rejected_records_stored_individually"] = counts.get("m4_rejected_record", 0)
    return {"status": "PASS" if ok else "FAIL", "importer": {"name": IMPORTER_NAME, "version": IMPORTER_VERSION},
            "totals": totals, "datasets": datasets, "tables": tables, "integrity": integrity,
            "accounting": accounting, "m4_source_accounting": m4, "admitted_assets": int(admitted),
            "source_cross_references_of_admitted_assets": int(xrefs),
            "source_records_first_stored_by_this_run": int(_one(cur, "SELECT count(*) FROM source_record WHERE first_run_no = %s",
                                                               (run_no,)))}


# ---- the import -------------------------------------------------------------------------------------------------
# The checkpoints of one dataset: next batch number, rows accounted for, and whether they form ONE chain — batch k
# starts at the row after batch k−1 ended, from row 0. (0008 refuses a checkpoint that would break the chain; this
# also covers checkpoints written before 0008.)
CHECKPOINT_CHAIN_SQL = """
    SELECT coalesce(max(batch_no) + 1, 0), coalesce(sum(rows_read), 0)::bigint, coalesce(bool_and(in_chain), true)
      FROM (SELECT batch_no, rows_read,
                   batch_no = row_number() OVER w - 1
                   AND first_row = coalesce(sum(rows_read) OVER (w ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS in_chain
              FROM m4_import_batch WHERE import_uid = %s AND path = %s WINDOW w AS (ORDER BY batch_no)) b"""


def _begin(cur, options: Options) -> None:
    cur.execute("SET LOCAL statement_timeout = %s", (f"{int(options.statement_timeout_s)}s",))
    cur.execute("SET LOCAL work_mem = %s", (f"{int(options.work_mem_mb)}MB",))      # one batch is sorted / held in memory


def _load_dataset(engine, con, run_dir: Path, entry: dict, ctx: dict, options: Options, timings: Timings,
                  replay: bool) -> dict:
    ds = D.DATASETS[entry["dataset"]]
    path = Path(run_dir) / entry["path"]
    with engine.connect() as conn:
        cur = conn.connection.cursor()
        cur.execute(CHECKPOINT_CHAIN_SQL, (ctx["import_uid"], entry["path"]))
        next_batch, done, chain_ok = cur.fetchone()
        conn.rollback()
    if not chain_ok:
        raise ImportFailed(f"{entry['path']}: the checkpoints of this dataset do not form one chain from row 0 "
                           "(a batch number or a first row is out of sequence); nothing was read — the import stays incomplete")
    next_batch, done = (0, 0) if replay else (int(next_batch), int(done))
    stats = {"path": entry["path"], "dataset": ds.name, "rows_expected": entry["rows"], "rows_already_checkpointed": done,
             "rows_read": 0, "rows_inserted": 0, "rows_existing": 0, "batches": 0, "seconds": 0.0}
    if done > entry["rows"]:
        raise ImportFailed(f"{entry['path']}: {done} rows are checkpointed but the manifest has {entry['rows']}")
    if done == entry["rows"]:
        return stats
    select = D.load_select(ds, file_columns(con, path))
    copy_cols = ", ".join(c.name for c in ds.cols)
    t_ds = time.perf_counter()
    chunks = stream(con, path, select, done, max(1, min(options.chunk_rows, options.batch_rows)))
    batch_no = next_batch
    while True:
        t0 = time.perf_counter()
        chunk = next(chunks, None)
        if chunk is None:
            timings.add("extraction", t0)
            break
        first_row, n, last = chunk[0], 0, False
        params = {"import_uid": ctx["import_uid"], "batch_no": batch_no, "run_no": ctx["run_no"],
                  "row_run_id": ctx["row_run_id"], "release_nos": ctx["release_nos"]}
        with engine.begin() as conn:
            cur = conn.connection.cursor()
            _begin(cur, options)
            cur.execute("SELECT set_config('twin.m4_import_uid', %s, true), set_config('twin.m4_batch_no', %s, true)",
                        (ctx["import_uid"], str(batch_no)))
            # one transaction = one batch: chunks of file rows are staged until the batch is full (memory holds one chunk)
            while True:
                rows_ = chunk[1].num_rows
                csv = to_csv(chunk[1])
                chunk = None
                t0 = timings.add("extraction", t0)
                cur.copy_expert(f"COPY {ds.stage} ({copy_cols}) FROM STDIN WITH (FORMAT csv)", csv)   # nosec B608  # stage table and column names are those of the Dataset definitions in datasets.py (module literals); rows travel as COPY data
                if cur.rowcount != rows_:
                    raise ImportFailed(f"{entry['path']} batch {batch_no}: {cur.rowcount} of {rows_} rows reached staging")
                del csv
                n += rows_
                t0 = timings.add("staging", t0)
                if n >= options.batch_rows:
                    break
                chunk = next(chunks, None)
                if chunk is None:
                    last = True
                    t0 = timings.add("extraction", t0)
                    break
            batch = "s.import_uid = %(import_uid)s AND s.batch_no = %(batch_no)s"
            found = []
            if ds.checks:                 # every row-level check in ONE pass over the staged batch
                cur.execute("SELECT " + ", ".join(f"count(*) FILTER (WHERE {pred})" for _label, pred in ds.checks)
                            + f" FROM {ds.stage} s WHERE {batch}", params)   # nosec B608  # predicates and stage table are module literals of datasets.py (ds.checks, ds.stage), `batch` is the literal above; values are bound
                found = [(bad, label) for bad, (label, _pred) in zip(cur.fetchone(), ds.checks) if bad]
            if ds.unique:
                bad = _one(cur, f"SELECT count(*) FROM (SELECT 1 FROM {ds.stage} s WHERE {batch} GROUP BY {ds.unique[1]} "
                                "HAVING count(*) > 1) x", params)   # nosec B608  # stage table and GROUP BY column list are module literals of datasets.py (ds.stage, ds.unique), `batch` is the literal above; values are bound
                if bad:
                    found.append((bad, ds.unique[0]))
            if found:
                raise ImportFailed(f"{entry['path']} batch {batch_no} (rows {first_row}..{first_row + n - 1}): "
                                   + "; ".join(f"{bad} {label}" for bad, label in found) + " — the batch was not stored")
            t0 = timings.add("validation", t0)
            cur.execute(ds.move, params)
            inserted = cur.rowcount
            if replay and inserted:
                raise ImportFailed(f"{entry['path']} batch {batch_no}: replay stored {inserted} row(s) that were missing from "
                                   "a complete import — the stored evidence was not complete; rolled back")
            if not replay and inserted != n:
                # A batch is stored with its checkpoint or not at all, so a first load finds none of its rows:
                # a row that is already there has the logical key of a row of an earlier batch (a duplicate in
                # the file set) or was stored outside a checkpoint. Either way the count cannot reconcile.
                raise ImportFailed(f"{entry['path']} batch {batch_no} (rows {first_row}..{first_row + n - 1}): {n - inserted} "
                                   f"of {n} rows were already stored under the same key — unexpected duplicate logical "
                                   "records; the batch was not stored")
            if not replay:
                cur.execute("INSERT INTO m4_import_batch (import_uid, path, batch_no, first_row, rows_read, rows_inserted, "
                            "rows_existing) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                            (ctx["import_uid"], entry["path"], batch_no, first_row, n, inserted, n - inserted))
            cur.execute(f"DELETE FROM {ds.stage} WHERE import_uid = %(import_uid)s AND batch_no = %(batch_no)s", params)   # nosec B608  # ds.stage is a staging table name literal of datasets.py; import_uid and batch_no are bound
            t0 = timings.add("insertion", t0)
            if options.fault:
                options.fault("before_commit", {"path": entry["path"], "batch_no": batch_no, "dataset": ds.name})
        t0 = timings.add("commit", t0)
        stats["rows_read"] += n
        stats["rows_inserted"] += inserted
        stats["rows_existing"] += n - inserted
        stats["batches"] += 1
        batch_no += 1
        if options.progress:
            at = done + stats["rows_read"]
            el = time.perf_counter() - t_ds
            options.log(f"  batch {batch_no - 1} of {entry['path']}: {at}/{entry['rows']} rows "
                        f"({100.0 * at / max(1, entry['rows']):.1f} %), {stats['rows_read'] / max(el, 1e-9):,.0f} rows/s, "
                        f"peak RSS {peak_rss_mb()} MB")
        if options.fault:
            options.fault("after_commit", {"path": entry["path"], "batch_no": batch_no - 1, "dataset": ds.name})
        if last:
            break
    stats["seconds"] = round(time.perf_counter() - t_ds, 3)
    if done + stats["rows_read"] != entry["rows"]:
        raise ImportFailed(f"{entry['path']}: {done + stats['rows_read']} rows were read, the manifest has {entry['rows']}")
    return stats


def import_run(engine, run_dir: Path, *, evidence_class: Optional[str] = None, options: Optional[Options] = None) -> dict:
    """Import (or continue, or replay) the M4 run in `run_dir`. `engine` is the twin runtime engine (twin_worker),
    already past the readiness gate. Returns a report; raises Refused / ImportFailed."""
    options = options or Options()
    log = options.log
    run_dir = Path(run_dir)
    timings = Timings()
    t_all = time.perf_counter()
    manifest, msha = read_manifest(run_dir)
    evidence_class = resolve_evidence_class(manifest, evidence_class)
    check_key_components(manifest)
    entries = plan(manifest)
    t0 = time.perf_counter()
    problems = check_run_files(run_dir, entries)
    timings.add("file_checksums", t0)
    if problems:
        raise Refused("the run directory does not match its manifest: " + "; ".join(problems[:5])
                      + (f" (+{len(problems) - 5} more)" if len(problems) > 5 else ""))
    rid = manifest["processing_run_id"]
    con = open_duck(options.memory_limit, options.threads)
    lock_conn = engine.connect()
    try:
        check_columns(con, run_dir, entries)
        lock = lock_conn.connection.cursor()
        deadline = time.monotonic() + max(0, int(options.lock_wait_s))
        while True:
            lock.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", ("twin.m4.import:" + rid,))
            if lock.fetchone()[0]:
                break
            lock_conn.connection.commit()
            if time.monotonic() >= deadline:
                raise Refused(f"another import of run {rid} is in progress (its session still holds the run's lock"
                              + (f" after {int(options.lock_wait_s)} s" if options.lock_wait_s else "") + ")")
            time.sleep(1.0)
        lock_conn.connection.commit()

        t0 = time.perf_counter()
        with engine.begin() as conn:
            cur = conn.connection.cursor()
            _begin(cur, options)
            state = _existing(cur, manifest, msha)
            resumed = state is not None and not state["complete"]
            if state is None:
                cur.execute("SELECT run_no FROM m4_run WHERE processing_run_id = %s", (rid,))
                row = cur.fetchone()
                load = None
                if row is not None:
                    cur.execute("SELECT import_uid::text, completed_at IS NOT NULL FROM m4_import WHERE run_no = %s "
                                "AND import_kind = 'evidence_load'", (row[0],))
                    load = cur.fetchone()
                if row is not None and load is not None:
                    state = _equivalent_execution(cur, run_dir, manifest, msha, evidence_class, entries, row[0], load)
                else:
                    state = _register(cur, run_dir, manifest, msha, evidence_class, entries,
                                      source_files(con, run_dir, entries), options)
            elif state["evidence_class"] != evidence_class:
                raise Refused(f"run {rid} is recorded as {state['evidence_class']}; it cannot be imported as {evidence_class}")
            elif resumed:
                cur.execute("INSERT INTO m4_import_event (import_uid, event_type, detail) VALUES (%s, 'resumed', %s)",
                            (state["import_uid"], json.dumps({"run_dir": str(run_dir)})))
        timings.add("registration", t0)
        if "refused" in state:       # the refusal itself was recorded (publication_event) and committed
            raise Refused(state["refused"])

        report = {"processing_run_id": rid, "execution_id": manifest["execution_id"], "manifest_sha256": msha,
                  "evidence_class": evidence_class, "import_uid": state["import_uid"], "import_kind": state["import_kind"],
                  "resumed": resumed, "batch_rows": options.batch_rows, "chunk_rows": options.chunk_rows, "datasets": []}
        if state["import_kind"] == "equivalent_execution":
            report.update(outcome="equivalent_execution_recorded", status="PASS")
            return _finish(report, timings, t_all)
        replay = bool(state["complete"] and options.replay)
        if state["complete"] and not replay:
            log(f"run {rid}: import {state['import_uid']} is already complete; nothing to do")
            report.update(outcome="already_complete", status="PASS")
            return _finish(report, timings, t_all)

        with engine.connect() as conn:
            cur = conn.connection.cursor()
            # The releases of THIS manifest only. A file can be present, byte for byte, in two releases of one
            # source (a new release that leaves a tile unchanged): each is its own source_file and gives its own
            # source record keys. Joining a staged row to every release of the source would store it once per
            # release (M5.1a defect, fixed in importer 1.1.0).
            release_nos = _manifest_release_nos(cur, manifest)
            conn.rollback()
        ctx = {"import_uid": state["import_uid"], "run_no": state["run_no"], "row_run_id": _row_run_id(manifest),
               "release_nos": release_nos}
        for e in entries:
            if e["disposition"] != "load":
                continue
            stats = _load_dataset(engine, con, run_dir, e, ctx, options, timings, replay)
            report["datasets"].append(stats)
            log(f"{'replayed' if replay else 'loaded'} {e['path']}: {stats['rows_read']} rows read "
                f"({stats['rows_inserted']} stored, {stats['rows_existing']} already present) in {stats['seconds']} s")

        t0 = time.perf_counter()
        with engine.begin() as conn:
            cur = conn.connection.cursor()
            _begin(cur, options)
            if replay:
                detail = {"rows_read": sum(d["rows_read"] for d in report["datasets"]),
                          "rows_inserted": sum(d["rows_inserted"] for d in report["datasets"])}
                cur.execute("INSERT INTO m4_import_event (import_uid, event_type, detail) VALUES (%s, 'replayed', %s)",
                            (state["import_uid"], json.dumps(detail)))
                report.update(outcome="replayed", status="PASS", replay=detail)
            else:
                rec = reconcile(cur, state["import_uid"], state["run_no"], manifest, run_dir)
                report["reconciliation"] = rec
                if rec["status"] == "PASS":
                    cur.execute("UPDATE m4_import SET completed_at = clock_timestamp(), reconciliation = %s WHERE import_uid = %s",
                                (json.dumps(rec), state["import_uid"]))
                    cur.execute("INSERT INTO m4_import_event (import_uid, event_type, detail) VALUES (%s, 'completed', %s)",
                                (state["import_uid"], json.dumps({"rows_checkpointed": sum(d["rows_checkpointed"]
                                                                                           for d in rec["datasets"]),
                                                                  "importer_version": IMPORTER_VERSION})))
                    report.update(outcome="completed", status="PASS")
                else:
                    cur.execute("INSERT INTO m4_import_event (import_uid, event_type, detail) VALUES (%s, 'verification_failed', %s)",
                                (state["import_uid"], json.dumps(_failures(rec))))
                    report.update(outcome="reconciliation_failed", status="FAIL")
        timings.add("finalization", t0)
        if report["status"] == "FAIL":
            _finish(report, timings, t_all)
            raise ImportFailed("the import did not reconcile and stays INCOMPLETE: " + json.dumps(_failures(rec))[:1500])
        return _finish(report, timings, t_all)
    finally:
        try:
            # A pooled connection outlives close(): the session lock is released explicitly (a no-op if it was
            # never taken), and the connection is discarded rather than returned to the pool.
            try:
                cur = lock_conn.connection.cursor()
                cur.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", ("twin.m4.import:" + rid,))
                lock_conn.connection.commit()
            except Exception:                                    # noqa: BLE001 — the session may already be gone
                pass   # nosec B110  # releasing the run's advisory lock is best effort; the session is discarded two lines below (invalidate), which releases the lock when the unlock could not be sent
            lock_conn.invalidate()
            lock_conn.close()
        finally:
            con.close()


def _failures(rec: dict) -> dict:
    return {"datasets": [d for d in rec["datasets"] if d["status"] == "FAIL"],
            "tables": [t for t in rec["tables"] if t["status"] != "PASS"],
            "integrity": {k: v for k, v in rec["integrity"].items() if v},
            "m4_source_accounting": rec["m4_source_accounting"] if rec["m4_source_accounting"]["status"] == "FAIL" else None}


def _finish(report: dict, timings: Timings, t_all: float) -> dict:
    report["seconds"] = {k: round(v, 3) for k, v in timings.seconds.items()}
    report["seconds"]["total"] = round(time.perf_counter() - t_all, 3)
    report["peak_rss_mb"] = peak_rss_mb()
    return report


def record_correction(engine, processing_run_id: str, *, note: str, actor: str) -> str:
    """A correction to an import's record is a new event beside it: the provenance itself is never edited."""
    if not note.strip() or not actor.strip():
        raise ValueError("a correction needs a note and an actor")
    with engine.begin() as conn:
        cur = conn.connection.cursor()
        cur.execute("""SELECT i.import_uid::text FROM m4_import i JOIN m4_run r USING (run_no)
                        WHERE r.processing_run_id = %s AND i.import_kind = 'evidence_load'""", (processing_run_id,))
        row = cur.fetchone()
        if row is None:
            raise Refused(f"run {processing_run_id} has no evidence import")
        return _one(cur, "INSERT INTO m4_import_event (import_uid, event_type, detail) VALUES (%s, 'correction', %s) "
                         "RETURNING event_uid::text", (row[0], json.dumps({"note": note, "actor": actor})))


# ---- verification -----------------------------------------------------------------------------------------------
def _digest(con, relation: str) -> tuple[int, str]:
    n, d = con.execute(f"SELECT count(*), coalesce(bit_xor(md5_number_lower(r::VARCHAR)), 0)::VARCHAR FROM {relation} r").fetchone()   # nosec B608  # DuckDB statement; `relation` is built only by deep_verify: read_csv of its own temp file (name is a hex digest, column spec from datasets.py) or a SELECT over D.verify_file_select with the path quoted by _q
    return int(n), str(d)


def deep_verify(engine, run_dir: Path, manifest: dict, run_no: int, entries: list[dict], options: Options,
                tmp_dir: Path) -> list[dict]:
    """Read every loaded dataset back from the database in the file's own layout and compare an order-independent
    digest of the rows with the file's: equal count and digest = nothing was lost or altered on the way in."""
    con = open_duck(options.memory_limit, options.threads)
    case = "CASE sr.source_id " + " ".join(
        f"WHEN '{_q(s['source_id'])}' THEN '{_q(k)}'" for k, s in sorted(manifest["sources"].items())) + " END"
    # The CASE text is passed through cur.mogrify with the query below: a '%' in a manifest source id or key must
    # stay a literal character there, never be read as a placeholder.
    case = case.replace("%", "%%")
    out = []
    try:
        for e in entries:
            if e["disposition"] != "load":
                continue
            ds = D.DATASETS[e["dataset"]]
            path = Path(run_dir) / e["path"]
            where = ["t.run_no = %(run_no)s"]
            if ds.json_row:
                where.append("t.dataset = %(dataset)s")
            if "source_key" in ds.partition:
                where.append(("t.source_key" if ds.name == "source_footprints" else case) + " = %(source_key)s")
            if "county_key" in ds.partition:
                where.append("t.county_key = %(county_key)s")
            sql = f"SELECT {D.verify_db_select(ds, case)} FROM {ds.db_from} WHERE {' AND '.join(where)}"   # nosec B608  # select list, FROM and WHERE are module literals of datasets.py / the lines above; the only manifest text is the CASE of source ids/keys, as string literals with quotes doubled (_q) and % doubled; values are bound by mogrify
            params = {"run_no": run_no, "dataset": ds.name, "source_key": e["source_key"], "county_key": e["county_key"],
                      "row_run_id": _row_run_id(manifest)}
            csv_path = tmp_dir / (hashlib.sha256(e["path"].encode()).hexdigest()[:16] + ".csv")
            with engine.connect() as conn:
                cur = conn.connection.cursor()
                _begin(cur, options)
                with open(csv_path, "wb") as f:
                    cur.copy_expert("COPY (" + cur.mogrify(sql, params).decode() + ") TO STDOUT WITH (FORMAT csv, NULL '\\N')", f)
                conn.rollback()
            cols = D.verify_columns(ds)
            spec = "{" + ", ".join(f"'{c.name}': '{D.DUCK_TYPE[c.kind]}'" for c in cols) + "}"
            db_n, db_d = _digest(con, f"read_csv('{_q(csv_path)}', header = false, columns = {spec}, nullstr = '\\N', "
                                      "quote = '\"', escape = '\"', allow_quoted_nulls = false, auto_detect = false, delim = ',')")
            csv_path.unlink()
            if e["rows"] == 0:       # an empty file has no typed geometry column to render; there is nothing to compare
                f_n, f_d = 0, "0"
            else:
                f_n, f_d = _digest(con, f"(SELECT {D.verify_file_select(ds, file_columns(con, path))} "   # nosec B608  # DuckDB statement; D.verify_file_select renders module column definitions (file column names only after the plain-identifier check in D.load_select), path quoted by _q
                                        f"FROM read_parquet('{_q(path)}'))")
            out.append({"path": e["path"], "rows_file": f_n, "rows_database": db_n, "digest_file": f_d, "digest_database": db_d,
                        "status": "PASS" if (f_n, f_d) == (db_n, db_d) else "FAIL"})
    finally:
        con.close()
    return out


def verify(engine, processing_run_id: str, *, run_dir: Optional[Path] = None, deep: bool = False,
           options: Optional[Options] = None, tmp_dir: Optional[Path] = None, record: bool = True) -> dict:
    """Re-run the reconciliation of a run's evidence import against the database as it is now. With `run_dir`
    the files are re-hashed against the stored manifest; with `deep` every row is read back and compared."""
    options = options or Options()
    with engine.connect() as conn:
        cur = conn.connection.cursor()
        _begin(cur, options)
        cur.execute("""SELECT i.import_uid::text, i.run_no, i.completed_at IS NOT NULL, i.manifest_sha256, g.manifest
                         FROM m4_import i JOIN m4_run r USING (run_no) JOIN dataset_generation g USING (generation_uid)
                        WHERE r.processing_run_id = %s AND i.import_kind = 'evidence_load'""", (processing_run_id,))
        row = cur.fetchone()
        if row is None:
            raise Refused(f"run {processing_run_id} has no evidence import")
        import_uid, run_no, complete, msha, manifest = row
        rec = reconcile(cur, import_uid, run_no, manifest, run_dir)
        conn.rollback()
    report = {"processing_run_id": processing_run_id, "import_uid": import_uid, "import_complete": bool(complete),
              "reconciliation": rec, "files": None, "deep": None}
    entries = plan(manifest)
    ok = rec["status"] == "PASS" and bool(complete)
    if run_dir is not None:
        man2, msha2 = read_manifest(Path(run_dir))
        problems = check_run_files(Path(run_dir), entries)
        if msha2 != msha:
            problems.insert(0, "run-manifest.json differs from the manifest stored with the import")
        report["files"] = {"status": "PASS" if not problems else "FAIL", "problems": problems, "files_checked": len(entries)}
        ok = ok and not problems
        if deep and not problems:
            import tempfile
            with tempfile.TemporaryDirectory(prefix="m5-verify-", dir=tmp_dir) as tmp:
                report["deep"] = deep_verify(engine, Path(run_dir), manifest, run_no, entries, options, Path(tmp))
            ok = ok and all(d["status"] == "PASS" for d in report["deep"])
    elif deep:
        raise Refused("a deep verification needs the run directory (the files the rows are compared with)")
    report["status"] = "PASS" if ok else "FAIL"
    if record:
        with engine.begin() as conn:
            cur = conn.connection.cursor()
            cur.execute("INSERT INTO m4_import_event (import_uid, event_type, detail) VALUES (%s, %s, %s)",
                        (import_uid, "verified" if ok else "verification_failed",
                         json.dumps({"deep": bool(report["deep"]), "files": bool(report["files"]),
                                     "failures": None if ok else _failures(rec)})))
    return report
