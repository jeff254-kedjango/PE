"""M4 county-wide building inventory — command line.

    python -m PE.twin.inventory verify-sources                       # checksums of the raw acquisition (read-only)
    python -m PE.twin.inventory run --out-root DIR                   # the full three-county pipeline
    python -m PE.twin.inventory run --out-root DIR --resume RUN_DIR  # continue a failed execution
    python -m PE.twin.inventory summary RUN_DIR [--county nairobi]   # print the run's summaries
    python -m PE.twin.inventory sample-design RUN_DIR --seed S       # reviewer work package (H3 res-9 cells)
    python -m PE.twin.inventory assess RUN_DIR [--reference DIR]     # 05 §6.1 quality assessment
    python -m PE.twin.inventory compare RUN_DIR_A RUN_DIR_B          # reproducibility of two executions

Exit status: 0 success (for `assess`: an assessment was written, whatever its decision; for
`compare` / `verify-sources`: PASS), 1 failed check or pipeline failure, 2 usage.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import duckdb

from . import quality, raw
from .config import COUNTIES, Params, RunConfig, default_crosscheck_boundary, default_raw_root
from .engine import InventoryError, auto_resources, write_json
from .pipeline import Run, compare_runs, load_run


def _cmd_verify(a) -> int:
    snap = raw.snapshot(a.raw_root)
    try:
        rep = raw.verify_sources(a.raw_root, snap, tuple(a.sources.split(",")), check_gzip=a.gzip)
    except InventoryError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    for f in rep["files"]:
        print(f"{f['status']:5} {f['source']:9} tile {f['tile_id']:>9}  sha256 {f['actual_sha256'][:16]}…  "
              f"{f['actual_bytes']:>13,} B  {f.get('gzip_recheck', '')}  {f['path']}")
    if rep["osm"]:
        o = rep["osm"]
        print(f"{o['status']:5} osm       (not in the manifest) sha256 {o['sha256'][:16]}…  md5 {o['md5_check']}  "
              f"snapshot {o['header'].get('osmosis_replication_timestamp', 'UNKNOWN')}  "
              f"origin {o['header'].get('osmosis_replication_base_url', 'UNKNOWN')}")
    b = rep["boundary"]
    print(f"{b['status']:5} boundary  (not in the manifest) sha256 {b['sha256'][:16]}…  version {b['source_version']}  "
          f"— operational baseline, not legally authoritative")
    if a.json:
        write_json(a.json, {**rep, "raw_files": snap})
        print(f"wrote {a.json}")
    print(f"PASS: {len(rep['files'])} manifest files match their recorded SHA-256; {len(snap)} raw files hashed")
    return 0


def _cmd_run(a) -> int:
    cross = None if a.no_crosscheck_boundary else (a.crosscheck_boundary or default_crosscheck_boundary())
    try:
        memory_limit, threads = auto_resources(a.memory_limit, a.threads)
    except ValueError:
        print(f"error: --threads must be 'auto' or a whole number, got {a.threads!r}", file=sys.stderr)
        return 2
    cfg = RunConfig(raw_root=a.raw_root, out_root=a.out_root, sources=tuple(a.sources.split(",")), crosscheck_boundary=cross,
                    params=Params(shared_origin_min_iou=a.shared_origin_min_iou,
                                  shared_origin_max_hausdorff_m=a.shared_origin_max_hausdorff_m),
                    memory_limit=memory_limit, threads=threads, keep_work=a.keep_work)
    try:
        run_dir = Run(cfg, resume_dir=a.resume).execute()
    except (InventoryError, duckdb.Error) as exc:
        print(f"M4 run failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"RUN_DIR={run_dir}")
    return 0


def _cmd_summary(a) -> int:
    load_run(a.run_dir)
    rep = a.run_dir / "reports"
    if a.county:
        print(json.dumps(json.loads((rep / f"county-{a.county}.json").read_text()), indent=2))
    elif a.report:
        print(json.dumps(json.loads((rep / f"{a.report}.json").read_text()), indent=2))
    else:
        print((rep / "summary.md").read_text())
    return 0


def _cmd_sample(a) -> int:
    out = quality.design_sample(a.run_dir, a.seed, a.out)
    print(json.dumps(json.loads((out / "sample-design.json").read_text())["allocation"], indent=2, default=str))
    print(f"SAMPLE_DESIGN_DIR={out}")
    return 0


def _cmd_assess(a) -> int:
    out = quality.assess(a.run_dir, a.reference, a.out)
    rep = json.loads((out / "quality-assessment.json").read_text())
    print(f"evidence class: {rep['evidence_class'] or 'NONE'}")
    print(f"decision: {rep['decision']['status']} — {rep['decision']['reason']}")
    for p in rep.get("problems") or []:
        print(f"  BLOCKED: {p}")
    counts: dict = {}
    for r in rep["results"]:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print("result rows by status: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print(f"ASSESSMENT_DIR={out}")
    return 0


def _cmd_compare(a) -> int:
    rep = compare_runs(a.run_a, a.run_b)
    if a.json:
        write_json(a.json, rep)
    print(f"same processing_run_id: {rep['same_processing_run_id']}")
    if not rep["same_pipeline_version"]:
        print(f"pipeline versions: {rep['a']['pipeline_version']} vs {rep['b']['pipeline_version']} "
              f"(datasets equal apart from their pipeline_version column: {rep['datasets_equal_only_ignoring_pipeline_version']})")
    print(f"datasets compared: {rep['datasets_compared']}; content-equal: {rep['datasets_content_equal']}; "
          f"byte-identical files: {rep['datasets_byte_identical']}")
    for d in rep["datasets"]:
        if not (d["content_equal"] or d.get("content_equal_ignoring_pipeline_version")):
            print(f"  DIFFERENT: {d['path']} rows {d['rows_a']} vs {d['rows_b']}")
    print(rep["status"])
    return 0 if rep["status"] == "PASS" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.inventory", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def raw_args(p):
        p.add_argument("--raw-root", type=Path, default=default_raw_root(),
                       help="raw acquisition directory (read-only; default $PE_M4_DATA_ROOT or ~/.local/share/pe-m4-building-inventory)")
        p.add_argument("--sources", default="google,microsoft,osm", help="comma-separated subset of google,microsoft,osm,project (project: project-held footprint "
                                                                     "files listed in the acquisition manifest, 1.3.0)")

    p = sub.add_parser("verify-sources", help="recalculate and compare the raw files' checksums")
    raw_args(p)
    p.add_argument("--gzip", action="store_true", help="also re-test every gzip stream to its end")
    p.add_argument("--json", type=Path, help="write the full integrity report here")
    p.set_defaults(fn=_cmd_verify)

    p = sub.add_parser("run", help="run the inventory pipeline")
    raw_args(p)
    p.add_argument("--out-root", type=Path, required=True, help="directory for executions (outside the raw directory)")
    p.add_argument("--resume", type=Path, help="continue this failed execution directory")
    p.add_argument("--crosscheck-boundary", type=Path, help="OCHA COD-AB ADM1 GeoJSON or its zip (default: the M3 acquisition)")
    p.add_argument("--no-crosscheck-boundary", action="store_true", help="geoBoundaries only (recorded as a limitation)")
    p.add_argument("--memory-limit", default="auto",
                   help="DuckDB memory limit, e.g. 1GB; 'auto' (default) = min(3 GB, half of physical RAM), at least 512 MB")
    p.add_argument("--threads", default="auto",
                   help="DuckDB threads; 'auto' (default) = min(4, logical CPUs). Neither option changes a result")
    p.add_argument("--keep-work", action="store_true", help="keep the DuckDB work database after success")
    p.add_argument("--shared-origin-min-iou", type=float, default=Params().shared_origin_min_iou,
                   help="PROPOSED shared-origin diagnostic threshold (cross-source IoU; diagnostic only, default %(default)s)")
    p.add_argument("--shared-origin-max-hausdorff-m", type=float, default=Params().shared_origin_max_hausdorff_m,
                   help="PROPOSED shared-origin diagnostic threshold (Hausdorff, m; diagnostic only, default %(default)s)")
    p.set_defaults(fn=_cmd_run)

    p = sub.add_parser("summary", help="print a completed run's summary")
    p.add_argument("run_dir", type=Path)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--county", choices=sorted(COUNTIES))
    g.add_argument("--report", choices=["summary", "source-accounting", "coverage", "geometry-validation",
                                        "matching-diagnostics", "licensing", "performance", "source-integrity"])
    p.set_defaults(fn=_cmd_summary)

    p = sub.add_parser("sample-design", help="draw the reviewers' H3 res-9 cells")
    p.add_argument("run_dir", type=Path)
    p.add_argument("--seed", required=True)
    p.add_argument("--out", type=Path)
    p.set_defaults(fn=_cmd_sample)

    p = sub.add_parser("assess", help="05 §6.1 quality assessment")
    p.add_argument("run_dir", type=Path)
    p.add_argument("--reference", type=Path, help="reference dataset directory (contract pe-m4-reference-sample/1)")
    p.add_argument("--out", type=Path)
    p.set_defaults(fn=_cmd_assess)

    p = sub.add_parser("compare", help="compare two executions' outputs")
    p.add_argument("run_a", type=Path)
    p.add_argument("run_b", type=Path)
    p.add_argument("--json", type=Path)
    p.set_defaults(fn=_cmd_compare)

    a = ap.parse_args(argv)
    for s in getattr(a, "sources", "").split(","):
        if s and s not in ("google", "microsoft", "osm", "project"):
            ap.error(f"unknown source {s!r}")
    try:
        return a.fn(a)
    except InventoryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except duckdb.Error as exc:     # an engine failure is reported with its cause; the run state keeps the traceback
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
