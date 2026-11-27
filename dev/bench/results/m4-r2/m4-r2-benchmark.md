# M4 R2 benchmark — baseline R2, hardened R2 and the follow-up

Measured 2026-11-27T01:40:00Z on Intel(R) Core(TM) i7-8665U CPU @ 1.90GHz (8 logical CPUs), Linux-6.6.87.2-microsoft-standard-WSL2-x86_64-with-glibc2.35, Python 3.10.12, DuckDB 1.5.6. **Baseline R2** = `twin/inventory` at commit `4891bdc` (before the hardening); **hardened R2** = commit `e3e3ec0` (where the follow-up started); both read from git. **Follow-up** = commit `e3e3ec0` + the uncommitted follow-up changes. Same machine, same session, same seeded synthetic inputs (the same objects), 3 warm-up runs and 20 measured repetitions of each, interleaved (`dev/bench/m4_r2_bench.py`). P95 is nearest-rank. A negative change is an improvement.

Load average of the machine (1 / 5 / 15 min) when the measurement started: 2.3 / 5.6 / 7.2; when it ended: 1.8 / 5.8 / 7.5. The machine is shared: on a loaded machine wall-clock medians and above all P95s move by tens of per cent between identical runs — the rows marked *identical code* below show by how much in this very session.

## OSM multipolygon assembly — `ingest.stage_osm`

Written PBFs of valid multipolygon relations (shapes of the R2 tests; the cost measured is that of checking them). 20 measured repetitions per variant in 4 alternating blocks, each a fresh subprocess with its own warm-up; DuckDB with 2 threads. *Assembly* is the relation-assembly step alone (every check lives there); *CPU* is its process CPU time over all threads; *peak RSS* is the high-water mark (VmHWM) of a fresh subprocess that runs the stage once — median (and maximum) of 5 such subprocesses.

| relations | variant | assembly median ms | assembly P95 ms | assembly min ms | assembly CPU median ms | stage median ms | stage P95 ms | peak RSS MB: median (max) | relations built |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | baseline R2 | 113.6 | 137.8 | 81.9 | 150.4 | 222.1 | 259.6 | 119.1 (119.4) | 400 |
| 400 | hardened R2 | 133.1 | 170.1 | 121.0 | 174.4 | 259.4 | 412.3 | 118.9 (121.3) | 400 |
| 400 | follow-up | 113.3 | 143.8 | 107.3 | 166.5 | 204.8 | 250.7 | 118.2 (119.3) | 400 |
| 2,000 | R1 | 336.8 | 596.8 | 293.0 | 417.9 | 544.3 | 813.1 | 135.2 (138.2) | 2,000 |
| 2,000 | baseline R2 | 391.1 | 450.4 | 347.6 | 490.2 | 585.7 | 701.4 | 141.5 (142.4) | 2,000 |
| 2,000 | hardened R2 | 330.0 | 406.6 | 265.0 | 397.2 | 512.5 | 690.4 | 147.0 (148.1) | 2,000 |
| 2,000 | follow-up | 262.0 | 361.6 | 220.8 | 431.4 | 439.1 | 532.9 | 147.1 (148.7) | 2,000 |
| 8,000 | baseline R2 | 1694.2 | 2225.6 | 1602.0 | 1942.7 | 2079.8 | 2633.3 | 176.9 (179.4) | 6,162 |
| 8,000 | hardened R2 | 705.1 | 922.8 | 667.4 | 834.4 | 1098.2 | 1305.0 | 195.1 (204.9) | 6,162 |
| 8,000 | follow-up | 576.9 | 632.8 | 513.9 | 990.4 | 956.7 | 1059.8 | 194.0 (199.0) | 6,162 |

Follow-up against baseline R2 (the pre-hardening code):

| relations | assembly median | assembly P95 | assembly CPU median | µs per relation (median) | stage median | stage P95 | peak RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | -0.3 % (1.00×) | +4.4 % (1.04×) | +10.7 % | -0.7 | -7.8 % (0.92×) | -3.4 % (0.97×) | -0.8 % (0.99×) |
| 2,000 | -33.0 % (0.67×) | -19.7 % (0.80×) | -12.0 % | -64.5 | -25.0 % (0.75×) | -24.0 % (0.76×) | +3.9 % (1.04×) |
| 8,000 | -65.9 % (0.34×) | -71.6 % (0.28×) | -49.0 % | -139.7 | -54.0 % (0.46×) | -59.8 % (0.40×) | +9.6 % (1.10×) |

Follow-up against hardened R2 (the start of this pass):

| relations | assembly median | assembly P95 | assembly CPU median | µs per relation (median) | stage median | stage P95 | peak RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | -14.9 % (0.85×) | -15.4 % (0.85×) | -4.5 % | -49.6 | -21.0 % (0.79×) | -39.2 % (0.61×) | -0.6 % (0.99×) |
| 2,000 | -20.6 % (0.79×) | -11.1 % (0.89×) | +8.6 % | -34.0 | -14.3 % (0.86×) | -22.8 % (0.77×) | +0.1 % (1.00×) |
| 8,000 | -18.2 % (0.82×) | -31.4 % (0.69×) | +18.7 % | -16.0 | -12.9 % (0.87×) | -18.8 % (0.81×) | -0.6 % (0.99×) |

Built geometry byte-identical in every variant of every size: True; staging rows (reason, geometry, members) identical in baseline R2, hardened R2 and the follow-up: True. Every column of the `osm_relation` diagnostics identical in every block (run to run) — hardened R2: False; follow-up: True. On the smallest extract the follow-up normalised and checked 400 relations on the 1e-07° grid (topology preserved: 400; area conserved: 400; largest area residual 7.54e-08 m², 0.03% of the tolerance).

## Matching — `assignment.solve`

`assignment.py` of the follow-up is byte-identical to hardened R2: True — the two right-hand columns then measure the same code twice (*identical code*).

| workload | eligible pairs | median ms: baseline R2 → hardened R2 → follow-up | follow-up vs baseline | P95 ms: baseline → hardened R2 → follow-up | follow-up vs baseline | peak MB (tracemalloc): baseline → follow-up | change | follow-up vs hardened R2: median / P95 / peak | identical result |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| small_sparse | 189 | 0.66 → 0.49 → 0.49 | -26.8 % (0.73×) | 0.85 → 0.58 → 0.59 | -30.8 % (0.69×) | 0.10 → 0.03 | -70.7 % (0.29×) | -0.1 % / +1.0 % / +0.0 % (identical code) | yes |
| medium_sparse | 5,015 | 26.64 → 19.80 → 20.11 | -24.5 % (0.75×) | 31.92 → 23.06 → 23.27 | -27.1 % (0.73×) | 2.33 → 0.61 | -73.7 % (0.26×) | +1.5 % / +0.9 % / +0.0 % (identical code) | yes |
| large_sparse | 100,179 | 1086.50 → 508.12 → 527.61 | -51.4 % (0.49×) | 1229.80 → 594.99 → 617.52 | -49.8 % (0.50×) | 53.18 → 16.80 | -68.4 % (0.32×) | +3.8 % / +3.8 % / +0.0 % (identical code) | yes |
| dense_60x60 | 3,600 | 61.90 → 17.01 → 16.37 | -73.5 % (0.26×) | 85.12 → 20.07 → 20.85 | -75.5 % (0.24×) | 1.85 → 1.14 | -38.2 % (0.62×) | -3.7 % / +3.9 % / +0.0 % (identical code) | yes |
| dense_150x150_half | 11,191 | 432.51 → 78.03 → 76.37 | -82.3 % (0.18×) | 530.67 → 103.76 → 101.24 | -80.9 % (0.19×) | 6.90 → 4.48 | -35.1 % (0.65×) | -2.1 % / -2.4 % / +0.0 % (identical code) | yes |
| multi_component | 18,408 | 192.73 → 138.68 → 136.03 | -29.4 % (0.71×) | 203.24 → 146.47 → 154.66 | -23.9 % (0.76×) | 7.89 → 2.76 | -65.0 % (0.35×) | -1.9 % / +5.6 % / +0.0 % (identical code) | yes |

The follow-up returns the same pairs and the same summary as baseline R2 and as hardened R2 on every workload (asserted). Every result was also verified: one-to-one, maximum cardinality against an independent augmenting-path matcher, and every contested component with ≤ 9 pairs against exhaustive enumeration of all four objectives.

Context — the graphs and the superseded R1 greedy function on the same inputs:

| workload | candidates | references | components (contested) | largest component (pairs) | matches greedy → exact | greedy median / P95 ms | greedy peak MB |
|---|---:|---:|---:|---:|---:|---:|---:|
| small_sparse | 181 | 186 | 178 (10) | 3 | 178 → 179 | 0.31 / 0.36 | 0.04 |
| medium_sparse | 4,766 | 4,760 | 4,511 (380) | 3 | 4,511 → 4,635 | 12.04 / 14.30 | 0.72 |
| large_sparse | 95,214 | 95,161 | 90,196 (7,494) | 3 | 90,196 → 92,685 | 405.82 / 519.82 | 17.59 |
| dense_60x60 | 60 | 60 | 1 (1) | 3,600 | 60 → 60 | 6.76 / 8.80 | 0.52 |
| dense_150x150_half | 150 | 150 | 1 (1) | 11,191 | 149 → 150 | 23.05 / 32.96 | 1.61 |
| multi_component | 8,318 | 8,872 | 3,000 (2,388) | 25 | 6,560 → 6,786 | 43.60 / 53.30 | 2.65 |

## Assessment — handing the selected pairs to DuckDB

500 selected pairs into the assessment's table `m11`: one parameterised INSERT per row (baseline R2) against `quality.insert_rows` (one bulk insert; hardened R2 and follow-up); identical table contents (asserted). `quality.py` of the follow-up is byte-identical to hardened R2: True.

| workload | median ms: baseline R2 → hardened R2 → follow-up | follow-up vs baseline | P95 ms: baseline → hardened R2 → follow-up | follow-up vs baseline | peak MB (tracemalloc): baseline → follow-up | change | follow-up vs hardened R2: median / P95 / peak |
|---|---:|---:|---:|---:|---:|---:|---:|
| assessment_load (500 rows) | 841.1 → 4.76 → 4.74 | -99.4 % (0.01×) | 948.8 → 5.33 → 5.22 | -99.5 % (0.01×) | 0.051 → 0.007 | -87.2 % (0.13×) | -0.4 % / -2.2 % / +0.0 % (identical code) |

## Verdict

Measures (median time, P95 time, peak memory) in which the follow-up is above **baseline R2**: **osm 400 relations: assembly_p95_s; osm 2,000 relations: peak_rss_kb; osm 8,000 relations: peak_rss_kb**.

Measures in which the follow-up is above **hardened R2** where the follow-up changed the code (OSM): **osm 2,000 relations: peak_rss_kb**.

Measures in which the follow-up is above hardened R2 although the code is byte-identical — the size of the session's measurement noise, not a change: **matching small_sparse: p95_s; matching medium_sparse: median_s; matching medium_sparse: p95_s; matching large_sparse: median_s; matching large_sparse: p95_s; matching dense_60x60: p95_s; matching multi_component: p95_s**.
