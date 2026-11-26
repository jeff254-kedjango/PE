"""M4 R2 performance evidence: reference matching (R1 greedy against the R2 exact assignment) and OSM
multipolygon assembly (R1 against R2 with the ring-topology and area-conservation checks).

    PYTHONPATH=<directory containing PE> <twin venv>/bin/python dev/bench/m4_r2_bench.py \\
        --out dev/bench/results/m4-r2

Everything is DETERMINISTIC and SYNTHETIC (seeded `random.Random`; no real building, no reference data —
none exists yet). Both algorithms of a comparison get the very same input object, on the same machine,
in the same process state, measured by the same procedure:

  matching  per workload and algorithm: --warmup unmeasured runs, then --reps measured runs
            (time.perf_counter, garbage collected before each run); median, nearest-rank P95, min, max.
            Peak memory: tracemalloc peak of the call (Python allocations above the already-built input),
            from 3 separate unmeasured-for-time runs — tracemalloc slows the code, so it never runs
            during a timed repetition. Every exact result is checked: one-to-one, maximum cardinality
            against an independent augmenting-path matcher, and — for every connected component
            with ≤ 9 eligible pairs — all four objectives against exhaustive enumeration.
  osm       ingest.stage_osm on one written PBF of --osm-relations multipolygon relations, R1 code
            (twin/inventory at the R1 baseline commit, extracted read-only from git into a temp dir)
            against the working tree; each variant in its own subprocesses (so ru_maxrss is its own), in
            alternating blocks r1, r2, r1, r2 of --reps / 2 measured runs after --warmup runs each. Reported
            for the whole stage and for the relation-assembly step alone (where every R2 check lives).

Workloads (matching). 'Sparse' graphs follow what IoU ≥ 0.5 allows geometrically: most references have
exactly one eligible candidate; a contested component needs overlapping candidates (duplicates) or
overlapping references, so contested components are few and small. Dense components are deliberately
unrealistic stress cases.
"""
from __future__ import annotations

import argparse
import gc
import json
import math
import os
import platform
import random
import resource
import subprocess
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
R1_BASELINE = "6fb96045daa1bce937261b60c37261e86610460f"


# ------------------------------------------------------------------------------------------------
# matching workloads
# ------------------------------------------------------------------------------------------------
def _val(rng):
    return round(rng.uniform(0.5, 1.0), 6), round(rng.uniform(0.0, 5.0), 3)


def sparse_graph(n_refs: int, seed: int, contested: float = 0.08) -> list[tuple]:
    """n_refs reference buildings. 1 − contested − 0.05 of them have one eligible candidate; `contested` of
    them sit in a small contested component (two candidates for one reference; one candidate for two
    references; or the greedy counterexample shape C1–R1, C1–R2, C2–R1); 5 % have no eligible candidate."""
    rng, pairs, c = random.Random(seed), [], 0
    r = 0
    while r < n_refs:
        u = rng.random()
        if u < 0.05:
            r += 1
        elif u < 0.05 + contested and r + 1 < n_refs:
            shape = rng.choice(["two_candidates", "two_references", "counterexample"])
            if shape == "two_candidates":
                pairs += [(f"c{c}", f"r{r}", *_val(rng)), (f"c{c + 1}", f"r{r}", *_val(rng))]
                c, r = c + 2, r + 1
            elif shape == "two_references":
                pairs += [(f"c{c}", f"r{r}", *_val(rng)), (f"c{c}", f"r{r + 1}", *_val(rng))]
                c, r = c + 1, r + 2
            else:
                pairs += [(f"c{c}", f"r{r}", 0.95, 1.0), (f"c{c}", f"r{r + 1}", 0.90, 2.0), (f"c{c + 1}", f"r{r}", 0.94, 1.5)]
                c, r = c + 2, r + 2
        else:
            pairs.append((f"c{c}", f"r{r}", *_val(rng)))
            c, r = c + 1, r + 1
    rng.shuffle(pairs)
    return pairs


def dense_graph(n: int, seed: int, density: float = 1.0) -> list[tuple]:
    """One component: n candidates × n references, each pair eligible with probability `density`."""
    rng = random.Random(seed)
    pairs = [(f"c{i:04d}", f"r{j:04d}", *_val(rng)) for i in range(n) for j in range(n) if rng.random() < density or i == j]
    rng.shuffle(pairs)
    return pairs


def multi_component_graph(n_components: int, seed: int) -> list[tuple]:
    """Disconnected components of mixed shapes: single pairs, stars, chains (2–8 candidates), complete k × k (k 2–5)."""
    rng, pairs = random.Random(seed), []
    for k in range(n_components):
        shape = rng.choice(["pair", "star_r", "star_c", "chain", "complete"])
        p = f"g{k}_"
        if shape == "pair":
            pairs.append((p + "c", p + "r", *_val(rng)))
        elif shape == "star_r":
            pairs += [(f"{p}c{i}", p + "r", *_val(rng)) for i in range(rng.randint(2, 5))]
        elif shape == "star_c":
            pairs += [(p + "c", f"{p}r{i}", *_val(rng)) for i in range(rng.randint(2, 5))]
        elif shape == "chain":
            for i in range(rng.randint(2, 8)):
                pairs.append((f"{p}c{i}", f"{p}r{i}", *_val(rng)))
                pairs.append((f"{p}c{i}", f"{p}r{i + 1}", *_val(rng)))
        else:
            n = rng.randint(2, 5)
            pairs += [(f"{p}c{i}", f"{p}r{j}", *_val(rng)) for i in range(n) for j in range(n)]
    rng.shuffle(pairs)
    return pairs


WORKLOADS = [
    ("small_sparse", "200 reference buildings, 8 % in small contested components", lambda: sparse_graph(200, 1)),
    ("medium_sparse", "5 000 reference buildings (≈ 5× the 05 §6.1 minimum sample), 8 % contested", lambda: sparse_graph(5_000, 2)),
    ("large_sparse", "100 000 reference buildings, 8 % contested", lambda: sparse_graph(100_000, 3)),
    ("dense_60x60", "ONE complete component, 60 candidates × 60 references (3 600 eligible pairs)", lambda: dense_graph(60, 4)),
    ("dense_150x150_half", "ONE component, 150 × 150 with half of the pairs eligible (≈ 11 300 pairs)", lambda: dense_graph(150, 5, 0.5)),
    ("multi_component", "3 000 disconnected components: pairs, stars, chains (≤ 8), complete k × k (k ≤ 5)", lambda: multi_component_graph(3_000, 6)),
]


def brute_force(pairs):
    edge = {(c, r): (round(i * 1e9), round(d * 1e6)) for c, r, i, d in pairs}
    cands = sorted({c for c, _ in edge})
    best = [None, None]

    def walk(k, used, cur):
        if k == len(cands):
            sel = [(c, r) for c, r in zip(cands, cur) if r is not None]
            key = (-len(sel), -sum(edge[e][0] for e in sel), sum(edge[e][1] for e in sel),
                   tuple((0, r) if r is not None else (1, "") for r in cur))
            if best[0] is None or key < best[0]:
                best[:] = [key, sel]
            return
        for r in sorted(r for c, r in edge if c == cands[k] and r not in used):
            walk(k + 1, used | {r}, cur + [r])
        walk(k + 1, used, cur + [None])
    walk(0, frozenset(), [])
    return sorted(best[1] or [])


def nearest_rank(values, q):
    v = sorted(values)
    return v[max(1, math.ceil(q * len(v))) - 1]


def timed(fn, arg, warmup, reps):
    for _ in range(warmup):
        fn(arg)
    out = []
    for _ in range(reps):
        gc.collect()
        t = time.perf_counter()
        fn(arg)
        out.append(time.perf_counter() - t)
    return {"repetitions": reps, "warmup": warmup, "median_s": nearest_rank(out, 0.5), "p95_s": nearest_rank(out, 0.95),
            "min_s": min(out), "max_s": max(out)}


def peak_memory(fn, arg, runs=3):
    peaks = []
    for _ in range(runs):
        gc.collect()
        tracemalloc.start()
        fn(arg)
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
    return max(peaks)


def bench_matching(warmup, reps):
    from PE.twin.inventory import assignment, quality
    results = []
    for name, description, build in WORKLOADS:
        pairs = build()
        greedy = quality.greedy_one_to_one(pairs)
        exact, summary = assignment.solve(pairs)
        # correctness of the measured result
        assert len({p[0] for p in exact}) == len(exact) == len({p[1] for p in exact}), name
        assert set(exact) <= set(pairs), name
        independent = _max_cardinality(pairs)
        assert len(exact) == independent, (name, len(exact), independent)
        edges = assignment._edges(pairs)
        isolated, contested = assignment._components(edges)
        comps = [[k] for k in isolated] + contested
        by_comp = {}
        for p in exact:
            by_comp.setdefault((str(p[0]), str(p[1])), None)
        checked = 0
        for keys in comps:
            if 1 < len(keys) <= 9:
                sub = [edges[k][2] for k in keys]
                want = brute_force(sub)
                got = sorted(k for k in keys if k in by_comp)
                assert got == want, (name, sub)
                checked += 1
        sizes = sorted((len(k) for k in comps), reverse=True)
        t_g, t_e = timed(quality.greedy_one_to_one, pairs, warmup, reps), timed(assignment.solve, pairs, warmup, reps)
        m_g, m_e = peak_memory(quality.greedy_one_to_one, pairs), peak_memory(assignment.solve, pairs)
        iou_g = sum(assignment.quantise_iou(p[2]) for p in greedy)
        results.append({
            "workload": name, "description": description,
            "graph": {"candidate_nodes": summary["candidates_with_an_eligible_pair"],
                      "reference_nodes": summary["references_with_an_eligible_pair"],
                      "eligible_edges": summary["eligible_pairs"], "connected_components": summary["connected_components"],
                      "contested_components": summary["contested_components"],
                      "component_sizes_by_eligible_pair_count": summary["components_by_eligible_pair_count"]
                      if len(summary["components_by_eligible_pair_count"]) <= 12 else
                      {"largest": sizes[:5], "distinct_sizes": len(summary["components_by_eligible_pair_count"])},
                      "largest_component": summary["largest_component"]},
            "greedy_r1": {"selected_matches": len(greedy), "total_iou": iou_g / 1e9, **t_g, "peak_traced_bytes": m_g},
            "exact_r2": {"selected_matches": len(exact), "total_iou": summary["total_iou"],
                         "total_centroid_distance_m": summary["total_centroid_distance_m"], **t_e, "peak_traced_bytes": m_e},
            "verification": {"one_to_one": True, "maximum_cardinality_confirmed_by_independent_matcher": independent,
                             "contested_components_confirmed_by_exhaustive_enumeration": checked,
                             "contested_components_too_large_to_enumerate": sum(1 for k in comps if len(k) > 9)},
            "relative": {"additional_matches": len(exact) - len(greedy),
                         "median_time_ratio_exact_over_greedy": t_e["median_s"] / t_g["median_s"],
                         "p95_time_ratio_exact_over_greedy": t_e["p95_s"] / t_g["p95_s"],
                         "peak_memory_ratio_exact_over_greedy": m_e / m_g if m_g else None}})
        print(f"[matching] {name}: edges {summary['eligible_pairs']:,}  greedy {len(greedy):,} in {t_g['median_s'] * 1e3:.2f} ms  "
              f"exact {len(exact):,} in {t_e['median_s'] * 1e3:.2f} ms", flush=True)
    return results


def _max_cardinality(pairs) -> int:
    """Independent maximum-cardinality check: repeated BFS augmenting paths on plain dictionaries (shares no
    code with the solver)."""
    adj: dict = {}
    for c, r, *_ in pairs:
        adj.setdefault(c, []).append(r)
    mc: dict = {}
    mr: dict = {}
    for start in adj:
        parent, queue, end = {}, [start], None
        seen_c = {start}
        while queue and end is None:
            c = queue.pop(0)
            for r in adj[c]:
                if r in parent:
                    continue
                parent[r] = c
                nxt = mr.get(r)
                if nxt is None:
                    end = r
                    break
                if nxt not in seen_c:
                    seen_c.add(nxt)
                    queue.append(nxt)
        while end is not None:
            c = parent[end]
            prev = mc.get(c)
            mc[c], mr[end] = end, c
            end = prev
    return len(mc)


# ------------------------------------------------------------------------------------------------
# OSM assembly
# ------------------------------------------------------------------------------------------------
def write_osm_fixture(path: Path, n_relations: int, seed: int) -> dict:
    """n_relations building multipolygon relations on a 60 m grid in the Nairobi test box, in the shapes the
    R2 tests cover: outer + hole (40 %), two outers + hole (20 %), outer + two holes (15 %), island in a hole
    (15 %), outer split over two ways + hole (10 %). All valid — the cost measured is that of checking them."""
    from PE.twin.tests import inventory_fixture as F
    rng = random.Random(seed)
    nodes, ways, rels, nid, wid = {}, [], [], [0], [0]

    def ring(x, y, w, h=None):
        return F.rect("nairobi", x, y, w, w if h is None else h)

    def way(r, split=False):
        refs = []
        for (lon, lat) in r[:-1]:
            nid[0] += 1
            nodes[nid[0]] = (lon, lat)
            refs.append(nid[0])
        if not split:
            wid[0] += 1
            ways.append((wid[0], {}, refs + [refs[0]]))
            return [wid[0]]
        wid[0] += 2
        ways.append((wid[0] - 1, {}, refs[:3]))
        ways.append((wid[0], {}, [refs[2], refs[3], refs[0]]))
        return [wid[0] - 1, wid[0]]
    side = math.ceil(math.sqrt(n_relations))
    shapes = {}
    for k in range(n_relations):
        x, y = (k % side) * 60.0 - 800, (k // side) * 60.0 - 800
        u = rng.random()
        if u < 0.40:
            shape, m = "outer_hole", [(way(ring(x, y, 40)), "outer"), (way(ring(x + 10, y + 10, 10)), "inner")]
        elif u < 0.60:
            shape, m = "two_outers_hole", [(way(ring(x, y, 20)), "outer"), (way(ring(x + 25, y, 20)), "outer"),
                                           (way(ring(x + 5, y + 5, 6)), "inner")]
        elif u < 0.75:
            shape, m = "outer_two_holes", [(way(ring(x, y, 40)), "outer"), (way(ring(x + 5, y + 5, 8)), "inner"),
                                           (way(ring(x + 22, y + 22, 8)), "inner")]
        elif u < 0.90:
            shape, m = "island_in_hole", [(way(ring(x, y, 40)), "outer"), (way(ring(x + 10, y + 10, 20)), "inner"),
                                          (way(ring(x + 17, y + 17, 6)), "outer")]
        else:
            shape, m = "split_outer_hole", [(way(ring(x, y, 40), split=True), "outer"), (way(ring(x + 10, y + 10, 10)), "inner")]
        shapes[shape] = shapes.get(shape, 0) + 1
        rels.append((k + 1, {"type": "multipolygon", "building": "yes"}, [(w, role) for ws, role in m for w in ws]))
    F.write_pbf(path, nodes, ways, rels)
    return {"relations": n_relations, "ways": len(ways), "nodes": len(nodes), "shapes": shapes, "bytes": path.stat().st_size}


def osm_worker(variant: str, pbf: Path, warmup: int, reps: int) -> None:
    """Runs in a subprocess whose sys.path decides which twin/inventory is measured."""
    import importlib
    pkg = "PE.twin.inventory" if variant == "r2" else "m4r1base.inventory"
    ingest = importlib.import_module(pkg + ".ingest")
    engine = importlib.import_module(pkg + ".engine")
    tmp = Path(tempfile.mkdtemp(prefix="m4r2bench-"))
    bboxes = [{"county_key": "nairobi", "w": 36.78, "s": -1.32, "e": 36.84, "n": -1.26}]
    times, assembly, last = [], [], None
    inner, spent = ingest._assemble_relations, [0.0]

    def timed_assembly(con):                 # the relation-assembly step alone (where every R2 check lives)
        t0 = time.perf_counter()
        inner(con)
        spent[0] = time.perf_counter() - t0
    ingest._assemble_relations = timed_assembly
    for k in range(warmup + reps):
        con = engine.connect(":memory:", tmp / f"t{k}", "2GB", 2)
        ingest.clear_source(con, "osm")
        gc.collect()
        t = time.perf_counter()
        res = ingest.stage_osm(con, pbf, "openstreetmap/bench.osm.pbf", bboxes, lambda m: None)
        dt = time.perf_counter() - t
        if k >= warmup:
            times.append(dt)
            assembly.append(spent[0])
        last = {"status_counts": res["relation_assembly"]["status_counts"], "reconciliation": res["reconciliation"]["status"],
                "area_conservation": res["relation_assembly"].get("area_conservation"),
                "geometry_sha256": con.execute("SELECT sha256(string_agg(hex(ST_AsWKB(geom)), ',' ORDER BY relation_id)) "
                                               "FROM osm_relation WHERE geom IS NOT NULL").fetchone()[0]}
        con.close()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    print(json.dumps({"variant": variant, "module": ingest.__file__, "times_s": times, "assembly_times_s": assembly,
                      "peak_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, **last}))


def bench_osm(n_relations, warmup, reps, tmp: Path):
    pbf = tmp / "bench.osm.pbf"
    fixture = write_osm_fixture(pbf, n_relations, 7)
    base = tmp / "r1" / "m4r1base"
    base.mkdir(parents=True)
    (base / "__init__.py").write_text("")
    # the R1 baseline code, read from git history (read-only), as a package of its own
    tar = subprocess.run(["git", "-C", str(REPO), "archive", R1_BASELINE, "twin/inventory"], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(base), "--strip-components=1", "--wildcards", "twin/inventory/*.py"], input=tar, check=True)
    out = {"fixture": fixture,
           "note": "ingest.stage_osm end to end (PBF reads, way and relation staging, assembly, reconciliation) and its "
                   "relation-assembly step alone; R1 = twin/inventory at " + R1_BASELINE + ". The variants run in alternating "
                   "blocks (r1, r2, r1, r2), each block a fresh subprocess with its own warm-up, so machine drift affects "
                   "both alike"}
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp / "r1"), os.environ.get("PYTHONPATH", "")]))
    half = (reps + 1) // 2
    blocks: dict = {"r1": [], "r2": []}
    for variant in ("r1", "r2", "r1", "r2"):
        res = subprocess.run([sys.executable, __file__, "--osm-worker", variant, "--pbf", str(pbf), "--warmup", str(warmup),
                              "--reps", str(half)], check=True, capture_output=True, text=True, env=env)
        blocks[variant].append(json.loads(res.stdout.strip().splitlines()[-1]))
    for variant, bl in blocks.items():
        t = [x for b in bl for x in b["times_s"]]
        a = [x for b in bl for x in b["assembly_times_s"]]
        assert bl[0]["geometry_sha256"] == bl[1]["geometry_sha256"] and bl[0]["status_counts"] == bl[1]["status_counts"]
        out[variant] = {"variant": variant, "module": bl[0]["module"], "repetitions": len(t), "warmup_per_block": warmup,
                        "median_s": nearest_rank(t, 0.5), "p95_s": nearest_rank(t, 0.95), "min_s": min(t), "max_s": max(t),
                        "assembly_median_s": nearest_rank(a, 0.5), "assembly_p95_s": nearest_rank(a, 0.95), "assembly_min_s": min(a),
                        "peak_rss_kb": max(b["peak_rss_kb"] for b in bl),
                        **{k: bl[0][k] for k in ("status_counts", "reconciliation", "area_conservation", "geometry_sha256")}}
        print(f"[osm] {variant}: stage median {out[variant]['median_s'] * 1e3:.1f} ms  p95 {out[variant]['p95_s'] * 1e3:.1f} ms; "
              f"assembly median {out[variant]['assembly_median_s'] * 1e3:.1f} ms  p95 {out[variant]['assembly_p95_s'] * 1e3:.1f} ms; "
              f"peak RSS {out[variant]['peak_rss_kb'] / 1024:.0f} MB  {out[variant]['status_counts']}", flush=True)
    out["relative"] = {"median_time_ratio_r2_over_r1": out["r2"]["median_s"] / out["r1"]["median_s"],
                       "p95_time_ratio_r2_over_r1": out["r2"]["p95_s"] / out["r1"]["p95_s"],
                       "assembly_median_ratio_r2_over_r1": out["r2"]["assembly_median_s"] / out["r1"]["assembly_median_s"],
                       "assembly_p95_ratio_r2_over_r1": out["r2"]["assembly_p95_s"] / out["r1"]["assembly_p95_s"],
                       "assembly_added_median_us_per_relation":
                           (out["r2"]["assembly_median_s"] - out["r1"]["assembly_median_s"]) * 1e6 / n_relations,
                       "peak_rss_ratio_r2_over_r1": out["r2"]["peak_rss_kb"] / out["r1"]["peak_rss_kb"],
                       "identical_built_geometry": out["r1"]["geometry_sha256"] == out["r2"]["geometry_sha256"]}
    return out


def environment():
    import duckdb
    cpu = next((line.split(":", 1)[1].strip() for line in open("/proc/cpuinfo") if line.startswith("model name")), None) \
        if os.path.exists("/proc/cpuinfo") else None
    return {"measured_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "python": platform.python_version(),
            "platform": platform.platform(), "cpu": cpu, "logical_cpus": os.cpu_count(), "duckdb": duckdb.__version__,
            "git_head": subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip(),
            "working_tree": "uncommitted R2 changes on top of git_head"}


def markdown(env, matching, osm) -> str:
    md = ["# M4 R2 benchmark — reference matching and OSM assembly", "",
          f"Measured {env['measured_utc']} on {env['cpu']} ({env['logical_cpus']} logical CPUs), {env['platform']}, "
          f"Python {env['python']}, DuckDB {env['duckdb']}; base commit `{env['git_head'][:7]}` + the uncommitted R2 changes. "
          "Synthetic, seeded inputs (`dev/bench/m4_r2_bench.py`); both algorithms get the same input object.", "",
          "## Matching: R1 greedy against R2 exact (maximum cardinality → total IoU → total distance → ids)", "",
          "| workload | candidates | references | eligible pairs | components (contested) | largest component (pairs) | "
          "matches greedy → exact | greedy median / P95 ms | exact median / P95 ms | time ratio (median) | "
          "peak memory greedy → exact (MB) |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in matching:
        g, e, gr = r["greedy_r1"], r["exact_r2"], r["graph"]
        md.append(f"| {r['workload']} | {gr['candidate_nodes']:,} | {gr['reference_nodes']:,} | {gr['eligible_edges']:,} | "
                  f"{gr['connected_components']:,} ({gr['contested_components']:,}) | {gr['largest_component']['eligible_pairs']:,} | "
                  f"{g['selected_matches']:,} → {e['selected_matches']:,} | {g['median_s'] * 1e3:.2f} / {g['p95_s'] * 1e3:.2f} | "
                  f"{e['median_s'] * 1e3:.2f} / {e['p95_s'] * 1e3:.2f} | {r['relative']['median_time_ratio_exact_over_greedy']:.1f}× | "
                  f"{g['peak_traced_bytes'] / 1e6:.2f} → {e['peak_traced_bytes'] / 1e6:.2f} |")
    md += ["", f"{matching[0]['greedy_r1']['warmup']} warm-up + {matching[0]['greedy_r1']['repetitions']} measured repetitions per "
           "workload and algorithm; P95 is nearest-rank; peak memory is the tracemalloc peak of the call. Every exact result was "
           "verified: one-to-one, maximum cardinality against an independent augmenting-path matcher, and every contested "
           "component with ≤ 9 pairs against exhaustive enumeration of all four objectives.", ""]
    if osm:
        a, b, rel = osm["r1"], osm["r2"], osm["relative"]
        md += ["## OSM multipolygon assembly: R1 against R2 (ring-overlap tests + area conservation)", "",
               f"`ingest.stage_osm` end to end on one PBF of {osm['fixture']['relations']:,} valid multipolygon relations "
               f"({osm['fixture']['ways']:,} ways, {osm['fixture']['nodes']:,} nodes; shapes {osm['fixture']['shapes']}).", "",
               "| variant | whole stage median / P95 ms | assembly step median / P95 / min ms | peak RSS MB | relations built |",
               "|---|---:|---:|---:|---:|",
               f"| R1 baseline | {a['median_s'] * 1e3:.1f} / {a['p95_s'] * 1e3:.1f} | {a['assembly_median_s'] * 1e3:.1f} / "
               f"{a['assembly_p95_s'] * 1e3:.1f} / {a['assembly_min_s'] * 1e3:.1f} | {a['peak_rss_kb'] / 1024:.0f} | "
               f"{a['status_counts'].get('built', 0):,} |",
               f"| R2 | {b['median_s'] * 1e3:.1f} / {b['p95_s'] * 1e3:.1f} | {b['assembly_median_s'] * 1e3:.1f} / "
               f"{b['assembly_p95_s'] * 1e3:.1f} / {b['assembly_min_s'] * 1e3:.1f} | {b['peak_rss_kb'] / 1024:.0f} | "
               f"{b['status_counts'].get('built', 0):,} |",
               "", f"Assembly step R2 / R1: median {rel['assembly_median_ratio_r2_over_r1']:.2f}×, P95 "
               f"{rel['assembly_p95_ratio_r2_over_r1']:.2f}× ({rel['assembly_added_median_us_per_relation']:+.1f} µs per relation at the "
               f"median). Whole stage R2 / R1: median {rel['median_time_ratio_r2_over_r1']:.2f}×, P95 "
               f"{rel['p95_time_ratio_r2_over_r1']:.2f}× — the stage is dominated by reading the PBF, so its ratio mostly shows "
               f"run-to-run noise. Peak RSS {rel['peak_rss_ratio_r2_over_r1']:.2f}×. Built geometry identical in both: "
               f"{rel['identical_built_geometry']}. R2 maximum relative area residual of the built relations: "
               f"{b['area_conservation']['max_relative_residual_of_built_relations']!r} (tolerance "
               f"{b['area_conservation']['relative_tolerance']!r}). {a['repetitions']} measured repetitions per variant, in two "
               "alternating blocks, each block a fresh subprocess with its own warm-up runs.", ""]
    return "\n".join(md)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path)
    ap.add_argument("--warmup", type=int, default=3)
    ap.add_argument("--reps", type=int, default=20)
    ap.add_argument("--osm-relations", type=int, default=2000)
    ap.add_argument("--skip-osm", action="store_true")
    ap.add_argument("--osm-worker", choices=("r1", "r2"))
    ap.add_argument("--pbf", type=Path)
    a = ap.parse_args()
    if a.osm_worker:
        osm_worker(a.osm_worker, a.pbf, a.warmup, a.reps)
        return
    if a.out is None:
        ap.error("--out is required")
    if a.reps < 20:
        print("NOTE: fewer than 20 repetitions — not acceptance evidence", file=sys.stderr)
    env = environment()
    matching = bench_matching(a.warmup, a.reps)
    osm = None
    if not a.skip_osm:
        with tempfile.TemporaryDirectory(prefix="m4r2bench-") as tmp:
            osm = bench_osm(a.osm_relations, a.warmup, a.reps, Path(tmp))
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "m4-r2-benchmark.json").write_text(json.dumps({"environment": env, "matching": matching, "osm_assembly": osm}, indent=1) + "\n")
    (a.out / "m4-r2-benchmark.md").write_text(markdown(env, matching, osm))
    print(f"written: {a.out}/m4-r2-benchmark.json, {a.out}/m4-r2-benchmark.md")


if __name__ == "__main__":
    main()
