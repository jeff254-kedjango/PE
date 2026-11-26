# M4 R2 benchmark — baseline R2 against the hardened R2

Measured 2026-11-26T22:34:21Z on Intel(R) Core(TM) i7-8665U CPU @ 1.90GHz (8 logical CPUs), Linux-6.6.87.2-microsoft-standard-WSL2-x86_64-with-glibc2.35, Python 3.10.12, DuckDB 1.5.6. **Baseline R2** = `twin/inventory` at commit `4891bdc`, read from git; **hardened** = commit `4891bdc` + the uncommitted hardening changes. Same machine, same process, same seeded synthetic inputs (the same objects), 3 warm-up runs and 20 measured repetitions of each, interleaved (`dev/bench/m4_r2_bench.py`). P95 is nearest-rank. A negative change is an improvement.

## Matching — `assignment.solve`, baseline R2 → hardened

| workload | eligible pairs | median ms | change | P95 ms | change | peak memory MB (tracemalloc) | change | identical result |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| small_sparse | 189 | 0.53 → 0.39 | -25.7 % (0.74×) | 0.64 → 0.47 | -26.0 % (0.74×) | 0.10 → 0.03 | -70.7 % (0.29×) | yes |
| medium_sparse | 5,015 | 31.53 → 23.01 | -27.0 % (0.73×) | 68.55 → 63.25 | -7.7 % (0.92×) | 2.33 → 0.61 | -73.7 % (0.26×) | yes |
| large_sparse | 100,179 | 1185.47 → 569.07 | -52.0 % (0.48×) | 1346.83 → 644.88 | -52.1 % (0.48×) | 53.18 → 16.80 | -68.4 % (0.32×) | yes |
| dense_60x60 | 3,600 | 50.04 → 13.44 | -73.1 % (0.27×) | 79.07 → 17.72 | -77.6 % (0.22×) | 1.85 → 1.14 | -38.2 % (0.62×) | yes |
| dense_150x150_half | 11,191 | 361.78 → 69.38 | -80.8 % (0.19×) | 408.21 → 85.80 | -79.0 % (0.21×) | 6.90 → 4.48 | -35.1 % (0.65×) | yes |
| multi_component | 18,408 | 200.82 → 148.39 | -26.1 % (0.74×) | 299.79 → 168.12 | -43.9 % (0.56×) | 7.89 → 2.76 | -65.0 % (0.35×) | yes |

The hardened solver returns the same pairs and the same summary as the baseline on every workload (asserted). Every result was also verified: one-to-one, maximum cardinality against an independent augmenting-path matcher, and every contested component with ≤ 9 pairs against exhaustive enumeration of all four objectives.

Context — the graphs and the superseded R1 greedy function on the same inputs:

| workload | candidates | references | components (contested) | largest component (pairs) | matches greedy → exact | greedy median / P95 ms | greedy peak MB |
|---|---:|---:|---:|---:|---:|---:|---:|
| small_sparse | 181 | 186 | 178 (10) | 3 | 178 → 179 | 0.26 / 0.29 | 0.04 |
| medium_sparse | 4,766 | 4,760 | 4,511 (380) | 3 | 4,511 → 4,635 | 15.98 / 23.66 | 0.72 |
| large_sparse | 95,214 | 95,161 | 90,196 (7,494) | 3 | 90,196 → 92,685 | 429.20 / 495.02 | 17.59 |
| dense_60x60 | 60 | 60 | 1 (1) | 3,600 | 60 → 60 | 5.02 / 6.25 | 0.52 |
| dense_150x150_half | 150 | 150 | 1 (1) | 11,191 | 149 → 150 | 20.36 / 23.64 | 1.61 |
| multi_component | 8,318 | 8,872 | 3,000 (2,388) | 25 | 6,560 → 6,786 | 51.69 / 60.99 | 2.65 |

## Assessment — handing the selected pairs to DuckDB, baseline R2 → hardened

500 selected pairs into the assessment's table `m11`: one parameterised INSERT per row (baseline R2) against `quality.insert_rows` (one bulk insert); identical table contents (asserted).

| workload | median ms | change | P95 ms | change | peak memory MB (tracemalloc) | change |
|---|---:|---:|---:|---:|---:|---:|
| assessment_load (500 rows) | 1087.3 → 6.29 | -99.4 % (0.01×) | 2239.0 → 14.68 | -99.3 % (0.01×) | 0.052 → 0.007 | -87.2 % (0.13×) |

## OSM multipolygon assembly — `ingest.stage_osm`, R1, baseline R2, hardened

One PBF of 2,000 valid multipolygon relations (5,161 ways, 19,832 nodes; shapes {'outer_hole': 839, 'outer_two_holes': 275, 'two_outers_hole': 375, 'island_in_hole': 308, 'split_outer_hole': 203}). 20 measured repetitions per variant in 4 alternating blocks, each a fresh subprocess with its own warm-up.

| variant | whole stage median / P95 ms | assembly step median / P95 / min ms | peak RSS MB | relations built |
|---|---:|---:|---:|---:|
| R1 | 619.0 / 792.9 | 392.4 / 452.9 / 317.7 | 236.4 | 2,000 |
| baseline R2 | 775.4 / 1058.0 | 515.0 / 598.8 / 383.7 | 236.4 | 2,000 |
| hardened | 551.5 / 912.4 | 351.0 / 521.7 / 294.6 | 236.4 | 2,000 |

Hardened against baseline R2 at 2,000 relations — assembly step: median -31.9 % (0.68×), P95 -12.9 % (0.87×) (-82.0 µs per relation at the median); whole stage: median -28.9 % (0.71×), P95 -13.8 % (0.86×); peak RSS +0.0 % (1.00×). Built geometry byte-identical in all three: True; staging rows (reason, geometry, members) identical between baseline R2 and hardened: True. The hardened run additionally normalised and checked 2,000 relations on the 1e-07° grid (topology preserved: 2,000; area conserved: 2,000; largest area residual 8.04e-08 m², 0.04% of the tolerance).

The same comparison on smaller and larger extracts (same shapes and seed; baseline R2 → hardened). The hardening removes a cost that grew with relations × ways (a nested-loop join) and adds one that is proportional to the relations (the normalisation check), so the balance depends on the size of the extract:

| relations | assembly step median ms | change | assembly step P95 ms | change | whole stage median ms | change | whole stage P95 ms | change | peak RSS MB | change |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | 139.6 → 156.4 | +12.0 % (1.12×) | 164.7 → 213.8 | +29.8 % (1.30×) | 264.9 → 292.6 | +10.4 % (1.10×) | 306.5 → 467.1 | +52.4 % (1.52×) | 236.4 → 236.4 | +0.0 % (1.00×) |
| 2,000 | 515.0 → 351.0 | -31.9 % (0.68×) | 598.8 → 521.7 | -12.9 % (0.87×) | 775.4 → 551.5 | -28.9 % (0.71×) | 1058.0 → 912.4 | -13.8 % (0.86×) | 236.4 → 236.4 | +0.0 % (1.00×) |
| 8,000 | 2282.3 → 923.4 | -59.5 % (0.40×) | 2952.0 → 1290.9 | -56.3 % (0.44×) | 2792.3 → 1400.2 | -49.9 % (0.50×) | 3507.4 → 1823.6 | -48.0 % (0.52×) | 236.4 → 236.4 | +0.0 % (1.00×) |

## Verdict

Measurements in which the hardened code is worse than baseline R2 in median time, P95 time or peak memory: **osm_stage at 400 relations: median_s, p95_s, assembly_median_s, assembly_p95_s**.
