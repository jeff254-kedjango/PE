# M4 R2 benchmark — baseline R2, hardened R2 and the follow-up (EARLIER RUN 2)

Earlier run 2 of 2, kept as a further sample cited in `twin/inventory/README.md`. Inventory code as in `m4-r2-benchmark.md` except the form of the slice predicate (`id % n` here, floor modulo there — the same slices for the positive ids of these extracts); same benchmark script.

Measured 2026-11-27T01:14:00Z on Intel(R) Core(TM) i7-8665U CPU @ 1.90GHz (8 logical CPUs), Linux-6.6.87.2-microsoft-standard-WSL2-x86_64-with-glibc2.35, Python 3.10.12, DuckDB 1.5.6. **Baseline R2** = `twin/inventory` at commit `4891bdc` (before the hardening); **hardened R2** = commit `e3e3ec0` (where the follow-up started); both read from git. **Follow-up** = commit `e3e3ec0` + the uncommitted follow-up changes. Same machine, same session, same seeded synthetic inputs (the same objects), 3 warm-up runs and 20 measured repetitions of each, interleaved (`dev/bench/m4_r2_bench.py`). P95 is nearest-rank. A negative change is an improvement.

Load average of the machine (1 / 5 / 15 min) when the measurement started: 5.8 / 5.4 / 6.9; when it ended: 2.2 / 3.9 / 6.1. The machine is shared: on a loaded machine wall-clock medians and above all P95s move by tens of per cent between identical runs — the rows marked *identical code* below show by how much in this very session.

## OSM multipolygon assembly — `ingest.stage_osm`

Written PBFs of valid multipolygon relations (shapes of the R2 tests; the cost measured is that of checking them). 20 measured repetitions per variant in 4 alternating blocks, each a fresh subprocess with its own warm-up; DuckDB with 2 threads. *Assembly* is the relation-assembly step alone (every check lives there); *CPU* is its process CPU time over all threads; *peak RSS* is the high-water mark (VmHWM) of a fresh subprocess that runs the stage once — median (and maximum) of 5 such subprocesses.

| relations | variant | assembly median ms | assembly P95 ms | assembly min ms | assembly CPU median ms | stage median ms | stage P95 ms | peak RSS MB: median (max) | relations built |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | baseline R2 | 115.4 | 137.9 | 82.7 | 154.5 | 223.1 | 261.9 | 118.5 (120.2) | 400 |
| 400 | hardened R2 | 103.6 | 134.0 | 89.7 | 130.1 | 195.8 | 235.2 | 119.3 (121.8) | 400 |
| 400 | follow-up | 93.6 | 117.7 | 79.6 | 142.9 | 162.1 | 209.9 | 117.9 (118.4) | 400 |
| 2,000 | R1 | 370.7 | 429.8 | 277.1 | 478.5 | 564.9 | 671.3 | 133.2 (138.3) | 2,000 |
| 2,000 | baseline R2 | 431.5 | 487.0 | 322.0 | 551.6 | 640.7 | 735.4 | 141.8 (144.4) | 2,000 |
| 2,000 | hardened R2 | 321.9 | 422.5 | 263.7 | 393.4 | 527.1 | 642.6 | 145.5 (146.7) | 2,000 |
| 2,000 | follow-up | 277.9 | 338.5 | 243.9 | 460.7 | 455.7 | 538.4 | 145.9 (151.1) | 2,000 |
| 8,000 | baseline R2 | 1893.3 | 2131.8 | 1684.6 | 2171.1 | 2347.2 | 2544.2 | 177.1 (179.1) | 6,162 |
| 8,000 | hardened R2 | 773.1 | 972.1 | 676.7 | 927.5 | 1196.1 | 1391.5 | 192.3 (201.2) | 6,162 |
| 8,000 | follow-up | 604.7 | 787.1 | 512.4 | 1021.9 | 1003.3 | 1229.7 | 194.1 (196.8) | 6,162 |

Follow-up against baseline R2 (the pre-hardening code):

| relations | assembly median | assembly P95 | assembly CPU median | µs per relation (median) | stage median | stage P95 | peak RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | -18.9 % (0.81×) | -14.7 % (0.85×) | -7.5 % | -54.4 | -27.3 % (0.73×) | -19.9 % (0.80×) | -0.6 % (0.99×) |
| 2,000 | -35.6 % (0.64×) | -30.5 % (0.70×) | -16.5 % | -76.8 | -28.9 % (0.71×) | -26.8 % (0.73×) | +2.9 % (1.03×) |
| 8,000 | -68.1 % (0.32×) | -63.1 % (0.37×) | -52.9 % | -161.1 | -57.3 % (0.43×) | -51.7 % (0.48×) | +9.6 % (1.10×) |

Follow-up against hardened R2 (the start of this pass):

| relations | assembly median | assembly P95 | assembly CPU median | µs per relation (median) | stage median | stage P95 | peak RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | -9.6 % (0.90×) | -12.2 % (0.88×) | +9.8 % | -24.9 | -17.2 % (0.83×) | -10.7 % (0.89×) | -1.2 % (0.99×) |
| 2,000 | -13.7 % (0.86×) | -19.9 % (0.80×) | +17.1 % | -22.0 | -13.6 % (0.86×) | -16.2 % (0.84×) | +0.3 % (1.00×) |
| 8,000 | -21.8 % (0.78×) | -19.0 % (0.81×) | +10.2 % | -21.1 | -16.1 % (0.84×) | -11.6 % (0.88×) | +0.9 % (1.01×) |

Built geometry byte-identical in every variant of every size: True; staging rows (reason, geometry, members) identical in baseline R2, hardened R2 and the follow-up: True. Every column of the `osm_relation` diagnostics identical in every block (run to run) — hardened R2: False; follow-up: True. On the smallest extract the follow-up normalised and checked 400 relations on the 1e-07° grid (topology preserved: 400; area conserved: 400; largest area residual 7.54e-08 m², 0.03% of the tolerance).

## Matching — `assignment.solve`

`assignment.py` of the follow-up is byte-identical to hardened R2: True — the two right-hand columns then measure the same code twice (*identical code*).

| workload | eligible pairs | median ms: baseline R2 → hardened R2 → follow-up | follow-up vs baseline | P95 ms: baseline → hardened R2 → follow-up | follow-up vs baseline | peak MB (tracemalloc): baseline → follow-up | change | follow-up vs hardened R2: median / P95 / peak | identical result |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| small_sparse | 189 | 0.83 → 0.61 → 0.62 | -25.3 % (0.75×) | 1.84 → 1.74 → 1.73 | -6.0 % (0.94×) | 0.10 → 0.03 | -70.7 % (0.29×) | +1.2 % / -0.4 % / +0.0 % (identical code) | yes |
| medium_sparse | 5,015 | 36.50 → 30.24 → 24.55 | -32.7 % (0.67×) | 96.69 → 78.11 → 50.99 | -47.3 % (0.53×) | 2.33 → 0.61 | -73.7 % (0.26×) | -18.8 % / -34.7 % / +0.0 % (identical code) | yes |
| large_sparse | 100,179 | 1169.83 → 595.47 → 574.17 | -50.9 % (0.49×) | 1300.45 → 682.64 → 702.84 | -46.0 % (0.54×) | 53.18 → 16.80 | -68.4 % (0.32×) | -3.6 % / +3.0 % / +0.0 % (identical code) | yes |
| dense_60x60 | 3,600 | 61.91 → 16.94 → 17.77 | -71.3 % (0.29×) | 92.82 → 27.28 → 26.26 | -71.7 % (0.28×) | 1.85 → 1.14 | -38.2 % (0.62×) | +4.9 % / -3.7 % / +0.0 % (identical code) | yes |
| dense_150x150_half | 11,191 | 375.54 → 75.89 → 76.12 | -79.7 % (0.20×) | 992.68 → 204.01 → 177.40 | -82.1 % (0.18×) | 6.90 → 4.48 | -35.1 % (0.65×) | +0.3 % / -13.0 % / +0.0 % (identical code) | yes |
| multi_component | 18,408 | 454.38 → 336.58 → 348.76 | -23.2 % (0.77×) | 595.15 → 519.70 → 474.40 | -20.3 % (0.80×) | 7.89 → 2.76 | -65.0 % (0.35×) | +3.6 % / -8.7 % / +0.0 % (identical code) | yes |

The follow-up returns the same pairs and the same summary as baseline R2 and as hardened R2 on every workload (asserted). Every result was also verified: one-to-one, maximum cardinality against an independent augmenting-path matcher, and every contested component with ≤ 9 pairs against exhaustive enumeration of all four objectives.

Context — the graphs and the superseded R1 greedy function on the same inputs:

| workload | candidates | references | components (contested) | largest component (pairs) | matches greedy → exact | greedy median / P95 ms | greedy peak MB |
|---|---:|---:|---:|---:|---:|---:|---:|
| small_sparse | 181 | 186 | 178 (10) | 3 | 178 → 179 | 0.35 / 0.83 | 0.04 |
| medium_sparse | 4,766 | 4,760 | 4,511 (380) | 3 | 4,511 → 4,635 | 14.87 / 44.99 | 0.72 |
| large_sparse | 95,214 | 95,161 | 90,196 (7,494) | 3 | 90,196 → 92,685 | 458.54 / 651.20 | 17.59 |
| dense_60x60 | 60 | 60 | 1 (1) | 3,600 | 60 → 60 | 7.03 / 10.43 | 0.52 |
| dense_150x150_half | 150 | 150 | 1 (1) | 11,191 | 149 → 150 | 23.33 / 72.31 | 1.61 |
| multi_component | 8,318 | 8,872 | 3,000 (2,388) | 25 | 6,560 → 6,786 | 108.77 / 199.48 | 2.65 |

## Assessment — handing the selected pairs to DuckDB

500 selected pairs into the assessment's table `m11`: one parameterised INSERT per row (baseline R2) against `quality.insert_rows` (one bulk insert; hardened R2 and follow-up); identical table contents (asserted). `quality.py` of the follow-up is byte-identical to hardened R2: True.

| workload | median ms: baseline R2 → hardened R2 → follow-up | follow-up vs baseline | P95 ms: baseline → hardened R2 → follow-up | follow-up vs baseline | peak MB (tracemalloc): baseline → follow-up | change | follow-up vs hardened R2: median / P95 / peak |
|---|---:|---:|---:|---:|---:|---:|---:|
| assessment_load (500 rows) | 2462.3 → 10.89 → 9.44 | -99.6 % (0.00×) | 3054.8 → 24.91 → 22.99 | -99.2 % (0.01×) | 0.051 → 0.006 | -87.4 % (0.13×) | -13.2 % / -7.7 % / -1.1 % (identical code) |

## Verdict

Measures (median time, P95 time, peak memory) in which the follow-up is above **baseline R2**: **osm 2,000 relations: peak_rss_kb; osm 8,000 relations: peak_rss_kb**.

Measures in which the follow-up is above **hardened R2** where the follow-up changed the code (OSM): **osm 2,000 relations: peak_rss_kb; osm 8,000 relations: peak_rss_kb**.

Measures in which the follow-up is above hardened R2 although the code is byte-identical — the size of the session's measurement noise, not a change: **matching small_sparse: median_s; matching large_sparse: p95_s; matching dense_60x60: median_s; matching dense_150x150_half: median_s; matching multi_component: median_s**.
