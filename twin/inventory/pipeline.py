"""The M4 run: stages, resumability, exports, manifest.

    <out_root>/<execution_id>/
        run-manifest.json      identity, versions, config, input checksums, outputs (rows, sha256, digest), stages
        state.json             stage completion (what --resume continues from)
        inventory/…            GeoParquet: source footprints (per source, per county), candidates, members
        diagnostics/…          match pairs, coverage (merge) flags, rejected records
        reference/…            H3 res-9 sampling frame
        reports/…              summary.json / summary.md and the detailed reports
        logs/run.log
        work/                  DuckDB work database + spill directory (removed on success unless --keep-work)

`processing_run_id` is a hash of what decides the rows (run_identity): the pipeline's MAJOR version, the output
schema and match ruleset, the engine versions, the parameters and the input checksums. A MINOR or PATCH release
— one that by contract leaves the rows of unchanged inputs as they were — keeps the id, so a failed execution
can be resumed and two executions compared across such a release. The exact release and code are recorded
(pipeline_version, code, build_fingerprint, builds) rather than hashed into the id. `execution_id` adds the
start time, so a re-execution never overwrites an earlier one; `compare` checks that two executions agree.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess  # nosec B404  # used only by code_identity() to run git: absolute path from shutil.which, fixed argument list, no shell
import tempfile
import traceback
from pathlib import Path

from . import MATCH_RULESET, OUTPUT_SCHEMA, PIPELINE_NAME, PIPELINE_VERSION, RUN_IDENTITY, ingest, matching, raw, reports
from .config import (BOUNDARY_SOURCE, COUNTIES, CROSSCHECK_BOUNDARY_SOURCE, LICENSING_STATE, METRIC_CRS, SOURCES,
                     STORAGE_CRS, RunConfig)
from .engine import (InventoryError, Timer, connect, content_digest, engine_versions, export_parquet, peak_rss_mb, rows,
                     sha256_file, sha256_json, sql_str, write_json)

PKG = Path(__file__).resolve().parent
REPO = PKG.parents[1]


def code_identity() -> dict:
    h = hashlib.sha256()
    files = sorted(p for p in PKG.glob("*.py"))
    for p in files:
        h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    out = {"code_sha256": h.hexdigest(), "files": [p.name for p in files], "git_sha": "UNKNOWN", "git_dirty": None}
    try:
        git = shutil.which("git")        # resolved once to an absolute path; without git the identity stays UNKNOWN
        if git is None:
            raise FileNotFoundError("git executable not found on PATH")
        out["git_sha"] = subprocess.run([git, "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True,  # nosec B603  # argument list, no shell: git resolved by shutil.which, fixed options and this package's own REPO path
                                        check=True, timeout=20).stdout.strip()
        st = subprocess.run([git, "-C", str(REPO), "status", "--porcelain", "--", str(PKG)], capture_output=True,  # nosec B603  # argument list, no shell: git resolved by shutil.which, fixed options and this package's own REPO / PKG paths
                            text=True, check=True, timeout=20).stdout.strip()
        out["git_dirty"] = bool(st)
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def compatibility_line(pipeline_version: str) -> str:
    """MAJOR of MAJOR.MINOR.PATCH — the part of the release that identifies a run (see run_identity)."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", str(pipeline_version))
    if not m:
        raise InventoryError(f"pipeline version {pipeline_version!r} is not MAJOR.MINOR.PATCH")
    return m.group(1)


def run_identity(*, engine: dict, params: dict, sources, inputs: dict, crosscheck_boundary_sha256: str | None,
                 code_sha256: str, pipeline_version: str | None = None) -> dict:
    """processing_run_id and what it is a hash of.

    Hashed (`identity`): everything that decides the rows — the pipeline and its compatibility line (the MAJOR
    version), the output schema and the match ruleset, the engine and extension versions, every parameter
    (coord_grid_deg among them), the selected sources and the SHA-256 of every input file.
    NOT hashed: the MINOR and PATCH parts of the version and the code hash. The contract of a MINOR/PATCH release
    is that the rows of unchanged inputs and parameters stay as they were (hardening, performance, reports); a
    change that alters rows raises MAJOR, the output schema or the ruleset — and with it the id. The release and
    the code are still on record: `build_fingerprint` is the id of (identity, pipeline_version, code), so two
    executions of the same run by different builds are told apart without being different runs."""
    version = PIPELINE_VERSION if pipeline_version is None else pipeline_version
    identity = {"scheme": RUN_IDENTITY, "pipeline": PIPELINE_NAME, "pipeline_compatibility": compatibility_line(version),
                "output_schema": OUTPUT_SCHEMA, "match_ruleset": MATCH_RULESET, "engine": engine, "params": params,
                "sources": list(sources), "inputs": inputs, "crosscheck_boundary_sha256": crosscheck_boundary_sha256,
                "storage_crs": STORAGE_CRS, "metric_crs": METRIC_CRS}
    config_hash = sha256_json(identity)
    build = sha256_json({"config_sha256": config_hash, "pipeline_version": version, "code_sha256": code_sha256})
    return {"processing_run_id": "m4run-" + config_hash[:16], "config_sha256": config_hash,
            "build_fingerprint": "m4build-" + build[:16], "pipeline_version": version, "code_sha256": code_sha256,
            "identity": identity}


def _guard_paths(cfg: RunConfig) -> None:
    rawp, outp = cfg.raw_root.resolve(), cfg.out_root.resolve()
    if outp == rawp or rawp in outp.parents or outp in rawp.parents:
        raise InventoryError(f"the output root ({outp}) and the raw acquisition directory ({rawp}) must be disjoint: "
                             "derived data is never written into the raw acquisition")


def _releases(manifest: dict, osm_info: dict | None) -> dict:
    rel = {k: v["source_release"] for k, v in SOURCES.items()}
    for f in manifest["files"]:
        m = re.search(r"/(\d{4}-\d{2}-\d{2})/", f.get("source_url") or "")
        if f["source"] == "microsoft" and m:
            rel["microsoft"] = m.group(1)
        m = re.search(r"/(v\d+)/", f.get("source_url") or "")
        if f["source"] == "google" and m:
            rel["google"] = m.group(1)
        if f["source"] == "project" and f.get("source_release"):
            rel["project"] = str(f["source_release"])      # project-held documents state their release in the manifest
    if osm_info and osm_info.get("header", {}).get("osmosis_replication_timestamp"):
        rel["osm"] = "extract-" + osm_info["header"]["osmosis_replication_timestamp"]
    return rel


class Run:
    def __init__(self, cfg: RunConfig, resume_dir: Path | None = None):
        self.cfg = cfg
        _guard_paths(cfg)
        self.code = code_identity()
        self.resume_dir = resume_dir
        self.dir: Path | None = None
        self.state: dict = {}
        self.log = logging.getLogger("m4")
        self.con = None

    # ---- lifecycle -------------------------------------------------------------------------
    def _open(self, ident: dict, inputs: dict) -> None:
        cfg, run_id = self.cfg, ident["processing_run_id"]
        build = {k: ident[k] for k in ("pipeline_version", "code_sha256", "build_fingerprint")}
        if self.resume_dir is not None:
            self.dir = self.resume_dir
            self.state = json.loads((self.dir / "state.json").read_text())
            if self.state["processing_run_id"] != run_id:
                raise InventoryError(
                    f"cannot resume {self.dir}: it belongs to {self.state['processing_run_id']} but the present inputs, "
                    f"parameters, engine and pipeline compatibility line give {run_id} — start a new run instead")
            if self.state.get("status") == "complete":
                raise InventoryError(f"{self.dir} is already complete; nothing to resume")
            self.state["resumed_utc"] = self.state.get("resumed_utc", []) + [_now()]
            self.state.setdefault("builds", []).append({"event": "resume", "utc": _now(), **build})
        else:
            started = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            self.dir = cfg.out_root / f"{run_id}-{started}"
            if self.dir.exists():
                raise InventoryError(f"{self.dir} already exists — refusing to overwrite an earlier execution")
            self.dir.mkdir(parents=True)
            self.state = {"processing_run_id": run_id, "execution_id": self.dir.name, "status": "running",
                          "started_utc": _now(), "builds": [{"event": "start", "utc": _now(), **build}], "stages": {}}
        self.build = build
        (self.dir / "logs").mkdir(exist_ok=True)
        handler = logging.FileHandler(self.dir / "logs" / "run.log")
        handler.setFormatter(logging.Formatter("%(asctime)sZ %(levelname)s %(message)s", "%Y-%m-%dT%H:%M:%S"))
        logging.Formatter.converter = __import__("time").gmtime
        self.log.handlers = [handler, logging.StreamHandler()]
        self.log.handlers[1].setFormatter(logging.Formatter("%(message)s"))
        self.log.setLevel(logging.INFO)
        self._save_state()
        work = self.dir / "work"
        self.con = connect(work / "work.duckdb", work / "tmp", cfg.memory_limit, cfg.threads)
        if len({b["build_fingerprint"] for b in self.state["builds"]}) > 1:
            self.log.info("resuming with another build of the same run: " + " → ".join(
                f"{b['pipeline_version']} ({b['build_fingerprint']})" for b in self.state["builds"])
                + "; completed stages keep the build that ran them (state.json / run-manifest.json: stages, builds)")

    def _save_state(self) -> None:
        # the checkpoint a resume continues from: on the device before the next stage starts
        write_json(self.dir / "state.json", self.state, durable=True)

    def stage(self, name: str, fn):
        """Run one stage once; a completed stage is skipped on resume and its recorded result reused."""
        done = self.state["stages"].get(name)
        if done and done.get("status") == "complete":
            self.log.info(f"[{name}] already complete — skipped (resume)")
            return done.get("result")
        self.log.info(f"[{name}] start")
        self.state["stages"][name] = {"status": "running", "started_utc": _now(),
                                      "attempts": (done or {}).get("attempts", 0) + 1,
                                      "pipeline_version": self.build["pipeline_version"],
                                      "build_fingerprint": self.build["build_fingerprint"]}
        self._save_state()
        try:
            with Timer() as t:
                result = fn()
        except Exception as exc:
            self.state["stages"][name].update(status="failed", error=f"{type(exc).__name__}: {exc}",
                                              traceback=traceback.format_exc(), failed_utc=_now())
            self.state["status"] = "failed"
            self._save_state()
            self.log.error(f"[{name}] FAILED: {type(exc).__name__}: {exc}")
            raise
        self.state["stages"][name].update(status="complete", seconds=t.seconds, peak_rss_mb=peak_rss_mb(),
                                          finished_utc=_now(), result=result)
        self.state["status"] = "running"
        self._save_state()
        self.log.info(f"[{name}] complete in {t.seconds:.1f}s (process peak RSS {peak_rss_mb():.0f} MB)")
        return result

    # ---- the run ---------------------------------------------------------------------------
    def execute(self) -> Path:
        cfg = self.cfg
        with Timer() as t_hash:
            before = raw.snapshot(cfg.raw_root)
        manifest = raw.load_manifest(cfg.raw_root)
        integrity = raw.verify_sources(cfg.raw_root, before, cfg.sources)
        src_files = {s: sorted((f for f in manifest["files"] if f["source"] == s), key=lambda f: f["path"])
                     for s in ("google", "microsoft", "project")}
        for s in cfg.sources:
            if s in src_files and not src_files[s]:
                raise InventoryError(f"source '{s}' was selected but the acquisition manifest lists no file for it")
        inputs = {f["path"]: before[f["path"]]["sha256"] for s in cfg.sources if s in src_files for f in src_files[s]}
        support = [raw.BOUNDARY_FILE, raw.BOUNDARY_META, raw.GOOGLE_TILES, raw.GOOGLE_THRESHOLDS, raw.MS_LICENSE]
        if "osm" in cfg.sources:
            support.append(raw.OSM_PBF)
        links_rel, _ = raw.microsoft_catalogue(cfg.raw_root)
        if links_rel:
            support.append(links_rel)
        for rel in support:
            if rel in before:
                inputs[rel] = before[rel]["sha256"]
        xcheck_sha = sha256_file(cfg.crosscheck_boundary) if cfg.crosscheck_boundary else None
        boot = connect(":memory:", cfg.out_root / ".probe-tmp", "512MB", 1)
        versions = engine_versions(boot)
        boot.close()
        shutil.rmtree(cfg.out_root / ".probe-tmp", ignore_errors=True)
        ident = run_identity(engine=versions, params=cfg.params.as_dict(), sources=cfg.sources, inputs=inputs,
                             crosscheck_boundary_sha256=xcheck_sha, code_sha256=self.code["code_sha256"])
        run_id, config_hash, version = ident["processing_run_id"], ident["config_sha256"], ident["pipeline_version"]
        self._open(ident, inputs)
        self.log.info(f"processing_run_id {run_id} (pipeline {version}, build {ident['build_fingerprint']}); "
                      f"execution directory {self.dir}")
        releases = _releases(manifest, integrity.get("osm"))
        file_sha = dict(inputs)
        ctx = {"raw_snapshot_seconds": t_hash.seconds}
        try:
            write_json(self.dir / "reports" / "source-integrity.json", {
                "checked_utc": _now(), "raw_root": str(cfg.raw_root), "hash_seconds": t_hash.seconds,
                "hashed_bytes": sum(v["bytes"] for v in before.values()), **integrity,
                "raw_files": before})
            bnd = self.stage("boundaries", lambda: ingest.load_boundaries(
                self.con, cfg.raw_root, cfg.crosscheck_boundary, cfg.params))
            bboxes = bnd["bboxes"]
            staged = {}
            if "google" in cfg.sources:
                def _g():
                    ingest.clear_source(self.con, "google")
                    r = ingest.stage_google(self.con, cfg.raw_root, src_files["google"], bboxes, self.log.info)
                    ingest.consolidate_occurrences(self.con, "google")
                    return r
                staged["google"] = self.stage("ingest:google", _g)
            if "microsoft" in cfg.sources:
                def _m():
                    ingest.clear_source(self.con, "microsoft")
                    r = ingest.stage_microsoft(self.con, cfg.raw_root, src_files["microsoft"], bboxes, self.log.info)
                    ingest.consolidate_occurrences(self.con, "microsoft")
                    return r
                staged["microsoft"] = self.stage("ingest:microsoft", _m)
            if "project" in cfg.sources:
                def _p():
                    ingest.clear_source(self.con, "project")
                    r = ingest.stage_project(self.con, cfg.raw_root, src_files["project"], bboxes, self.log.info)
                    ingest.consolidate_occurrences(self.con, "project")
                    return r
                staged["project"] = self.stage("ingest:project", _p)
            if "osm" in cfg.sources:
                def _o():
                    ingest.clear_source(self.con, "osm")
                    r = ingest.stage_osm(self.con, cfg.raw_root / raw.OSM_PBF, raw.OSM_PBF, bboxes, self.log.info,
                                         coord_grid_deg=cfg.params.coord_grid_deg)
                    ingest.consolidate_occurrences(self.con, "osm")
                    return r
                staged["osm"] = self.stage("ingest:osm", _o)

            def _fp():
                thr = cfg.raw_root / raw.GOOGLE_THRESHOLDS
                ingest.build_footprints(self.con, cfg.params, run_id, version, file_sha, releases,
                                        thr if thr.is_file() else None, log=self.log.info)
                return {"accounting": ingest.reconcile(self.con),
                        "footprints": self.con.execute("SELECT count(*) FROM footprint").fetchone()[0]}
            fp = self.stage("footprints", _fp)

            def _match():
                matching.build_pairs(self.con, cfg.params, sorted(COUNTIES))
                matching.build_coverage_flags(self.con, cfg.params)
                matching.build_shared_origin(self.con, cfg.params)
                return {"pairs": self.con.execute("SELECT count(*) FROM match_pair").fetchone()[0],
                        "coverage_flags": self.con.execute("SELECT count(*) FROM coverage_flag").fetchone()[0],
                        "suspected_shared_origin_pairs": self.con.execute("SELECT count(*) FROM shared_origin_pair").fetchone()[0]}
            mt = self.stage("matching", _match)

            def _cand():
                r = matching.build_candidates(self.con, cfg.params, run_id)
                matching.build_frame(self.con, cfg.params)
                r["frame_cells"] = self.con.execute("SELECT count(*) FROM h3_frame").fetchone()[0]
                return r
            self.stage("candidates", _cand)
            outputs = self.stage("export", self._export)
            ctx.update(integrity=integrity, boundaries=bnd, staged=staged, accounting=fp["accounting"], releases=releases,
                       manifest=manifest, matching=mt)
            rep = self.stage("reports", lambda: reports.write_all(self, ctx))

            after = raw.snapshot(cfg.raw_root)
            changes = raw.diff_snapshots(before, after)
            if changes:
                raise InventoryError("the raw acquisition directory changed during the run:\n  " + "\n  ".join(changes))
            self.con.close()
            self.con = None
            work_bytes = sum(p.stat().st_size for p in (self.dir / "work").rglob("*") if p.is_file())
            if not cfg.keep_work:
                shutil.rmtree(self.dir / "work")
            total = sum(s.get("seconds", 0) for s in self.state["stages"].values()) + t_hash.seconds
            perf = reports.performance(self, ctx, total, work_bytes, outputs)
            write_json(self.dir / "reports" / "performance.json", perf)
            self.state.update(status="complete", finished_utc=_now())
            self._save_state()
            write_json(self.dir / "run-manifest.json", {
                "schema": OUTPUT_SCHEMA, "pipeline": PIPELINE_NAME, "pipeline_version": version,
                "processing_run_id": run_id, "execution_id": self.dir.name, "config_sha256": config_hash,
                "run_identity": {
                    "scheme": RUN_IDENTITY, "pipeline_compatibility": ident["identity"]["pipeline_compatibility"],
                    "hashed": sorted(ident["identity"]),
                    "not_hashed": ["pipeline_version beyond MAJOR", "code (code.code_sha256, code.git_sha)"],
                    "contract": "a MINOR or PATCH release leaves the rows of unchanged inputs and parameters as they "
                                "were; a release that changes rows raises MAJOR, the output schema or the match ruleset"},
                "build_fingerprint": ident["build_fingerprint"], "builds": self.state["builds"],
                "status": "complete", "started_utc": self.state["started_utc"], "finished_utc": self.state["finished_utc"],
                "code": self.code, "engine": versions,
                "environment": {"python": platform.python_version(), "platform": platform.platform(),
                                "class": "DEV (05 §1.2: developer-machine results are never acceptance evidence for SRV-REF targets)"},
                "parameters": cfg.params.as_dict(),
                "parameter_status": "PROVISIONAL / PROPOSED — see twin/inventory/config.py",
                "match_ruleset": {"id": MATCH_RULESET, **matching.ruleset(cfg.params)},
                "crs": {"storage": STORAGE_CRS, "metric": METRIC_CRS,
                        "transform": f"PROJ via DuckDB spatial ST_Transform('{STORAGE_CRS}', '{METRIC_CRS}', always_xy := true)"},
                "sources": {k: {**SOURCES[k], "source_release": releases[k], **LICENSING_STATE} for k in cfg.sources},
                "boundary": {"baseline": {**BOUNDARY_SOURCE, "source_version": integrity["boundary"]["source_version"],
                                          "file": raw.BOUNDARY_FILE, "sha256": before[raw.BOUNDARY_FILE]["sha256"]},
                             "crosscheck": ({**CROSSCHECK_BOUNDARY_SOURCE, "file": str(cfg.crosscheck_boundary),
                                             "sha256": xcheck_sha} if cfg.crosscheck_boundary else None)},
                "raw_root": str(cfg.raw_root),
                "inputs": [{"path": k, "sha256": v, "bytes": before[k]["bytes"]} for k, v in sorted(inputs.items())],
                "raw_directory_unchanged": {"status": "PASS", "files_compared": len(before),
                                            "method": "size + mtime_ns + SHA-256 of every file before and after the run"},
                "outputs": outputs, "reports": rep,
                "stages": {k: {x: v.get(x) for x in ("status", "seconds", "peak_rss_mb", "attempts", "pipeline_version",
                                                     "build_fingerprint")}
                           for k, v in self.state["stages"].items()},
                "identity_scope": "footprint_id is source-scoped and content-derived; candidate_id is scoped to this "
                                  "processing_run_id. Neither is a permanent building identity (M5 mints wsp: IDs).",
            }, durable=True)
            self.log.info(f"run complete: {self.dir}")
            return self.dir
        except Exception as exc:
            self.state["status"] = "failed"
            self.state["error"] = f"{type(exc).__name__}: {exc}"
            self._save_state()
            self.log.error(f"run FAILED ({type(exc).__name__}: {exc}); diagnose with {self.dir}/state.json and logs/run.log; "
                           f"continue with: --resume {self.dir}")
            raise
        finally:
            if self.con is not None:
                self.con.close()

    # ---- exports ---------------------------------------------------------------------------
    def _export(self) -> list[dict]:
        con, out = self.con, []
        geo = f"geometry::GEOMETRY('{STORAGE_CRS}') AS geometry"

        def emit(dataset, select, order, rel, **extra):
            r = export_parquet(con, select, order, self.dir / rel)
            r["path"] = rel
            out.append({"dataset": dataset, **extra, **r})

        for s in self.cfg.sources:
            for county in sorted(COUNTIES):
                emit("source_footprints",
                     f"SELECT * EXCLUDE (g_utm, geometry), {geo} FROM footprint "
                     f"WHERE source_key = {sql_str(s)} AND county_key = {sql_str(county)}",  # nosec B608  # geo is built from the STORAGE_CRS constant; the source key and the config.COUNTIES key are quoted by sql_str
                     "h3_r5, footprint_id", f"inventory/source_footprints/source={s}/county={county}.parquet",
                     source_key=s, county_key=county, licence_id=SOURCES[s]["licence_id"])
            write_json(self.dir / f"inventory/source_footprints/source={s}/LICENCE.json", {
                "source_key": s, **{k: SOURCES[s][k] for k in ("source_id", "catalogue_ref", "name", "provider", "licence_id",
                                                               "licence_statement", "licence_evidence_files", "share_alike",
                                                               "attribution")},
                **LICENSING_STATE,
                "note": "These files hold records of this one source only. Recorded licence statements are not a legal "
                        "determination and no redistribution right is claimed (ADR-0008: OPEN)."})
            emit("source_occurrences", f"SELECT * FROM source_occurrence WHERE source_key = {sql_str(s)}",  # nosec B608  # only the source key (google/microsoft/osm from the run configuration) is interpolated, quoted by sql_str
                 "source_file, locator_value, occurrence_key", f"inventory/source_occurrences/source={s}/occurrences.parquet",
                 source_key=s, licence_id=SOURCES[s]["licence_id"])
            write_json(self.dir / f"inventory/source_occurrences/source={s}/LICENCE.json",
                       json.loads((self.dir / f"inventory/source_footprints/source={s}/LICENCE.json").read_text()))
        for county in sorted(COUNTIES):
            w = f"WHERE county_key = {sql_str(county)}"
            emit("building_candidates", f"SELECT * EXCLUDE (geometry), {geo} FROM candidate {w}", "h3_r5, candidate_id",  # nosec B608  # geo is built from the STORAGE_CRS constant; w is WHERE county_key = sql_str(a config.COUNTIES key)
                 f"inventory/building_candidates/county={county}.parquet", county_key=county)
            emit("candidate_members", f"SELECT * FROM candidate_member {w}", "candidate_id, footprint_id",  # nosec B608  # w is WHERE county_key = sql_str(a config.COUNTIES key)
                 f"inventory/candidate_members/county={county}.parquet", county_key=county)
            emit("match_pairs", f"SELECT * FROM match_pair {w}", "pair_id",  # nosec B608  # w is WHERE county_key = sql_str(a config.COUNTIES key)
                 f"diagnostics/match_pairs/county={county}.parquet", county_key=county)
        emit("coverage_flags", "SELECT * FROM coverage_flag", "footprint_id, other_source_key", "diagnostics/coverage_flags.parquet")
        emit("shared_origin_pairs", "SELECT * FROM shared_origin_pair", "pair_id", "diagnostics/shared_origin_pairs.parquet")
        if "osm" in self.cfg.sources:
            emit("osm_relations", "SELECT * EXCLUDE (geom) FROM osm_relation", "relation_id", "diagnostics/osm_relations.parquet")
            emit("osm_relation_members", "SELECT * FROM osm_relation_member", "relation_id, member_index",
                 "diagnostics/osm_relation_members.parquet")
        emit("rejected_records", "SELECT * FROM rejected_record", "source_key, record_key", "diagnostics/rejected_records.parquet")
        emit("h3_r9_frame", "SELECT * FROM h3_frame", "county_key, h3_r9", "reference/h3_r9_frame.parquet")
        emit("county_boundaries",
             f"SELECT county_key, name, iso, shape_id, 'baseline' AS role, geom::GEOMETRY('{STORAGE_CRS}') AS geometry FROM county",  # nosec B608  # only the STORAGE_CRS constant is interpolated
             "county_key", "reference/county_boundaries.parquet")
        return out


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_run(run_dir: Path) -> dict:
    man = run_dir / "run-manifest.json"
    if not man.is_file():
        state = run_dir / "state.json"
        status = json.loads(state.read_text()).get("status") if state.is_file() else "not a run directory"
        raise InventoryError(f"{run_dir} has no run-manifest.json (status: {status}); only complete runs can be read")
    return json.loads(man.read_text())


VERSION_COLUMN = "pipeline_version"     # the one output column that names the release that wrote the row


def compare_runs(a_dir: Path, b_dir: Path) -> dict:
    """Two executions agree when they have the same processing_run_id and every output dataset has the
    same row count and content digest (file SHA-256 is reported too).

    Two executions of the same run by DIFFERENT releases (a MINOR/PATCH release keeps the id) cannot have equal
    digests where a dataset carries the release in a column of its own. Those datasets — only those, and only
    then — are read again and compared without that column: equal rows apart from `pipeline_version` agree
    (`content_equal_ignoring_pipeline_version`), and the report says how many datasets agreed only in that way."""
    a, b = load_run(a_dir), load_run(b_dir)
    key = lambda o: o["path"]   # noqa: E731
    ao, bo = {key(o): o for o in a["outputs"]}, {key(o): o for o in b["outputs"]}
    rows_ = []
    for p in sorted(set(ao) | set(bo)):
        x, y = ao.get(p), bo.get(p)
        rows_.append({"path": p, "rows_a": x and x["rows"], "rows_b": y and y["rows"],
                      "content_equal": bool(x and y and x["rows"] == y["rows"] and x["content_digest"] == y["content_digest"]),
                      "file_sha256_equal": bool(x and y and x["sha256"] == y["sha256"])})
    same_id = a["processing_run_id"] == b["processing_run_id"]
    versions = {"a": a.get("pipeline_version"), "b": b.get("pipeline_version")}
    cross_version = versions["a"] != versions["b"]
    recheck = [r for r in rows_ if cross_version and same_id and not r["content_equal"] and r["rows_a"] is not None
               and r["rows_a"] == r["rows_b"]]
    if recheck:
        with tempfile.TemporaryDirectory(prefix="m4-compare-") as tmp:
            con = connect(":memory:", Path(tmp), "512MB", 1)
            try:
                for r in recheck:
                    files = [d / r["path"] for d in (a_dir, b_dir)]
                    cols = [{c[0] for c in con.execute(f"DESCRIBE SELECT * FROM read_parquet({sql_str(f)})").fetchall()}  # nosec B608  # only the parquet path (run directory + the path recorded in that run's manifest) is interpolated, quoted by sql_str
                            for f in files]
                    if all(VERSION_COLUMN in c for c in cols):
                        da, db = (content_digest(con, f, exclude=(VERSION_COLUMN,)) for f in files)
                        r["content_equal_ignoring_pipeline_version"] = da == db
            finally:
                con.close()
    agree = lambda r: r["content_equal"] or r.get("content_equal_ignoring_pipeline_version", False)   # noqa: E731
    ok = same_id and all(agree(r) for r in rows_)
    return {"a": {"dir": str(a_dir), "execution_id": a["execution_id"], "processing_run_id": a["processing_run_id"],
                  "pipeline_version": versions["a"], "build_fingerprint": a.get("build_fingerprint")},
            "b": {"dir": str(b_dir), "execution_id": b["execution_id"], "processing_run_id": b["processing_run_id"],
                  "pipeline_version": versions["b"], "build_fingerprint": b.get("build_fingerprint")},
            "same_processing_run_id": same_id, "same_pipeline_version": not cross_version, "datasets": rows_,
            "datasets_compared": len(rows_), "datasets_content_equal": sum(r["content_equal"] for r in rows_),
            "datasets_equal_only_ignoring_pipeline_version": sum(1 for r in rows_ if not r["content_equal"] and agree(r)),
            "datasets_byte_identical": sum(r["file_sha256_equal"] for r in rows_),
            "status": "PASS" if ok else "FAIL"}


def env_info() -> dict:
    mem = None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal"):
                mem = round(int(line.split()[1]) / 1048576, 1)
    except OSError:
        pass
    return {"cpus": os.cpu_count(), "mem_total_gb": mem, "platform": platform.platform(), "python": platform.python_version()}
