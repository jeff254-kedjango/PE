"""Performance evidence for the twin spatial core (docs/insar-city-digital-twin/08-m2-spatial-foundation.md
§10). Disposable PostgreSQL only: a throwaway cluster is initdb'd into a private temp dir (loopback,
its own socket, fsync ON — durable writes are measured, not a test shortcut), provisioned and migrated
with the production tooling, loaded with DETERMINISTIC SIMULATED data, measured, and removed.

    PYTHONPATH=<root containing PE> <twin venv>/bin/python dev/bench/twin_spatial_bench.py \\
        --out dev/bench/results/twin-m2/run-1.json

Data (all simulated, source_system 'test', origin 'simulated'; spread over approximate test boxes of the
three counties — twin/tests/helpers.py — never real buildings or places):
  footprints  --footprints building footprints (12 m squares), as asset + asset_geometry_version
  points      --points point observations
Scenarios (each: warm-up, then --rounds independent measured rounds; percentiles nearest-rank):
  init        provision + migrate a fresh database (wall time)
  verify      schema_check.ready as the read-only runtime role (per call)
  insert      footprint and point insert throughput (rows/s per batch = per round)
  bbox        footprints in a random ~1 km² box, LIMIT 1000 (the P-01 maximum response size)
  identify    footprints containing a random point (ST_Intersects)
  intersect   footprints intersecting a random 250 m-radius polygon (count)
  distance    observations within 100 m (geography) + the 10 nearest (KNN)
  transform   ST_Transform 4326 → 32737 of 100,000 points (throughput) and of one point (latency)
  concurrent  open-model 25 req/s for --steady-s after --warmup-s, 50 connections, 70 % identify /
              30 % bbox; latency measured from the SCHEDULED send time (queueing included)
Resource usage: server (all processes of the throwaway cluster) and client RSS and CPU, sampled 1/s.
This measures the DATABASE layer only: no HTTP API exists yet, so P-01..P-05 are not verified by it.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import queue
import random
import re
import subprocess  # nosec B404  # runs initdb / pg_ctl of the test Cluster's PostgreSQL bin directory with argv lists, never a shell
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from PE.ops.db import privileges as P
from PE.twin import schema_check
from PE.twin.tests.conftest import Cluster, TwinDB, provision
from PE.twin.tests.helpers import (COUNTY_TEST_BBOXES, insert_assets_with_footprints, points,
                                   simulated_provenance)


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    k = max(0, min(len(s) - 1, int(-(-p * len(s) // 100)) - 1))       # nearest rank
    return s[k]


def summary(ms: list[float], errors: int = 0) -> dict:
    return {"n": len(ms), "errors": errors, "median_ms": pct(ms, 50), "p95_ms": pct(ms, 95), "p99_ms": pct(ms, 99),
            "max_ms": max(ms) if ms else None}


class Sampler(threading.Thread):
    """Server (cluster processes) and client RSS / CPU, once per second."""

    def __init__(self, datadir: Path):
        super().__init__(daemon=True)
        self.datadir, self.stop_ev, self.samples = str(datadir), threading.Event(), []
        self.tick = os.sysconf("SC_CLK_TCK")

    def _server_pids(self) -> list[int]:
        try:
            post = int((Path(self.datadir) / "postmaster.pid").read_text().split()[0])
        except (OSError, ValueError):
            return []
        out = [post]
        for p in Path("/proc").iterdir():
            if p.name.isdigit():
                try:
                    if int((p / "stat").read_text().rsplit(")", 1)[1].split()[1]) == post:
                        out.append(int(p.name))
                except (OSError, ValueError, IndexError):
                    pass
        return out

    @staticmethod
    def _rss_cpu(pid: int) -> tuple[int, int]:
        try:
            rss = next(int(l.split()[1]) for l in Path(f"/proc/{pid}/status").read_text().splitlines()
                       if l.startswith("VmRSS:")) * 1024
            f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            return rss, int(f[11]) + int(f[12])
        except (OSError, StopIteration, ValueError, IndexError):
            return 0, 0

    def run(self):
        last = None
        while not self.stop_ev.is_set():
            t = time.monotonic()
            srv = [self._rss_cpu(p) for p in self._server_pids()]
            cli = self._rss_cpu(os.getpid())
            cpu = sum(c for _, c in srv)
            if last is not None:
                dt = t - last[0]
                self.samples.append({"server_rss_mb": sum(r for r, _ in srv) / 2**20,
                                     "server_cpu_pct": (cpu - last[1]) / self.tick / dt * 100,
                                     "client_rss_mb": cli[0] / 2**20,
                                     "client_cpu_pct": (cli[1] - last[2]) / self.tick / dt * 100,
                                     "loadavg_1m": os.getloadavg()[0]})
            last = (t, cpu, cli[1])
            self.stop_ev.wait(1.0)

    def window(self, start: int) -> dict:
        s = self.samples[start:]
        if not s:
            return {}
        keys = s[0].keys()
        return {k: {"mean": sum(x[k] for x in s) / len(s), "max": max(x[k] for x in s)} for k in keys}


def random_bbox(rng: random.Random, km: float = 1.0) -> tuple[float, float, float, float]:
    name = rng.choice(list(COUNTY_TEST_BBOXES))
    w, s, e, n = COUNTY_TEST_BBOXES[name]
    d = km / 111.0
    x, y = rng.uniform(w, e - d), rng.uniform(s, n - d)
    return x, y, x + d, y + d


def random_point_near_data(rng, pts) -> tuple[float, float]:
    lon, lat, _ = pts[rng.randrange(len(pts))]
    return lon + rng.uniform(-3e-5, 3e-5), lat + rng.uniform(-3e-5, 3e-5)


Q_BBOX = ("SELECT asset_uid, ST_AsBinary(geom) FROM asset_geometry_version "
          "WHERE geom && ST_MakeEnvelope(:w, :s, :e, :n, 4326) LIMIT 1000")
Q_IDENT = "SELECT asset_uid FROM asset_geometry_version WHERE ST_Intersects(geom, ST_SetSRID(ST_MakePoint(:x, :y), 4326))"
Q_INTER = ("SELECT count(*) FROM asset_geometry_version WHERE ST_Intersects(geom, "
           "ST_Buffer(ST_SetSRID(ST_MakePoint(:x, :y), 4326)::geography, 250)::geometry)")
Q_DIST = ("SELECT count(*) FROM observation WHERE ST_DWithin(geom::geography, "
          "ST_SetSRID(ST_MakePoint(:x, :y), 4326)::geography, 100) AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(:x, :y), 4326), 0.002)")
Q_KNN = ("SELECT observation_uid FROM observation ORDER BY geom <-> ST_SetSRID(ST_MakePoint(:x, :y), 4326) LIMIT 10")


def timed_queries(eng, n: int, make, rng) -> tuple[list[float], int, list[int]]:
    ms, err, sizes = [], 0, []
    with eng.connect() as c:
        for _ in range(n):
            sql, args = make(rng)
            t = time.perf_counter()
            try:
                rows = c.execute(text(sql), args).fetchall()
                ms.append((time.perf_counter() - t) * 1000)
                sizes.append(len(rows))
            except Exception:  # noqa: BLE001 — counted
                err += 1
                c.rollback()
    return ms, err, sizes


def rounds(eng, name, make, *, warm: int, n: int, k: int, seed: int) -> dict:
    timed_queries(eng, warm, make, random.Random(seed))  # nosec B311  # seeded generator of benchmark query parameters (bboxes / points near the simulated data), reproducible on purpose; no secret or identifier
    out = []
    for r in range(k):
        ms, err, sizes = timed_queries(eng, n, make, random.Random(seed + 1 + r))  # nosec B311  # seeded generator of benchmark query parameters (bboxes / points near the simulated data), reproducible on purpose; no secret or identifier
        out.append({**summary(ms, err), "rows_median": pct(sizes, 50), "rows_max": max(sizes) if sizes else None})
    print(f"  {name}: " + "; ".join(f"p50 {x['median_ms']:.2f} p95 {x['p95_ms']:.2f} p99 {x['p99_ms']:.2f} ms" for x in out), flush=True)
    return {"warmup_queries": warm, "queries_per_round": n, "rounds": out}


def concurrent_round(url: str, pts, *, rate: float, conns: int, warmup_s: float, steady_s: float, seed: int) -> dict:
    """Open model: a scheduler emits requests at `rate`/s; `conns` workers execute them; latency is
    completion − scheduled time, so queueing behind a slow database is counted, not hidden."""
    eng = create_engine(url, pool_size=conns, max_overflow=0, pool_pre_ping=False)
    rng = random.Random(seed)  # nosec B311  # seeded generator of benchmark query parameters (bboxes / points near the simulated data), reproducible on purpose; no secret or identifier
    q: queue.Queue = queue.Queue()
    lat: list[tuple[float, float, str, bool]] = []
    lock = threading.Lock()
    stop = object()

    def worker():
        with eng.connect() as c:
            while True:
                item = q.get()
                if item is stop:
                    return
                sched, kind, args = item
                ok = True
                try:
                    c.execute(text(Q_IDENT if kind == "identify" else Q_BBOX), args).fetchall()
                except Exception:  # noqa: BLE001
                    ok = False
                    c.rollback()
                done = time.monotonic()
                with lock:
                    lat.append((sched, (done - sched) * 1000, kind, ok))
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(conns)]
    for t in threads:
        t.start()
    t0 = time.monotonic()
    total = warmup_s + steady_s
    i = 0
    while True:
        sched = t0 + i / rate
        if sched - t0 >= total:
            break
        now = time.monotonic()
        if sched > now:
            time.sleep(sched - now)
        if rng.random() < 0.7:
            x, y = random_point_near_data(rng, pts)
            q.put((sched, "identify", {"x": x, "y": y}))
        else:
            w, s, e, n = random_bbox(rng)
            q.put((sched, "bbox", {"w": w, "s": s, "e": e, "n": n}))
        i += 1
    for _ in threads:
        q.put(stop)
    for t in threads:
        t.join()
    eng.dispose()
    steady = [x for x in lat if x[0] - t0 >= warmup_s]
    ms = [x[1] for x in steady if x[3]]
    errors = sum(1 for x in steady if not x[3])
    by = {k: summary([x[1] for x in steady if x[2] == k and x[3]]) for k in ("identify", "bbox")}
    achieved = len(steady) / steady_s
    return {"rate_target_rps": rate, "rate_achieved_rps": achieved, "connections": conns, "warmup_s": warmup_s,
            "steady_s": steady_s, **summary(ms, errors), "error_rate": errors / max(1, len(steady)), "by_kind": by}


def env_facts(c) -> dict:
    cpu = next((l.split(":", 1)[1].strip() for l in Path("/proc/cpuinfo").read_text().splitlines()
                if l.startswith("model name")), "unknown")
    mem = next(int(l.split()[1]) for l in Path("/proc/meminfo").read_text().splitlines() if l.startswith("MemTotal"))
    settings = dict(c.execute(text("""SELECT name, setting || coalesce(unit, '') FROM pg_settings
                                       WHERE name IN ('shared_buffers','work_mem','effective_cache_size','fsync',
                                                      'synchronous_commit','max_connections','jit','random_page_cost')""")).all())
    return {"cpu_model": cpu, "logical_cpus": os.cpu_count(), "ram_gib": round(mem / 2**20, 2),
            "kernel": platform.release(), "os": platform.platform(), "python": platform.python_version(),
            **schema_check.postgis_facts(c), "settings": settings}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    ap.add_argument("--footprints", type=int, default=2_000_000)
    ap.add_argument("--points", type=int, default=1_000_000)
    ap.add_argument("--batches", type=int, default=4, help="insert batches (= measured insert rounds)")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--queries", type=int, default=2000)
    ap.add_argument("--warmup-queries", type=int, default=200)
    ap.add_argument("--rate", type=float, default=25.0)
    ap.add_argument("--connections", type=int, default=50)
    ap.add_argument("--warmup-s", type=float, default=300.0)
    ap.add_argument("--steady-s", type=float, default=600.0)
    ap.add_argument("--shared-buffers", default="512MB")
    a = ap.parse_args(argv)
    if not re.fullmatch(r"[0-9]+(kB|MB|GB|TB)?", a.shared_buffers):     # it goes into pg_ctl's -o option string below
        ap.error(f"--shared-buffers {a.shared_buffers!r}: expected a PostgreSQL memory size such as 512MB")
    from PE.ops.backup.benchmarks import bench_lock
    lock = bench_lock.acquire_benchmark_lock("dev/bench/twin_spatial_bench.py")
    cl = Cluster("bench")
    report: dict = {"tool": "dev/bench/twin_spatial_bench.py", "args": vars(a),
                    "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "data": "deterministic SIMULATED test data (twin/tests/helpers.py); not real buildings or places"}
    try:
        subprocess.run([cl.bin / "initdb", "-D", cl.dir / "data", "-U", "bench", "--auth=trust", "-E", "UTF8",  # nosec B603  # initdb of twin/tests/conftest.pg_bin() (PE_PG_BIN or /usr/lib/postgresql/*/bin), argv list; -D is the Cluster's mkdtemp directory
                        "--locale=C"], check=True, capture_output=True)
        subprocess.run([cl.bin / "pg_ctl", "-D", cl.dir / "data", "-w", "-l", cl.dir / "log", "-o",  # nosec B603  # pg_ctl of the same bin directory, argv list; the -o string holds the Cluster's free port, its mkdtemp directory and --shared-buffers, pattern-checked after parse_args
                        f"-p {cl.port} -c listen_addresses=127.0.0.1 -k {cl.dir} -c max_connections=200 "
                        f"-c shared_buffers={a.shared_buffers}", "start"], check=True, capture_output=True)
        sampler = Sampler(cl.dir / "data")
        sampler.start()
        with create_engine(cl.url(), poolclass=NullPool).connect() as c:
            report["environment"] = env_facts(c)
        print(json.dumps(report["environment"], indent=1), flush=True)

        # init: provision + migrate a fresh database (1 warm-up + rounds)
        init = []
        for r in range(a.rounds + 1):
            name = f"init_{r}"
            t = time.perf_counter()
            provision(cl, name)
            TwinDB(cl, name, P.TWIN).migrate()
            dt = time.perf_counter() - t
            if r:
                init.append(dt * 1000)
            cl.admin(f'DROP DATABASE "{name}" WITH (FORCE)')
        report["init"] = summary(init)
        print(f"  init: {report['init']}", flush=True)

        db_name = "twin_bench"
        provision(cl, db_name)
        db = TwinDB(cl, db_name, P.TWIN)
        db.migrate()
        api = db.engine("twin_api")
        # verify: readiness as the API role
        ms = []
        with api.connect() as c:
            for i in range(10 + a.rounds * 20):
                t = time.perf_counter()
                if not schema_check.ready(c, P.TWIN) == []:
                    raise AssertionError("schema_check.ready reported findings for the migrated benchmark database")
                if i >= 10:
                    ms.append((time.perf_counter() - t) * 1000)
        report["verify"] = {"warmup_calls": 10, "rounds": [summary(ms[i * 20:(i + 1) * 20]) for i in range(a.rounds)]}

        # insert: footprints and points, in batches (each batch = one measured round)
        fp = points(a.footprints, seed=11)
        pts = points(a.points, seed=12)
        ins = {"footprints": [], "points": []}
        w = db.worker()
        with w.begin() as c:
            prov = simulated_provenance(c, label="bench")
        mark = len(sampler.samples)
        for kind, data in (("footprints", fp), ("points", pts)):
            size = -(-len(data) // a.batches)
            for b in range(a.batches):
                chunk = data[b * size:(b + 1) * size]
                t = time.perf_counter()
                with w.begin() as c:
                    if kind == "footprints":
                        insert_assets_with_footprints(c, prov, chunk, seed=100 + b)
                    else:
                        chunk_rows = [(lon, lat, f"{b}") for lon, lat, _ in chunk]
                        _insert_points_batch(c, prov, chunk_rows, offset=b * size)
                dt = time.perf_counter() - t
                ins[kind].append({"rows": len(chunk), "seconds": round(dt, 3), "rows_per_s": round(len(chunk) / dt, 1)})
                print(f"  insert {kind} batch {b}: {len(chunk)} rows {dt:.1f}s ({len(chunk)/dt:.0f}/s)", flush=True)
        ins["resources"] = sampler.window(mark)
        report["insert"] = ins
        cl.admin("VACUUM ANALYZE", db=db_name)
        with db.superuser().connect() as c:
            report["dataset"] = {
                "footprints": c.execute(text("SELECT count(*) FROM asset_geometry_version")).scalar(),
                "observations": c.execute(text("SELECT count(*) FROM observation")).scalar(),
                "footprint_vertices_avg": c.execute(text("SELECT avg(ST_NPoints(geom)) FROM asset_geometry_version")).scalar(),
                "sizes_mb": dict(c.execute(text("""
                    SELECT relname, round(pg_total_relation_size(oid) / 1048576.0, 1)::float FROM pg_class
                     WHERE relname IN ('asset','asset_geometry_version','observation','ix_observation_geom',
                                       'ix_asset_geometry_geom')""")).all()),
                "database_mb": c.execute(text("SELECT round(pg_database_size(current_database()) / 1048576.0, 1)::float")).scalar()}
        print(f"  dataset: {report['dataset']}", flush=True)

        q = {}
        mark = len(sampler.samples)
        q["bbox"] = rounds(api, "bbox", lambda r: (Q_BBOX, dict(zip("wsen", random_bbox(r)))),
                           warm=a.warmup_queries, n=a.queries, k=a.rounds, seed=21)
        q["identify"] = rounds(api, "identify", lambda r: (Q_IDENT, dict(zip("xy", random_point_near_data(r, fp)))),
                               warm=a.warmup_queries, n=a.queries, k=a.rounds, seed=31)
        q["intersect"] = rounds(api, "intersect", lambda r: (Q_INTER, dict(zip("xy", random_point_near_data(r, fp)))),
                                warm=a.warmup_queries // 2, n=a.queries // 2, k=a.rounds, seed=41)
        q["distance_dwithin_100m"] = rounds(api, "dwithin", lambda r: (Q_DIST, dict(zip("xy", random_point_near_data(r, pts)))),
                                            warm=a.warmup_queries, n=a.queries, k=a.rounds, seed=51)
        q["distance_knn10"] = rounds(api, "knn", lambda r: (Q_KNN, dict(zip("xy", random_point_near_data(r, pts)))),
                                     warm=a.warmup_queries, n=a.queries, k=a.rounds, seed=61)
        q["transform_point"] = rounds(api, "transform1", lambda r: (
            "SELECT ST_AsBinary(ST_Transform(ST_SetSRID(ST_MakePoint(:x, :y), 4326), 32737))",
            dict(zip("xy", random_point_near_data(r, pts)))), warm=a.warmup_queries, n=a.queries, k=a.rounds, seed=71)
        tr = []
        with api.connect() as c:
            c.execute(text("SELECT count(ST_Transform(geom, 32737)) FROM (SELECT geom FROM observation LIMIT 100000) s"))
            for _ in range(a.rounds):
                t = time.perf_counter()
                n = c.execute(text("SELECT count(ST_Transform(geom, 32737)) FROM (SELECT geom FROM observation LIMIT 100000) s")).scalar()
                dt = time.perf_counter() - t
                tr.append({"points": n, "seconds": round(dt, 3), "points_per_s": round(n / dt, 1)})
        q["transform_bulk_100k"] = {"rounds": tr}
        q["resources"] = sampler.window(mark)
        report["queries"] = q

        conc = []
        for r in range(a.rounds):
            mark = len(sampler.samples)
            res = concurrent_round(db.url("twin_api"), fp, rate=a.rate, conns=a.connections,
                                   warmup_s=a.warmup_s, steady_s=a.steady_s, seed=81 + r)
            res["resources"] = sampler.window(mark)
            conc.append(res)
            print(f"  concurrent round {r}: {res['rate_achieved_rps']:.1f} rps p50 {res['median_ms']:.2f} "
                  f"p95 {res['p95_ms']:.2f} p99 {res['p99_ms']:.2f} errors {res['errors']}", flush=True)
        report["concurrent"] = conc
        sampler.stop_ev.set()
        report["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    finally:
        cl.stop()
        lock.release()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(report, indent=2, default=str) + "\n")
    print(f"wrote {a.out}")
    return 0


def _insert_points_batch(c, prov, rows, offset: int) -> None:
    from psycopg2.extras import execute_values
    cur = c.connection.cursor()
    data = [(prov, f"p{offset + i}", f"test:point:{offset + i}", float((offset + i) % 97), lon, lat)
            for i, (lon, lat, _b) in enumerate(rows)]
    try:
        execute_values(cur, """
            INSERT INTO observation (provenance_uid, origin_class, source_record_key, subject_ref, quantity, value, unit,
                uncertainty, uncertainty_kind, observed_at, geom, position_accuracy_m, position_accuracy_basis, method)
            VALUES %s""", data,
            template="(%s::uuid, 'simulated', %s, %s, 'test_value', %s, '1', NULL, 'unknown', '2026-01-01T00:00:00Z', "
                     "ST_SetSRID(ST_MakePoint(%s, %s), 4326), NULL, 'not_assessed', 'benchmark fixture')",
            page_size=5000)
    finally:
        cur.close()


if __name__ == "__main__":
    sys.exit(main())
