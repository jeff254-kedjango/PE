# M4 R2 benchmark — baseline R2, hardened R2 and the follow-up (EARLIER RUN 1)

Earlier run 1 of 2, kept as a further sample cited in `twin/inventory/README.md`. Inventory code as in `m4-r2-benchmark.md` except the form of the slice predicate (`id % n` here, floor modulo there — the same slices for the positive ids of these extracts). *Peak RSS* here is the high-water mark after a block of 8 consecutive runs in one process (maximum of the blocks), which includes what the allocator keeps from run to run; the later runs measure one run of the stage in a fresh process.

Measured 2026-11-27T00:58:11Z on Intel(R) Core(TM) i7-8665U CPU @ 1.90GHz (8 logical CPUs), Linux-6.6.87.2-microsoft-standard-WSL2-x86_64-with-glibc2.35, Python 3.10.12, DuckDB 1.5.6. **Baseline R2** = `twin/inventory` at commit `4891bdc` (before the hardening); **hardened R2** = commit `e3e3ec0` (where the follow-up started); both read from git. **Follow-up** = commit `e3e3ec0` + the uncommitted follow-up changes. Same machine, same session, same seeded synthetic inputs (the same objects), 3 warm-up runs and 20 measured repetitions of each, interleaved (`dev/bench/m4_r2_bench.py`). P95 is nearest-rank. A negative change is an improvement.

Load average of the machine (1 / 5 / 15 min) when the measurement started: 2.3 / 5.8 / 8.8; when it ended: 1.6 / 4.9 / 7.7. The machine is shared: on a loaded machine wall-clock medians and above all P95s move by tens of per cent between identical runs — the rows marked *identical code* below show by how much in this very session.

## OSM multipolygon assembly — `ingest.stage_osm`

Written PBFs of valid multipolygon relations (shapes of the R2 tests; the cost measured is that of checking them). 20 measured repetitions per variant in 4 alternating blocks, each a fresh subprocess with its own warm-up; DuckDB with 2 threads. *Assembly* is the relation-assembly step alone (every check lives there); *CPU* is its process CPU time over all threads; *peak RSS* is the subprocess's own high-water mark (VmHWM).

| relations | variant | assembly median ms | assembly P95 ms | assembly min ms | assembly CPU median ms | stage median ms | stage P95 ms | peak RSS MB | relations built |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | baseline R2 | 112.3 | 138.0 | 81.1 | 141.8 | 215.5 | 258.0 | 121.9 | 400 |
| 400 | hardened R2 | 137.2 | 176.7 | 90.8 | 171.6 | 252.3 | 316.0 | 124.1 | 400 |
| 400 | follow-up | 109.5 | 131.2 | 97.4 | 159.9 | 188.0 | 233.5 | 120.2 | 400 |
| 2,000 | R1 | 387.4 | 493.5 | 298.8 | 489.2 | 588.9 | 775.5 | 144.5 | 2,000 |
| 2,000 | baseline R2 | 413.9 | 541.8 | 355.1 | 508.9 | 615.6 | 790.7 | 153.4 | 2,000 |
| 2,000 | hardened R2 | 375.1 | 430.2 | 292.1 | 448.7 | 602.2 | 675.9 | 162.1 | 2,000 |
| 2,000 | follow-up | 297.4 | 374.1 | 235.1 | 481.0 | 476.3 | 607.7 | 161.0 | 2,000 |
| 8,000 | baseline R2 | 1953.3 | 2224.3 | 1798.1 | 2229.1 | 2368.1 | 2766.2 | 205.4 | 6,162 |
| 8,000 | hardened R2 | 796.2 | 1120.9 | 685.2 | 940.5 | 1202.6 | 1636.5 | 231.8 | 6,162 |
| 8,000 | follow-up | 663.4 | 935.8 | 508.2 | 1139.9 | 1074.6 | 1440.6 | 235.1 | 6,162 |

Follow-up against baseline R2 (the pre-hardening code):

| relations | assembly median | assembly P95 | assembly CPU median | µs per relation (median) | stage median | stage P95 | peak RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | -2.5 % (0.98×) | -4.9 % (0.95×) | +12.8 % | -6.9 | -12.8 % (0.87×) | -9.5 % (0.91×) | -1.4 % (0.99×) |
| 2,000 | -28.1 % (0.72×) | -31.0 % (0.69×) | -5.5 % | -58.2 | -22.6 % (0.77×) | -23.2 % (0.77×) | +5.0 % (1.05×) |
| 8,000 | -66.0 % (0.34×) | -57.9 % (0.42×) | -48.9 % | -161.2 | -54.6 % (0.45×) | -47.9 % (0.52×) | +14.5 % (1.14×) |

Follow-up against hardened R2 (the start of this pass):

| relations | assembly median | assembly P95 | assembly CPU median | µs per relation (median) | stage median | stage P95 | peak RSS |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 400 | -20.2 % (0.80×) | -25.7 % (0.74×) | -6.8 % | -69.2 | -25.5 % (0.75×) | -26.1 % (0.74×) | -3.1 % (0.97×) |
| 2,000 | -20.7 % (0.79×) | -13.0 % (0.87×) | +7.2 % | -38.8 | -20.9 % (0.79×) | -10.1 % (0.90×) | -0.7 % (0.99×) |
| 8,000 | -16.7 % (0.83×) | -16.5 % (0.83×) | +21.2 % | -16.6 | -10.6 % (0.89×) | -12.0 % (0.88×) | +1.4 % (1.01×) |

Built geometry byte-identical in every variant of every size: True; staging rows (reason, geometry, members) identical in baseline R2, hardened R2 and the follow-up: True. Every column of the `osm_relation` diagnostics identical in every block (run to run) — hardened R2: False; follow-up: True. On the smallest extract the follow-up normalised and checked 400 relations on the 1e-07° grid (topology preserved: 400; area conserved: 400; largest area residual 7.54e-08 m², 0.03% of the tolerance).

## Matching — `assignment.solve`

`assignment.py` of the follow-up is byte-identical to hardened R2: True — the two right-hand columns then measure the same code twice (*identical code*).

| workload | eligible pairs | median ms: baseline R2 → hardened R2 → follow-up | follow-up vs baseline | P95 ms: baseline → hardened R2 → follow-up | follow-up vs baseline | peak MB (tracemalloc): baseline → follow-up | change | follow-up vs hardened R2: median / P95 / peak | identical result |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| small_sparse | 189 | 0.65 → 0.48 → 0.47 | -28.5 % (0.71×) | 0.72 → 0.54 → 0.56 | -22.3 % (0.78×) | 0.10 → 0.03 | -70.7 % (0.29×) | -3.1 % / +3.0 % / +0.0 % (identical code) | yes |
| medium_sparse | 5,015 | 27.35 → 20.33 → 19.74 | -27.8 % (0.72×) | 37.44 → 24.48 → 24.90 | -33.5 % (0.67×) | 2.33 → 0.61 | -73.7 % (0.26×) | -2.9 % / +1.7 % / +0.0 % (identical code) | yes |
| large_sparse | 100,179 | 1113.35 → 540.83 → 545.09 | -51.0 % (0.49×) | 1451.03 → 685.76 → 640.61 | -55.9 % (0.44×) | 53.18 → 16.80 | -68.4 % (0.32×) | +0.8 % / -6.6 % / +0.0 % (identical code) | yes |
| dense_60x60 | 3,600 | 56.18 → 15.52 → 16.75 | -70.2 % (0.30×) | 130.11 → 26.91 → 40.90 | -68.6 % (0.31×) | 1.85 → 1.14 | -38.2 % (0.62×) | +7.9 % / +52.0 % / +0.0 % (identical code) | yes |
| dense_150x150_half | 11,191 | 421.39 → 80.67 → 78.88 | -81.3 % (0.19×) | 560.70 → 100.07 → 113.98 | -79.7 % (0.20×) | 6.90 → 4.48 | -35.1 % (0.65×) | -2.2 % / +13.9 % / +0.0 % (identical code) | yes |
| multi_component | 18,408 | 210.32 → 144.18 → 144.75 | -31.2 % (0.69×) | 255.51 → 210.15 → 210.86 | -17.5 % (0.83×) | 7.89 → 2.76 | -65.0 % (0.35×) | +0.4 % / +0.3 % / +0.0 % (identical code) | yes |

The follow-up returns the same pairs and the same summary as baseline R2 and as hardened R2 on every workload (asserted). Every result was also verified: one-to-one, maximum cardinality against an independent augmenting-path matcher, and every contested component with ≤ 9 pairs against exhaustive enumeration of all four objectives.

Context — the graphs and the superseded R1 greedy function on the same inputs:

| workload | candidates | references | components (contested) | largest component (pairs) | matches greedy → exact | greedy median / P95 ms | greedy peak MB |
|---|---:|---:|---:|---:|---:|---:|---:|
| small_sparse | 181 | 186 | 178 (10) | 3 | 178 → 179 | 0.30 / 0.34 | 0.04 |
| medium_sparse | 4,766 | 4,760 | 4,511 (380) | 3 | 4,511 → 4,635 | 13.29 / 17.03 | 0.72 |
| large_sparse | 95,214 | 95,161 | 90,196 (7,494) | 3 | 90,196 → 92,685 | 455.78 / 547.50 | 17.59 |
| dense_60x60 | 60 | 60 | 1 (1) | 3,600 | 60 → 60 | 5.97 / 7.50 | 0.52 |
| dense_150x150_half | 150 | 150 | 1 (1) | 11,191 | 149 → 150 | 22.23 / 28.34 | 1.61 |
| multi_component | 8,318 | 8,872 | 3,000 (2,388) | 25 | 6,560 → 6,786 | 48.33 / 64.44 | 2.65 |

## Assessment — handing the selected pairs to DuckDB

500 selected pairs into the assessment's table `m11`: one parameterised INSERT per row (baseline R2) against `quality.insert_rows` (one bulk insert; hardened R2 and follow-up); identical table contents (asserted). `quality.py` of the follow-up is byte-identical to hardened R2: True.

| workload | median ms: baseline R2 → hardened R2 → follow-up | follow-up vs baseline | P95 ms: baseline → hardened R2 → follow-up | follow-up vs baseline | peak MB (tracemalloc): baseline → follow-up | change | follow-up vs hardened R2: median / P95 / peak |
|---|---:|---:|---:|---:|---:|---:|---:|
| assessment_load (500 rows) | 1011.9 → 5.76 → 5.77 | -99.4 % (0.01×) | 1385.6 → 6.40 → 7.80 | -99.4 % (0.01×) | 0.051 → 0.007 | -87.2 % (0.13×) | +0.1 % / +22.0 % / +0.0 % (identical code) |

## Verdict

Measures (median time, P95 time, peak memory) in which the follow-up is above **baseline R2**: **osm 2,000 relations: peak_rss_kb; osm 8,000 relations: peak_rss_kb**.

Measures in which the follow-up is above **hardened R2** where the follow-up changed the code (OSM): **osm 8,000 relations: peak_rss_kb**.

Measures in which the follow-up is above hardened R2 although the code is byte-identical — the size of the session's measurement noise, not a change: **matching small_sparse: p95_s; matching medium_sparse: p95_s; matching large_sparse: median_s; matching dense_60x60: median_s; matching dense_60x60: p95_s; matching dense_150x150_half: p95_s; matching multi_component: median_s; matching multi_component: p95_s; assessment_load: median_s; assessment_load: p95_s**.
