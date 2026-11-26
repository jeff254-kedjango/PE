"""M4 R2 performance evidence, with the committed R2 as the baseline of the hardening pass.

    PYTHONPATH=<directory containing PE> <twin venv>/bin/python dev/bench/m4_r2_bench.py \\
        --out dev/bench/results/m4-r2

Three things are measured, each as BASELINE R2 (twin/inventory at commit R2_BASELINE, extracted read-only from
git into a temp dir and imported as a package of its own) against the HARDENED working tree, on the same
machine, in the same process state, on the very same input objects, with the same seeds, warm-up and repetitions:

  matching    assignment.solve on six seeded synthetic graphs (the R2 benchmark's workloads, unchanged). Per
              workload --warmup unmeasured runs of every algorithm, then --reps rounds; in each round the R1
              greedy function, the baseline exact solver and the hardened exact solver are timed one after the
              other, the order rotating from round to round, so machine drift falls on all of them alike
              (time.perf_counter, garbage collected before each call). Median, nearest-rank P95, min, max.
              A measurement is the mean of as many consecutive calls as make it last ≥ 50 ms (1 for slow calls).
              Peak memory: tracemalloc peak of the call (Python allocations above the already-built input), the
              largest of 3 separate runs — tracemalloc slows the code, so it never runs during a timed call.
              Checks on every workload: hardened result == baseline result (pairs AND summary), one-to-one,
              maximum cardinality against an independent augmenting-path matcher, and every contested component
              with ≤ 9 eligible pairs against exhaustive enumeration of all four objectives (components found
              here by a union-find that shares nothing with the solver).
  load        the assessor's hand-over of the selected pairs to DuckDB (quality._load_and_measure): baseline, one
              parameterised INSERT per row (executemany); hardened, quality.insert_rows. --load-rows pairs.
  osm         ingest.stage_osm on one written PBF of --osm-relations multipolygon relations: R1 (R1_BASELINE),
              baseline R2 and hardened. Each variant runs in its own subprocesses (so ru_maxrss is its own), in
              --osm-blocks alternating blocks, each block --warmup unmeasured + --reps / blocks measured runs.
              Reported for the whole stage and for the relation-assembly step alone (where the checks live).
              All three must build byte-identical geometry. --osm-other-sizes repeats baseline R2 against hardened
              on smaller and larger extracts of the same shapes.

Everything is DETERMINISTIC and SYNTHETIC (seeded `random.Random`; no real building, no reference data — none
exists yet). 'Sparse' graphs follow what IoU ≥ 0.5 allows geometrically: most references have exactly one
eligible candidate; contested components are few and small. Dense components are deliberately unrealistic
stress cases.
"""
from __future__ import annotations

import argparse
import gc
import importlib
import json
import math
import os
import platform
import random
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
R1_BASELINE = "6fb96045daa1bce937261b60c37261e86610460f"
R2_BASELINE = "4891bdcf2a028a6f5f4c5f559490b640eda10b84"      # feat(inventory): implement M4 R2 … — the hardening baseline
BASELINES = {"r1": ("m4r1base", R1_BASELINE), "r2": ("m4r2base", R2_BASELINE)}


def extract_baselines(root: Path) -> None:
    """twin/inventory of each baseline commit as an importable package under `root` (read from git, read-only)."""
    for pkg, commit in BASELINES.values():
        base = root / pkg
        base.mkdir(parents=True)
        (base / "__init__.py").write_text("")
        tar = subprocess.run(["git", "-C", str(REPO), "archive", commit, "twin/inventory"], check=True, capture_output=True).stdout
        subprocess.run(["tar", "-x", "-C", str(base), "--strip-components=1", "--wildcards", "twin/inventory/*.py"],
                       input=tar, check=True)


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


def components(pairs) -> list[list[tuple]]:
    """Connected components of the pair graph (union-find over the node names; independent of the solver)."""
    parent: dict = {}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for c, r, *_ in pairs:
        a, b = ("c", c), ("r", r)
        parent.setdefault(a, a)
        parent.setdefault(b, b)
        parent[find(a)] = find(b)
    out: dict = {}
    for p in pairs:
        out.setdefault(find(("c", p[0])), []).append(p)
    return list(out.values())


def max_cardinality(pairs) -> int:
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


def nearest_rank(values, q):
    v = sorted(values)
    return v[max(1, math.ceil(q * len(v))) - 1]


def stats(times: list[float], warmup: int, number: int = 1) -> dict:
    return {"repetitions": len(times), "warmup": warmup, "calls_per_repetition": number, "median_s": nearest_rank(times, 0.5),
            "p95_s": nearest_rank(times, 0.95), "min_s": min(times), "max_s": max(times)}


MIN_SAMPLE_S = 0.05     # a measured repetition lasts at least this long: short calls are repeated and averaged


def interleaved(calls: dict, warmup: int, reps: int, reference: str | None = None) -> dict:
    """{name: stats} for {name: zero-argument callable}: warm-up of each, then `reps` rounds in which every callable
    is measured once, the order rotating by one from round to round. A measurement is the mean of `number`
    consecutive calls, `number` being the same for every callable: as many as make one call of `reference`
    (default: the first callable) last MIN_SAMPLE_S — 1 for anything slower than that. Sub-millisecond calls are
    otherwise measured mostly by scheduler noise."""
    names = list(calls)
    for _ in range(warmup):
        for n in names:
            calls[n]()
    t = time.perf_counter()
    calls[reference or names[0]]()
    number = max(1, min(500, math.ceil(MIN_SAMPLE_S / max(time.perf_counter() - t, 1e-9))))
    times: dict = {n: [] for n in names}
    for k in range(reps):
        for n in names[k % len(names):] + names[:k % len(names)]:
            call = calls[n]
            gc.collect()
            t = time.perf_counter()
            for _ in range(number):
                call()
            times[n].append((time.perf_counter() - t) / number)
    return {n: stats(times[n], warmup, number) for n in names}


def peak_memory(call, runs=3) -> int:
    peaks = []
    for _ in range(runs):
        gc.collect()
        tracemalloc.start()
        call()
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
    return max(peaks)


def delta(base: dict, new: dict, keys=("median_s", "p95_s", "peak_traced_bytes")) -> dict:
    """hardened ÷ baseline and the percentage change for each measure; 'not_worse' = every measure ≤ baseline."""
    out = {}
    for k in keys:
        out[k] = {"ratio": new[k] / base[k] if base[k] else None,
                  "change_percent": (new[k] / base[k] - 1) * 100 if base[k] else None, "not_worse": new[k] <= base[k]}
    out["not_worse"] = all(v["not_worse"] for v in out.values())
    return out


def bench_matching(warmup, reps):
    from PE.twin.inventory import assignment as hardened, quality
    baseline = importlib.import_module("m4r2base.inventory.assignment")
    results = []
    for name, description, build in WORKLOADS:
        pairs = build()
        greedy = quality.greedy_one_to_one(pairs)
        exact, summary = hardened.solve(pairs)
        base_exact, base_summary = baseline.solve(pairs)
        # correctness of the measured result
        assert (exact, summary) == (base_exact, base_summary), name
        assert len({p[0] for p in exact}) == len(exact) == len({p[1] for p in exact}), name
        assert set(exact) <= set(pairs), name
        independent = max_cardinality(pairs)
        assert len(exact) == independent, (name, len(exact), independent)
        chosen = set(exact)
        comps = components(pairs)
        checked = 0
        for comp in comps:
            if 1 < len(comp) <= 9:
                assert sorted((p[0], p[1]) for p in comp if p in chosen) == brute_force(comp), (name, comp)
                checked += 1
        sizes = sorted((len(k) for k in comps), reverse=True)
        t = interleaved({"greedy_r1": lambda: quality.greedy_one_to_one(pairs), "exact_r2_baseline": lambda: baseline.solve(pairs),
                         "exact_hardened": lambda: hardened.solve(pairs)}, warmup, reps, "exact_r2_baseline")
        mem = {"greedy_r1": peak_memory(lambda: quality.greedy_one_to_one(pairs)),
               "exact_r2_baseline": peak_memory(lambda: baseline.solve(pairs)), "exact_hardened": peak_memory(lambda: hardened.solve(pairs))}
        for k in t:
            t[k]["peak_traced_bytes"] = mem[k]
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
            "greedy_r1": {"selected_matches": len(greedy), "total_iou": sum(round(p[2] * 1e9) for p in greedy) / 1e9, **t["greedy_r1"]},
            "exact_r2_baseline": {"selected_matches": len(base_exact), "total_iou": base_summary["total_iou"],
                                  "total_centroid_distance_m": base_summary["total_centroid_distance_m"], **t["exact_r2_baseline"]},
            "exact_hardened": {"selected_matches": len(exact), "total_iou": summary["total_iou"],
                               "total_centroid_distance_m": summary["total_centroid_distance_m"], **t["exact_hardened"]},
            "verification": {"hardened_result_equals_baseline_pairs_and_summary": True, "one_to_one": True,
                             "maximum_cardinality_confirmed_by_independent_matcher": independent,
                             "contested_components_confirmed_by_exhaustive_enumeration": checked,
                             "contested_components_too_large_to_enumerate": sum(1 for k in comps if len(k) > 9)},
            "hardened_vs_baseline": delta(t["exact_r2_baseline"], t["exact_hardened"]),
            "additional_matches_over_greedy": len(exact) - len(greedy)})
        d = results[-1]["hardened_vs_baseline"]
        print(f"[matching] {name}: baseline {t['exact_r2_baseline']['median_s'] * 1e3:.2f} ms → hardened "
              f"{t['exact_hardened']['median_s'] * 1e3:.2f} ms ({d['median_s']['change_percent']:+.1f} %), P95 "
              f"{d['p95_s']['change_percent']:+.1f} %, peak {d['peak_traced_bytes']['change_percent']:+.1f} %", flush=True)
    return results


def bench_load(n_rows, warmup, reps):
    """The assessor handing the selected pairs to DuckDB: one INSERT per row (baseline R2) against one bulk insert."""
    import duckdb
    from PE.twin.inventory import quality
    rng = random.Random(8)
    m11 = [(f"cand-{i:07d}", f"ref-{i:07d}", *_val(rng)) for i in range(n_rows)]
    cols = {"cid": "VARCHAR", "rid": "VARCHAR", "iou": "DOUBLE", "cd": "DOUBLE"}
    con = duckdb.connect()

    def fresh():
        con.execute("CREATE OR REPLACE TABLE m11 (cid VARCHAR, rid VARCHAR, iou DOUBLE, cd DOUBLE)")

    def base():                                        # quality._load_and_measure at R2_BASELINE, verbatim
        fresh()
        con.executemany("INSERT INTO m11 VALUES (?, ?, ?, ?)", [list(p) for p in m11])

    def new():
        fresh()
        quality.insert_rows(con, "m11", cols, m11)
    base()
    want = con.execute("SELECT * FROM m11 ORDER BY cid").fetchall()
    new()
    assert con.execute("SELECT * FROM m11 ORDER BY cid").fetchall() == want == sorted(m11)
    t = interleaved({"per_row_insert_r2_baseline": base, "bulk_insert_hardened": new}, warmup, reps, "per_row_insert_r2_baseline")
    t["per_row_insert_r2_baseline"]["peak_traced_bytes"] = peak_memory(base)
    t["bulk_insert_hardened"]["peak_traced_bytes"] = peak_memory(new)
    con.close()
    out = {"workload": "assessment_load", "rows": n_rows, "identical_table_contents": True,
           "description": f"{n_rows:,} selected pairs handed to DuckDB (table m11 of the assessment)", **t,
           "hardened_vs_baseline": delta(t["per_row_insert_r2_baseline"], t["bulk_insert_hardened"])}
    print(f"[load] {n_rows:,} rows: baseline {t['per_row_insert_r2_baseline']['median_s'] * 1e3:.1f} ms → hardened "
          f"{t['bulk_insert_hardened']['median_s'] * 1e3:.2f} ms", flush=True)
    return out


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
    pkg = "PE.twin.inventory" if variant == "hardened" else BASELINES[variant][0] + ".inventory"
    ingest = importlib.import_module(pkg + ".ingest")
    engine = importlib.import_module(pkg + ".engine")
    tmp = Path(tempfile.mkdtemp(prefix="m4r2bench-"))
    bboxes = [{"county_key": "nairobi", "w": 36.78, "s": -1.32, "e": 36.84, "n": -1.26}]
    times, assembly, last = [], [], None
    inner, spent = ingest._assemble_relations, [0.0]

    def timed_assembly(con, *args):          # the relation-assembly step alone (where every check lives)
        t0 = time.perf_counter()
        inner(con, *args)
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
        asm = res["relation_assembly"]
        last = {"status_counts": asm["status_counts"], "reconciliation": res["reconciliation"]["status"],
                "area_conservation": asm.get("area_conservation"), "post_normalisation": asm.get("post_normalisation"),
                "geometry_sha256": con.execute("SELECT sha256(string_agg(hex(ST_AsWKB(geom)), ',' ORDER BY relation_id)) "
                                               "FROM osm_relation WHERE geom IS NOT NULL").fetchone()[0],
                "staging_sha256": con.execute("SELECT sha256(string_agg(footprint_id || coalesce(pre_reason, '') || "
                                              "coalesce(hex(ST_AsWKB(g0)), '') || coalesce(source_members, ''), ',' ORDER BY footprint_id)) "
                                              "FROM stg").fetchone()[0]}
        con.close()
    shutil.rmtree(tmp, ignore_errors=True)
    print(json.dumps({"variant": variant, "module": ingest.__file__, "times_s": times, "assembly_times_s": assembly,
                      "peak_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, **last}))


def bench_osm(n_relations, warmup, reps, n_blocks, tmp: Path, base_root: Path, variants=("r1", "r2", "hardened")):
    pbf = tmp / f"bench-{n_relations}.osm.pbf"
    fixture = write_osm_fixture(pbf, n_relations, 7)
    out = {"fixture": fixture,
           "variants": {"r1": "twin/inventory at " + R1_BASELINE, "r2": "twin/inventory at " + R2_BASELINE + " (baseline R2)",
                        "hardened": "the working tree"},
           "note": f"ingest.stage_osm end to end (PBF reads, way and relation staging, assembly, reconciliation) and its "
                   f"relation-assembly step alone. {n_blocks} alternating blocks per variant, each block a fresh subprocess "
                   f"with its own {warmup} warm-up runs; the order of the variants rotates from block to block"}
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(base_root), os.environ.get("PYTHONPATH", "")]))
    per_block = math.ceil(reps / n_blocks)
    blocks: dict = {v: [] for v in variants}
    for b in range(n_blocks):
        for variant in variants[b % len(variants):] + variants[:b % len(variants)]:
            res = subprocess.run([sys.executable, __file__, "--osm-worker", variant, "--pbf", str(pbf), "--warmup", str(warmup),
                                  "--reps", str(per_block)], check=True, capture_output=True, text=True, env=env)
            blocks[variant].append(json.loads(res.stdout.strip().splitlines()[-1]))
    for variant, bl in blocks.items():
        t = [x for b in bl for x in b["times_s"]]
        a = [x for b in bl for x in b["assembly_times_s"]]
        assert all(b["geometry_sha256"] == bl[0]["geometry_sha256"] and b["status_counts"] == bl[0]["status_counts"] for b in bl)
        out[variant] = {"variant": variant, "module": bl[0]["module"], "repetitions": len(t), "warmup_per_block": warmup,
                        "blocks": n_blocks, "median_s": nearest_rank(t, 0.5), "p95_s": nearest_rank(t, 0.95), "min_s": min(t),
                        "max_s": max(t), "assembly_median_s": nearest_rank(a, 0.5), "assembly_p95_s": nearest_rank(a, 0.95),
                        "assembly_min_s": min(a), "peak_rss_kb": max(b["peak_rss_kb"] for b in bl),
                        "peak_rss_kb_per_block": [b["peak_rss_kb"] for b in bl],
                        **{k: bl[0][k] for k in ("status_counts", "reconciliation", "area_conservation", "post_normalisation",
                                                 "geometry_sha256", "staging_sha256")}}
        print(f"[osm] {variant}: stage median {out[variant]['median_s'] * 1e3:.1f} ms  p95 {out[variant]['p95_s'] * 1e3:.1f} ms; "
              f"assembly median {out[variant]['assembly_median_s'] * 1e3:.1f} ms  p95 {out[variant]['assembly_p95_s'] * 1e3:.1f} ms; "
              f"peak RSS {out[variant]['peak_rss_kb'] / 1024:.0f} MB  {out[variant]['status_counts']}", flush=True)
    keys = ("median_s", "p95_s", "assembly_median_s", "assembly_p95_s", "peak_rss_kb")
    out["hardened_vs_baseline"] = delta(out["r2"], out["hardened"], keys)
    if "r1" in variants:
        out["r2_vs_r1"] = delta(out["r1"], out["r2"], keys)
    out["identical_built_geometry"] = len({out[v]["geometry_sha256"] for v in variants}) == 1
    out["identical_staging_rows_r2_and_hardened"] = out["r2"]["staging_sha256"] == out["hardened"]["staging_sha256"]
    out["hardened_vs_baseline"]["assembly_median_change_us_per_relation"] = \
        (out["hardened"]["assembly_median_s"] - out["r2"]["assembly_median_s"]) * 1e6 / n_relations
    return out


def environment():
    import duckdb
    cpu = next((line.split(":", 1)[1].strip() for line in open("/proc/cpuinfo") if line.startswith("model name")), None) \
        if os.path.exists("/proc/cpuinfo") else None
    git = lambda *a: subprocess.run(["git", "-C", str(REPO), *a], capture_output=True, text=True).stdout.strip()   # noqa: E731
    return {"measured_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "python": platform.python_version(),
            "platform": platform.platform(), "cpu": cpu, "logical_cpus": os.cpu_count(), "duckdb": duckdb.__version__,
            "git_head": git("rev-parse", "HEAD"), "baseline_r2_commit": R2_BASELINE, "baseline_r1_commit": R1_BASELINE,
            "working_tree": "hardened = git_head + the uncommitted changes listed in working_tree_changes",
            "working_tree_changes": git("status", "--short").splitlines()}


def _pct(d: dict) -> str:
    return f"{d['change_percent']:+.1f} % ({d['ratio']:.2f}×)"


def markdown(env, matching, load, osm, other, args) -> str:
    md = ["# M4 R2 benchmark — baseline R2 against the hardened R2", "",
          f"Measured {env['measured_utc']} on {env['cpu']} ({env['logical_cpus']} logical CPUs), {env['platform']}, "
          f"Python {env['python']}, DuckDB {env['duckdb']}. **Baseline R2** = `twin/inventory` at commit "
          f"`{env['baseline_r2_commit'][:7]}`, read from git; **hardened** = commit `{env['git_head'][:7]}` + the uncommitted "
          "hardening changes. Same machine, same process, same seeded synthetic inputs (the same objects), "
          f"{args.warmup} warm-up runs and {args.reps} measured repetitions of each, interleaved "
          "(`dev/bench/m4_r2_bench.py`). P95 is nearest-rank. A negative change is an improvement.", "",
          "## Matching — `assignment.solve`, baseline R2 → hardened", "",
          "| workload | eligible pairs | median ms | change | P95 ms | change | peak memory MB (tracemalloc) | change | identical result |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    worse = []
    for r in matching:
        b, h, d = r["exact_r2_baseline"], r["exact_hardened"], r["hardened_vs_baseline"]
        md.append(f"| {r['workload']} | {r['graph']['eligible_edges']:,} | {b['median_s'] * 1e3:.2f} → {h['median_s'] * 1e3:.2f} | "
                  f"{_pct(d['median_s'])} | {b['p95_s'] * 1e3:.2f} → {h['p95_s'] * 1e3:.2f} | {_pct(d['p95_s'])} | "
                  f"{b['peak_traced_bytes'] / 1e6:.2f} → {h['peak_traced_bytes'] / 1e6:.2f} | {_pct(d['peak_traced_bytes'])} | yes |")
        if not d["not_worse"]:
            worse.append(r["workload"])
    md += ["", "The hardened solver returns the same pairs and the same summary as the baseline on every workload (asserted). Every "
           "result was also verified: one-to-one, maximum cardinality against an independent augmenting-path matcher, and every "
           "contested component with ≤ 9 pairs against exhaustive enumeration of all four objectives.", "",
           "Context — the graphs and the superseded R1 greedy function on the same inputs:", "",
           "| workload | candidates | references | components (contested) | largest component (pairs) | matches greedy → exact | "
           "greedy median / P95 ms | greedy peak MB |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in matching:
        g, gr = r["greedy_r1"], r["graph"]
        md.append(f"| {r['workload']} | {gr['candidate_nodes']:,} | {gr['reference_nodes']:,} | {gr['connected_components']:,} "
                  f"({gr['contested_components']:,}) | {gr['largest_component']['eligible_pairs']:,} | {g['selected_matches']:,} → "
                  f"{r['exact_hardened']['selected_matches']:,} | {g['median_s'] * 1e3:.2f} / {g['p95_s'] * 1e3:.2f} | "
                  f"{g['peak_traced_bytes'] / 1e6:.2f} |")
    if load:
        b, h, d = load["per_row_insert_r2_baseline"], load["bulk_insert_hardened"], load["hardened_vs_baseline"]
        md += ["", "## Assessment — handing the selected pairs to DuckDB, baseline R2 → hardened", "",
               f"{load['rows']:,} selected pairs into the assessment's table `m11`: one parameterised INSERT per row (baseline R2) "
               "against `quality.insert_rows` (one bulk insert); identical table contents (asserted).", "",
               "| workload | median ms | change | P95 ms | change | peak memory MB (tracemalloc) | change |", "|---|---:|---:|---:|---:|---:|---:|",
               f"| assessment_load ({load['rows']:,} rows) | {b['median_s'] * 1e3:.1f} → {h['median_s'] * 1e3:.2f} | {_pct(d['median_s'])} | "
               f"{b['p95_s'] * 1e3:.1f} → {h['p95_s'] * 1e3:.2f} | {_pct(d['p95_s'])} | {b['peak_traced_bytes'] / 1e6:.3f} → "
               f"{h['peak_traced_bytes'] / 1e6:.3f} | {_pct(d['peak_traced_bytes'])} |"]
        if not d["not_worse"]:
            worse.append("assessment_load")
    if osm:
        d = osm["hardened_vs_baseline"]
        md += ["", "## OSM multipolygon assembly — `ingest.stage_osm`, R1, baseline R2, hardened", "",
               f"One PBF of {osm['fixture']['relations']:,} valid multipolygon relations ({osm['fixture']['ways']:,} ways, "
               f"{osm['fixture']['nodes']:,} nodes; shapes {osm['fixture']['shapes']}). {osm['hardened']['repetitions']} measured "
               f"repetitions per variant in {osm['hardened']['blocks']} alternating blocks, each a fresh subprocess with its own warm-up.",
               "", "| variant | whole stage median / P95 ms | assembly step median / P95 / min ms | peak RSS MB | relations built |",
               "|---|---:|---:|---:|---:|"]
        for v, label in (("r1", "R1"), ("r2", "baseline R2"), ("hardened", "hardened")):
            x = osm[v]
            md.append(f"| {label} | {x['median_s'] * 1e3:.1f} / {x['p95_s'] * 1e3:.1f} | {x['assembly_median_s'] * 1e3:.1f} / "
                      f"{x['assembly_p95_s'] * 1e3:.1f} / {x['assembly_min_s'] * 1e3:.1f} | {x['peak_rss_kb'] / 1024:.1f} | "
                      f"{x['status_counts'].get('built', 0):,} |")
        post = osm["hardened"]["post_normalisation"]
        md += ["", f"Hardened against baseline R2 at {osm['fixture']['relations']:,} relations — assembly step: median {_pct(d['assembly_median_s'])}, P95 {_pct(d['assembly_p95_s'])} "
               f"({d['assembly_median_change_us_per_relation']:+.1f} µs per relation at the median); whole stage: median "
               f"{_pct(d['median_s'])}, P95 {_pct(d['p95_s'])}; peak RSS {_pct(d['peak_rss_kb'])}. Built geometry byte-identical in "
               f"all three: {osm['identical_built_geometry']}; staging rows (reason, geometry, members) identical between baseline R2 "
               f"and hardened: {osm['identical_staging_rows_r2_and_hardened']}. The hardened run additionally normalised and checked "
               f"{post['relations_assessed']:,} relations on the {post['coord_grid_deg']:g}° grid (topology preserved: "
               f"{post['topology_preserved']:,}; area conserved: {post['area_conserved']:,}; largest area residual "
               f"{post['max_abs_area_residual_m2_of_built_relations']:.3g} m², "
               f"{post['max_residual_as_fraction_of_tolerance_built_relations_against_member_rings']:.2%} of the tolerance)."]
        if not d["not_worse"]:
            worse.append("osm_stage: " + ", ".join(k for k, v in d.items() if isinstance(v, dict) and not v["not_worse"]))
        if other:
            md += ["", "The same comparison on smaller and larger extracts (same shapes and seed; baseline R2 → hardened). The "
                   "hardening removes a cost that grew with relations × ways (a nested-loop join) and adds one that is "
                   "proportional to the relations (the normalisation check), so the balance depends on the size of the extract:",
                   "", "| relations | assembly step median ms | change | assembly step P95 ms | change | whole stage median ms | change | "
                   "whole stage P95 ms | change | peak RSS MB | change |", "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
            for o in sorted(other + [osm], key=lambda o: o["fixture"]["relations"]):
                b, h, d = o["r2"], o["hardened"], o["hardened_vs_baseline"]
                md.append(f"| {o['fixture']['relations']:,} | {b['assembly_median_s'] * 1e3:.1f} → {h['assembly_median_s'] * 1e3:.1f} | "
                          f"{_pct(d['assembly_median_s'])} | {b['assembly_p95_s'] * 1e3:.1f} → {h['assembly_p95_s'] * 1e3:.1f} | "
                          f"{_pct(d['assembly_p95_s'])} | {b['median_s'] * 1e3:.1f} → {h['median_s'] * 1e3:.1f} | {_pct(d['median_s'])} | "
                          f"{b['p95_s'] * 1e3:.1f} → {h['p95_s'] * 1e3:.1f} | {_pct(d['p95_s'])} | {b['peak_rss_kb'] / 1024:.1f} → "
                          f"{h['peak_rss_kb'] / 1024:.1f} | {_pct(d['peak_rss_kb'])} |")
                if o is not osm and not d["not_worse"]:
                    worse.append(f"osm_stage at {o['fixture']['relations']:,} relations: "
                                 + ", ".join(k for k, v in d.items() if isinstance(v, dict) and not v["not_worse"]))
    md += ["", "## Verdict", "", "Measurements in which the hardened code is worse than baseline R2 in median time, P95 time or "
           "peak memory: " + ("**none**." if not worse else "**" + "; ".join(worse) + "**."), ""]
    return "\n".join(md)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path)
    ap.add_argument("--warmup", type=int, default=3)
    ap.add_argument("--reps", type=int, default=20)
    ap.add_argument("--osm-relations", type=int, default=2000)
    ap.add_argument("--osm-blocks", type=int, default=4)
    ap.add_argument("--osm-other-sizes", default="400,8000",
                    help="further extract sizes for baseline R2 against hardened (comma-separated; empty for none)")
    ap.add_argument("--load-rows", type=int, default=500)
    ap.add_argument("--skip-osm", action="store_true")
    ap.add_argument("--skip-load", action="store_true")
    ap.add_argument("--osm-worker", choices=("r1", "r2", "hardened"))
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
    with tempfile.TemporaryDirectory(prefix="m4r2bench-") as tmp:
        base_root = Path(tmp) / "baselines"
        extract_baselines(base_root)
        sys.path.insert(0, str(base_root))
        matching = bench_matching(a.warmup, a.reps)
        load = None if a.skip_load else bench_load(a.load_rows, a.warmup, a.reps)
        osm = None if a.skip_osm else bench_osm(a.osm_relations, a.warmup, a.reps, a.osm_blocks, Path(tmp), base_root)
        other = [] if a.skip_osm else [bench_osm(int(n), a.warmup, a.reps, a.osm_blocks, Path(tmp), base_root, ("r2", "hardened"))
                                       for n in a.osm_other_sizes.split(",") if n.strip()]
    worse = [r["workload"] for r in matching if not r["hardened_vs_baseline"]["not_worse"]]
    worse += ["assessment_load"] if load and not load["hardened_vs_baseline"]["not_worse"] else []
    worse += [f"osm_stage ({o['fixture']['relations']} relations)" for o in ([osm] if osm else []) + other
              if not o["hardened_vs_baseline"]["not_worse"]]
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "m4-r2-benchmark.json").write_text(json.dumps(
        {"environment": env, "method": {"warmup": a.warmup, "repetitions": a.reps, "osm_blocks": a.osm_blocks,
                                        "percentile": "nearest rank", "peak_memory": "tracemalloc peak of the call (matching, load); "
                                                                                     "ru_maxrss of the subprocess (osm)"},
         "matching": matching, "assessment_load": load, "osm_assembly": osm, "osm_assembly_other_sizes": other,
         "measurements_worse_than_baseline_r2": worse}, indent=1) + "\n")
    (a.out / "m4-r2-benchmark.md").write_text(markdown(env, matching, load, osm, other, a))
    print(f"written: {a.out}/m4-r2-benchmark.json, {a.out}/m4-r2-benchmark.md; worse than baseline: {worse or 'none'}")


if __name__ == "__main__":
    main()
