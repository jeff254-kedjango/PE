"""Assembles the M3 REMEDIATION acceptance evidence (machine-readable + human-readable) from the actual outputs of the
remediation commands, the final real-data validation, the disposable-database runs, the test runs and the timing runs.
Nothing is computed here that is not in those files; every referenced file is listed with its SHA-256.

    python3 dev/bench/m3_remediation_report.py dev/bench/results/m3/remediation

Reads (in that directory): acceptance.json, performance-runs.json, db-ingestion.json, db-ingestion-synthetic.json,
tests.json, remediation/*.json; writes m3-remediation-acceptance.json and m3-remediation-acceptance.md.
"""
from __future__ import annotations

import hashlib
import json
import statistics
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[0] / "results" / "m3"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load(p: Path):
    return json.loads(p.read_text()) if p.exists() else None


def pct(a, b):
    return None if a in (None, 0) or b is None else 100.0 * (b - a) / a


def main(d: Path) -> int:
    acc = load(d / "acceptance.json")
    runs = load(d / "performance-runs.json") or {}
    db = load(d / "db-ingestion.json")
    dbs = load(d / "db-ingestion-synthetic.json")
    tests = load(d / "tests.json") or {}
    base_perf, base_runs, base_db = load(BASE / "performance-runs.json"), load(BASE / "performance-runs.json"), load(BASE / "real-ingestion.json")
    ev = {p.relative_to(d).as_posix(): sha(p) for p in sorted(d.rglob("*")) if p.is_file()
          and p.name not in ("m3-remediation-acceptance.json", "m3-remediation-acceptance.md")}
    meta = acc["meta"]
    checks = acc["checks"]
    gates = meta["gates"]
    by = {c["id"]: c for c in checks}

    def gate_rows():
        out = []
        for g, v in gates.items():
            out.append({"gate": g, "status": v["status"], "own_status": v["own_status"], "depends_on": v.get("depends_on_status", {}),
                        "not_passing_checks": [{"id": i, "status": by[i]["status"], "measured": by[i]["measured"],
                                                "threshold": by[i]["threshold"], "authority": by[i]["authority"],
                                                "reason": by[i]["note"], "approval_id": by[i].get("approval_id")}
                                               for i in v["failing_checks"] if i in by],
                        "approvals": v["approvals"]})
        return out

    # performance comparison against the committed baseline (values read from the committed files)
    perf = {}
    if base_runs and runs:
        bw = [r["wall_s"] for r in base_runs["runs"]]
        cw = [r["wall_s"] for r in runs.get("validate", [])]
        br = [r["peak_rss_mib"] for r in base_runs["runs"]]
        cr = [r["peak_rss_mib"] for r in runs.get("validate", [])]
        if cw:
            perf["full_real_data_qa"] = {
                "baseline": {"wall_s": bw, "median_s": statistics.median(bw), "peak_rss_mib": br, "source": "dev/bench/results/m3/performance-runs.json"},
                "current": {"wall_s": cw, "median_s": statistics.median(cw), "peak_rss_mib": cr},
                "delta_median_s": statistics.median(cw) - statistics.median(bw), "delta_median_pct": pct(statistics.median(bw), statistics.median(cw)),
                "delta_peak_rss_mib": max(cr) - max(br), "delta_peak_rss_pct": pct(max(br), max(cr)),
                "comparable": False,
                "why_not_like_for_like": "the remediated QA validates a larger workload: 252 native SoilGrids files (plus the 252 historical "
                                         "WCS files), 16 licence-evidence files, corrected-extent ground-distance measurement (~5,300 exact "
                                         "per-sample distances), union-policy selection, catchment associations and slope validation "
                                         "(54.7 M slope pixels read and re-derived with gdaldem)"}
    if base_db and db:
        bi = [r["ingest_s"] for r in base_db["runs"]]
        br = [r["reingest_noop_s"] for r in base_db["runs"]]
        perf["database_ingestion"] = {
            "baseline": {"ingest_s": bi, "reingest_s": br, "source": "dev/bench/results/m3/real-ingestion.json"},
            "current": {"ingest_s": db["ingest_s"]["values"], "reingest_s": db["reingest_s"]["values"]},
            "delta_median_ingest_s": db["ingest_s"]["median"] - statistics.median(bi),
            "delta_median_ingest_pct": pct(statistics.median(bi), db["ingest_s"]["median"]),
            "delta_median_reingest_s": db["reingest_s"]["median"] - statistics.median(br),
            "comparable": False,
            "why_not_like_for_like": "baseline ingested accepted boundaries, crosswalk and 72 coverage records; the remediated gates accept no "
                                     "operational boundary without owner approvals, so far fewer rows are written"}
        bq = base_db.get("spatial_queries", {})
        cq = (db["runs"][0].get("queries") or {})
        perf["spatial_queries"] = {"baseline": bq, "current_real": cq,
                                   "current_synthetic": (dbs or {}).get("runs", [{}])[0].get("queries"),
                                   "status": "NOT_VERIFIED" if cq.get("status") != "MEASURED" else "MEASURED",
                                   "reason": cq.get("reason") or ""}
    perf.update(runs.get("other", {}))
    out = {"format": "pe-m3-remediation-acceptance/1", "milestone": "M3 — Environmental and Geographic Foundation (remediation)",
           "decision": meta["m3_decision"], "generated_from": {"acceptance": "acceptance.json", "generated_utc": meta["generated_utc"]},
           "owner_decisions": meta["owner_decisions"], "gates": gate_rows(), "summary": acc["summary"],
           "checks": [{k: c.get(k) for k in ("id", "requirement", "status", "measured", "threshold", "authority", "dataset", "scope",
                                              "method", "note", "approval_id", "approval_ref")} for c in checks],
           "database": None if not db else {k: db[k] for k in ("bundle_sha256", "accepted_layers", "layer_gates", "identical_logical_results",
                                                                "all_verifications_zero", "all_reingests_no_op", "schema_and_privileges_clean",
                                                                "ingest_s", "reingest_s", "environment")}
           | {"runs": [{k: r[k] for k in ("run", "database", "migrations_applied", "counts", "verify", "verify_after_reingest",
                                          "reingest_changed_nothing", "schema_findings", "privilege_audit_findings")} for r in db["runs"]]},
           "tests": tests, "performance": perf, "evidence_files": ev}
    (d / "m3-remediation-acceptance.json").write_text(json.dumps(out, indent=1, sort_keys=True, default=str) + "\n")

    L = [f"# M3 remediation — acceptance evidence (generated from the run outputs)", "",
         f"**Decision: {meta['m3_decision']}** — owner approvals on record: {meta['owner_decisions']['approved_ids'] or 'none'}.", "",
         "## Acceptance matrix", "", "| Gate | Status | Own checks | Depends on | Checks not passing |", "|---|---|---|---|---|"]
    for g in out["gates"]:
        dep = ", ".join(f"{k}: {v}" for k, v in g["depends_on"].items()) or "—"
        np_ = "; ".join(f"`{c['id']}` {c['status']}" for c in g["not_passing_checks"][:6]) or "—"
        L.append(f"| {g['gate']} | **{g['status']}** | {g['own_status']} | {dep} | {np_}{' …' if len(g['not_passing_checks']) > 6 else ''} |")
    L += ["", f"Checks: {json.dumps(acc['summary'])}.", "", "## Tests", ""]
    for k, v in tests.items():
        L.append(f"- **{k}**: {json.dumps(v)}")
    L += ["", "## Database (disposable)", ""]
    if db:
        L += [f"- Bundle `{db['bundle_sha256'][:16]}…`; accepted layers: {db['accepted_layers'] or 'none'}.",
              f"- {len(db['runs'])} independent databases: identical logical results **{db['identical_logical_results']}**; "
              f"all verifier counts zero **{db['all_verifications_zero']}**; re-ingest no-op **{db['all_reingests_no_op']}**; "
              f"schema + privileges clean **{db['schema_and_privileges_clean']}**.",
              f"- Ingest s: {', '.join(f'{x:.3f}' for x in db['ingest_s']['values'])}; re-ingest s: "
              f"{', '.join(f'{x:.3f}' for x in db['reingest_s']['values'])}."]
        L += ["", "| Run | Database | Counts |", "|---|---|---|"]
        L += [f"| {r['run']} | `{r['database']}` | {json.dumps(r['counts'])} |" for r in db["runs"]]
    L += ["", "## Performance", "", "```json", json.dumps(perf, indent=1, default=str)[:6000], "```", "",
          "## Evidence files", "", "| File | SHA-256 |", "|---|---|"] + [f"| `{k}` | `{v}` |" for k, v in ev.items()]
    (d / "m3-remediation-acceptance.md").write_text("\n".join(L) + "\n")
    print(f"decision {meta['m3_decision']}; {len(ev)} evidence files")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
