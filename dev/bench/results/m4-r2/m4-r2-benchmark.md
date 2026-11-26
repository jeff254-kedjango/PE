# M4 R2 benchmark — reference matching and OSM assembly

Measured 2026-11-26T20:01:11Z on Intel(R) Core(TM) i7-8665U CPU @ 1.90GHz (8 logical CPUs), Linux-6.6.87.2-microsoft-standard-WSL2-x86_64-with-glibc2.35, Python 3.10.12, DuckDB 1.5.6; base commit `6fb9604` + the uncommitted R2 changes. Synthetic, seeded inputs (`dev/bench/m4_r2_bench.py`); both algorithms get the same input object.

## Matching: R1 greedy against R2 exact (maximum cardinality → total IoU → total distance → ids)

| workload | candidates | references | eligible pairs | components (contested) | largest component (pairs) | matches greedy → exact | greedy median / P95 ms | exact median / P95 ms | time ratio (median) | peak memory greedy → exact (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| small_sparse | 181 | 186 | 189 | 178 (10) | 3 | 178 → 179 | 0.39 / 0.52 | 0.84 / 1.18 | 2.2× | 0.04 → 0.10 |
| medium_sparse | 4,766 | 4,760 | 5,015 | 4,511 (380) | 3 | 4,511 → 4,635 | 15.34 / 19.69 | 35.15 / 42.69 | 2.3× | 0.72 → 2.33 |
| large_sparse | 95,214 | 95,161 | 100,179 | 90,196 (7,494) | 3 | 90,196 → 92,685 | 552.76 / 752.37 | 1335.33 / 1558.94 | 2.4× | 17.59 → 53.18 |
| dense_60x60 | 60 | 60 | 3,600 | 1 (1) | 3,600 | 60 → 60 | 12.72 / 33.39 | 118.80 / 167.21 | 9.3× | 0.52 → 1.85 |
| dense_150x150_half | 150 | 150 | 11,191 | 1 (1) | 11,191 | 149 → 150 | 30.07 / 47.29 | 1025.32 / 2329.72 | 34.1× | 1.61 → 6.90 |
| multi_component | 8,318 | 8,872 | 18,408 | 3,000 (2,388) | 25 | 6,560 → 6,786 | 73.96 / 188.41 | 370.83 / 665.98 | 5.0× | 2.65 → 7.89 |

3 warm-up + 20 measured repetitions per workload and algorithm; P95 is nearest-rank; peak memory is the tracemalloc peak of the call. Every exact result was verified: one-to-one, maximum cardinality against an independent augmenting-path matcher, and every contested component with ≤ 9 pairs against exhaustive enumeration of all four objectives.

## OSM multipolygon assembly: R1 against R2 (ring-overlap tests + area conservation)

`ingest.stage_osm` end to end on one PBF of 2,000 valid multipolygon relations (5,161 ways, 19,832 nodes; shapes {'outer_hole': 839, 'outer_two_holes': 275, 'two_outers_hole': 375, 'island_in_hole': 308, 'split_outer_hole': 203}).

| variant | whole stage median / P95 ms | assembly step median / P95 / min ms | peak RSS MB | relations built |
|---|---:|---:|---:|---:|
| R1 baseline | 825.8 / 1151.1 | 533.5 / 757.6 / 418.1 | 266 | 2,000 |
| R2 | 849.6 / 1089.9 | 597.4 / 797.9 / 506.7 | 266 | 2,000 |

Assembly step R2 / R1: median 1.12×, P95 1.05× (+31.9 µs per relation at the median). Whole stage R2 / R1: median 1.03×, P95 0.95× — the stage is dominated by reading the PBF, so its ratio mostly shows run-to-run noise. Peak RSS 1.00×. Built geometry identical in both: True. R2 maximum relative area residual of the built relations: 2.7789324010229137e-16 (tolerance 1e-09). 20 measured repetitions per variant, in two alternating blocks, each block a fresh subprocess with its own warm-up runs.
