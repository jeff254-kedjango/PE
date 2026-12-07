"""M5.1 identity-operation benchmark (assignment §13.3): latency of identity creation, idempotent retrieval and the
indexed lookups, with nearest-rank P50 / P95 / P99 (05 §1.3), sample counts and the query plans.

One disposable database holds
  * the REAL evidence in --run-dir (the sample, or the full run): its candidates are only READ — none is admitted;
  * an ARTIFICIAL M4 run of `--bulk` isolated single-source footprints, built here by the M4 pipeline and imported
    as artificial_test_fixture, with an explicitly approved TEST policy: every admission measured is of an
    artificial candidate (the database refuses a test policy on real evidence).

Each operation: a warm-up, then `--repetitions` measured passes. The client is co-located (no network), one
pooled connection, statements as the services issue them. No latency threshold exists for these operations in
05 (P-03 concerns HTTP API reads): the figures are measurements, reported for owner review, not PASS / FAIL.
"""
from __future__ import annotations

import argparse
import random
import re
import sys
import threading
import time
from pathlib import Path

from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as X  # noqa: E402

from PE.twin.identity import admission as A  # noqa: E402
from PE.twin.identity import importer as I  # noqa: E402
from PE.twin.tests.identity_support import add_policy, build_bulk_run  # noqa: E402

POLICY = ("bench.single-source", 1)


def timed(fn, items) -> list[float]:
    out = []
    for it in items:
        t0 = time.perf_counter()
        fn(it)
        out.append((time.perf_counter() - t0) * 1000.0)
    return out


def passes(fn, items, reps: int, warm: int = 200) -> dict:
    for it in items[:warm]:
        fn(it)
    runs = [timed(fn, items) for _ in range(reps)]
    return {"passes": [X.percentiles(r) for r in runs], "pooled": X.percentiles([x for r in runs for x in r]),
            "operations_per_second": round(1000.0 / (sum(sum(r) for r in runs) / sum(len(r) for r in runs)), 1)}


def explain(conn, sql: str, params: dict) -> dict:
    cur = conn.connection.cursor()
    cur.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql, params)
    plan = [r[0] for r in cur.fetchall()]
    conn.connection.rollback()
    nodes = sorted(set(re.findall(r"(Seq Scan on \w+|Index (?:Only )?Scan using \w+ on \w+|Bitmap Index Scan on \w+)", "\n".join(plan))))
    return {"sql": " ".join(sql.split()), "nodes": nodes, "sequential_scans": [n for n in nodes if n.startswith("Seq Scan")],
            "plan": plan}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-dir", type=Path, default=None, help="M4 run (or sample) to import as the real evidence")
    ap.add_argument("--attach", default=None, metavar="CLUSTER_DIR:PORT:DATABASE",
                    help="instead of --run-dir: a cluster kept by import_benchmark.py --keep, whose database already holds "
                         "the real evidence (it is restarted, used, and left stopped)")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--work", type=Path, default=None)
    ap.add_argument("--evidence-class", default=None)
    ap.add_argument("--bulk", type=int, default=6000, help="artificial candidates to build (admission subjects)")
    ap.add_argument("--create", type=int, default=1000, help="admissions per measured pass")
    ap.add_argument("--lookups", type=int, default=3000, help="lookups per measured pass")
    ap.add_argument("--repetitions", type=int, default=3)
    ap.add_argument("--label", default="sample")
    a = ap.parse_args()
    X.require_own_checkout()
    out = X.guard_out(a.out)
    work = X.guard_out(a.work or out / "pg")
    need = 100 + a.create * a.repetitions + 2000
    if a.bulk < need:
        raise SystemExit(f"--bulk must be at least {need}")
    rng = random.Random(20261127)  # nosec B311  # fixed seed on purpose — it only shuffles and samples benchmark subjects reproducibly; nothing it draws is an identifier, key or secret
    if (a.run_dir is None) == (a.attach is None):
        raise SystemExit("give exactly one of --run-dir and --attach")
    if a.attach:
        cdir, cport, cdb = a.attach.rsplit(":", 2)
        cluster = X.BenchCluster.attach(Path(cdir), int(cport)).restart()
    else:
        cluster = X.BenchCluster(work).start()
    doc = {"what": "M5.1 identity operations: latency percentiles (nearest rank), co-located client, one pooled connection",
           "label": a.label, "environment": X.environment(cluster), "samples_per_pass": {"create": a.create, "lookups": a.lookups},
           "repetitions": a.repetitions,
           "thresholds": "none defined by 05 for these database operations — measurements only (NOT a PASS / FAIL)"}
    try:
        from PE.ops.db import privileges as P
        from PE.twin.tests.conftest import TwinDB
        t0 = time.time()
        if a.attach:
            db = TwinDB(cluster, cdb, P.TWIN)
            loader = db.worker()
            with loader.connect() as c:
                rid = c.execute(text("""SELECT r.processing_run_id FROM m4_run r JOIN m4_import i USING (run_no)
                                         WHERE r.evidence_class <> 'artificial_test_fixture' AND i.completed_at IS NOT NULL
                                         ORDER BY r.run_no LIMIT 1""")).scalar()
            if rid is None:
                raise SystemExit(f"database {cdb} holds no completed import of real evidence")
            real = {"processing_run_id": rid}
        else:
            db = X.new_database(cluster, "twin_identity_bench")
            loader = db.worker()
            real = I.import_run(loader, a.run_dir, evidence_class=a.evidence_class, options=I.Options(log=lambda m: None))
        doc["environment"].update(X.postgis_versions(db))
        bulk_dir = build_bulk_run(work / "bulk-m4", a.bulk)
        bulk = I.import_run(loader, bulk_dir, evidence_class="artificial_test_fixture", options=I.Options(log=lambda m: None))
        loader.dispose()
        add_policy(db, POLICY[0], POLICY[1])
        cluster.admin("ANALYZE", db=db.name)
        doc["setup_seconds"] = round(time.time() - t0, 1)
        real_rid, bulk_rid = real["processing_run_id"], bulk["processing_run_id"]
        eng = create_engine(db.url("twin_worker"), pool_size=1, max_overflow=0)      # one warm connection, as a service holds
        with eng.connect() as c:
            cur = c.connection.cursor()
            cur.execute("""SELECT r.processing_run_id, r.evidence_class, count(*) FROM m4_candidate c JOIN m4_run r USING (run_no)
                            GROUP BY 1, 2 ORDER BY 1""")
            doc["database"] = {"runs": [{"processing_run_id": r[0], "evidence_class": r[1], "candidates": r[2]} for r in cur.fetchall()]}
            for t in ("m4_candidate", "m4_candidate_member", "m4_source_footprint", "source_record", "m4_match_pair"):
                cur.execute(f"SELECT count(*) FROM {t}")  # nosec B608  # t iterates the literal tuple of table names on the line above
                doc["database"][t] = cur.fetchone()[0]
            cur.execute("""SELECT c.candidate_id FROM m4_candidate c JOIN m4_run r USING (run_no) WHERE r.processing_run_id = %s
                              AND c.candidate_status = 'single_source' AND NOT c.review_required ORDER BY c.candidate_id""", (bulk_rid,))
            subjects = [r[0] for r in cur.fetchall()]
            # lookup subjects: a hash-drawn subset of about 20 000 of each kind (never the whole inventory in memory)
            cur.execute("SET LOCAL statement_timeout = 0")

            def drawn(column: str, source: str, where: str, params: tuple) -> list:
                cur.execute(f"SELECT count(*) FROM {source} WHERE {where}", params)  # nosec B608  # drawn() is local and called three times just below with literal column / table / predicate text only; the run id is bound (%s, params)
                k = max(1, cur.fetchone()[0] // 20000)
                cur.execute(f"SELECT {column} FROM {source} WHERE {where} AND abs(hashtext({column})) %% {k} = 0", params)  # nosec B608  # column / source / where are the literals of the three drawn() calls below, k is an int computed from count(*); the run id is bound (%s, params)
                return [r[0] for r in cur.fetchall()]
            run_no = "(SELECT run_no FROM m4_run WHERE processing_run_id = %s)"
            real_cands = drawn("candidate_id", "m4_candidate", f"run_no = {run_no}", (real_rid,))
            real_keys = drawn("source_record_key", "m4_source_occurrence", f"run_no = {run_no}", (real_rid,))
            ways = drawn("source_native_id", "source_record", "source_native_id LIKE 'way/%%'", ())
            doc["lookup_subject_pools"] = {"real_candidates": len(real_cands), "real_source_record_keys": len(real_keys),
                                           "osm_ways": len(ways), "drawn_by": "abs(hashtext(id)) % k = 0"}
            c.connection.rollback()
        rng.shuffle(subjects)
        if len(subjects) < need:
            raise SystemExit(f"the artificial run has {len(subjects)} clean single-source candidates; {need} needed")
        ops = {}

        # ---- identity creation: each pass admits `create` DISTINCT artificial candidates ----
        def admit(cid):
            return A.admit(eng, processing_run_id=bulk_rid, candidate_id=cid, policy_id=POLICY[0], policy_version=POLICY[1],
                           idempotency_key="bench:" + cid, actor="benchmark", reason="benchmark of an artificial candidate")
        for cid in subjects[:100]:
            admit(cid)
        created, runs = [], []
        for i in range(a.repetitions):
            batch = subjects[100 + i * a.create: 100 + (i + 1) * a.create]
            runs.append(timed(admit, batch))
            created += batch
        ops["identity_creation (admit: decision, asset, admission, member, geometry version, xref — one transaction)"] = {
            "passes": [X.percentiles(r) for r in runs], "pooled": X.percentiles([x for r in runs for x in r]),
            "operations_per_second": round(1000.0 / (sum(sum(r) for r in runs) / sum(len(r) for r in runs)), 1)}
        ops["idempotent_identity_retrieval (admit repeated with the same key)"] = passes(admit, created[:a.lookups], a.repetitions)

        # ---- concurrent creation: 8 connections, distinct candidates ----
        rest = subjects[100 + a.repetitions * a.create: 100 + a.repetitions * a.create + 2000]
        lat, lock, errors = [], threading.Lock(), []

        def worker(chunk):
            e = create_engine(db.url("twin_worker"), pool_size=1, max_overflow=0)
            try:
                mine = []
                for cid in chunk:
                    t0 = time.perf_counter()
                    A.admit(e, processing_run_id=bulk_rid, candidate_id=cid, policy_id=POLICY[0], policy_version=POLICY[1],
                            idempotency_key="bench:" + cid, actor="benchmark", reason="benchmark of an artificial candidate")
                    mine.append((time.perf_counter() - t0) * 1000.0)
                with lock:
                    lat.extend(mine)
            except Exception as exc:                 # noqa: BLE001 — reported in the result
                errors.append(repr(exc))
            finally:
                e.dispose()
        threads = [threading.Thread(target=worker, args=(rest[i::8],)) for i in range(8)]
        t0 = time.perf_counter()
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        wall = time.perf_counter() - t0
        ops["concurrent_identity_creation (8 connections, distinct candidates)"] = {
            "pooled": X.percentiles(lat), "admissions": len(lat), "wall_seconds": round(wall, 2),
            "admissions_per_second": round(len(lat) / wall, 1), "errors": errors}

        # ---- lookups ----
        conn = eng.connect()
        admitted = created + rest
        with_ids = {}
        cur = conn.connection.cursor()
        cur.execute("""SELECT a.candidate_id, s.wsp_id, m.source_id, m.source_record_key FROM identity_admission a
                         JOIN asset s USING (asset_uid) JOIN identity_admission_member m USING (asset_uid)""")
        for cid, wsp, sid, key in cur.fetchall():
            with_ids[cid] = (wsp, sid, key)
        conn.connection.rollback()
        look = [with_ids[c] for c in rng.sample(admitted, a.lookups)]
        rc = rng.sample(real_cands, min(len(real_cands), a.lookups))
        rk = rng.sample(real_keys, min(len(real_keys), a.lookups))
        rw = rng.sample(ways, min(len(ways), a.lookups))

        def end(fn):
            def run(x):
                fn(x)
                conn.connection.rollback()           # each lookup is its own short transaction
            return run
        ops["source_cross_reference_lookup (asset_xref by source_id + source record key)"] = passes(
            end(lambda v: A.xrefs(conn, source_id=v[1], external_id=v[2])), look, a.repetitions)
        ops["source_cross_reference_lookup (asset_xref by wsp_id)"] = passes(end(lambda v: A.xrefs(conn, wsp_id=v[0])), look, a.repetitions)
        ops["candidate_lookup (run + candidate id, with identity state) — REAL evidence"] = passes(
            end(lambda c_: A.candidate(conn, real_rid, c_)), rc, a.repetitions)
        ops["candidate_member_retrieval (run + candidate id) — REAL evidence"] = passes(
            end(lambda c_: A.candidate_members(conn, real_rid, c_)), rc, a.repetitions)
        ops["admission_decision_lookup (by run + candidate id)"] = passes(
            end(lambda c_: A.admission(conn, processing_run_id=bulk_rid, candidate_id=c_)), rng.sample(admitted, a.lookups), a.repetitions)
        ops["admission_decision_lookup (by wsp_id)"] = passes(end(lambda v: A.admission(conn, wsp_id=v[0])), look, a.repetitions)
        ops["decision_history (run + candidate id)"] = passes(
            end(lambda c_: A.decisions(conn, bulk_rid, c_)), rng.sample(admitted, a.lookups), a.repetitions)

        def record(key):
            cur.execute("SELECT * FROM v_source_record WHERE source_record_key = %s", (key,))
            cur.fetchall()

        def native(way):
            cur.execute("SELECT source_record_key FROM source_record WHERE source_native_id = %s", (way,))
            cur.fetchall()

        def pairs(cid):
            cur.execute("""SELECT p.pair_id, p.match_band FROM m4_candidate_member m JOIN m4_match_pair p
                             ON p.run_no = m.run_no AND (p.a_footprint_id = m.footprint_id)
                            WHERE m.run_no = (SELECT run_no FROM m4_run WHERE processing_run_id = %s) AND m.candidate_id = %s
                           UNION ALL
                           SELECT p.pair_id, p.match_band FROM m4_candidate_member m JOIN m4_match_pair p
                             ON p.run_no = m.run_no AND (p.b_footprint_id = m.footprint_id)
                            WHERE m.run_no = (SELECT run_no FROM m4_run WHERE processing_run_id = %s) AND m.candidate_id = %s""",
                        (real_rid, cid, real_rid, cid))
            cur.fetchall()
        ops["source_record_lookup (by source_record_key, with file and release) — REAL evidence"] = passes(end(record), rk, a.repetitions)
        ops["source_record_lookup (by OSM native id) — REAL evidence"] = passes(end(native), rw, a.repetitions)
        ops["pair_evidence_of_a_candidate (both ends) — REAL evidence"] = passes(end(pairs), rc, a.repetitions)
        doc["operations"] = ops

        # ---- query plans of the indexed lookups ----
        one, cand = look[0], rc[0]
        run_no = "(SELECT run_no FROM m4_run WHERE processing_run_id = %(r)s)"
        doc["query_plans"] = {
            "candidate by run + id": explain(conn, f"SELECT * FROM v_candidate_identity v WHERE v.run_no = {run_no} AND v.candidate_id = %(c)s",  # nosec B608  # run_no is the literal sub-select assigned two lines above; run and candidate ids are bound (%(r)s, %(c)s)
                                              {"r": real_rid, "c": cand}),
            "candidate members": explain(conn, f"""SELECT m.footprint_id, f.source_record_key FROM m4_candidate_member m
                JOIN m4_source_footprint f ON f.run_no = m.run_no AND f.footprint_id = m.footprint_id
                WHERE m.run_no = {run_no} AND m.candidate_id = %(c)s""", {"r": real_rid, "c": cand}),  # nosec B608  # run_no is the literal sub-select assigned above the dict; run and candidate ids are bound (%(r)s, %(c)s)
            "xref by source record key": explain(conn, "SELECT * FROM asset_xref x WHERE x.source_id = %(s)s AND x.external_id = %(e)s",
                                                  {"s": one[1], "e": one[2]}),
            "xref by asset": explain(conn, "SELECT x.* FROM asset_xref x JOIN asset s USING (asset_uid) WHERE s.wsp_id = %(w)s", {"w": one[0]}),
            "admission by wsp_id": explain(conn, "SELECT * FROM v_identity_admission v WHERE v.wsp_id = %(w)s", {"w": one[0]}),
            "source record by key": explain(conn, "SELECT * FROM v_source_record WHERE source_record_key = %(k)s", {"k": rk[0]}),
            "source record by native id": explain(conn, "SELECT source_record_key FROM source_record WHERE source_native_id = %(n)s",
                                                   {"n": rw[0]}),
            "pairs of a footprint": explain(conn, f"""SELECT p.pair_id FROM m4_match_pair p WHERE p.run_no = {run_no}
                AND p.a_footprint_id = (SELECT footprint_id FROM m4_candidate_member WHERE run_no = {run_no} AND candidate_id = %(c)s LIMIT 1)""",  # nosec B608  # run_no is the literal sub-select assigned above the dict; run and candidate ids are bound (%(r)s, %(c)s)
                                             {"r": real_rid, "c": cand}),
            "candidates intersecting a point (GiST)": explain(conn, """SELECT c.candidate_id FROM m4_candidate c
                WHERE ST_Intersects(c.geom, (SELECT ST_Centroid(geom) FROM m4_candidate WHERE candidate_id = %(c)s))""", {"c": cand}),
        }
        doc["sequential_scans_in_plans"] = {k: v["sequential_scans"] for k, v in doc["query_plans"].items() if v["sequential_scans"]}
        conn.close()
        with eng.connect() as c:
            doc["outcomes"] = A.outcomes(c)
            cur = c.connection.cursor()
            cur.execute("""SELECT r.evidence_class, count(*) FROM identity_admission a JOIN m4_run r USING (run_no) GROUP BY 1""")
            doc["admissions_by_evidence_class"] = dict(cur.fetchall())
            c.connection.rollback()
        eng.dispose()
        doc["real_candidates_admitted"] = sum(n for k, n in doc["admissions_by_evidence_class"].items() if k != "artificial_test_fixture")
        doc["database_sizes"] = X.relation_sizes(db)
        doc["environment"]["load_average_at_end"] = list(__import__("os").getloadavg())
        ok = not errors and doc["real_candidates_admitted"] == 0
        doc["status"] = "MEASURED" if ok else "FAIL"
    finally:
        cluster.stop(keep=bool(a.attach))
    X.write_json(out / f"identity-benchmark-{a.label}.json", doc)
    for name, v in doc.get("operations", {}).items():
        p = v["pooled"]
        print(f"{name}: n={p['n']} P50 {p['p50_ms']} ms  P95 {p['p95_ms']} ms  P99 {p['p99_ms']} ms")
    return 0 if doc.get("status") == "MEASURED" else 1


if __name__ == "__main__":
    sys.exit(main())
