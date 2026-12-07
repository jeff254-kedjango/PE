"""M5.2 Workstream 1 — bounded performance measurements of the identity operations this workstream added:
registration (create / reconcile / hold), the issuance guard, matching and evidence persistence, the twin API
(spatial lookup, identity reads, the review queue, a reviewer's decision end to end), adjudication at the worker,
the property hierarchy and the geometry queries. One invocation is ONE run; dev/m5/identity_ops_compare.py repeats it
and compares two revisions on the same workload.

    PY=.ci-work/venvs/twin/bin/python
    ALIAS=$(mktemp -d); ln -s "$PWD" "$ALIAS/PE"; export PYTHONPATH=$ALIAS
    $PY dev/m5/identity_ops_benchmark.py --out .ci-work/m5-2/ws1/evidence/performance [--buildings 2000]

WHAT THIS IS — AND IS NOT
  * A BOUNDED, DETERMINISTIC workload on a SYNTHETIC inventory (invented 3 m squares on a 6 m grid in the Nairobi
    test box, a quarter of them with a second, overlapping footprint of another source). It measures the code
    paths; it says nothing about real building density, real overlap rates or county scale.
  * DEV class (05 §1.2): a developer machine that other work shares. A result here is a measurement, never
    acceptance evidence for an SRV-REF target (P-01 … P-03) — those stay NOT VERIFIED.
  * Not a rerun of anything of M5.1: the M4 import is timed only because the workload needs it, and is reported
    as context, not as a result of this benchmark.
  * Everything runs on a disposable cluster made here and removed afterwards; the API is the real application
    (uvicorn) with the real adjudication worker and a TEST authority (twin/e2e/authority_stub.py) — so every API
    request includes one session-authority round trip, as in a deployment.

Method: every API measurement discards a warm-up (--warmup requests) and then records --samples sequential
requests per endpoint; the mixed load (70 % point identify / 30 % bbox, 05 P-01's mix) runs --clients threads.
Percentiles are nearest-rank (05 §1.3). Throughputs are wall-clock, single process unless stated.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import resource
import signal
import subprocess  # nosec B404  # starts this checkout's own API, worker and test authority with fixed argument vectors
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as CM  # noqa: E402

from sqlalchemy import text  # noqa: E402

from PE.twin.e2e import stack as ST  # noqa: E402
from PE.twin.identity import adjudication as J, importer as I, matching as M, registration as R  # noqa: E402
from PE.twin.inventory import pipeline  # noqa: E402
from PE.twin.inventory.config import Params, RunConfig  # noqa: E402
from PE.twin.tests import inventory_fixture as F  # noqa: E402
from PE.twin.tests.identity_support import bulk_extra  # noqa: E402
from PE.twin.tests.operations_support import REVIEWER_POLICY, SYSTEM_POLICY, install_policies  # noqa: E402

SETTINGS = {**CM.BENCH_SETTINGS, "shared_buffers": "512MB"}          # a shared host: a modest, stated buffer size


def workload(n: int) -> dict:
    """n isolated Google squares (identity_support.bulk_extra) plus, deterministically:
       every 4th  — a Microsoft square shifted 1.5 m (IoU 0.33, half covered: review band, a separate candidate);
       every 20th — a Microsoft square shifted 0.2 m (IoU 0.88: M4 groups it with the Google one)."""
    extra = bulk_extra(n)
    ms, cols = [], 200
    for i in range(n):
        x, y = 400 + 6 * (i % cols), 1380 + 6 * (i // cols)
        if i % 20 == 10:
            ms.append(F.ms_feature(F.rect("nairobi", x + 0.2, y, 3, 3)))
        elif i % 4 == 1:
            ms.append(F.ms_feature(F.rect("nairobi", x + 1.5, y, 3, 3)))
    extra["ms_102"] = list(extra.get("ms_102", [])) + ms
    return extra


IDENTITY_GLOBS = ("twin/identity/*.py", "twin/api/*.py", "twin/migrations/*.sql", "twin/*.py", "ops/db/privileges.py")


def code_identity() -> dict:
    """WHICH code this process is measuring — read from the package it actually imported, not from a label: the
    directory the package PE was loaded from, the files the measured modules were loaded from, and the SHA-256 of
    every source file of the identity code, the API, the migrations and the role model in that directory. The
    comparison driver (identity_ops_compare.py) checks these hashes against `git show <revision>:<file>`."""
    import hashlib
    import PE
    root = Path(list(PE.__path__)[0]).resolve()
    files = {}
    for pattern in IDENTITY_GLOBS:
        for f in sorted(root.glob(pattern)):
            files[str(f.relative_to(root))] = hashlib.sha256(f.read_bytes()).hexdigest()
    tree = hashlib.sha256("".join(f"{k} {v}\n" for k, v in sorted(files.items())).encode()).hexdigest()
    loaded = {m.__name__: str(Path(m.__file__).resolve()) for m in (J, I, M, R, ST, pipeline)}
    return {"package_root": str(root), "files": files, "tree_sha256": tree, "modules_loaded_from": loaded,
            "all_modules_under_package_root": all(v.startswith(str(root) + "/") for v in loaded.values()),
            "migrations": sorted(k.rsplit("/", 1)[1] for k in files if k.endswith(".sql")),
            "markers": {"adjudication_checks_stale_evidence_at_apply": hasattr(J, "_stale_evidence"),
                        "worker_survives_failed_requests": "apply_failed" in Path(J.__file__).read_text()}}


# ---- resource and database measurement during a stage (WS1 acceptance-gap closure) -----------------------------------
CLK_TCK = os.sysconf("SC_CLK_TCK")
PAGE_KB = os.sysconf("SC_PAGE_SIZE") // 1024


def _proc_children() -> dict:
    kids: dict = {}
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                ppid = int(open(f"/proc/{d}/stat").read().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            kids.setdefault(ppid, []).append(int(d))
    return kids


def _tree(root: int, kids: dict) -> list:
    out, todo = [], [root]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


def _cpu_rss(pid: int):
    """(utime + stime ticks, RSS kB) of one process, or None when it is gone."""
    try:
        f = open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()
        return int(f[11]) + int(f[12]), int(f[21]) * PAGE_KB
    except (OSError, IndexError, ValueError):
        return None


def _host_cpu():
    f = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    idle = f[3] + f[4]
    return sum(f), idle


PG_DB_COUNTERS = ("xact_commit", "xact_rollback", "blks_read", "blks_hit", "tup_returned", "tup_fetched", "tup_inserted", "tup_updated",
                  "tup_deleted", "temp_files", "temp_bytes", "deadlocks", "conflicts")


class Stage:
    """Samples, every `interval` s while a stage runs: CPU time and RSS of each named process group (a process and
    its descendants, read from /proc), host CPU busy share, and from PostgreSQL the number of active backends and of
    backends waiting for a lock in the measured database. Reports deltas of pg_stat_database and pg_stat_bgwriter.
    CPU utilisation is CPU-seconds per wall-second x 100 (100 % = one core)."""

    def __init__(self, name: str, groups: dict, sup_engine, dbname: str, interval: float = 0.2):
        self.name, self.groups, self.sup, self.dbname, self.interval = name, groups, sup_engine, dbname, interval
        self.cpu_first: dict = {}
        self.cpu_last: dict = {}
        self.rss_peak = {g: 0 for g in groups}
        self.active_max = self.lock_waiters_max = self.lock_wait_samples = self.samples = self.failed_samples = 0
        self.stop_flag = threading.Event()

    def _pg(self, sql: str):
        with self.sup.connect() as c:
            return c.execute(text(sql), {"d": self.dbname}).fetchone()

    def _tick(self, kids):
        for g, root in self.groups.items():
            rss = 0
            for pid in _tree(root, kids):
                v = _cpu_rss(pid)
                if v is None:
                    continue
                self.cpu_first.setdefault((g, pid), v[0])
                self.cpu_last[(g, pid)] = v[0]
                rss += v[1]
            self.rss_peak[g] = max(self.rss_peak[g], rss)

    def _loop(self):
        while not self.stop_flag.is_set():
            self._tick(_proc_children())
            try:
                active, waiting = self._pg("""SELECT count(*) FILTER (WHERE state = 'active'), count(*) FILTER (WHERE wait_event_type = 'Lock')
                                                FROM pg_stat_activity WHERE datname = :d AND pid <> pg_backend_pid()""")
                self.active_max, self.lock_waiters_max = max(self.active_max, active), max(self.lock_waiters_max, waiting)
                self.lock_wait_samples += 1 if waiting else 0
            except Exception:                         # noqa: BLE001 — a sample is skipped, never the measurement
                self.failed_samples += 1
            self.samples += 1
            self.stop_flag.wait(self.interval)

    def __enter__(self):
        cols = ", ".join(PG_DB_COUNTERS)
        self.db0 = self._pg(f"SELECT {cols} FROM pg_stat_database WHERE datname = :d")   # nosec B608  # constant column names
        self.bg0 = self._pg("SELECT buffers_checkpoint + buffers_clean + buffers_backend FROM pg_stat_bgwriter")
        self.host0, self.t0 = _host_cpu(), time.perf_counter()
        self._tick(_proc_children())
        self.th = threading.Thread(target=self._loop, daemon=True)
        self.th.start()
        return self

    def __exit__(self, *exc):
        self.stop_flag.set()
        self.th.join(timeout=5)
        self._tick(_proc_children())
        wall = time.perf_counter() - self.t0
        h1 = _host_cpu()
        cols = ", ".join(PG_DB_COUNTERS)
        db1 = self._pg(f"SELECT {cols} FROM pg_stat_database WHERE datname = :d")         # nosec B608  # constant column names
        bg1 = self._pg("SELECT buffers_checkpoint + buffers_clean + buffers_backend FROM pg_stat_bgwriter")
        cpu = {}
        for g in self.groups:
            ticks = sum(self.cpu_last[k] - self.cpu_first[k] for k in self.cpu_last if k[0] == g)
            cpu[g] = {"cpu_seconds": round(ticks / CLK_TCK, 2), "cpu_utilisation_percent": round(ticks / CLK_TCK / wall * 100, 1) if wall else None,
                      "peak_rss_mb": round(self.rss_peak[g] / 1024, 1)}
        dt, di = h1[0] - self.host0[0], h1[1] - self.host0[1]
        blks = {k: int(b) - int(a) for k, a, b in zip(PG_DB_COUNTERS, self.db0, db1)}
        hits = blks["blks_hit"] + blks["blks_read"]
        self.result = {"stage": self.name, "wall_seconds": round(wall, 2), "processes": cpu,
                       "host_cpu_busy_percent": round((dt - di) / dt * 100, 1) if dt else None,
                       "postgres": {**blks, "buffer_hit_ratio": round(blks["blks_hit"] / hits, 4) if hits else None,
                                    "buffers_written": int(bg1[0]) - int(self.bg0[0]), "max_active_backends": self.active_max,
                                    "max_backends_waiting_for_a_lock": self.lock_waiters_max,
                                    "samples_with_a_lock_wait": self.lock_wait_samples, "samples": self.samples,
                                    "samples_failed": self.failed_samples}}
        return False


def postmaster_pid(cluster) -> int:
    return int((Path(cluster.dir) / "data" / "postmaster.pid").read_text().split()[0])


def closed_loop(client, paths: list, clients: int, per_client: int, warmup: int, method: str = "GET", bodies=None) -> dict:
    """`clients` threads, each sending `per_client` requests back to back (closed loop, no think time) after `warmup`
    discarded requests of its own. Latency per request; throughput = completed requests / wall time of the measured
    part; an error is any status outside 2xx or a request that raised (timeout, connection refused)."""
    lat, errors, codes, lock, warm_errors = [], [0], {}, threading.Lock(), [0]
    gate = threading.Barrier(clients + 1)

    def worker(k):
        mine = [paths[(k * per_client + i) % len(paths)] for i in range(warmup + per_client)]
        for path in mine[:warmup]:
            try:
                client.call(path)
            except Exception:                         # noqa: BLE001 — warm-up only, counted
                with lock:
                    warm_errors[0] += 1
        gate.wait()
        for i, path in enumerate(mine[warmup:]):
            try:
                if bodies is None:
                    status, ms_, _ = client.call(path, method)
                else:
                    body, hdr = bodies(k, i, path)
                    status, ms_, _ = client.call(path, method, body, hdr)
            except Exception:                         # noqa: BLE001 — counted as an error
                status, ms_ = 0, None
            with lock:
                codes[status] = codes.get(status, 0) + 1
                if ms_ is not None:
                    lat.append(ms_)
                if not 200 <= status < 300:
                    errors[0] += 1
    threads = [threading.Thread(target=worker, args=(k,)) for k in range(clients)]
    [t.start() for t in threads]
    gate.wait()
    t0 = time.perf_counter()
    [t.join() for t in threads]
    wall = time.perf_counter() - t0
    n = clients * per_client
    return {"clients": clients, "requests": n, **CM.percentiles(lat), "throughput_rps": round(n / wall, 1) if wall else None,
            "errors": errors[0], "error_rate": round(errors[0] / n, 4) if n else None, "status_codes": codes,
            "warmup_errors": warm_errors[0]}


def timed(fn):
    t0 = time.perf_counter()
    out = fn()
    return out, time.perf_counter() - t0


def vm_hwm_mb(pid: int):
    try:
        for line in open(f"/proc/{pid}/status"):
            if line.startswith("VmHWM"):
                return round(int(line.split()[1]) / 1024, 1)
    except OSError:
        return None


class Client:
    def __init__(self, base: str, token: str):
        if not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}", base):
            # the bearer token of the run is sent to `base`: only the server this benchmark started on loopback
            raise ValueError(f"the benchmark client talks to http://127.0.0.1:<port> only (got {base!r})")
        self.base, self.token = base, token

    def call(self, path: str, method: str = "GET", body=None, headers=None):
        req = urllib.request.Request(self.base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json", **(headers or {})})
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=30) as r:      # nosec B310  # http://127.0.0.1 only (the server started below)
                data, status = r.read(), r.status
        except urllib.error.HTTPError as e:
            data, status = e.read(), e.code
        return status, (time.perf_counter() - t0) * 1000, data


def measure(client: Client, name: str, paths, *, warmup: int, samples: int) -> dict:
    lat, statuses, size = [], {}, 0
    for i in range(warmup + samples):
        status, ms, data = client.call(paths[i % len(paths)])
        if i >= warmup:
            lat.append(ms)
            statuses[status] = statuses.get(status, 0) + 1
            size = max(size, len(data))
    return {"endpoint": name, **CM.percentiles(lat), "status_codes": statuses, "largest_response_bytes": size,
            "requests_per_second_sequential": round(len(lat) / (sum(lat) / 1000), 1)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--work", type=Path, default=None)
    ap.add_argument("--buildings", type=int, default=2000, help="synthetic Google footprints (bounded: 200 … 8000)")
    ap.add_argument("--warmup", type=int, default=30)
    ap.add_argument("--samples", type=int, default=300)
    ap.add_argument("--clients", type=int, default=4)
    ap.add_argument("--decisions", type=int, default=30)
    ap.add_argument("--hierarchy", type=int, default=100, help="buildings given synthetic units (part, 2 dwellings, parcel)")
    ap.add_argument("--concurrency", type=lambda v: tuple(int(x) for x in v.split(",")), default=(1, 5, 20),
                    help="caller counts of the concurrency sweep (default 1,5,20)")
    ap.add_argument("--per-client", type=int, default=40, help="measured requests per caller and workload in the sweep")
    ap.add_argument("--decisions-per-caller", type=int, default=3, help="decisions each concurrent reviewer files")
    a = ap.parse_args()
    if not 200 <= a.buildings <= 8000:
        raise SystemExit("--buildings is bounded to 200 … 8000: this is not a county-scale benchmark")
    CM.require_own_checkout()
    out = CM.guard_out(a.out)
    work = CM.guard_out(a.work or out / "work")
    rng = random.Random(52)                                      # nosec B311  # a reproducible request mix, not a secret
    doc = {"what": "M5.2 WS1 identity operations — bounded DEV measurements on a SYNTHETIC workload",
           "label": "DEV · SYNTHETIC · BOUNDED — not SRV-REF acceptance, not county scale",
           "parameters": {"buildings": a.buildings, "warmup": a.warmup, "samples": a.samples, "clients": a.clients,
                          "decisions": a.decisions, "hierarchy": a.hierarchy}}
    cluster = CM.BenchCluster(work / "pg", SETTINGS).start()
    procs = []
    try:
        doc["environment"] = CM.environment(cluster)
        doc["code_identity"] = code_identity()
        # ---- workload ----------------------------------------------------------------------------------------------
        info = F.build_raw(work / "raw", workload(a.buildings))

        def m4(out_name, params=None):
            kw = {"params": params} if params is not None else {}
            return pipeline.Run(RunConfig(raw_root=work / "raw", out_root=work / out_name, crosscheck_boundary=info["crosscheck"],
                                          memory_limit="1GB", threads=2, **kw)).execute()
        (run_a, t_m4) = timed(lambda: m4("out-a"))
        run_b = m4("out-b", Params(match_centroid_m=1.0))
        rid_a = json.loads((Path(run_a) / "run-manifest.json").read_text())["processing_run_id"]
        rid_b = json.loads((Path(run_b) / "run-manifest.json").read_text())["processing_run_id"]
        db = CM.new_database(cluster, "twin_bench")
        doc["environment"]["postgis"] = CM.postgis_versions(db)
        w = db.worker()
        opts = I.Options(log=lambda m: None)
        (_, t_import) = timed(lambda: I.import_run(w, run_a, evidence_class="artificial_test_fixture", options=opts))
        install_policies(db)

        def one(sql, **kw):
            with db.superuser().connect() as c:
                return c.execute(text(sql), kw).scalar()
        n_cand = one("SELECT count(*) FROM m4_candidate")
        doc["workload"] = {
            "source_combinations": dict(db.superuser().connect().execute(text(
                "SELECT array_to_string(member_sources, '+'), count(*) FROM m4_candidate GROUP BY 1 ORDER BY 1")).fetchall()),
            "candidates_run_a": n_cand, "m4_pairs_run_a": one("SELECT count(*) FROM m4_match_pair"),
            "source_records": one("SELECT count(*) FROM source_record"),
            "context_not_a_result": {"m4_pipeline_seconds": round(t_m4, 2), "m5_1_import_seconds": round(t_import, 2)},
            "policy": f"{SYSTEM_POLICY[0]}/{SYSTEM_POLICY[1]} (TEST fixture policy: single- and multi-source, flagged included)"}

        # ---- registration: create / hold (issuance guard) -----------------------------------------------------------
        sup = db.superuser()
        groups_db = {"benchmark_process (registration / matching run in-process)": os.getpid(), "postgres": postmaster_pid(cluster)}
        stages = {}
        stage_reg = Stage("registration", groups_db, sup, "twin_bench")
        stage_reg.__enter__()
        (reg, t_reg) = timed(lambda: R.register_run(w, rid_a, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1],
                                                    actor="bench", detail_limit=0))
        (reg2, t_reg2) = timed(lambda: R.register_run(w, rid_a, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1],
                                                      actor="bench", detail_limit=0))
        stage_reg.__exit__(None, None, None)
        stages["registration (create + replay)"] = stage_reg.result
        doc["registration"] = {
            "candidates_examined": reg["candidates_examined"], "outcomes": reg["outcomes"], "seconds": round(t_reg, 2),
            "candidates_per_second": round(reg["candidates_examined"] / t_reg, 1),
            "identities_created_per_second": round(reg["identities_created"] / t_reg, 1),
            "replay": {"candidates_examined": reg2["candidates_examined"], "identities_created": reg2["identities_created"],
                       "seconds": round(t_reg2, 2), "candidates_per_second": round(reg2["candidates_examined"] / max(t_reg2, 1e-9), 1)},
            "concurrency": "1 process (one registration runs at a time, by design)"}

        # ---- matching and evidence persistence ------------------------------------------------------------------------
        cfg = json.dumps(M.canonical_config())
        with db.superuser().connect() as c:
            (pairs, t_join) = timed(lambda: c.execute(text("""
                SELECT count(*) FROM m4_candidate c JOIN asset_geometry_version v ON v.superseded_at IS NULL AND ST_Intersects(v.geom, c.geom)
                  JOIN asset a ON a.asset_uid = v.asset_uid AND a.kind = 'building' AND a.status = 'active'
                 WHERE twin_candidate_state(c.run_no, c.candidate_id) = 'candidate'""")).scalar())
            (n_eval, t_eval) = timed(lambda: c.execute(text("""
                SELECT count(*) FILTER (WHERE (f ->> 'comparable')::boolean) FROM (
                    SELECT twin_match_evaluate(a.geom, b.geom, CAST(:cfg AS jsonb)) AS f
                      FROM asset_geometry_version a JOIN asset_geometry_version b ON a.asset_uid < b.asset_uid AND ST_DWithin(a.geom, b.geom, 0.00008)
                     LIMIT 5000) x"""), {"cfg": cfg}).scalar())
        with Stage("matching run", groups_db, sup, "twin_bench") as st_m:
            (ms, t_match) = timed(lambda: M.run_matching(w, rid_a))
        stages["matching run"] = st_m.result
        (ms2, t_match2) = timed(lambda: M.run_matching(w, rid_a))
        stored = ms["candidate_asset"]["proposals_stored"] + ms["asset_asset"]["proposals_stored"]
        evaluated = ms["candidate_asset"]["overlapping_pairs_evaluated"] + ms["asset_asset"]["overlapping_pairs_evaluated"]
        doc["matching"] = {
            "candidate_pair_generation": {"what": "GiST spatial join of open candidates with current asset geometries (no evaluation)",
                                          "pairs": int(pairs), "seconds": round(t_join, 3),
                                          "pairs_per_second": round(pairs / max(t_join, 1e-9), 1)},
            "feature_evaluation": {"what": "twin_match_evaluate() on neighbouring asset pairs (features, rule, band)", "pairs": 5000,
                                   "comparable": int(n_eval), "seconds": round(t_eval, 3),
                                   "pairs_per_second": round(5000 / max(t_eval, 1e-9), 1),
                                   "microseconds_per_pair": round(t_eval / 5000 * 1e6, 1)},
            "run": {"candidates_evaluated": ms["candidate_asset"]["candidates_evaluated"],
                    "active_assets": ms["asset_asset"]["active_building_assets"], "pairs_evaluated": evaluated,
                    "proposals_stored": stored, "seconds": round(t_match, 2),
                    "pairs_evaluated_per_second": round(evaluated / t_match, 1),
                    "proposals_persisted_per_second": round(stored / t_match, 1),
                    "stored_by_kind_band_relationship": ms["stored_by_kind_band_relationship"]},
            "repeat_run_stores_nothing": {"proposals_stored": ms2["candidate_asset"]["proposals_stored"] + ms2["asset_asset"]["proposals_stored"],
                                          "seconds": round(t_match2, 2)},
            "concurrency": "1 transaction (one matcher runs at a time, by design)"}
        with w.connect() as c:
            doc["review_queue_rate"] = M.review_queue_rate(c, rid_a)["total"]

        # ---- reconciliation: the same source records in another run ---------------------------------------------------
        (_, t_import_b) = timed(lambda: I.import_run(w, run_b, evidence_class="artificial_test_fixture", options=opts))
        with Stage("reconciliation", groups_db, sup, "twin_bench") as st_r:
            (regb, t_regb) = timed(lambda: R.register_run(w, rid_b, policy_id=SYSTEM_POLICY[0], policy_version=SYSTEM_POLICY[1],
                                                          actor="bench", detail_limit=0))
        stages["reconciliation"] = st_r.result
        with w.connect() as c:
            integrity = R.registry_integrity(c)
        doc["reconciliation"] = {"candidates_examined": regb["candidates_examined"], "outcomes": regb["outcomes"],
                                 "seconds": round(t_regb, 2), "candidates_per_second": round(regb["candidates_examined"] / t_regb, 1),
                                 "identities_created": regb["identities_created"], "registry_integrity": integrity["status"],
                                 "context_not_a_result": {"m5_1_import_seconds": round(t_import_b, 2)}}

        # ---- geometry queries -----------------------------------------------------------------------------------------
        lon0, lat0 = F.rect("nairobi", 400 + 6 * 100, 1380 + 6 * (a.buildings // 400), 0, 0)[0]
        with db.engine(db.model.readonly[0]).connect() as c:
            plans = {}
            for name, sql in (("bbox ≈ 0.04 km²", f"""SELECT s.wsp_id FROM asset_geometry_version v JOIN asset s ON s.asset_uid = v.asset_uid
                                 WHERE v.superseded_at IS NULL AND s.kind = 'building' AND s.status = 'active'
                                   AND v.geom && ST_MakeEnvelope({lon0 - 0.001}, {lat0 - 0.001}, {lon0 + 0.001}, {lat0 + 0.001}, 4326)
                                   AND ST_Intersects(v.geom, ST_MakeEnvelope({lon0 - 0.001}, {lat0 - 0.001}, {lon0 + 0.001}, {lat0 + 0.001}, 4326))
                                 ORDER BY s.wsp_id LIMIT 501"""),      # nosec B608  # floats computed here
                              ("point, 25 m — geography distance only (the form of the WS1.a API)",
                               f"""SELECT s.wsp_id FROM asset_geometry_version v JOIN asset s ON s.asset_uid = v.asset_uid
                                 WHERE v.superseded_at IS NULL AND s.kind = 'building' AND s.status = 'active'
                                   AND ST_DWithin(v.geom::geography, ST_SetSRID(ST_MakePoint({lon0}, {lat0}), 4326)::geography, 25)
                                 ORDER BY s.wsp_id LIMIT 501"""),      # nosec B608  # floats computed here
                              ("point, 25 m — index-supported box, then the exact distance (the form of the WS1.b API)",
                               f"""SELECT s.wsp_id FROM asset_geometry_version v JOIN asset s ON s.asset_uid = v.asset_uid
                                 WHERE v.superseded_at IS NULL AND s.kind = 'building' AND s.status = 'active'
                                   AND v.geom && ST_Envelope(ST_Buffer(ST_SetSRID(ST_MakePoint({lon0}, {lat0}), 4326)::geography, 28.5)::geometry)
                                   AND ST_DWithin(v.geom::geography, ST_SetSRID(ST_MakePoint({lon0}, {lat0}), 4326)::geography, 25)
                                 ORDER BY s.wsp_id LIMIT 501""")):      # nosec B608  # floats computed here
                rows = [r[0] for r in c.execute(text("EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) " + sql))]
                plans[name] = {"uses_gist_index": any("ix_asset_geometry_geom" in r for r in rows),
                               "execution_time_ms": float(next(r for r in rows if r.startswith("Execution Time")).split()[2]),
                               "planning_time_ms": float(next(r for r in rows if r.startswith("Planning Time")).split()[2]),
                               "plan": rows}
        doc["geometry_queries"] = plans

        # ---- the API: the real application, the real worker, a TEST authority ------------------------------------------
        priv, pub = ST.write_keys(work)
        p_auth, p_api = ST.free_ports(2)
        secret = "bench-" + os.urandom(12).hex()

        def spawn(name, cmd, env):
            p = subprocess.Popen([str(x) for x in cmd], env={**CM.child_env(), **env}, stdout=open(out / f"{name}.log", "w"),   # nosec B603  # this interpreter, module names and ports from this function; no shell
                                 stderr=subprocess.STDOUT, start_new_session=True)
            procs.append(p)
            return p
        py = sys.executable
        spawn("authority", [py, "-m", "uvicorn", "PE.twin.e2e.authority_stub:app", "--host", "127.0.0.1", "--port", p_auth, "--log-level", "warning"],
              {"TWIN_E2E_PRIVATE_KEY_PATH": str(priv), "TWIN_E2E_PUBLIC_KEY_PATH": str(pub), "TWIN_E2E_INTROSPECTION_SECRET": secret,
               "TWIN_E2E_WEB_ORIGIN": "http://127.0.0.1:1"})
        api_proc = spawn("twin-api", [py, "-m", "PE.twin.api", "--port", p_api],
                         {"TWIN_ENV": "development", "TWIN_DATABASE_URL": db.url(db.model.readonly[0]),
                          "TWIN_REVIEW_DATABASE_URL": db.url(db.model.submitter_roles[0]), "TWIN_JWT_PUBLIC_KEY_PATH": str(pub),
                          "TWIN_JWT_SCOPE": ST.SCOPE, "TWIN_WEESPAS_URL": f"http://127.0.0.1:{p_auth}",
                          "TWIN_WEESPAS_INTROSPECTION_SECRET": secret, "TWIN_API_DECISION_WAIT_S": "15",
                          # one synthetic reviewer files every decision of the run: the per-reviewer backstop
                          # (twin/api/limits.py, 30 a minute) is not what is being measured
                          "TWIN_API_DECISIONS_PER_MINUTE": "100000"})
        worker_proc = spawn("adjudication-worker", [py, "-m", "PE.twin.identity", "adjudications", "--watch", "--poll-s", "0.05"],
                            {"TWIN_ENV": "development", "TWIN_DATABASE_URL": db.url(db.model.readwrite[0])})
        ST.wait_http(f"http://127.0.0.1:{p_auth}/login", name="test authority")
        ST.wait_http(f"http://127.0.0.1:{p_api}/readyz", name="twin API")
        req = urllib.request.Request(f"http://127.0.0.1:{p_auth}/__test/token", method="POST", data=json.dumps(
            {"sub": "weespas-user-0042", "role": "staff"}).encode(), headers={"Content-Type": "application/json"})
        token = json.loads(urllib.request.urlopen(req, timeout=10).read())["token"]      # nosec B310  # http://127.0.0.1 only
        client = Client(f"http://127.0.0.1:{p_api}", token)
        with db.superuser().connect() as c:
            wsp = [r[0] for r in c.execute(text("SELECT wsp_id FROM asset WHERE status = 'active' ORDER BY wsp_id"))]
            cents = [(r[0], r[1]) for r in c.execute(text(
                "SELECT ST_X(ST_PointOnSurface(geom)), ST_Y(ST_PointOnSurface(geom)) FROM asset_geometry_version ORDER BY asset_uid"))]
            props = [r[0] for r in c.execute(text("""SELECT p.proposal_uid::text FROM match_proposal p JOIN v_match_proposal_state v
                                                       USING (proposal_uid) WHERE v.state = 'open' AND p.review_required ORDER BY p.proposal_seq"""))]
        rng.shuffle(wsp)
        rng.shuffle(cents)
        pts = cents[:200]

        def bbox(lon, lat, half_deg=0.0015):                      # ≈ 330 m × 330 m ≈ 0.11 km², ≤ 1 km² (05 P-01)
            return f"/v1/assets?bbox={lon - half_deg:.7f},{lat - half_deg:.7f},{lon + half_deg:.7f},{lat + half_deg:.7f}"
        kw = {"warmup": a.warmup, "samples": a.samples}
        api = [
            measure(client, "GET /v1/assets?lon&lat (point identify, 25 m)", [f"/v1/assets?lon={x:.7f}&lat={y:.7f}" for x, y in pts], **kw),
            measure(client, "GET /v1/assets?bbox (≈ 0.11 km², ≤ 500 features)", [bbox(x, y) for x, y in pts], **kw),
            measure(client, "GET /v1/assets/{wsp_id}", [f"/v1/assets/{i}" for i in wsp[:200]], **kw),
            measure(client, "GET /v1/assets/{wsp_id}/xrefs", [f"/v1/assets/{i}/xrefs" for i in wsp[:200]], **kw),
            measure(client, "GET /v1/assets/{wsp_id}/lineage", [f"/v1/assets/{i}/lineage" for i in wsp[:200]], **kw),
            measure(client, "GET /v1/review-queue (page of 25)", ["/v1/review-queue?limit=25"], **kw),
            measure(client, "GET /v1/match-proposals/{uid} (full evidence)", [f"/v1/match-proposals/{u}" for u in props[:200]], **kw),
            measure(client, "GET /v1/me (authentication + session authority only)", ["/v1/me"], **kw),
        ]
        doc["api_latency_sequential"] = api
        # the P-01 mix under a few concurrent clients
        mix = [(f"/v1/assets?lon={x:.7f}&lat={y:.7f}" if rng.random() < 0.7 else bbox(x, y)) for x, y in (rng.choice(pts) for _ in range(a.samples * a.clients))]
        lat, lock, errors = [], threading.Lock(), [0]

        def run(chunk):
            for path in chunk:
                status, ms_, _ = client.call(path)
                with lock:
                    lat.append(ms_)
                    errors[0] += status != 200
        for path in mix[:a.warmup]:
            client.call(path)
        threads = [threading.Thread(target=run, args=(mix[i::a.clients],)) for i in range(a.clients)]
        t0 = time.perf_counter()
        [t.start() for t in threads]
        [t.join() for t in threads]
        wall = time.perf_counter() - t0
        doc["api_mixed_load"] = {"mix": "70 % point identify / 30 % bbox (05 P-01's mix)", "concurrent_clients": a.clients,
                                 **CM.percentiles(lat), "requests_per_second": round(len(lat) / wall, 1), "errors": errors[0],
                                 "note": "closed-loop clients on the same machine as the server and the database; 05's open-model "
                                         "protocol on SRV-REF is NOT what was run"}
        # ---- concurrency sweep: 1 / 5 / 20 closed-loop callers per workload (WS1 acceptance-gap closure) ---------------
        groups_api = {"twin_api": api_proc.pid, "adjudication_worker": worker_proc.pid, "postgres": postmaster_pid(cluster),
                      "benchmark_clients": os.getpid()}
        read_workloads = [
            ("GET /v1/assets?lon&lat (point identify, 25 m)", [f"/v1/assets?lon={x:.7f}&lat={y:.7f}" for x, y in pts]),
            ("GET /v1/assets?bbox (≈ 0.11 km²)", [bbox(x, y) for x, y in pts]),
            ("GET /v1/assets/{wsp_id} (identity registry read)", [f"/v1/assets/{i}" for i in wsp[:200]]),
            ("GET /v1/assets/{wsp_id}/xrefs (source references)", [f"/v1/assets/{i}/xrefs" for i in wsp[:200]]),
            ("GET /v1/review-queue (page of 25)", ["/v1/review-queue?limit=25"]),
            ("GET /v1/match-proposals/{uid} (proposal evidence)", [f"/v1/match-proposals/{u}" for u in props[:200]]),
        ]
        sweep = []
        for name, paths in read_workloads:
            for c in a.concurrency:
                with Stage(f"{name} × {c}", groups_api, sup, "twin_bench") as st:
                    r = closed_loop(client, paths, c, a.per_client, min(5, a.warmup))
                sweep.append({"workload": name, **r, "resources": st.result})
        doc["concurrency_sweep"] = {"what": "closed-loop callers without think time on the same machine as the API and the database; "
                                            "every request authenticated and introspected; DEV, synthetic",
                                    "levels": list(a.concurrency), "requests_per_caller": a.per_client, "results": sweep}

        # a reviewer's decision, end to end: POST → filed (twin_reviewer) → applied by the worker (twin_worker) → answer
        dec = []
        for i, uid in enumerate(props[:a.decisions]):
            _, _, data = client.call(f"/v1/match-proposals/{uid}")
            fp = json.loads(data)["evidence_fingerprint"]
            status, ms_, data = client.call(f"/v1/match-proposals/{uid}/adjudications", "POST",
                                            {"outcome": "different", "reason": "benchmark decision (synthetic)", "evidence_fingerprint": fp,
                                             "confirm": True}, {"Idempotency-Key": f"bench-decision-{i:05d}"})
            if status == 201 and json.loads(data)["status"] == "applied":
                dec.append(ms_)
        doc["decision_end_to_end"] = {"what": "POST /v1/match-proposals/{uid}/adjudications ('different'): authenticate, file the request, "
                                              "worker applies it (poll 50 ms), read the decision back",
                                      "decisions_applied": len(dec), "requested": min(a.decisions, len(props)), **CM.percentiles(dec)}
        # ---- adjudication at the worker: file (twin_reviewer) + apply (twin_worker), without the HTTP layer ------------
        rev = db.engine(db.model.submitter_roles[0])
        who = {"reviewer_subject": "weespas-user-0042", "reviewer_role": "staff",
               "authorization_evidence": {"authority": "BENCHMARK FIXTURE — no Weespas session was involved", "role_source": "fixture"}}
        with db.superuser().connect() as c:
            open_ca = [(r[0], r[1]) for r in c.execute(text("""
                SELECT p.proposal_uid::text, p.evidence_fingerprint FROM match_proposal p JOIN v_match_proposal_state v USING (proposal_uid)
                 WHERE v.state = 'open' AND p.review_required AND p.proposal_kind = 'candidate_asset' ORDER BY p.proposal_seq"""))]
        adj = {}
        for k, (outcome, payload) in enumerate((("same", None), ("not_a_building", {"applies_to": "candidate"}), ("different", None))):
            t_submit, t_apply, applied, other = [], [], 0, {}
            for i, (uid, fp) in enumerate(open_ca[k::3][:a.decisions]):
                t0 = time.perf_counter()
                q = J.submit(rev, proposal_uid=uid, evidence_fingerprint=fp, outcome=outcome, reason="benchmark decision (synthetic)",
                             idempotency_key=f"bench-worker-{outcome}-{i:05d}", payload=payload, **who)
                t1 = time.perf_counter()
                got = J.apply(w, q["request_uid"])
                t2 = time.perf_counter()
                if got.get("status") == "applied":
                    applied += 1
                    t_submit.append((t1 - t0) * 1000)
                    t_apply.append((t2 - t1) * 1000)
                else:
                    other[str(got.get("status"))] = other.get(str(got.get("status")), 0) + 1
            adj[outcome] = {"applied": applied, "not_applied": other, "submit": CM.percentiles(t_submit), "apply": CM.percentiles(t_apply)}
        rev.dispose()
        doc["adjudication_worker"] = {"what": "adjudication.submit() as twin_reviewer, then adjudication.apply() as twin_worker, per decision; "
                                              "candidate-and-asset proposals of the review band; split and merge are not timed (each needs "
                                              "a hand-built successor: covered functionally by the tests, not measured here)",
                                      "outcomes": adj}

        # ---- decisions under concurrency: distinct open proposals, 'different', through the API ---------------------
        with db.superuser().connect() as c:
            remaining = [r[0] for r in c.execute(text("""SELECT p.proposal_uid::text FROM match_proposal p JOIN v_match_proposal_state v
                                                          USING (proposal_uid) WHERE v.state = 'open' AND p.review_required
                                                          ORDER BY p.proposal_seq"""))]
        fps = {}
        with db.superuser().connect() as c:
            for u, f in c.execute(text("SELECT proposal_uid::text, evidence_fingerprint FROM match_proposal WHERE proposal_uid::text = ANY (:u)"),
                                  {"u": remaining}):
                fps[u] = f
        decision_sweep, used = [], 0
        for c in a.concurrency:
            n = c * a.decisions_per_caller
            batch = remaining[used:used + n]
            used += n
            if len(batch) < n:
                decision_sweep.append({"clients": c, "status": f"NOT RUN: {len(batch)} open proposals left, {n} needed"})
                continue
            paths = [f"/v1/match-proposals/{u}/adjudications" for u in batch]

            def body(k, i, path, _c=c):
                u = path.split("/")[3]
                return ({"outcome": "different", "reason": "benchmark decision under concurrency (synthetic)", "evidence_fingerprint": fps[u],
                         "confirm": True}, {"Idempotency-Key": f"bench-conc-{_c:02d}-{u}"})
            with Stage(f"decisions × {c}", groups_api, sup, "twin_bench") as st:
                r = closed_loop(client, paths, c, a.decisions_per_caller, 0, "POST", body)
            with db.superuser().connect() as cc:
                applied = cc.execute(text("""SELECT count(*) FROM identity_adjudication d JOIN adjudication_request q USING (request_uid)
                                              WHERE q.idempotency_key LIKE :k AND d.status = 'applied'"""), {"k": f"%bench-conc-{c:02d}-%"}).scalar()
            decision_sweep.append({**r, "decisions_applied": int(applied), "resources": st.result})
        doc["decision_concurrency"] = {"what": "POST /v1/match-proposals/{uid}/adjudications ('different') by concurrent reviewers, each on "
                                               "its own proposal; one adjudication worker applies them (by design); latency = until the "
                                               "applied decision is answered", "results": decision_sweep}

        # ---- property hierarchy: SYNTHETIC units on a simulated provenance record ---------------------------------------
        from PE.twin.identity import hierarchy as H
        from PE.twin.tests.operations_support import simulated_provenance
        prov = simulated_provenance(db, "bench-hierarchy")
        with db.superuser().connect() as c:
            hb = [r[0] for r in c.execute(text("SELECT wsp_id FROM asset WHERE kind = 'building' AND status = 'active' ORDER BY wsp_id LIMIT :n"),
                                          {"n": a.hierarchy})]
        t_part, t_dw, t_parcel, t_link, t_replay = [], [], [], [], []
        parts = []
        for i, b_id in enumerate(hb):
            def unit(kind, key, **more):
                t0 = time.perf_counter()
                r = H.register_unit(w, kind=kind, provenance_uid=prov, basis="benchmark unit (synthetic)", actor_subject="bench",
                                    idempotency_key=key, **more)
                return r, (time.perf_counter() - t0) * 1000
            r, ms_ = unit("building_part", f"bench-part-{i:06d}", parent_wsp_id=b_id)
            t_part.append(ms_)
            parts.append(r["wsp_id"])
            for j in range(2):
                r, ms_ = unit("dwelling", f"bench-dwelling-{i:06d}-{j}", parent_wsp_id=b_id)
                t_dw.append(ms_)
            r, ms_ = unit("parcel", f"bench-parcel-{i:06d}")
            t_parcel.append(ms_)
            t0 = time.perf_counter()
            H.link(w, parent_wsp_id=r["wsp_id"], child_wsp_id=b_id, provenance_uid=prov, basis="benchmark link (synthetic)", actor_subject="bench")
            t_link.append((time.perf_counter() - t0) * 1000)
            r, ms_ = unit("parcel", f"bench-parcel-{i:06d}")              # the same request again: answered from the registration
            if r["created"]:
                raise SystemExit("benchmark: a repeated unit registration created a second unit — idempotency is broken")
            t_replay.append(ms_)
        ro = db.engine(db.model.readonly[0])
        t_children, t_children_r, t_parents = [], [], []
        with ro.connect() as c:
            for b_id in hb * 2:
                for store, fn, opt in ((t_children, H.children, {}), (t_children_r, H.children, {"include_restricted": True}), (t_parents, H.parents, {})):
                    t0 = time.perf_counter()
                    fn(c, b_id, **opt)
                    store.append((time.perf_counter() - t0) * 1000)
        ro.dispose()
        doc["hierarchy"] = {
            "what": f"{len(hb)} buildings, each given 1 building part, 2 dwellings (restricted) and 1 parcel linked to it; one transaction per "
                    "operation as twin_worker; reads as twin_api (read-only) on one connection, the second half of the samples warm",
            "register_building_part": CM.percentiles(t_part), "register_dwelling": CM.percentiles(t_dw),
            "register_parcel": CM.percentiles(t_parcel), "link_parcel_building": CM.percentiles(t_link),
            "register_replay_idempotent": CM.percentiles(t_replay),
            "read_children_public": CM.percentiles(t_children[len(hb):]), "read_children_with_restricted": CM.percentiles(t_children_r[len(hb):]),
            "read_parents": CM.percentiles(t_parents[len(hb):]),
            "units_per_second_write": round((len(t_part) + len(t_dw) + len(t_parcel)) / ((sum(t_part) + sum(t_dw) + sum(t_parcel)) / 1000), 1)}
        doc["api_latency_sequential"].append(measure(client, "GET /v1/assets/{wsp_id}/hierarchy (public relations)",
                                                     [f"/v1/assets/{i}/hierarchy" for i in hb], **kw))
        with w.connect() as c:
            integrity = R.registry_integrity(c)
        doc["resource_stages"] = stages
        doc["memory"] = {"benchmark_process_peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
                         "twin_api_process_peak_rss_mb": vm_hwm_mb(api_proc.pid), "adjudication_worker_peak_rss_mb": vm_hwm_mb(worker_proc.pid),
                         "database_size_mb": round(one("SELECT pg_database_size(current_database())") / 1048576, 1)}
        doc["code_identity"]["schema_version_in_the_measured_database"] = one("SELECT max(version) FROM twin_schema_migrations")
        doc["final_registry"] = {"building_identities": one("SELECT count(*) FROM asset WHERE kind = 'building'"),
                                 "proposals": one("SELECT count(*) FROM match_proposal"),
                                 "adjudications_applied": one("SELECT count(*) FROM identity_adjudication WHERE status = 'applied'"),
                                 "integrity": integrity["status"]}
        w.dispose()
        doc["status"] = ("MEASURED (DEV). SRV-REF targets P-01 / P-03 (05 §2) are NOT VERIFIED: wrong environment class, closed-loop "
                         "load, synthetic and bounded workload.")
        CM.write_json(out / "identity-ops-benchmark.json", doc)
        print(json.dumps({k: doc[k] for k in ("registration", "reconciliation", "decision_end_to_end", "adjudication_worker", "hierarchy",
                                              "api_mixed_load", "memory")}, indent=1, default=str))
        print(json.dumps([{k: e[k] for k in ("endpoint", "p50_ms", "p95_ms", "p99_ms")} for e in api], indent=1))
        return 0
    finally:
        for p in procs:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
        cluster.stop()


if __name__ == "__main__":
    sys.exit(main())
