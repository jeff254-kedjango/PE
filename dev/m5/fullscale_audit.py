"""M5.1b audit of the full-scale evidence import — READ-ONLY. It establishes, from the authoritative M4 manifest and
from the evidence files earlier attempts left, exactly which datasets were ever reported loaded and which are
outstanding. It opens no database (the existing full-scale cluster is historical work and is not started), reads
no Parquet row, and writes only its report under --out.

    PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=<directory in which this checkout is importable as PE>
    $PY dev/m5/fullscale_audit.py --run-dir M4_RUN_DIR --evidence ~/.local/share/pe-m5-identity/b12d2391/evidence \\
        --out .ci-work/m5-1b/evidence [--hash-files]

A line of an import log ("loaded PATH: N rows read (…)") says that the importer of that attempt reported the dataset
loaded. It is NOT a reconciliation and NOT a completion: an attempt without a completion report is incomplete,
whatever its log says. The audit therefore never yields PASS for the full-scale import — only what is known.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402

from PE.twin.identity import importer as I  # noqa: E402

LOADED = re.compile(r"^loaded (\S+): (\d+) rows read \((\d+) stored, (\d+) already present\) in ([0-9.]+) s")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", required=True, type=Path)
    ap.add_argument("--evidence", required=True, type=Path, help="the evidence directory of the earlier attempts (only read)")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--hash-files", action="store_true", help="recompute the SHA-256 of all dataset files (≈ 3 GB read)")
    a = ap.parse_args()
    X.require_own_checkout()
    out = X.guard_out(a.out)
    manifest, msha = I.read_manifest(a.run_dir)
    entries = I.plan(manifest)
    load = [e for e in entries if e["disposition"] == "load"]
    problems = I.check_run_files(a.run_dir, entries) if a.hash_files else [
        f"{e['path']}: size differs from the manifest" for e in entries
        if not (a.run_dir / e["path"]).is_file() or (a.run_dir / e["path"]).stat().st_size != e["bytes"]]
    logs, other_logs = {}, {}
    rows_by_path = {e["path"]: e["rows"] for e in load}
    for name in sorted(p.name for p in a.evidence.iterdir() if p.suffix == ".log"):
        seen = {}
        for line in (a.evidence / name).read_text(errors="replace").splitlines():
            m = LOADED.match(line.strip())
            if m:
                seen[m.group(1)] = {"rows_read": int(m.group(2)), "rows_stored": int(m.group(3)), "rows_already_present": int(m.group(4)),
                                    "seconds": float(m.group(5))}
        # A log belongs to THIS run only if every dataset it reports has the manifest's row count: the 120k sample
        # has the same relative paths with other counts, and is another run.
        if seen and all(seen[p]["rows_read"] == rows_by_path[p] for p in seen if p in rows_by_path) \
                and any(p in rows_by_path for p in seen):
            logs[name] = seen
        elif seen:
            other_logs[name] = len(seen)
    completion = sorted(p.name for p in a.evidence.iterdir() if p.name in ("import-benchmark-full.json", "full-scale-import.json"))
    best = max(logs, key=lambda k: len(logs[k])) if logs else None
    datasets = []
    for e in load:
        rec = {"path": e["path"], "dataset": e["dataset"], "source_key": e["source_key"], "county_key": e["county_key"],
               "rows_expected": e["rows"], "bytes": e["bytes"], "sha256": e["sha256"], "reported_loaded_in": {}}
        for name, seen in logs.items():
            if e["path"] in seen:
                rec["reported_loaded_in"][name] = seen[e["path"]]
        latest = logs.get(best, {}).get(e["path"]) if best else None
        if latest is None:
            rec["state"] = "OUTSTANDING — no log of any attempt reports it loaded"
        elif latest["rows_read"] == e["rows"] and latest["rows_stored"] == e["rows"]:
            rec["state"] = f"reported loaded with the manifest's row count in {best} (not reconciled, not complete)"
        else:
            rec["state"] = f"reported loaded with ANOTHER row count in {best}: {latest['rows_read']} read, manifest {e['rows']}"
        datasets.append(rec)
    by = {}
    for d in datasets:
        k = by.setdefault(d["dataset"], {"files": 0, "rows_expected": 0, "files_reported_loaded": 0, "rows_reported_loaded": 0})
        k["files"] += 1
        k["rows_expected"] += d["rows_expected"]
        if best and best in d["reported_loaded_in"]:
            k["files_reported_loaded"] += 1
            k["rows_reported_loaded"] += d["reported_loaded_in"][best]["rows_read"]
    for k in by.values():
        k["rows_outstanding"] = k["rows_expected"] - k["rows_reported_loaded"]
    outstanding = [d for d in datasets if d["state"].startswith("OUTSTANDING")]
    doc = {
        "what": "read-only audit of the full-scale evidence import: authoritative manifest against the logs of earlier attempts",
        "run_dir": str(a.run_dir), "processing_run_id": manifest["processing_run_id"], "execution_id": manifest["execution_id"],
        "manifest_sha256": msha, "output_schema": manifest["schema"], "pipeline_version": manifest["pipeline_version"],
        "dataset_files": {"in_manifest": len(entries), "to_load": len(load), "registered_only": [e["path"] for e in entries if e["disposition"] != "load"],
                          "checked": "size and SHA-256" if a.hash_files else "size only", "problems": problems},
        "rows_expected_total": sum(e["rows"] for e in load), "rows_expected_by_dataset": {k: v["rows_expected"] for k, v in sorted(by.items())},
        "sources": {k: {"source_id": v.get("source_id"), "source_release": v.get("source_release")} for k, v in manifest["sources"].items()},
        "evidence_dir": str(a.evidence), "evidence_files": {p.name: {"bytes": p.stat().st_size, "sha256": sha256(p)}
                                                           for p in sorted(a.evidence.iterdir()) if p.is_file()},
        "logs_of_this_run": {k: len(v) for k, v in logs.items()}, "logs_of_other_runs_ignored": other_logs,
        "most_advanced_log": best,
        "completion_report_present": completion,
        "by_dataset": dict(sorted(by.items())), "datasets": datasets,
        "outstanding": {"files": len(outstanding), "rows": sum(d["rows_expected"] for d in outstanding),
                        "paths": [d["path"] for d in outstanding]},
        "never_evidenced": ["completion of the import (completed_at, reconciliation)", "final reconciliation of all tables with the manifest",
                            "integrity checks at full scale", "a repeat invocation storing nothing", "deep verification"],
        "existing_cluster": "NOT INSPECTED — the historical full-scale cluster is not started, read or written by this audit",
        "free_bytes": {"run_dir_filesystem": shutil.disk_usage(a.run_dir).free, "out_filesystem": shutil.disk_usage(out).free},
        "status": "NOT VERIFIED",
        "status_reason": "no attempt left a completion report; the most advanced log stops before all datasets were loaded",
    }
    X.write_json(out / "full-scale-audit.json", doc)
    md = ["# Full-scale evidence import — audit of what is known (read-only)", "",
          f"Status of the full-scale import: **{doc['status']}** — {doc['status_reason']}.", "",
          f"Run `{doc['processing_run_id']}` (execution `{doc['execution_id']}`), manifest SHA-256 `{msha}`; {len(load)} files to load, "
          f"{doc['rows_expected_total']:,} rows; files checked by {doc['dataset_files']['checked']}: {len(problems)} problems.", "",
          f"Most advanced earlier log: `{best}` ({len(logs.get(best, {}))} of {len(load)} files reported loaded). "
          f"Completion report present: {completion or 'none'}.", "",
          "| Dataset | Files | Rows expected | Files reported loaded | Rows reported loaded | Rows outstanding |", "|---|---:|---:|---:|---:|---:|"]
    md += [f"| {k} | {v['files']} | {v['rows_expected']:,} | {v['files_reported_loaded']} | {v['rows_reported_loaded']:,} | {v['rows_outstanding']:,} |"
           for k, v in sorted(by.items())]
    md += ["", "Outstanding files (no log reports them loaded):", ""] + [f"- `{d['path']}` — {d['rows_expected']:,} rows" for d in outstanding]
    md += ["", "Never evidenced by any attempt: " + "; ".join(doc["never_evidenced"]) + ".", ""]
    (out / "full-scale-audit.md").write_text("\n".join(md) + "\n")
    print(f"full-scale audit: {len(load) - len(outstanding)} of {len(load)} files reported loaded by {best}; "
          f"{doc['outstanding']['rows']:,} rows outstanding; status {doc['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
