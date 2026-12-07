"""M5.1b — 25 concurrent ADMISSION requests for ONE candidate, repeated over many candidates: correctness under
contention (exactly one identity, one decision, one ledger entry, one cross-reference per member) and latency.

What this is NOT (M5.1c): it does not measure concurrent IMPORTS. The importer is one process per run and has no
parallel workers inside an import; several importers at once — each its own run or its own database — are measured,
baseline against candidate, by `dev/m5/compare_import.py --workers N` (N importer processes, one database each, one
cluster). This script exercises the admission service only, on the tree it belongs to.

    PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=<directory in which this checkout is importable as PE>
    $PY dev/m5/concurrency_benchmark.py --out .ci-work/m5-1b/evidence [--trials 60 --requests 25]

A disposable cluster with durable settings; an ARTIFICIAL M4 run; an explicit TEST policy. For each trial one fresh
candidate is attacked by `--requests` threads released together, each on its own connection: half of the trials
with one idempotency key for all requests, half with a different key per request. Nothing here is real data.
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402

from PE.twin.identity import admission as A  # noqa: E402
from PE.twin.identity import importer as I  # noqa: E402
from PE.twin.tests.identity_support import add_policy, build_bulk_run  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--trials", type=int, default=60)
    ap.add_argument("--requests", type=int, default=25)
    a = ap.parse_args()
    X.require_own_checkout()
    out = X.guard_out(a.out)
    X.require_free(out, 3 * 1024 ** 3, "concurrency benchmark")
    work = Path(tempfile.mkdtemp(prefix="m5conc"))
    cluster = X.BenchCluster(out / "pg").start()
    try:
        db = X.new_database(cluster, "twin_concurrency")
        run_dir = build_bulk_run(work, max(200, a.trials + 20))
        eng = db.worker()
        imported = I.import_run(eng, run_dir, evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None))
        if imported["status"] != "PASS":
            raise RuntimeError(f"the artificial run was not imported: status {imported['status']!r}")
        eng.dispose()
        add_policy(db)
        with db.superuser().connect() as c:
            rid = c.execute(text("SELECT processing_run_id FROM m4_run")).scalar()
            cands = [r[0] for r in c.execute(text("SELECT candidate_id FROM m4_candidate WHERE candidate_status = 'single_source' "
                                                  "AND NOT review_required ORDER BY 1 LIMIT :n"), {"n": a.trials})]
        if len(cands) != a.trials:
            raise RuntimeError(f"the artificial run has {len(cands)} clean single-source candidates, {a.trials} trials need one each")
        engines = [db.engine("twin_worker") for _ in range(a.requests)]
        for e in engines:                                      # NullPool: every request opens its own connection
            with e.connect() as c:
                c.execute(text("SELECT 1"))
        latencies, trial_wall, failures, per_trial = {"same_key": [], "distinct_keys": []}, {"same_key": [], "distinct_keys": []}, [], []
        for t, cid in enumerate(cands):
            mode = "same_key" if t % 2 == 0 else "distinct_keys"
            gate = threading.Barrier(a.requests)
            res, err, lat = [None] * a.requests, [None] * a.requests, [0.0] * a.requests

            def attempt(i):
                try:
                    gate.wait(timeout=60)
                    t0 = time.perf_counter()
                    res[i] = A.admit(engines[i], processing_run_id=rid, candidate_id=cid, policy_id="test.single-source", policy_version=1,
                                     idempotency_key=f"conc-{t:04d}" if mode == "same_key" else f"conc-{t:04d}-{i:02d}",
                                     actor=f"bench-{i}", reason="concurrency benchmark")
                    lat[i] = (time.perf_counter() - t0) * 1000
                except Exception as exc:                       # noqa: BLE001 — recorded as a failure of the trial
                    err[i] = repr(exc)[:200]
            threads = [threading.Thread(target=attempt, args=(i,)) for i in range(a.requests)]
            t0 = time.perf_counter()
            for th in threads:
                th.start()
            for th in threads:
                th.join(timeout=300)
            wall = (time.perf_counter() - t0) * 1000
            ok = (all(e is None for e in err) and len({r.wsp_id for r in res}) == 1 and sum(r.created for r in res) == 1)
            with db.superuser().connect() as c:
                rows = c.execute(text("""
                    SELECT (SELECT count(*) FROM identity_decision d JOIN m4_run r USING (run_no) WHERE d.candidate_id = :c),
                           (SELECT count(*) FROM identity_admission x WHERE x.candidate_id = :c),
                           (SELECT count(*) FROM identity_admission_member m WHERE m.candidate_id = :c),
                           (SELECT count(*) FROM asset_xref x JOIN identity_admission ia USING (asset_uid) WHERE ia.candidate_id = :c),
                           (SELECT count(*) FROM wsp_identity_ledger l JOIN identity_admission ia USING (asset_uid) WHERE ia.candidate_id = :c)"""),
                                 {"c": cid}).one()
            ok = ok and tuple(rows) == (1, 1, 1, 1, 1)
            per_trial.append({"trial": t, "mode": mode, "ok": ok, "wall_ms": round(wall, 2), "errors": [e for e in err if e][:3],
                              "rows": {"decisions": rows[0], "admissions": rows[1], "members": rows[2], "xrefs": rows[3], "ledger": rows[4]}})
            if not ok:
                failures.append(per_trial[-1])
            latencies[mode] += lat
            trial_wall[mode].append(wall)
        for e in engines:
            e.dispose()
        with db.superuser().connect() as c:
            totals = {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in (  # nosec B608  # t iterates the literal tuple of table names that follows in this statement
                "asset", "wsp_identity_ledger", "identity_decision", "identity_admission", "identity_admission_member", "asset_xref",
                "asset_geometry_version", "asset_lineage")}
            dup = c.execute(text("SELECT count(*) FROM (SELECT 1 FROM asset_xref WHERE valid_to IS NULL GROUP BY external_id HAVING count(*) > 1) x")).scalar()
        expect = {**{k: a.trials for k in totals}, "asset_lineage": 0}
        ok = not failures and totals == expect and dup == 0
        doc = {"what": f"{a.requests} concurrent admission requests for one candidate, {a.trials} candidates (artificial evidence, TEST policy)",
               "environment": X.environment(cluster), "requests_per_trial": a.requests, "trials": a.trials,
               "request_latency_ms": {m: X.percentiles(v) for m, v in latencies.items()},
               "trial_wall_ms_all_requests_answered": {m: X.percentiles(v) for m, v in trial_wall.items()},
               "requests_total": a.trials * a.requests, "identities_created": totals["asset"], "rows_after": totals, "rows_expected": expect,
               "source_records_with_more_than_one_open_cross_reference": dup, "failed_trials": failures, "trials_detail": per_trial,
               "status": "PASS" if ok else "FAIL"}
        X.write_json(out / "concurrency-benchmark.json", doc)
        print(f"concurrency benchmark: {doc['status']}; request latency {doc['request_latency_ms']}")
        return 0 if ok else 1
    finally:
        cluster.stop()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
