"""M5.1c — provenance of the representative benchmark workload, from the raw acquisition to the run directory the
importer reads. READ-ONLY: it hashes files and compares manifests; it writes only its report.

    PY=.ci-work/venvs/twin/bin/python
    $PY dev/m5/workload_provenance.py --acquisition ~/.local/share/pe-m4-building-inventory \\
        --m4-run <M4 run directory> --sample ~/.local/share/pe-m5-identity/b12d2391/sample-120k --out .ci-work/m5-1c/workload

The chain it verifies (every link by SHA-256, nothing taken from a summary):

  1 acquisition   every file of m4-acquisition-manifest.json is present with the recorded size and SHA-256
  2 M4 run        run-manifest.json of the M4 run names its raw inputs by path and SHA-256: each must equal the
                  acquisition's file of that path (or a file of the acquisition directory with that SHA-256: OSM and
                  boundaries are acquired outside the footprint manifest); every dataset file of the run equals its
                  manifest (size and SHA-256)
  3 sample        the benchmark input (`pe-m5-sample/1`): its manifest names the M4 run it was drawn from
                  (`subset_of` / parent run id) and that run's manifest SHA-256; it carries the parent's raw inputs
                  unchanged; every dataset file equals the sample manifest

The sample is the established M5.1 representative input (ingestion-and-accounting.md §1.1): 120 124 core candidate
groups over all three counties and all source combinations — a deterministic subset of the full three-county run,
not a synthetic fixture. It is NOT the full-scale import, which is a separate gate.

Exit status 0: every link verified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def check_outputs(run_dir: Path, manifest: dict) -> dict:
    problems, rows, n = [], 0, 0
    for o in manifest["outputs"]:
        p = run_dir / o["path"]
        n += 1
        rows += int(o["rows"])
        if not p.is_file():
            problems.append(f"{o['path']}: missing")
        elif p.stat().st_size != int(o["bytes"]):
            problems.append(f"{o['path']}: {p.stat().st_size} bytes, manifest {o['bytes']}")
        elif sha256_file(p) != o["sha256"]:
            problems.append(f"{o['path']}: SHA-256 differs from the manifest")
    return {"files": n, "rows": rows, "problems": problems, "status": "PASS" if not problems else "FAIL"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--acquisition", required=True, type=Path)
    ap.add_argument("--m4-run", required=True, type=Path)
    ap.add_argument("--sample", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    acq, run, sample = a.acquisition.expanduser().resolve(), a.m4_run.expanduser().resolve(), a.sample.expanduser().resolve()
    t0 = time.time()

    # 1 acquisition
    am_path = acq / "m4-acquisition-manifest.json"
    am = json.loads(am_path.read_text())
    acq_files, acq_problems = [], []
    for f in am["files"]:
        p = acq / f["path"]
        rec = {"source": f["source"], "tile_id": f["tile_id"], "path": f["path"], "bytes_recorded": f["bytes"], "sha256_recorded": f["sha256"]}
        if not p.is_file():
            rec["status"] = "FAIL: missing"
        else:
            rec["bytes_actual"] = p.stat().st_size
            rec["sha256_actual"] = sha256_file(p)
            rec["status"] = "PASS" if (rec["bytes_actual"], rec["sha256_actual"]) == (f["bytes"], f["sha256"]) else "FAIL: differs"
        if rec["status"] != "PASS":
            acq_problems.append(rec)
        acq_files.append(rec)
    # 2 M4 run
    rm_path = run / "run-manifest.json"
    rm_sha = sha256_file(rm_path)
    rm = json.loads(rm_path.read_text())
    acq_by_path = {r["path"]: r for r in acq_files}
    inputs = []
    for i in rm.get("inputs", []):
        rec = {"path": i["path"], "sha256_in_run_manifest": i["sha256"], "bytes": i.get("bytes")}
        if i["path"] in acq_by_path:
            rec["acquisition_sha256"] = acq_by_path[i["path"]].get("sha256_actual")
            rec["status"] = "PASS" if rec["acquisition_sha256"] == i["sha256"] else "FAIL: the M4 run used another file"
            rec["link"] = "acquisition manifest"
        else:
            p = acq / i["path"]
            if p.is_file():
                rec["acquisition_sha256"] = sha256_file(p)
                rec["status"] = "PASS" if rec["acquisition_sha256"] == i["sha256"] else "FAIL: the file in the acquisition differs"
                rec["link"] = "file of the acquisition directory (acquired outside the footprint manifest)"
            else:
                rec["status"] = "NOT VERIFIED: not in the acquisition directory"
        inputs.append(rec)
    run_outputs = check_outputs(run, rm)
    footprint_files_used = sorted(i["path"] for i in rm.get("inputs", []) if i["path"] in acq_by_path)
    # 3 sample
    sm_path = sample / "run-manifest.json"
    sm_sha = sha256_file(sm_path)
    sm = json.loads(sm_path.read_text())
    smp = sm.get("sample") or {}
    sample_outputs = check_outputs(sample, sm)
    same_inputs = [i["sha256"] for i in sm.get("inputs", [])] == [i["sha256"] for i in rm.get("inputs", [])]
    by_dataset = {}
    for o in sm["outputs"]:
        by_dataset[o["dataset"]] = by_dataset.get(o["dataset"], 0) + int(o["rows"])
    sample_link = {
        "processing_run_id": sm["processing_run_id"], "manifest_sha256": sm_sha,
        "parent_processing_run_id": smp.get("parent_processing_run_id"), "parent_manifest_sha256_recorded": smp.get("parent_manifest_sha256"),
        "method": smp.get("method"), "seed": smp.get("seed"), "core_candidates": smp.get("core_candidates"),
        "parent_is_this_m4_run": smp.get("parent_processing_run_id") == rm["processing_run_id"],
        "parent_manifest_sha256_matches": smp.get("parent_manifest_sha256") in (None, rm_sha) and smp.get("parent_manifest_sha256") == rm_sha,
        "raw_inputs_identical_to_parent": same_inputs, "rows_by_dataset": by_dataset,
        "rows_to_load": sum(n for d, n in by_dataset.items() if d != "county_boundaries"),
        "counties": sorted({o.get("county_key") for o in sm["outputs"] if o.get("county_key")}),
        "sources": sorted({o.get("source_key") for o in sm["outputs"] if o.get("source_key")}),
        "outputs": sample_outputs}
    ok = (not acq_problems and all(i["status"] == "PASS" for i in inputs) and run_outputs["status"] == "PASS"
          and sample_outputs["status"] == "PASS" and sample_link["parent_is_this_m4_run"] and same_inputs
          and sample_link["parent_manifest_sha256_matches"])
    doc = {"what": "provenance of the M5 representative benchmark workload: acquisition → M4 run → sample (read-only)",
           "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "seconds": round(time.time() - t0, 1),
           "acquisition": {"dir": str(acq), "manifest": str(am_path), "manifest_sha256": sha256_file(am_path),
                           "summary_recorded": am.get("summary"), "files": acq_files, "files_verified": sum(r["status"] == "PASS" for r in acq_files),
                           "bytes_total": sum(r.get("bytes_actual", 0) for r in acq_files), "problems": acq_problems},
           "m4_run": {"dir": str(run), "processing_run_id": rm["processing_run_id"], "execution_id": rm["execution_id"],
                      "manifest_sha256": rm_sha, "pipeline_version": rm.get("pipeline_version"), "inputs": inputs,
                      "acquired_footprint_files_used": footprint_files_used, "outputs": run_outputs},
           "sample": sample_link,
           "raw_files_modified": False, "note": "nothing was written to the acquisition, the M4 run or the sample",
           "status": "PASS" if ok else "FAIL"}
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "workload-provenance.json").write_text(json.dumps(doc, indent=1) + "\n")
    print(json.dumps({"status": doc["status"], "acquisition_files_verified": doc["acquisition"]["files_verified"],
                      "acquisition_bytes": doc["acquisition"]["bytes_total"], "m4_inputs": [i["status"] for i in inputs],
                      "m4_outputs": run_outputs["status"], "sample_outputs": sample_outputs["status"],
                      "sample_parent_ok": sample_link["parent_is_this_m4_run"], "parent_sha_ok": sample_link["parent_manifest_sha256_matches"],
                      "inputs_identical": same_inputs, "rows_to_load": sample_link["rows_to_load"]}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
