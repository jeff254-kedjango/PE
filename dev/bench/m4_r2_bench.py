"""M4 R2 performance evidence: baseline R2 → hardened R2 → the follow-up (the working tree).

    PYTHONPATH=<directory containing PE> <twin venv>/bin/python dev/bench/m4_r2_bench.py \\
        --out dev/bench/results/m4-r2

Three things are measured, each as BASELINE R2 (twin/inventory at commit R2_BASELINE, the pre-hardening code)
and as HARDENED R2 (commit R2_HARDENED, the state the follow-up pass started from) — both extracted read-only
from git into a temp dir and imported as packages of their own — against the FOLLOW-UP working tree (called
`hardened` in the keys of the JSON, as before), on the same machine, in the same process state, on the very
same input objects, with the same seeds, warm-up and repetitions. Where the follow-up did not touch a module
(assignment.py, quality.py) the report says so: a difference between identical code is measurement noise.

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
  osm         ingest.stage_osm on written PBFs of --osm-sizes multipolygon relations (400 = the small extract):
              baseline R2, hardened R2 and the follow-up (and R1 on the --osm-relations size). Each variant runs
              in its own subprocesses, in --osm-blocks alternating blocks, each block --warmup unmeasured +
              --reps / blocks measured runs. Reported for the whole stage and for the relation-assembly step
              alone (where the checks live): wall-clock median / P95 / min, the CPU time of the assembly step
              (all threads of the process — it does not fall when work is spread over threads, and it is far
              less sensitive to other load on the machine than wall-clock time), and peak resident memory:
              the high-water mark (VmHWM of /proc/self/status, which starts at zero in a new program) of a
              fresh subprocess that runs the stage ONCE, as a pipeline run does — the median of
              --osm-memory-runs such subprocesses per variant, interleaved. (ru_maxrss is inherited from the
              parent across exec, so the earlier reports showed the parent's peak for every variant; and the
              mark after a block of consecutive runs in one process, also recorded, includes what the
              allocator keeps from run to run.) All variants must build byte-identical geometry and
              identical staging rows.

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
import subprocess  # nosec B404  # runs git / tar (absolute paths from shutil.which) and this interpreter with argv lists, never a shell
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
R1_BASELINE = "6fb96045daa1bce937261b60c37261e86610460f"
R2_BASELINE = "4891bdcf2a028a6f5f4c5f559490b640eda10b84"      # feat(inventory): implement M4 R2 … — the hardening baseline
R2_HARDENED = "e3e3ec027354266ba58c92d895938e2ba8d0e74f"      # chore(inventory): harden M4 R2 … — where the follow-up started
BASELINES = {"r1": ("m4r1base", R1_BASELINE), "r2": ("m4r2base", R2_BASELINE), "r2h": ("m4r2hbase", R2_HARDENED)}
LABELS = {"r1": "R1", "r2": "baseline R2", "r2h": "hardened R2", "hardened": "follow-up"}


def _exe(name: str) -> str:
    """Absolute path of `name` on PATH; a clear error when it is missing."""
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"{name} not found on PATH")
    return path


def extract_baselines(root: Path) -> None:
    """twin/inventory of each baseline commit as an importable package under `root` (read from git, read-only)."""
    git, tar_exe = _exe("git"), _exe("tar")
    for pkg, commit in BASELINES.values():
        base = root / pkg
        base.mkdir(parents=True)
        (base / "__init__.py").write_text("")
        tar = subprocess.run([git, "-C", str(REPO), "archive", commit, "twin/inventory"], check=True, capture_output=True).stdout  # nosec B603  # git resolved by _exe; REPO is this file's repository, commit one of the BASELINES literals
        subprocess.run([tar_exe, "-x", "-C", str(base), "--strip-components=1", "--wildcards", "twin/inventory/*.py"],  # nosec B603  # tar resolved by _exe; base is under the caller's TemporaryDirectory, the input is the git archive above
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
    rng, pairs, c = random.Random(seed), [], 0  # nosec B311  # seeded generator of synthetic benchmark match graphs (seed from WORKLOADS), reproducible on purpose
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
    rng = random.Random(seed)  # nosec B311  # seeded generator of synthetic benchmark match graphs (seed from WORKLOADS), reproducible on purpose
    pairs = [(f"c{i:04d}", f"r{j:04d}", *_val(rng)) for i in range(n) for j in range(n) if rng.random() < density or i == j]
    rng.shuffle(pairs)
    return pairs


def multi_component_graph(n_components: int, seed: int) -> list[tuple]:
    """Disconnected components of mixed shapes: single pairs, stars, chains (2–8 candidates), complete k × k (k 2–5)."""
    rng, pairs = random.Random(seed), []  # nosec B311  # seeded generator of synthetic benchmark match graphs (seed from WORKLOADS), reproducible on purpose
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
    start = importlib.import_module("m4r2hbase.inventory.assignment")
    same_code = Path(start.__file__).read_bytes() == Path(hardened.__file__).read_bytes()
    results = []
    for name, description, build in WORKLOADS:
        pairs = build()
        greedy = quality.greedy_one_to_one(pairs)
        exact, summary = hardened.solve(pairs)
        base_exact, base_summary = baseline.solve(pairs)
        # correctness of the measured result
        if not (exact, summary) == (base_exact, base_summary):
            raise AssertionError(name)
        if not len({p[0] for p in exact}) == len(exact) == len({p[1] for p in exact}):
            raise AssertionError(name)
        if not set(exact) <= set(pairs):
            raise AssertionError(name)
        independent = max_cardinality(pairs)
        if not len(exact) == independent:
            raise AssertionError((name, len(exact), independent))
        chosen = set(exact)
        comps = components(pairs)
        checked = 0
        for comp in comps:
            if 1 < len(comp) <= 9:
                if not sorted((p[0], p[1]) for p in comp if p in chosen) == brute_force(comp):
                    raise AssertionError((name, comp))
                checked += 1
        sizes = sorted((len(k) for k in comps), reverse=True)
        if not start.solve(pairs) == (exact, summary):
            raise AssertionError(name)
        t = interleaved({"greedy_r1": lambda: quality.greedy_one_to_one(pairs), "exact_r2_baseline": lambda: baseline.solve(pairs),
                         "exact_r2_hardened": lambda: start.solve(pairs),
                         "exact_hardened": lambda: hardened.solve(pairs)}, warmup, reps, "exact_r2_baseline")
        mem = {"greedy_r1": peak_memory(lambda: quality.greedy_one_to_one(pairs)),
               "exact_r2_baseline": peak_memory(lambda: baseline.solve(pairs)),
               "exact_r2_hardened": peak_memory(lambda: start.solve(pairs)), "exact_hardened": peak_memory(lambda: hardened.solve(pairs))}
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
            "exact_r2_hardened": {"selected_matches": len(exact), **t["exact_r2_hardened"]},
            "exact_hardened": {"selected_matches": len(exact), "total_iou": summary["total_iou"],
                               "total_centroid_distance_m": summary["total_centroid_distance_m"], **t["exact_hardened"]},
            "followup_code_identical_to_hardened_r2": same_code,
            "hardened_vs_r2_hardened": delta(t["exact_r2_hardened"], t["exact_hardened"]),
            "verification": {"hardened_result_equals_baseline_pairs_and_summary": True, "one_to_one": True,
                             "maximum_cardinality_confirmed_by_independent_matcher": independent,
                             "contested_components_confirmed_by_exhaustive_enumeration": checked,
                             "contested_components_too_large_to_enumerate": sum(1 for k in comps if len(k) > 9)},
            "hardened_vs_baseline": delta(t["exact_r2_baseline"], t["exact_hardened"]),
            "additional_matches_over_greedy": len(exact) - len(greedy)})
        d = results[-1]["hardened_vs_baseline"]
        print(f"[matching] {name}: baseline {t['exact_r2_baseline']['median_s'] * 1e3:.2f} ms → hardened R2 "
              f"{t['exact_r2_hardened']['median_s'] * 1e3:.2f} ms → follow-up "
              f"{t['exact_hardened']['median_s'] * 1e3:.2f} ms ({d['median_s']['change_percent']:+.1f} % on baseline), P95 "
              f"{d['p95_s']['change_percent']:+.1f} %, peak {d['peak_traced_bytes']['change_percent']:+.1f} %", flush=True)
    return results


def bench_load(n_rows, warmup, reps):
    """The assessor handing the selected pairs to DuckDB: one INSERT per row (baseline R2) against one bulk insert."""
    import duckdb
    from PE.twin.inventory import quality
    start = importlib.import_module("m4r2hbase.inventory.quality")
    same_code = Path(start.__file__).read_bytes() == Path(quality.__file__).read_bytes()
    rng = random.Random(8)  # nosec B311  # seeded generator of synthetic benchmark IoU / distance values for the DuckDB load, reproducible on purpose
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

    def mid():
        fresh()
        start.insert_rows(con, "m11", cols, m11)
    base()
    want = con.execute("SELECT * FROM m11 ORDER BY cid").fetchall()
    new()
    if not con.execute("SELECT * FROM m11 ORDER BY cid").fetchall() == want == sorted(m11):
        raise AssertionError("bulk insert (follow-up) left different table contents than the per-row baseline")
    mid()
    if not con.execute("SELECT * FROM m11 ORDER BY cid").fetchall() == want:
        raise AssertionError("bulk insert (hardened R2) left different table contents than the per-row baseline")
    # the bulk inserts take milliseconds, the per-row baseline a second: each is timed against its own scale
    t = interleaved({"per_row_insert_r2_baseline": base}, warmup, reps)
    t.update(interleaved({"bulk_insert_r2_hardened": mid, "bulk_insert_hardened": new}, warmup, reps))
    t["per_row_insert_r2_baseline"]["peak_traced_bytes"] = peak_memory(base)
    t["bulk_insert_r2_hardened"]["peak_traced_bytes"] = peak_memory(mid)
    t["bulk_insert_hardened"]["peak_traced_bytes"] = peak_memory(new)
    con.close()
    out = {"workload": "assessment_load", "rows": n_rows, "identical_table_contents": True,
           "description": f"{n_rows:,} selected pairs handed to DuckDB (table m11 of the assessment)", **t,
           "followup_code_identical_to_hardened_r2": same_code,
           "hardened_vs_r2_hardened": delta(t["bulk_insert_r2_hardened"], t["bulk_insert_hardened"]),
           "hardened_vs_baseline": delta(t["per_row_insert_r2_baseline"], t["bulk_insert_hardened"])}
    print(f"[load] {n_rows:,} rows: baseline {t['per_row_insert_r2_baseline']['median_s'] * 1e3:.1f} ms → hardened R2 "
          f"{t['bulk_insert_r2_hardened']['median_s'] * 1e3:.2f} ms → follow-up {t['bulk_insert_hardened']['median_s'] * 1e3:.2f} ms",
          flush=True)
    return out


# ------------------------------------------------------------------------------------------------
# OSM assembly
# ------------------------------------------------------------------------------------------------
def write_osm_fixture(path: Path, n_relations: int, seed: int) -> dict:
    """n_relations building multipolygon relations on a 60 m grid in the Nairobi test box, in the shapes the
    R2 tests cover: outer + hole (40 %), two outers + hole (20 %), outer + two holes (15 %), island in a hole
    (15 %), outer split over two ways + hole (10 %). All valid — the cost measured is that of checking them."""
    from PE.twin.tests import inventory_fixture as F
    rng = random.Random(seed)  # nosec B311  # seeded generator of synthetic benchmark OSM relation shapes (seed 7 from bench_osm), reproducible on purpose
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
    times, assembly, assembly_cpu, last = [], [], [], None
    inner, spent = ingest._assemble_relations, [0.0, 0.0]

    def timed_assembly(con, *args):          # the relation-assembly step alone (where every check lives)
        t0, c0 = time.perf_counter(), time.process_time()
        inner(con, *args)
        spent[:] = [time.perf_counter() - t0, time.process_time() - c0]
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
            assembly_cpu.append(spent[1])
        asm = res["relation_assembly"]
        last = {"status_counts": asm["status_counts"], "reconciliation": res["reconciliation"]["status"],
                "area_conservation": asm.get("area_conservation"), "post_normalisation": asm.get("post_normalisation"),
                "geometry_sha256": con.execute("SELECT sha256(string_agg(hex(ST_AsWKB(geom)), ',' ORDER BY relation_id)) "
                                               "FROM osm_relation WHERE geom IS NOT NULL").fetchone()[0],
                # every column of the diagnostics table (to the last bit): equal from run to run?
                "relation_rows_sha256": con.execute(
                    "SELECT sha256(string_agg(o::VARCHAR, '|' ORDER BY relation_id)) FROM "
                    "(SELECT * EXCLUDE (geom) FROM osm_relation) o").fetchone()[0],
                "staging_sha256": con.execute("SELECT sha256(string_agg(footprint_id || coalesce(pre_reason, '') || "
                                              "coalesce(hex(ST_AsWKB(g0)), '') || coalesce(source_members, ''), ',' ORDER BY footprint_id)) "
                                              "FROM stg").fetchone()[0]}
        con.close()
    shutil.rmtree(tmp, ignore_errors=True)
    print(json.dumps({"variant": variant, "module": ingest.__file__, "times_s": times, "assembly_times_s": assembly,
                      "assembly_cpu_s": assembly_cpu, "peak_rss_kb": peak_rss_kb(), **last}))


def peak_rss_kb() -> int:
    """Peak resident memory of THIS program: VmHWM (reset by exec). ru_maxrss survives exec — a subprocess started
    by a parent that once held 236 MB reports 236 MB whatever it does itself."""
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    except OSError:
        pass
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def bench_osm(n_relations, warmup, reps, n_blocks, tmp: Path, base_root: Path, variants=("r1", "r2", "r2h", "hardened"),
              memory_runs: int = 5):
    pbf = tmp / f"bench-{n_relations}.osm.pbf"
    fixture = write_osm_fixture(pbf, n_relations, 7)
    out = {"fixture": fixture,
           "variants": {"r1": "twin/inventory at " + R1_BASELINE, "r2": "twin/inventory at " + R2_BASELINE + " (baseline R2)",
                        "r2h": "twin/inventory at " + R2_HARDENED + " (hardened R2, the start of the follow-up)",
                        "hardened": "the working tree (the follow-up)"},
           "note": f"ingest.stage_osm end to end (PBF reads, way and relation staging, assembly, reconciliation) and its "
                   f"relation-assembly step alone. {n_blocks} alternating blocks per variant, each block a fresh subprocess "
                   f"with its own {warmup} warm-up runs; the order of the variants rotates from block to block"}
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(base_root), os.environ.get("PYTHONPATH", "")]))
    per_block = math.ceil(reps / n_blocks)
    blocks: dict = {v: [] for v in variants}
    for b in range(n_blocks):
        for variant in variants[b % len(variants):] + variants[:b % len(variants)]:
            res = subprocess.run([sys.executable, __file__, "--osm-worker", variant, "--pbf", str(pbf), "--warmup", str(warmup),  # nosec B603  # this interpreter re-runs this file; variant is one of the literal tuples passed by main, pbf the fixture written above, the rest ints
                                  "--reps", str(per_block)], check=True, capture_output=True, text=True, env=env)
            blocks[variant].append(json.loads(res.stdout.strip().splitlines()[-1]))
    single: dict = {v: [] for v in variants}        # peak memory of ONE run of the stage in a process of its own
    for b in range(memory_runs):
        for variant in variants[b % len(variants):] + variants[:b % len(variants)]:
            res = subprocess.run([sys.executable, __file__, "--osm-worker", variant, "--pbf", str(pbf), "--warmup", "0",  # nosec B603  # this interpreter re-runs this file; variant is one of the literal tuples passed by main, pbf the fixture written above
                                  "--reps", "1"], check=True, capture_output=True, text=True, env=env)
            single[variant].append(json.loads(res.stdout.strip().splitlines()[-1])["peak_rss_kb"])
    for variant, bl in blocks.items():
        t = [x for b in bl for x in b["times_s"]]
        a = [x for b in bl for x in b["assembly_times_s"]]
        c = [x for b in bl for x in b.get("assembly_cpu_s", [])]
        if not all(b["geometry_sha256"] == bl[0]["geometry_sha256"] and b["status_counts"] == bl[0]["status_counts"] for b in bl):
            raise AssertionError(f"{variant}: built geometry / status counts differ between blocks")
        out[variant] = {"variant": variant, "module": bl[0]["module"], "repetitions": len(t), "warmup_per_block": warmup,
                        "blocks": n_blocks, "median_s": nearest_rank(t, 0.5), "p95_s": nearest_rank(t, 0.95), "min_s": min(t),
                        "max_s": max(t), "assembly_median_s": nearest_rank(a, 0.5), "assembly_p95_s": nearest_rank(a, 0.95),
                        "assembly_min_s": min(a), "assembly_cpu_median_s": nearest_rank(c, 0.5), "assembly_cpu_min_s": min(c),
                        "peak_rss_kb": nearest_rank(single[variant], 0.5), "peak_rss_single_run_kb": single[variant],
                        "peak_rss_single_run_max_kb": max(single[variant]),
                        "peak_rss_after_block_of_runs_kb": [b["peak_rss_kb"] for b in bl],
                        "relation_rows_identical_in_every_block": len({b["relation_rows_sha256"] for b in bl}) == 1,
                        **{k: bl[0][k] for k in ("status_counts", "reconciliation", "area_conservation", "post_normalisation",
                                                 "geometry_sha256", "staging_sha256")}}
        print(f"[osm {n_relations}] {variant}: stage median {out[variant]['median_s'] * 1e3:.1f} ms  p95 {out[variant]['p95_s'] * 1e3:.1f} ms; "
              f"assembly median {out[variant]['assembly_median_s'] * 1e3:.1f} ms  p95 {out[variant]['assembly_p95_s'] * 1e3:.1f} ms  "
              f"cpu {out[variant]['assembly_cpu_median_s'] * 1e3:.1f} ms; "
              f"peak RSS {out[variant]['peak_rss_kb'] / 1024:.0f} MB  {out[variant]['status_counts']}", flush=True)
    keys = ("median_s", "p95_s", "assembly_median_s", "assembly_p95_s", "peak_rss_kb")
    out["hardened_vs_baseline"] = delta(out["r2"], out["hardened"], keys)
    out["hardened_vs_r2_hardened"] = delta(out["r2h"], out["hardened"], keys)
    out["r2_hardened_vs_baseline"] = delta(out["r2"], out["r2h"], keys)
    if "r1" in variants:
        out["r2_vs_r1"] = delta(out["r1"], out["r2"], keys)
    out["identical_built_geometry"] = len({out[v]["geometry_sha256"] for v in variants}) == 1
    out["identical_staging_rows_r2_and_hardened"] = len({out[v]["staging_sha256"] for v in ("r2", "r2h", "hardened")}) == 1
    for name, ref in (("hardened_vs_baseline", "r2"), ("hardened_vs_r2_hardened", "r2h")):
        out[name]["assembly_median_change_us_per_relation"] = \
            (out["hardened"]["assembly_median_s"] - out[ref]["assembly_median_s"]) * 1e6 / n_relations
        out[name]["assembly_cpu_median_change_percent"] = \
            (out["hardened"]["assembly_cpu_median_s"] / out[ref]["assembly_cpu_median_s"] - 1) * 100
    return out


def environment():
    import duckdb
    cpu = next((line.split(":", 1)[1].strip() for line in open("/proc/cpuinfo") if line.startswith("model name")), None) \
        if os.path.exists("/proc/cpuinfo") else None
    git_exe = _exe("git")
    git = lambda *a: subprocess.run([git_exe, "-C", str(REPO), *a], capture_output=True, text=True).stdout.strip()   # noqa: E731  # nosec B603  # git resolved by _exe; REPO is this file's repository, a is ("rev-parse", "HEAD") / ("status", "--short") below
    return {"measured_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "python": platform.python_version(),
            "platform": platform.platform(), "cpu": cpu, "logical_cpus": os.cpu_count(), "duckdb": duckdb.__version__,
            "git_head": git("rev-parse", "HEAD"), "baseline_r2_commit": R2_BASELINE, "baseline_r1_commit": R1_BASELINE,
            "hardened_r2_commit": R2_HARDENED, "load_average_at_start": list(os.getloadavg()),
            "working_tree": "follow-up (key 'hardened') = git_head + the uncommitted changes listed in working_tree_changes",
            "working_tree_changes": git("status", "--short").splitlines()}


def _pct(d: dict) -> str:
    return f"{d['change_percent']:+.1f} % ({d['ratio']:.2f}×)"


def _worse(d: dict) -> list[str]:
    return [k for k, v in d.items() if isinstance(v, dict) and "not_worse" in v and not v["not_worse"]]


def verdicts(matching, load, osm_runs) -> dict:
    """Every measure (median, P95, peak memory) in which the follow-up is above a reference, by reference. Where the
    follow-up's code is byte-identical to hardened R2 the difference is listed apart: it can only be noise."""
    base, start, noise = [], [], []
    for r in matching:
        base += [f"matching {r['workload']}: {k}" for k in _worse(r["hardened_vs_baseline"])]
        (noise if r["followup_code_identical_to_hardened_r2"] else start).extend(
            f"matching {r['workload']}: {k}" for k in _worse(r["hardened_vs_r2_hardened"]))
    if load:
        base += [f"assessment_load: {k}" for k in _worse(load["hardened_vs_baseline"])]
        (noise if load["followup_code_identical_to_hardened_r2"] else start).extend(
            f"assessment_load: {k}" for k in _worse(load["hardened_vs_r2_hardened"]))
    for o in osm_runs:
        n = o["fixture"]["relations"]
        base += [f"osm {n:,} relations: {k}" for k in _worse(o["hardened_vs_baseline"])]
        start += [f"osm {n:,} relations: {k}" for k in _worse(o["hardened_vs_r2_hardened"])]
    return {"worse_than_baseline_r2": base, "worse_than_hardened_r2": start,
            "above_hardened_r2_with_byte_identical_code_ie_noise": noise}


def markdown(env, matching, load, osm_runs, verdict, args) -> str:
    md = ["# M4 R2 benchmark — baseline R2, hardened R2 and the follow-up", "",
          f"Measured {env['measured_utc']} on {env['cpu']} ({env['logical_cpus']} logical CPUs), {env['platform']}, "
          f"Python {env['python']}, DuckDB {env['duckdb']}. **Baseline R2** = `twin/inventory` at commit "
          f"`{env['baseline_r2_commit'][:7]}` (before the hardening); **hardened R2** = commit `{env['hardened_r2_commit'][:7]}` "
          f"(where the follow-up started); both read from git. **Follow-up** = commit `{env['git_head'][:7]}` + the uncommitted "
          "follow-up changes. Same machine, same session, same seeded synthetic inputs (the same objects), "
          f"{args.warmup} warm-up runs and {args.reps} measured repetitions of each, interleaved "
          "(`dev/bench/m4_r2_bench.py`). P95 is nearest-rank. A negative change is an improvement.", "",
          f"Load average of the machine (1 / 5 / 15 min) when the measurement started: "
          f"{' / '.join(f'{x:.1f}' for x in env['load_average_at_start'])}; when it ended: "
          f"{' / '.join(f'{x:.1f}' for x in env['load_average_at_end'])}. The machine is shared: on a loaded machine wall-clock "
          "medians and above all P95s move by tens of per cent between identical runs — the rows marked *identical code* "
          "below show by how much in this very session.", "",
          "## OSM multipolygon assembly — `ingest.stage_osm`", "",
          "Written PBFs of valid multipolygon relations (shapes of the R2 tests; the cost measured is that of checking them). "
          f"{osm_runs[0]['hardened']['repetitions'] if osm_runs else 0} measured repetitions per variant in "
          f"{args.osm_blocks} alternating blocks, each a fresh subprocess with its own warm-up; DuckDB with 2 threads. "
          "*Assembly* is the relation-assembly step alone (every check lives there); *CPU* is its process CPU time over all "
          "threads; *peak RSS* is the high-water mark (VmHWM) of a fresh subprocess that runs the stage once — median "
          f"(and maximum) of {args.osm_memory_runs} such subprocesses.", "",
          "| relations | variant | assembly median ms | assembly P95 ms | assembly min ms | assembly CPU median ms | "
          "stage median ms | stage P95 ms | peak RSS MB: median (max) | relations built |", "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for o in osm_runs:
        for v in ("r1", "r2", "r2h", "hardened"):
            if v not in o:
                continue
            x = o[v]
            md.append(f"| {o['fixture']['relations']:,} | {LABELS[v]} | {x['assembly_median_s'] * 1e3:.1f} | {x['assembly_p95_s'] * 1e3:.1f} | "
                      f"{x['assembly_min_s'] * 1e3:.1f} | {x['assembly_cpu_median_s'] * 1e3:.1f} | {x['median_s'] * 1e3:.1f} | "
                      f"{x['p95_s'] * 1e3:.1f} | {x['peak_rss_kb'] / 1024:.1f} ({x['peak_rss_single_run_max_kb'] / 1024:.1f}) | "
                      f"{x['status_counts'].get('built', 0):,} |")
    for title, key, ref in (("Follow-up against baseline R2 (the pre-hardening code)", "hardened_vs_baseline", "r2"),
                            ("Follow-up against hardened R2 (the start of this pass)", "hardened_vs_r2_hardened", "r2h")):
        md += ["", f"{title}:", "",
               "| relations | assembly median | assembly P95 | assembly CPU median | µs per relation (median) | stage median | "
               "stage P95 | peak RSS |", "|---:|---:|---:|---:|---:|---:|---:|---:|"]
        for o in osm_runs:
            d = o[key]
            md.append(f"| {o['fixture']['relations']:,} | {_pct(d['assembly_median_s'])} | {_pct(d['assembly_p95_s'])} | "
                      f"{d['assembly_cpu_median_change_percent']:+.1f} % | {d['assembly_median_change_us_per_relation']:+.1f} | "
                      f"{_pct(d['median_s'])} | {_pct(d['p95_s'])} | {_pct(d['peak_rss_kb'])} |")
    if osm_runs:
        post = osm_runs[0]["hardened"]["post_normalisation"]
        md += ["", "Built geometry byte-identical in every variant of every size: "
               f"{all(o['identical_built_geometry'] for o in osm_runs)}; staging rows (reason, geometry, members) identical in baseline R2, "
               f"hardened R2 and the follow-up: {all(o['identical_staging_rows_r2_and_hardened'] for o in osm_runs)}. Every column of the "
               "`osm_relation` diagnostics identical in every block (run to run) — hardened R2: "
               f"{all(o['r2h']['relation_rows_identical_in_every_block'] for o in osm_runs)}; follow-up: "
               f"{all(o['hardened']['relation_rows_identical_in_every_block'] for o in osm_runs)}. On the smallest extract the follow-up "
               f"normalised and checked {post['relations_assessed']:,} relations on the {post['coord_grid_deg']:g}° grid (topology preserved: "
               f"{post['topology_preserved']:,}; area conserved: {post['area_conserved']:,}; largest area residual "
               f"{post['max_abs_area_residual_m2_of_built_relations']:.3g} m², "
               f"{post['max_residual_as_fraction_of_tolerance_built_relations_against_member_rings']:.2%} of the tolerance)."]
    md += ["", "## Matching — `assignment.solve`", "",
           f"`assignment.py` of the follow-up is byte-identical to hardened R2: "
           f"{all(r['followup_code_identical_to_hardened_r2'] for r in matching)} — the two right-hand columns then measure the "
           "same code twice (*identical code*).", "",
           "| workload | eligible pairs | median ms: baseline R2 → hardened R2 → follow-up | follow-up vs baseline | P95 ms: baseline → "
           "hardened R2 → follow-up | follow-up vs baseline | peak MB (tracemalloc): baseline → follow-up | change | "
           "follow-up vs hardened R2: median / P95 / peak | identical result |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in matching:
        b, m, h, d, e = (r["exact_r2_baseline"], r["exact_r2_hardened"], r["exact_hardened"], r["hardened_vs_baseline"],
                         r["hardened_vs_r2_hardened"])
        md.append(f"| {r['workload']} | {r['graph']['eligible_edges']:,} | {b['median_s'] * 1e3:.2f} → {m['median_s'] * 1e3:.2f} → "
                  f"{h['median_s'] * 1e3:.2f} | {_pct(d['median_s'])} | {b['p95_s'] * 1e3:.2f} → {m['p95_s'] * 1e3:.2f} → {h['p95_s'] * 1e3:.2f} | "
                  f"{_pct(d['p95_s'])} | {b['peak_traced_bytes'] / 1e6:.2f} → {h['peak_traced_bytes'] / 1e6:.2f} | "
                  f"{_pct(d['peak_traced_bytes'])} | {e['median_s']['change_percent']:+.1f} % / {e['p95_s']['change_percent']:+.1f} % / "
                  f"{e['peak_traced_bytes']['change_percent']:+.1f} %"
                  f"{' (identical code)' if r['followup_code_identical_to_hardened_r2'] else ''} | yes |")
    md += ["", "The follow-up returns the same pairs and the same summary as baseline R2 and as hardened R2 on every workload "
           "(asserted). Every result was also verified: one-to-one, maximum cardinality against an independent augmenting-path "
           "matcher, and every contested component with ≤ 9 pairs against exhaustive enumeration of all four objectives.", "",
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
        b, m, h, d, e = (load["per_row_insert_r2_baseline"], load["bulk_insert_r2_hardened"], load["bulk_insert_hardened"],
                         load["hardened_vs_baseline"], load["hardened_vs_r2_hardened"])
        md += ["", "## Assessment — handing the selected pairs to DuckDB", "",
               f"{load['rows']:,} selected pairs into the assessment's table `m11`: one parameterised INSERT per row (baseline R2) "
               "against `quality.insert_rows` (one bulk insert; hardened R2 and follow-up); identical table contents (asserted). "
               f"`quality.py` of the follow-up is byte-identical to hardened R2: {load['followup_code_identical_to_hardened_r2']}.", "",
               "| workload | median ms: baseline R2 → hardened R2 → follow-up | follow-up vs baseline | P95 ms: baseline → hardened R2 → "
               "follow-up | follow-up vs baseline | peak MB (tracemalloc): baseline → follow-up | change | follow-up vs hardened R2: "
               "median / P95 / peak |", "|---|---:|---:|---:|---:|---:|---:|---:|",
               f"| assessment_load ({load['rows']:,} rows) | {b['median_s'] * 1e3:.1f} → {m['median_s'] * 1e3:.2f} → {h['median_s'] * 1e3:.2f} | "
               f"{_pct(d['median_s'])} | {b['p95_s'] * 1e3:.1f} → {m['p95_s'] * 1e3:.2f} → {h['p95_s'] * 1e3:.2f} | {_pct(d['p95_s'])} | "
               f"{b['peak_traced_bytes'] / 1e6:.3f} → {h['peak_traced_bytes'] / 1e6:.3f} | {_pct(d['peak_traced_bytes'])} | "
               f"{e['median_s']['change_percent']:+.1f} % / {e['p95_s']['change_percent']:+.1f} % / "
               f"{e['peak_traced_bytes']['change_percent']:+.1f} %"
               f"{' (identical code)' if load['followup_code_identical_to_hardened_r2'] else ''} |"]
    fmt = lambda xs: "**none**." if not xs else "**" + "; ".join(xs) + "**."   # noqa: E731
    md += ["", "## Verdict", "",
           "Measures (median time, P95 time, peak memory) in which the follow-up is above **baseline R2**: "
           + fmt(verdict["worse_than_baseline_r2"]), "",
           "Measures in which the follow-up is above **hardened R2** where the follow-up changed the code (OSM): "
           + fmt(verdict["worse_than_hardened_r2"]), "",
           "Measures in which the follow-up is above hardened R2 although the code is byte-identical — the size of the "
           "session's measurement noise, not a change: " + fmt(verdict["above_hardened_r2_with_byte_identical_code_ie_noise"]), ""]
    return "\n".join(md)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path)
    ap.add_argument("--warmup", type=int, default=3)
    ap.add_argument("--reps", type=int, default=20)
    ap.add_argument("--osm-sizes", default="400,2000,8000",
                    help="extract sizes in relations, comma-separated (400 = the small extract)")
    ap.add_argument("--osm-relations", type=int, default=2000, help="the size on which R1 is measured too")
    ap.add_argument("--osm-blocks", type=int, default=4)
    ap.add_argument("--osm-memory-runs", type=int, default=5, help="fresh single-run subprocesses per variant for peak memory")
    ap.add_argument("--load-rows", type=int, default=500)
    ap.add_argument("--skip-osm", action="store_true")
    ap.add_argument("--skip-load", action="store_true")
    ap.add_argument("--skip-matching", action="store_true", help="OSM only (the JSON then keeps no matching section)")
    ap.add_argument("--osm-worker", choices=("r1", "r2", "r2h", "hardened"))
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
        # the OSM stage first: its subprocesses are measured before this process has grown and warmed the machine
        osm_runs = [] if a.skip_osm else [
            bench_osm(int(n), a.warmup, a.reps, a.osm_blocks, Path(tmp), base_root,
                      ("r1", "r2", "r2h", "hardened") if int(n) == a.osm_relations else ("r2", "r2h", "hardened"),
                      a.osm_memory_runs)
            for n in a.osm_sizes.split(",") if n.strip()]
        matching = [] if a.skip_matching else bench_matching(a.warmup, a.reps)
        load = None if a.skip_load else bench_load(a.load_rows, a.warmup, a.reps)
    env["load_average_at_end"] = list(os.getloadavg())
    verdict = verdicts(matching, load, osm_runs)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "m4-r2-benchmark.json").write_text(json.dumps(
        {"environment": env, "method": {"warmup": a.warmup, "repetitions": a.reps, "osm_blocks": a.osm_blocks,
                                        "percentile": "nearest rank", "peak_memory": "tracemalloc peak of the call (matching, load); "
                                                                                     "median VmHWM of fresh single-run "
                                                                                     "subprocesses (osm)",
                                        "variants": {"baseline R2": R2_BASELINE, "hardened R2": R2_HARDENED,
                                                     "follow-up (keys: hardened)": "working tree"}},
         "osm_assembly": osm_runs, "matching": matching, "assessment_load": load, "verdict": verdict,
         "measurements_worse_than_baseline_r2": verdict["worse_than_baseline_r2"]}, indent=1) + "\n")
    (a.out / "m4-r2-benchmark.md").write_text(markdown(env, matching, load, osm_runs, verdict, a))
    print(f"written: {a.out}/m4-r2-benchmark.json, {a.out}/m4-r2-benchmark.md; verdict: {verdict}")


if __name__ == "__main__":
    main()
