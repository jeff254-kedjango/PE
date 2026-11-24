"""M3 database integration evidence: ingest ONE validator bundle into N independent, freshly provisioned disposable
twin databases on a throwaway PostgreSQL/PostGIS cluster (never a developer's or a live database), and record per
run: migrations, ingestion time, accepted records, verification, the repeat ingestion, schema / privilege audits,
and a logical fingerprint of the accepted data (identical fingerprints ⇒ identical logical results).

    .ci-work/venvs/twin/bin/python dev/bench/m3_ingest_bench.py BUNDLE.json --out RESULT.json [--runs 3]
        [--queries 600 --warmup 20]

The spatial-query workload (county point identify, geodesic county area, coverage lookup; 600 timed queries each
after 20 warm-up queries, as the read-only API role) needs ACCEPTED boundary records. When the gates withhold them
it is reported NOT_VERIFIED instead of being run against an empty table. The SQL of the committed baseline's query
runner was not committed, so these are reconstructions of the same three categories (stated in the result).
Holds the host-wide benchmark lock (like the twin test suite): disk-heavy runs are never concurrent.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import resource
import statistics
import sys
import tempfile
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_root = Path(tempfile.mkdtemp(prefix="pe-import-"))
(_root / "PE").symlink_to(REPO)
sys.path.insert(0, str(_root))

from sqlalchemy import text  # noqa: E402

from PE.ops.db import privileges as P  # noqa: E402
from PE.twin import ingest_m3 as I  # noqa: E402
from PE.twin import schema_check  # noqa: E402
from PE.twin.tests.conftest import Cluster, TwinDB, provision  # noqa: E402

FINGERPRINT = {
    "admin_unit": "SELECT code, level, name FROM admin_unit",
    "admin_boundary_version": """SELECT u.code, b.version, b.legal_status, p.layer, md5(ST_AsBinary(b.geom)) FROM admin_boundary_version b
                                   JOIN admin_unit u USING (admin_unit_uid) JOIN provenance p USING (provenance_uid)""",
    "admin_unit_source_code": """SELECT s.source_id, s.source_version, s.source_code, u.code, s.match_method, round(s.match_iou::numeric, 9)
                                   FROM admin_unit_source_code s JOIN admin_unit u USING (admin_unit_uid)""",
    "hydro_catchment": "SELECT level, hybas_id, next_down, md5(ST_AsBinary(geom)) FROM hydro_catchment",
    "processing_extent": """SELECT u.code, e.qa_gate, e.status, e.buffer_method, round(e.buffer_ground_min_m::numeric, 6),
                                   round(e.buffer_ground_max_m::numeric, 6), md5(ST_AsBinary(e.geom)), e.basin_ids::text
                              FROM processing_extent e JOIN admin_unit u USING (admin_unit_uid)""",
    "coverage_record": """SELECT c.layer, u.code, c.dimension::text, c.state::text, round(c.fraction::numeric, 9), c.limitations::text
                            FROM coverage_record c JOIN admin_unit u USING (admin_unit_uid)""",
    "provenance": """SELECT layer, origin_class::text, source_id, source_classification, review_state, limitations::text,
                            md5(quality::text), run_kind FROM provenance""",
    "processing_input": """SELECT r.scope, i.input_path, i.sha256, i.bytes, i.role FROM processing_input i JOIN processing_run r USING (run_uid)""",
}


def fingerprint(conn) -> dict:
    out = {}
    for t, q in FINGERPRINT.items():
        rows = sorted(json.dumps([str(x) for x in r]) for r in conn.execute(text(q)).all())
        out[t] = {"rows": len(rows), "sha256": hashlib.sha256("\n".join(rows).encode()).hexdigest()}
    return out


def counts(conn) -> dict:
    q = {"admin_units": "admin_unit", "boundary_versions": "admin_boundary_version", "source_codes": "admin_unit_source_code",
         "catchments": "hydro_catchment", "extents": "processing_extent", "coverage_records": "coverage_record",
         "provenance": "provenance", "processing_inputs": "processing_input", "generations": "dataset_generation"}
    out = {k: int(conn.execute(text(f"SELECT count(*) FROM {t}")).scalar()) for k, t in q.items()}
    out["provenance_by_review_state"] = dict(conn.execute(text("SELECT review_state, count(*) FROM provenance GROUP BY 1 ORDER BY 1")).all())
    out["coverage_by_state"] = dict(conn.execute(text("SELECT state::text, count(*) FROM coverage_record GROUP BY 1 ORDER BY 1")).all())
    out["db_bytes"] = int(conn.execute(text("SELECT pg_database_size(current_database())")).scalar())
    return out


def _stats(xs):
    xs = sorted(xs)
    return {"n": len(xs), "median_ms": statistics.median(xs), "p95_ms": xs[max(0, int(round(0.95 * len(xs))) - 1)], "max_ms": xs[-1]}


def queries(db: TwinDB, n: int, warm: int) -> dict:
    eng = db.api()
    try:
        with eng.connect() as c:
            units = [r[0] for r in c.execute(text("""SELECT DISTINCT b.admin_unit_uid::text FROM admin_boundary_version b""")).all()]
            cov = [tuple(r) for r in c.execute(text("SELECT admin_unit_uid::text, layer, dimension::text FROM coverage_record")).all()]
            if not units:
                return {"status": "NOT_VERIFIED", "reason": "no accepted boundary records: the gates withheld them (no owner approvals)"}
            rnd = random.Random(20261124)
            res = {}
            work = {
                "identify_county_point": (lambda: {"x": rnd.uniform(33.9, 41.9), "y": rnd.uniform(-4.7, 5.0)},
                                          """SELECT u.code FROM admin_boundary_version b JOIN admin_unit u USING (admin_unit_uid)
                                              WHERE ST_Intersects(b.geom, ST_SetSRID(ST_MakePoint(:x, :y), 4326))"""),
                "county_area_geodesic": (lambda: {"u": rnd.choice(units)},
                                         "SELECT ST_Area(geom::geography) FROM admin_boundary_version WHERE admin_unit_uid = CAST(:u AS uuid)"),
            }
            if cov:
                work["coverage_lookup"] = (lambda: dict(zip(("u", "l", "d"), rnd.choice(cov))),
                                           """SELECT state, fraction FROM coverage_record WHERE admin_unit_uid = CAST(:u AS uuid)
                                                AND layer = :l AND dimension = CAST(:d AS coverage_dimension)""")
            for name, (args, sql) in work.items():
                st = text(sql)
                for _ in range(warm):
                    c.execute(st, args()).all()
                xs = []
                for _ in range(n):
                    a = args()
                    t = time.perf_counter()
                    c.execute(st, a).all()
                    xs.append(1000 * (time.perf_counter() - t))
                res[name] = _stats(xs)
            if not cov:
                res["coverage_lookup"] = {"status": "NOT_VERIFIED", "reason": "no coverage records"}
            res["status"] = "MEASURED"
            return res
    finally:
        eng.dispose()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--queries", type=int, default=600)
    ap.add_argument("--warmup", type=int, default=20)
    a = ap.parse_args(argv)
    from PE.ops.backup.benchmarks import bench_lock
    lock = bench_lock.acquire_benchmark_lock("dev/bench/m3_ingest_bench")
    cl = Cluster().start()
    try:
        t = time.perf_counter()
        doc = I.load_bundle(a.bundle)
        load_s = time.perf_counter() - t
        runs = []
        env = None
        for i in range(a.runs):
            name = f"twin_m3bench_{i + 1}_{uuid.uuid4().hex[:6]}"
            provision(cl, name)
            db = TwinDB(cl, name, P.TWIN)
            t = time.perf_counter(); applied = db.migrate(); mig_s = time.perf_counter() - t
            with db.superuser().connect() as c:
                ready = schema_check.findings(c, db.model)
                audit = P.audit(c, db.model)
                applied_rows = [tuple(r) for r in c.execute(text("SELECT version, name, sha256 FROM twin_schema_migrations ORDER BY 1")).all()]
                if env is None:
                    env = {"server_version": c.execute(text("SHOW server_version")).scalar(),
                           "postgis": c.execute(text("SELECT postgis_full_version()")).scalar()}
            eng = db.worker()
            t = time.perf_counter(); first = I.ingest(eng, doc); ingest_s = time.perf_counter() - t
            v1 = I.verify(db.api())
            with db.superuser().connect() as c:
                c1, f1 = counts(c), fingerprint(c)
            t = time.perf_counter(); second = I.ingest(eng, doc); reingest_s = time.perf_counter() - t
            eng.dispose()
            v2 = I.verify(db.api())
            with db.superuser().connect() as c:
                c2, f2 = counts(c), fingerprint(c)
            q = queries(db, a.queries, a.warmup) if i == 0 else {"status": "measured on run 1 only"}
            runs.append({"run": i + 1, "database": name, "migrations_applied": applied, "migrations": applied_rows, "migrate_s": mig_s,
                         "schema_findings": ready, "privilege_audit_findings": audit,
                         "ingest_s": ingest_s, "ingest_result": first, "verify": v1, "counts": c1,
                         "reingest_s": reingest_s, "reingest_result": second, "verify_after_reingest": v2, "counts_after_reingest": c2,
                         "reingest_changed_nothing": c1 == c2 and f1 == f2, "fingerprint": f1, "queries": q})
            cl.admin(f'DROP DATABASE "{name}" WITH (FORCE)')
        fps = {json.dumps(r["fingerprint"], sort_keys=True) for r in runs}
        out = {"bundle": str(a.bundle), "bundle_sha256": doc["bundle_sha256"], "bundle_format": doc["format"],
               "decision_in_bundle": (doc.get("acceptance") or {}).get("decision"), "load_bundle_s": load_s,
               "accepted_layers": sorted(k for k in doc["layers"] if I.accepted(doc["layers"], k)),
               "layer_gates": {k: v["gate"] for k, v in doc["layers"].items()},
               "runs": runs, "identical_logical_results": len(fps) == 1,
               "all_verifications_zero": all(not any(r["verify"].values()) and not any(r["verify_after_reingest"].values()) for r in runs),
               "all_reingests_no_op": all(r["reingest_changed_nothing"] and r["reingest_result"].get("registered") is False for r in runs),
               "schema_and_privileges_clean": all(not r["schema_findings"] and not r["privilege_audit_findings"] for r in runs),
               "ingest_s": {"values": [r["ingest_s"] for r in runs], "median": statistics.median(r["ingest_s"] for r in runs)},
               "reingest_s": {"values": [r["reingest_s"] for r in runs], "median": statistics.median(r["reingest_s"] for r in runs)},
               "peak_rss_mib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024,
               "environment": {"postgres": env, "python": platform.python_version(), "cpu_count": os.cpu_count(),
                               "loadavg_end": os.getloadavg(), "cluster": "throwaway initdb cluster (fsync off), loopback only"},
               "query_note": "category reconstructions of the baseline workload (its SQL was not committed); 600 timed after 20 warm-up"}
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(out, indent=1, sort_keys=True, default=str) + "\n")
        print(json.dumps({k: out[k] for k in ("identical_logical_results", "all_verifications_zero", "all_reingests_no_op",
                                              "schema_and_privileges_clean", "ingest_s", "reingest_s", "accepted_layers")}, indent=1, default=str))
        ok = out["identical_logical_results"] and out["all_verifications_zero"] and out["all_reingests_no_op"] and out["schema_and_privileges_clean"]
        return 0 if ok else 1
    finally:
        cl.stop()
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
