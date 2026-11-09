# Benchmarks and capacity — Weespas, commerce, InSAR

1. **Kenya-wide launch readiness** (2026-11-05, baseline `82f980a`) — this report.
2. Appendix: the M3 authorization benchmark (`auth_bench.py`), kept as recorded.

Raw results are in `results/launch/` (one JSON per run; `summarize_launch.py` makes every table
below from them). Nothing here was measured outside one laptop: read §0 before any number.

---

## 0. Recommendation and what the evidence can and cannot show

**READY WITH CONDITIONS.** The code paths are secure under every failure and overload tried, and
fast at the premium targets on the measured hardware up to its capacity. The infrastructure that a
99.95 % nationwide launch needs does not exist yet. It is specified in §13, with the sizing that the
measurements support. Section 15 lists every acceptance criterion with its status.

What was measured, and where:

* **One laptop, everything on it.** An i7-8665U with 4 cores / 8 threads and a 15 W budget, under
  WSL2. It ran five services, two PostgreSQL clusters, Redis *and the load generator*, sharing the
  host with another benchmark campaign (serialized by a lock, §3).
  - Absolute capacity here is **35 requests/s of the realistic mix at the premium targets**
    (measured). That is half the modelled launch peak of 72 rps. This is a fact about this laptop,
    not about the code.
  - Production capacity is therefore derived from the measured **CPU cost per request** of each
    tier (§9), not from this machine's throughput.
* **No geographic measurement was possible.** Nothing is deployed, and no test agents exist in
  Kenyan networks. §10 isolates the network's share of the wait by **emulation** (`tc netem`) and
  says exactly what must be measured from Kenya before launch.
* **Availability (99.95 %/month) cannot be measured here.** §13 states the architecture it
  requires; §12 gives the measured recovery behaviour of each failure.

What changed in the code (§6–7), every item measured before and after:

| # | Change | Evidence (before → after) |
|---|---|---|
| 1 | RS256 signing key parsed once (`auth_service._rs256_signing_key`) | 46.6 → 1.2 ms per token signature; mints c16 12.5–13 → 41.5–50.9 rps, c64 130 dropped connections → 0 (3 rounds) |
| 2 | Analytics middleware: presence written ≤ 1/min, no post-commit re-read | `/auth/me` 8 → 6 statements, 3 → 2 pool checkouts, no commit (WAL flush) per page view; c16 37.5 → 50.6 rps, c64 31.2 → 47.4 rps |
| 3 | InSAR DuckDB routes run in the threadpool, not on the event loop | a 0.6 s query no longer stalls `/health` (test); viewport buildings c16 24.4 → 35.8 rps, at-date 28.2 → 44.8 rps |
| 4 | Authority pool in autocommit | 4 → 2 round trips per decision (PostgreSQL's own statement log); linearization point re-proved on this engine |
| 5 | Commerce SQL statements cacheable (GeoAlchemy2 disabled SQLAlchemy's cache) | byte-identical SQL; ~15 % of feed CPU was SQL compilation |
| 6 | Commerce / InSAR: one authority client per request thread | the shared pool's lock + per-request `select()` was the largest cost of the call under concurrency (profile); commerce authz wait at c16 166–323 → 55–77 ms |
| 7 | TCP liveness on every database pool; commerce connect timeout | a vanished database blocked queries > 45 s (~15 min) → error in 2–8 s |
| 8 | Startup schema work serialized (advisory lock) | 4 workers starting at once: 3 of 4 **died** in every trial → 0 |
| 9 | Admission control (bounded in-flight, fast 503) | at 72 rps (1.45× this host's saturation throughput), goodput 8.4 → 49.9 rps |
| 10 | Database-unreachable → 503 + Retry-After (not 500) | sign-in during an outage: 17 × 500 → 0 |

Defects 7 and 8 are production-reliability defects that the benchmark found; they were not
performance work. Both have checks that fail on `82f980a` and pass now.

**Security.** The decision is unchanged: one statement on the primary, no cache. **234
revocation probes** ran during normal load, overload (up to 10×) and every failure tried. Not one
revoked session was ever accepted, and no legitimate device was refused where that was recorded.
Every security, PostgreSQL, cross-service and browser test passes: 805 + 951 + 232 tests, E2E
71/71, browser 12/12 (§11).

---

## 1. Performance standards and how they are judged

Server-side time is measured inside each service (`pe_bench_timing.py`, §3). It runs from the
request reaching the application to the response start, so it excludes the client, the network
and the load generator.

| Class | Journeys | Target (server-side) |
|---|---|---|
| **Ordinary** authenticated API — held to the premium targets | everything below **except** the expensive classes — including the commerce feed and search | p50 ≤ 100 · p95 ≤ 200 · p99 ≤ 500 ms; unexpected 5xx < 0.1 % |
| Authorization decision (the authority endpoint itself) | `a_introspect` | p50 ≤ 25 · p95 ≤ 50 · p99 ≤ 100 ms |
| Password sign-in — bcrypt-12 is the security parameter | `w_login` | p95 ≤ 1000 ms |
| InSAR geospatial queries | `i_buildings`, `i_buildings_date`, `i_risk` | p95 ≤ 500 ms |
| InSAR AOI bundle (~0.8–1.1 MB, first visit) | `i_bundle` | p95 ≤ 300 ms |

The expensive classes are reported in every capacity table, beside the ordinary class; none is
dropped. A 503 from admission control (§7) is an intended refusal under overload, never under
target load. It is counted separately from unexpected 5xx, and no run that is claimed to meet a
target had any.

---

## 2. Architecture as built (request paths)

Established from the code and from statement traces on real PostgreSQL, not from documentation.

**Weespas' own routes** (`/api/v1/*`, e.g. `GET /auth/me`). The request passes through, in order:
1. uvicorn and CORS;
2. admission control (new);
3. `security_headers`, a BaseHTTPMiddleware;
4. the analytics `SessionMiddleware`: one `SELECT user_sessions` by cookie, on the request pool, in
   the threadpool, plus a presence write at most once a minute;
5. the route, which calls `get_current_user` → `session_authority.decide` on the **request pool**:
   `set_config(statement_timeout)`, then ONE `SELECT users LEFT JOIN auth_sessions` with the role
   rows, then `SET LOCAL statement_timeout TO DEFAULT`.

**Commerce and InSAR protected routes.**
1. An offline RS256 check with the public key.
2. One HTTP call to `POST /internal/auth/introspect` on the dedicated authority process
   (`PE.weespas.authority_app`) or the Weespas main app. It goes through a per-thread keep-alive
   client (connect 0.5 s, read 1.5 s), from FastAPI's threadpool, never the event loop.
3. On the authority:
   - the per-caller secret, JWT re-verification and audience binding;
   - a capacity limiter of 20 concurrent decisions per process;
   - `decide` on the **authority pool**: 20 fixed connections, autocommit, 1 s pool wait, 2 s
     connect, 1.5 s statement timeout, TCP liveness, and a hot standby refused at connect.
4. No cache, positive or negative: 401 when revoked, 503 when the decision cannot be taken.

**Redis** holds the OTP and login-rate counters and the SSE bus (Weespas), the trending cache and
the settlement denylist (commerce), and the per-account rate limiter (InSAR). It is not in any
authorization decision.

**Processes as shipped.**
- Every `dev/` launcher runs one uvicorn process with `--reload`.
- There is no worker count, no process manager, and no production HTTP stack: Weespas and commerce
  lack `uvloop`/`httptools`, while InSAR has them.
- FastAPI's threadpool is the default 40 threads per process.
- Database connections per process: up to 30 (request pool) + 20 (authority pool) = 50 per Weespas
  worker, and 30 per commerce worker, against PostgreSQL's default `max_connections` of 100.

**Deployment as documented (`deploy/`).**
- Reference nginx only: one TLS gateway, upstreams on loopback, no gzip, no upstream keep-alive
  (both added now, §7), and commerce not routed at all (the frontend calls `:8003` directly).
- No load balancer, no second instance, no database HA, no backup procedure.
- No metrics, tracing or error reporting: no Prometheus, OpenTelemetry or Sentry anywhere in the
  code.

**Which costs are inherent to authoritative revocation, and which are avoidable.** Inherent: one
PostgreSQL primary-key read per protected request, plus one internal HTTP round trip for commerce
and InSAR. Measured, the decision's PostgreSQL CPU is ~1 ms, and its round trips are 0.1 ms on
loopback (0.3–1 ms across hosts). Everything else in the ~10 ms of authority CPU per decision
measured on the main app was avoidable overhead: Python, the browser middleware stack, the pure-
Python HTTP stack, client pool locking and BEGIN/ROLLBACK round trips. §6 attributes it.

---

## 3. Method

**Harness.** `dev/bench/product_bench.py` succeeds `auth_bench.py`, which is kept for the M3
record below. It runs one throwaway stack per run, on private ports:
- Redis;
- PostgreSQL 14 "auth" (Weespas, the session authority) and PostgreSQL+PostGIS "app" (commerce),
  both with **fsync on and synchronous commit** — production durability, where commits cost a WAL
  flush (the M3 record ran fsync off);
- Weespas, commerce, InSAR, and optionally the dedicated authority process.

Every service runs behind `pe_bench_timing.py`, a benchmark-only ASGI wrapper (the same file for
every commit). It reports per request in a `Server-Timing` header:
- server-side time;
- database time and statement count;
- pool-checkout wait;
- time in calls to the authority;
- Redis time;
- threadpool use.

The harness also records:
- CPU per component from `/proc`, with reaped children included;
- memory (PSS) per component;
- peak PostgreSQL connections and **what active backends were waiting on**;
- transactions per request;
- a per-phase CPU-speed probe.

**Commits.** Each commit is run from a pristine `git archive` extract with this repository's venvs
and dev keys linked in; the shared repository and its worktrees are never modified.
- `5653671`: pre-M3, Redis markers.
- `fe38240`: M3.
- `82f980a`: M3 + bounded database operations, the baseline of this milestone.

This milestone's changes are measured as cumulative extracts of `82f980a` with one change added at
a time: `opt1-jwk` → `opt2-middleware` → `opt3-insar-threadpool` → `opt4-authority-autocommit` →
`opt5-commerce-sql-cache` → `final` (+ liveness, per-thread client, startup lock) → `final2`
(+ admission control and the 503 handler = this worktree).

**Fixtures.** Identical for every run, with deterministic seeds:
- 40 Weespas accounts × 3 signed-in devices = 120 device sessions, each with a commerce and an
  InSAR token minted from it.
- 10 sellers with one shop of 20 listings each.
- 1,200 background shops × 5 listings = 6,200 listings, created through commerce's own catalog
  code, placed around six towns: Nairobi 630 shops, Mombasa 156, Kisumu 138, Nakuru 120,
  Eldoret 117, Garissa 49.
- Every account saves 10 listings.
- InSAR on `demo.duckdb`: 5 AOIs (4 in Nairobi, 1 in Mombasa), 6,200 buildings, 148,800
  time-series rows.

**Load.** Python `httpx` (asyncio) on the **same host**.
- **Closed loop** for the journeys: each client sends its next request when the previous one
  answers; 2 s warm-up, 8 s measured; c1, c16, c64. The bcrypt-bound journeys run c1 and c16.
- **Open loop** for ramps and scenarios: Poisson arrivals from 2 processes. Latency counts from
  the *scheduled* send time, so there is no coordinated omission.
- Abuse limits keyed on the client IP are lifted, because one load generator stands in for
  thousands of users. Their Redis cost is still paid.

**Integrity.**
- Every run holds the host-wide benchmark locks, taken once per campaign with a blocking `flock` so
  campaigns queue fairly. One is `/tmp/pe-host-bench.lock`, which another campaign on this host
  was found to hold; the other is `/tmp/pe-bench-host.lock`.
- A phase starts only when processes outside the run use < 1.3 cores. It is re-run (up to 3 times)
  when they used > 1.5 cores during it.
- The host's floor with nothing else running is ~0.9–1.0 core: two editor/agent sessions, the
  VS Code server and kernel softirq.
- Every phase records a CPU-speed probe: a fixed loop, ~24 ms when the laptop is cool and up to
  60 ms when it throttles. Comparisons are read with it.
- Rounds of different commits are interleaved (A B C, A B C, …).
- Results that were disturbed are kept but **marked and excluded**: one round with my own
  experiments running, and a "2-worker" ramp that turned out to run one commerce worker (§12).
- Every multi-worker run verifies that all its workers survived startup.

**Reproduce.** From the repository root, with the venvs, PostgreSQL ≥ 14 + PostGIS and
redis-server:
```bash
weespas/.venv/bin/python dev/bench/product_bench.py --plan journeys --out j.json            # all journeys, c1/16/64
weespas/.venv/bin/python dev/bench/product_bench.py --plan ramp --ramp 25,50,75 --fast-http \
   --workers-weespas 2 --workers-commerce 2 --workers-insar 2 --authority dedicated --authority-workers 2 --out r.json
weespas/.venv/bin/python dev/bench/product_bench.py --plan scenario --probes \
   --scenario launch=72:120,double=144:120,burst5x=360:30 <same topology> --out s.json
weespas/.venv/bin/python dev/bench/product_bench.py --plan outage --probes --outage-rate 35 <same topology> --out o.json
weespas/.venv/bin/python dev/bench/product_bench.py --tree <git archive of a commit> ...   # historical
unshare -rn weespas/.venv/bin/python dev/bench/network_emulation.py --out net.json         # §10
weespas/.venv/bin/python dev/bench/summarize_launch.py journeys --prefix full- --trees 82f980a,final2
```
`--fast-http` needs `BENCH_FAST_HTTP_OVERLAY`, a directory with `uvloop` and `httptools`, so that
no venv is modified. Profiles (§6): `--profile <service>` with `BENCH_PY_SPY=<py-spy>`.

---

## 4. Historical comparison — `5653671` vs `fe38240` vs `82f980a`

Newly reproduced here, not copied from the M3 record (appendix), which ran fsync off and three
probes only. Pristine `git archive` trees; identical harness, fixtures and topology (one process
per service, the authority in the Weespas main app, as `dev/` runs them); fsync on; 3 rounds,
interleaved. `w_me` runs last so that `5653671`'s known collapse at c64 cannot poison the phases
after it. Each cell: rps median (min–max of 3) · server p50 / p95 / p99 ms · authz p50.

| journey | c | 5653671 rps (min–max) · server p50/p95/p99 · authz p50 | fe38240 rps (min–max) · server p50/p95/p99 · authz p50 | 82f980a rps (min–max) · server p50/p95/p99 · authz p50 |
|---|---|---|---|---|
| c_feed | 1 | 23.6 (19.1–26.1) · 32.8/80.7/110.9 | 15.5 (15.0–19.8) · 55.3/101.9/146.0 · 10.8 | 17.6 (15.6–18.6) · 48.2/105.0/123.7 · 9.4 |
| c_feed | 16 | 24.9 (19.0–27.5) · 636.2/792.1/874.6 | 19.4 (18.2–21.5) · 762.8/1123.3/1595.9 · 328.6 | 21.0 (20.8–21.1) · 701.1/1052.7/1245.6 · 288.1 |
| c_feed | 64 | 21.9 (14.4–26.8) · 2521.2/3418.0/4493.8 | 19.1 (17.4–20.2) · 3290.1/4786.5/5553.4 · 1344.8 | 18.0 (15.9–20.8) · 3417.1/5040.9/6099.5 · 1713.7 |
| c_saves | 1 | 84.6 (62.8–96.1) · 8.2/11.0/13.7 | 41.1 (40.6–47.0) · 19.9/24.8/30.3 · 10.9 | 42.5 (29.5–46.6) · 18.7/25.1/40.6 · 10.2 |
| c_saves | 16 | 112.4 (73.0–125.9) · 121.2/172.9/213.4 | 56.8 (56.2–66.0) · 248.5/390.9/462.1 · 156.6 | 64.5 (63.1–70.5) · 221.9/351.0/431.8 · 143.8 |
| c_saves | 64 | 113.0 (68.9–122.4) · 500.7/615.1/665.8 | 49.1 (31.5–52.1) · 1150.9/1930.3/2613.0 · 608.6 | 58.6 (57.5–58.9) · 985.3/1602.9/1932.0 · 506.8 |
| c_shop_profile | 1 | 64.2 (58.5–80.6) · 11.6/15.8/21.9 | 36.5 (33.6–36.6) · 22.8/35.7/42.4 · 10.6 | 39.9 (25.0–42.0) · 20.1/32.0/47.2 · 9.4 |
| c_shop_profile | 16 | 70.2 (61.5–101.1) · 190.4/303.2/385.8 | 48.9 (46.4–53.8) · 293.3/461.8/590.6 · 173.9 | 54.2 (40.5–60.2) · 256.3/475.3/605.5 · 182.9 |
| c_shop_profile | 64 | 66.1 (52.1–73.0) · 586.3/937.0/1116.3 | 50.1 (47.0–51.6) · 1140.3/1769.6/1970.1 · 584.9 | 47.0 (46.1–49.8) · 1281.5/1898.8/2443.8 · 669.3 |
| i_aois | 1 | 97.6 (95.4–100.8) · 6.7/9.3/11.4 | 52.2 (45.4–54.0) · 15.9/22.5/28.1 · 9.4 | 42.6 (32.8–51.1) · 19.0/26.8/31.6 · 11.5 |
| i_aois | 16 | 132.0 (115.8–140.9) · 90.3/122.7/160.6 | 81.2 (71.0–82.0) · 165.9/258.3/291.4 · 92.2 | 76.0 (61.9–86.0) · 174.1/288.5/439.8 · 96.9 |
| i_aois | 64 | 51.5 (41.2–59.1) · 14.6/268.9/290.3 | 57.8 (52.5–69.4) · 768.6/1067.7/1137.9 · 151.9 | 69.6 (61.4–72.6) · 730.9/1007.3/1150.1 · 173.4 |
| i_buildings | 1 | 26.0 (21.0–26.2) · 33.6/46.4/56.8 | 20.8 (19.0–24.5) · 42.3/54.2/70.3 · 10.2 | 18.0 (16.9–21.4) · 47.8/73.8/95.6 · 10.9 |
| i_buildings | 16 | 27.2 (24.2–28.5) · 480.1/614.8/726.2 | 18.6 (17.0–23.1) · 729.9/1144.9/1336.7 · 109.8 | 25.8 (15.4–26.4) · 532.8/693.9/767.0 · 92.6 |
| i_buildings | 64 | 28.2 (24.0–28.4) · 1979.6/2298.8/2504.4 | 22.8 (17.9–26.1) · 2271.1/3068.3/3275.0 · 199.2 | 27.8 (16.0–28.0) · 1975.6/2737.1/2743.3 · 191.6 |
| i_timeseries | 1 | 56.5 (52.2–61.1) · 14.2/17.3/22.0 | 34.5 (26.1–37.1) · 23.9/35.8/40.3 · 10.2 | 35.6 (26.4–36.2) · 22.9/38.2/52.1 · 9.8 |
| i_timeseries | 16 | 58.4 (54.0–71.8) · 217.8/311.4/351.2 | 47.0 (45.4–49.1) · 286.5/419.9/454.5 · 90.0 | 54.5 (53.6–60.4) · 249.5/371.6/473.0 · 85.8 |
| i_timeseries | 64 | 48.1 (46.4–55.5) · 600.4/836.9/891.7 ⚠2 5xx | 47.0 (38.1–47.9) · 997.2/1305.4/1488.7 · 174.0 | 49.8 (41.6–57.0) · 877.9/1143.7/1241.9 · 151.2 |
| w_me | 1 | 31.0 (30.4–35.0) · 24.7/38.9/66.3 | 34.6 (31.0–37.4) · 21.4/38.6/50.7 | 33.6 (19.8–42.2) · 23.0/37.2/63.6 |
| w_me | 16 | 39.1 (38.4–41.4) · 268.6/380.3/433.1 | 50.9 (30.9–51.4) · 247.1/340.7/379.1 | 50.2 (46.2–53.4) · 263.2/349.1/388.4 |
| w_me | 64 | 0.0 (0.0–0.0) · None/None/None | 48.6 (43.1–49.0) · 932.7/1377.3/1602.2 | 46.9 (44.9–54.8) · 1021.5/1398.8/1601.1 |
| a_introspect | 1 | — | 91.8 (70.8–93.4) · 7.0/9.5/11.3 | 88.4 (56.6–105.8) · 7.1/10.2/12.4 |
| a_introspect | 16 | — | 102.4 (89.5–106.9) · 100.5/157.7/239.6 | 111.1 (101.2–122.5) · 93.1/151.6/188.8 |
| a_introspect | 64 | — | 99.9 (61.6–104.9) · 392.7/550.5/622.5 | 90.2 (73.6–105.8) · 372.0/516.5/637.0 |


**The cost of authoritative revocation (`5653671` → `fe38240`).** Every commerce and InSAR request
gains one authority round trip, ~10 ms at c1 (the `authz` column). On these single-process
topologies, throughput halves where the route itself is cheap:
- `c_saves` c1 84.6 → 41.1 rps, c16 112.4 → 56.8;
- `i_aois` c1 97.6 → 52.2;
- `c_shop_profile` c1 64.2 → 36.5.

It hurts much less where the route's own work dominates: the feed, 23.6 → 15.5; viewport buildings,
26.0 → 20.8.

In exchange:
- the pre-M3 design **deadlocks at `/auth/me` c64 in every round (0 requests)**, and M3 serves ~48 rps
  there;
- the M3 record (appendix) shows it also lost commerce and InSAR entirely when Redis or the
  revocation worker faltered;
- M3 accepts no revoked session, ever (§11).

**The cost of the bounded database operations (`fe38240` → `82f980a`):** none measurable. The two
are within run-to-run spread everywhere; `82f980a` is slightly ahead at c16 / c64 (`c_saves` c64
49.1 → 58.6, `i_timeseries` c16 47.0 → 54.5).

**How much of the cost this milestone recovers** (§7). On the same single-process topology, the
final code serves `c_saves` c16 at 68.8 rps (`82f980a` 47.9–64.5). With the production shape of the
authority — dedicated process, fast HTTP — the decision costs ~7 ms at c1 and commerce `c_saves`
runs at 76 rps at c16 (`ab-authority-fast`). The remaining gap to `5653671` is the inherent round
trip, which buys the zero-window guarantee.

---

## 5. Current baseline (`82f980a`) — every product journey

Every journey of §1 (`JOURNEYS` in `product_bench.py`, the reasons beside each), closed loop at
c1 / c16 / c64, one process per service, the authority in the Weespas main app — the shape of the
`dev/` launchers. 3 rounds, interleaved with the final code's. The `82f980a` column of the table in
§7.1 *is* this baseline; the resource profile of representative journeys:

| Journey | c | statements / req | DB ms / req | pool checkouts | Weespas xacts / req | CPU ms / req (Weespas · commerce · InSAR · PG auth · PG app) |
|---|---|---:|---:|---:|---:|---|
| `w_me` | 1 | 9.6 | 15.1 | 3.6 | 7.0 | 28.1 · — · — · 5.6 · 0.5 |
| `w_mint_commerce` | 1 | 9.1 | 9.5 | 3.3 | 6.9 | **72.8** · — · — · 4.4 · 0.9 |
| `c_feed` | 1 | 7.0 | 13.2 | 1.0 | 2.0 | 9.9 · **41.4** · — · 1.3 · 7.9 |
| `c_saves` | 1 | 1.0 | 2.7 | 1.0 | 2.1 | 11.8 · 13.4 · — · 1.2 · 1.9 |
| `i_buildings` | 1 | — | — | — | 2.1 | 9.1 · — · **76.4** · 1.4 · 0.5 |
| `a_introspect` | 1 | 1.0 | 1.7 | 1.0 | 2.0 | 9.5 · — · — · 0.8 · 0.1 |

**Against the targets at c1** (no queueing — the per-request cost):
- The authorization decision meets its targets: `a_introspect` server p50 / p95 / p99 8.1 / 12.8 /
  16.1 ms (targets 25 / 50 / 100).
- Every ordinary journey meets the ordinary targets at c1. The token mints do too (p50 / p95 / p99
  81 / 112 / 171 ms), but each costs 73 ms of CPU — the PEM re-parse (§6) — which is what
  collapses them under concurrency.
- At c16 / c64, one process per service saturates at 13–95 rps per journey. Latency is then
  queueing: that shape is not a production topology (§9).

**The added latency of authorization on the product paths** (c1, server-side `authz` — the
authority call as commerce and InSAR see it — inside the request): 10–14 ms on every commerce and
InSAR journey, of their 15–57 ms server time. At c16 on the baseline it grows to 87–323 ms, the
authority (main app, one process) and the shared client pool saturating. On the final code at c16
it is 55–162 ms on the same single-process topology (§7.1). With the dedicated authority and the
fast HTTP stack it is ~7 ms at c1 (`ab-authority-*`).

---

## 6. Bottleneck analysis — what actually limits each path

Measured with the per-request attribution above, with PostgreSQL wait-event sampling, and with
sampling profiles (`py-spy`, launched as each service's parent; `ptrace_scope=1` forbids attaching).

**The database is not the bottleneck anywhere.** At the load where the ordinary p95 first broke
(50 rps), PostgreSQL's active backends were almost all `idle in transaction: ClientRead`: waiting
for the application's next statement. Not one `Lock` wait was sampled. The authority database
spent ~1 ms of CPU per decision, and the commerce database ~5 ms per request. **The first resource
to saturate is commerce's worker CPU (the Python GIL)**: 2 workers at ~1 core each, their in-flight
requests at the admission bound, while the database idled.

**Per-request CPU** at low contention (ms of CPU per mixed request, x2 topology, 25 rps):

| Weespas | authority | commerce | InSAR | PostgreSQL auth | PostgreSQL app | total |
|---:|---:|---:|---:|---:|---:|---:|
| 13.9 | 6.1 | 17.6 | 18.4 | 2.5 | 5.3 | **63.9** |

Under contention (50 rps on this host) commerce's per-request CPU rises 17.6 → 21.2 ms, and PG's
4.5 → 11 ms. That is GIL hand-off among 40 threads plus hyper-threading: by then 6 of 8 logical
CPUs are busy on a 4-core part.

**What each path spends its time on, and what was done about it:**

* **Token minting (Weespas)** — `jwt.encode(payload, <PEM string>)` re-parsed and re-*validated*
  the RSA private key on every token: 46.6 ms of CPU, against 1.24 ms to sign with the parsed key
  (`load_pem_private_key` alone: 48 ms; with validation skipped: 0.03 ms). Every user mints a
  commerce token on entering Trade and an InSAR token on opening the map. → change 1.
* **Every Weespas request** — a statement trace of a warm `/auth/me` showed 8 statements on 3 pool
  checkouts:
  - the analytics middleware's `UPDATE … ; COMMIT` on every page view, a WAL flush with fsync on,
    before the route ran;
  - a re-`SELECT` of the same row, caused by reading `sess.id` after `commit()` expired it;
  - the decision (set bound, `SELECT`, roles, reset).

  → change 2: 6 statements, 2 checkouts, no commit.
  The remaining profile of the authorization path: database round trips 49 %, the pool pre-ping
  16 %, the roles lazy-load 23 %. These are waits, not CPU.
* **InSAR** — every data handler was `async def` running synchronous DuckDB, so one query blocked
  the event loop and with it every other request of the worker, including those only waiting for
  the authority. → change 3.
  - Under the profiler, 81 % of `/buildings` handler time is DuckDB itself.
  - Every query re-reads Parquet through views and recomputes `row_number()` over all 148,800
    time-series rows to find each building's latest value. Materialising that view once at startup
    takes the query from **26.3 to 4.2 ms with identical results** (measured).
  - **Not done**: it changes when `/buildings` sees a pipeline refresh (to the next restart, as the
    bundles already do). That decision belongs to the InSAR owners. §14 has it as recommendation R2.
  - The views also hard-code absolute paths into this worktree, so `demo.duckdb` is not portable as
    a file.
* **The authority decision** — PostgreSQL's own statement log showed what a warm decision sends:
  `SELECT 1` (pool pre-ping), `BEGIN`, the decision, `ROLLBACK`. Four round trips, one of them the
  decision. → change 4 (autocommit), leaving two.
  - Removing the pre-ping too was measured (`exp-noping` vs `exp-ping`, same code otherwise). It
    gave **no measurable gain** here, and it would cost transparent recovery after a database
    restart. **Rejected.**
  - The dominant authority cost is Python. On the Weespas main app, one process with pure-Python
    HTTP, a decision cost 9.5–13 ms of CPU. On the dedicated authority process with the fast HTTP
    stack it cost ~5–6 ms at c1 (`ab-authority-*`).
  - The fast HTTP stack alone (A/B, the dedicated authority, two rounds each) cut CPU per request
    by 10–25 % on every path. Authority 5.3–11.5 → 4.8–8.8 ms; commerce `c_saves` 9.2–32 → 8.3–25 ms;
    Weespas `/auth/me` 15.9–24.7 → 13.4–20.2 ms. It is now in the requirements.
* **Commerce feed** — the most frequent journey, ~40 ms of CPU at c1. The profile:
  - ORM hydration of up to 500 candidate listings: ~27 %;
  - waiting on PostgreSQL: 21 %;
  - **SQL compilation: ~15 %**. GeoAlchemy2 0.14 declares `cache_ok = False` on its types and
    returns its non-cacheable `Geometry` from its `ST_*` classes, which it also registers into
    SQLAlchemy's `func` registry. Every statement touching `listings.geog` — the feed, search,
    storefronts, saves, the seller console — was compiled from scratch on every request. → change 5.
  - The sponsored lane: 11.5 %; ranking: 8 %.

  Not done: scoring on columns and hydrating only the 20 winners would remove most of the 27 %. It
  is a change to the ranking path, excluded by this milestone (R1 in §14).
* **The authority call from commerce / InSAR** — in the InSAR profile, 25 % of all CPU samples were
  inside the authority call. Of those, **41 % were `httpcore`'s connection-pool lock** and 14 % a
  `select()` over every pooled connection per request (`has_expired → is_socket_readable`). That is
  one shared `httpx.Client` serving 40 request threads. Commerce shows the same: 17.9 % of samples
  in the call, more than its feed handler. → change 6: one client per request thread.

**Found while measuring capacity — reliability defects:**

* **A database that vanishes leaves established connections blocked for ~15 minutes.** This is a
  host crash, a VM freeze, a partition, a failover. No reset arrives, so a query in flight waits for
  TCP retransmission, and `statement_timeout` cannot help.
  - Measured with 100 % packet loss in a network namespace, on the services' real engines:
    **> 45 s blocked in every case** on `82f980a`, for both shapes (sent after the loss started, or
    lost while awaiting the answer).
  - `tcp_user_timeout` alone fixes only the first shape. Keepalives fix the second. → change 7:
    errors in **2.1–7.7 s** (`dev/e2e/db_partition_check.py`).
  - Commerce also had **no `connect_timeout`**, so a new connection to an unreachable host would
    wait ~130 s of SYN retries.
* **Multi-worker startup kills workers.** `uvicorn --workers N` runs `create_tables()` in every
  worker at once; on a missing table they race in PostgreSQL's catalog (`UniqueViolation …
  pg_type_typname_nsp_index`). The loser exits, nothing restarts it, and `/health` stays green.
  - `dev/e2e/concurrent_startup_check.py` with 4 workers on a fresh database: on `82f980a`, **3 of
    4 died in every trial, for both Weespas and commerce**. → change 8: 4 of 4, every trial.
  - This is how a "2-worker" commerce measured as a single process, until the harness learned to
    check that every worker was alive.
* **Overload is a congestion collapse.** With no bound, excess requests queue — in the threadpool,
  in 30 s pool waits — past every client's timeout, while the servers keep working on requests
  nobody is waiting for. At 72 rps — 1.45× this host's saturation throughput (~50 rps) — goodput fell to **8.4 rps**.
  → change 9.
* **A database outage made sign-in return 500** (an unhandled `OperationalError` outside the
  authority). That is not a security problem — no session was granted — but it is unpredictable
  for clients and alerting. → change 10.

---

## 7. Implemented improvements — what changed, where, and why it is safe

Every change is the smallest one that removed a measured cost or defect. None touches what a
decision reads or when it is taken: one statement on the primary, no cache, 503 when
undecidable. The before/after tables are in §7.1.

| # | Change | Files | Why it cannot weaken revocation |
|---|---|---|---|
| 1 | The RS256 private key is parsed once per (PEM, algorithm): `_rs256_signing_key`, an `lru_cache` keyed on the PEM | `weespas/services/auth_service.py` | Same key, same signature. A rotated key is a new cache key, used from its first token (test). |
| 2 | Analytics presence written ≤ 1/min per visitor (as `users.last_seen_at` and the device list already were); the row id read before commit | `weespas/middleware/session.py` | Analytics only; the anonymous → signed-in link is still written at once (test). `usage_minutes` can under-count a session by < 60 s. |
| 3 | The five DuckDB data routes are plain `def` (threadpool); each request keeps its own `db.cursor()` | `InSAR-Final-main/backend/app/main.py` | Authorization is a dependency, unchanged; only where the query runs moved. |
| 4 | The authority pool is `isolation_level="AUTOCOMMIT"`; `revocation_status --cleanup-days` writes through the request pool | `weespas/core/database.py`, `weespas/scripts/revocation_status.py` | The decision is one read-only `SELECT`; in autocommit it is its own transaction, its snapshot taken when it starts — the linearization point, re-proved on this engine (`test_authority_engine.py`, incl. 15-trial stress). |
| 5 | Cacheable PostGIS type and `ST_*` expressions | `commerce/models/geo.py` (new), `models/{listing,seller,boost}.py`, `services/{proximity,boost}.py` | Byte-identical SQL and parameters (test against GeoAlchemy2's own functions). |
| 6 | One authority HTTP client per request thread (one keep-alive connection each) | `commerce/services/session_authority.py`, `InSAR-Final-main/backend/app/session_authority.py` | Same request, timeouts, retry rule and fail-closed checks; every call still asks (test: 60 concurrent → 60 calls; revoked → 60 × 401). |
| 7 | TCP keepalives + `tcp_user_timeout` on every pool; commerce `connect_timeout` | `weespas/core/{config,database}.py`, `commerce/core/{config,database}.py` | A dead connection becomes an error → 503, sooner. |
| 8 | Startup schema work under a session-level advisory lock (`lock_timeout` 120 s) | `weespas/core/database.py`, `commerce/core/database.py` | Startup only. |
| 9 | Admission control: ≤ N requests in flight per worker, else 503 + `Retry-After` after ≤ 250 ms | `weespas/middleware/admission.py`, `commerce/core/admission.py`, `InSAR-Final-main/backend/app/admission.py`; wired in each `main.py` / `authority_app.py` | It only refuses, before any work. A lock-free counter — no semaphore that could leak a permit (tests). |
| 10 | Database connectivity errors → 503 + `Retry-After` | `weespas/main.py`, `commerce/main.py` | A refusal either way; only the status changes (500 → 503). |
| — | `uvloop` + `httptools` in Weespas' and commerce's requirements; gateway gzip for JSON + upstream keep-alive | `*/requirements.txt`, `deploy/insar-gateway.conf` | Transport only. The nginx config is reference material and was **not run** (no nginx here). |

**Considered and rejected on evidence:**
* Removing the authority pool's pre-ping: no measurable gain (`exp-noping.json` vs `exp-ping.json`),
  and recovery after a database restart would get worse.
* Any cache of decisions: excluded by the guarantee.
* Reading the authority's database from commerce / InSAR: excluded by SECURITY.md §11.12.

**Recommended, not done** (§14): R1 the commerce feed's two-phase candidate load; R2 InSAR's
"latest per building" materialised at startup; R3 a statement timeout for the request pool's other
queries.

### 7.1 Before and after

Same topology as §5 (one process per service, the authority in the main app, **admission
control off**: per-request cost, like for like; the overload policy is measured in §9). 3 rounds
each, interleaved. **Read c1 with care**: the identical `82f980a` code measured `a_introspect` c1 at
59–89 rps across its rounds — the laptop slows as it heats through a session (the CPU probe tracks
it). At c1 the two versions are within that spread; the changes show at c16 / c64.

| journey | c | `82f980a`: rps median (min–max of 3 rounds) · server p50 / p95 / p99 ms · authz p50 | final: same |
|---|---|---|---|
| w_login | 1 | 2.8 (1.4–2.9) · 349.6/514.6/529.5 | 2.6 (2.5–2.9) · 348.9/424.6/485.2 |
| w_login | 16 | 12.9 (12.6–15.2) · 1162.8/1768.5/2080.4 | 11.5 (9.4–13.2) · 1302.1/1929.2/2317.8 |
| w_me | 1 | 19.6 (10.8–34.0) · 41.8/66.8/74.4 | 23.1 (22.8–40.0) · 32.9/71.9/99.0 |
| w_me | 16 | 37.5 (26.1–40.5) · 331.4/513.2/611.5 | 50.6 (45.9–59.2) · 255.2/355.4/407.1 |
| w_me | 64 | 31.2 (26.8–41.2) · 1385.1/1964.0/2130.2 | 47.4 (41.8–60.9) · 965.2/1254.9/1493.1 |
| w_sessions | 1 | 20.9 (12.8–27.9) · 41.0/56.6/73.7 | 25.0 (24.1–41.1) · 29.8/62.9/91.6 |
| w_sessions | 16 | 42.5 (38.6–42.8) · 306.6/458.0/503.8 | 39.9 (38.1–54.9) · 303.8/456.0/537.8 |
| w_sessions | 64 | 32.4 (31.0–34.4) · 1408.6/2012.2/2440.4 | 38.1 (29.5–44.1) · 1200.2/1596.6/1776.8 |
| w_favorites | 1 | 23.4 (21.4–31.4) · 33.5/57.1/81.9 | 26.2 (17.2–39.4) · 29.8/48.2/70.7 |
| w_favorites | 16 | 42.9 (39.1–44.6) · 310.4/392.7/454.4 | 44.0 (40.0–45.4) · 287.9/429.6/540.0 |
| w_favorites | 64 | 35.8 (33.4–43.2) · 1299.2/1793.1/2315.6 | 41.5 (34.1–53.1) · 1096.4/1504.8/1736.2 |
| w_mint_commerce | 1 | 11.4 (7.4–11.6) · 81.2/112.0/170.6 | 23.1 (21.4–38.9) · 33.3/79.7/96.8 |
| w_mint_commerce | 16 | 12.5 (11.4–13.0) · 1106.8/1567.4/1639.9 | 41.5 (40.8–45.4) · 302.4/427.4/520.7 |
| w_mint_commerce | 64 | 12.8 (10.2–13.1) · 3735.0/4762.4/4925.0 ⚠71 5xx | 43.4 (41.9–59.2) · 1040.7/1441.4/1621.8 |
| w_mint_insar | 1 | 11.4 (10.4–12.1) · 80.2/109.1/148.2 | 29.6 (27.2–43.0) · 24.7/44.3/72.3 |
| w_mint_insar | 16 | 13.0 (12.6–14.2) · 1014.9/1391.5/1521.8 | 50.9 (44.6–53.0) · 246.1/357.4/419.3 |
| w_mint_insar | 64 | 13.5 (12.5–13.8) · 3706.3/4780.3/4937.2 ⚠59 5xx | 43.9 (40.1–50.6) · 995.0/1389.9/1705.2 |
| w_insar_verify | 1 | 62.4 (41.8–63.5) · 12.1/15.7/20.8 | 44.8 (40.9–52.8) · 16.5/26.6/33.7 |
| w_insar_verify | 16 | 66.2 (61.0–69.9) · 176.6/264.1/331.6 | 67.2 (58.0–75.8) · 161.9/287.0/353.6 |
| w_insar_verify | 64 | 64.9 (56.0–69.5) · 698.3/1032.5/1225.9 | 61.6 (53.6–70.9) · 715.6/1156.8/1400.5 |
| w_revoke_device | 1 | 2.5 (2.2–2.9) · 32.9/46.2/46.8 | 3.1 (2.9–3.1) · 31.2/43.1/47.5 |
| w_revoke_device | 16 | 11.2 (9.6–11.4) · 343.6/543.0/620.1 | 11.9 (10.9–14.2) · 295.6/687.0/845.3 |
| w_revoke_all | 1 | 19.9 (14.4–20.0) · 44.4/71.1/95.5 | 19.0 (16.4–20.1) · 43.1/66.8/92.1 |
| w_revoke_all | 16 | 25.8 (23.9–27.8) · 537.1/785.6/851.8 | 33.2 (31.9–34.2) · 414.6/538.7/610.2 |
| c_feed | 1 | 15.2 (12.6–19.8) · 56.7/120.3/146.8 · 10.6 | 15.8 (15.4–19.8) · 52.9/110.8/124.6 · 11.0 |
| c_feed | 16 | 16.9 (16.5–22.1) · 860.1/1253.3/1445.0 · 323.3 | 22.9 (22.8–23.6) · 652.8/860.2/916.5 · 71.6 |
| c_feed | 64 | 18.5 (18.2–19.2) · 3059.9/4433.0/5613.3 · 1614.1 | 21.5 (20.0–22.1) · 2735.2/3525.0/4010.8 · 118.2 |
| c_search | 1 | 21.4 (18.6–28.6) · 38.5/68.0/75.6 · 11.5 | 24.1 (22.1–24.6) · 33.8/59.8/73.1 · 10.4 |
| c_search | 16 | 47.6 (32.2–48.6) · 304.9/483.6/617.6 · 205.7 | 53.9 (37.9–56.5) · 258.8/466.1/541.3 · 74.1 |
| c_search | 64 | 40.9 (35.1–41.6) · 1402.2/2242.9/2631.6 · 726.6 | 51.2 (42.4–52.2) · 1118.8/1463.2/1628.2 · 100.5 |
| c_shop_profile | 1 | 30.1 (27.4–43.1) · 26.8/44.1/52.8 · 12.2 | 26.5 (25.6–27.8) · 30.5/47.5/52.8 · 13.9 |
| c_shop_profile | 16 | 55.2 (38.6–56.9) · 260.3/459.8/661.4 · 187.3 | 57.8 (54.2–65.9) · 251.9/361.2/425.2 · 69.0 |
| c_shop_profile | 64 | 42.9 (31.2–49.4) · 1411.5/2142.9/2614.5 · 721.0 | 51.9 (46.9–65.6) · 1163.1/1412.7/1490.0 · 99.8 |
| c_storefront | 1 | 24.1 (23.5–32.8) · 34.5/56.5/78.5 · 14.2 | 24.0 (23.1–24.5) · 35.0/50.2/60.4 · 13.8 |
| c_storefront | 16 | 40.5 (35.1–46.5) · 361.7/570.8/665.7 · 228.6 | 46.5 (43.5–50.6) · 307.8/444.1/554.2 · 74.5 |
| c_storefront | 64 | 40.6 (37.2–41.4) · 1445.8/2236.3/2747.0 · 771.2 | 50.8 (48.6–52.9) · 1132.8/1391.3/1477.3 · 96.2 |
| c_saves | 1 | 32.2 (29.4–41.1) · 23.9/40.8/52.6 · 13.0 | 30.2 (29.6–32.0) · 26.0/41.0/55.1 · 13.5 |
| c_saves | 16 | 47.9 (47.2–56.4) · 277.4/578.3/843.4 · 166.4 | 68.8 (57.5–72.1) · 202.9/303.7/374.7 · 77.2 |
| c_saves | 64 | 42.4 (26.1–52.0) · 1331.1/2053.0/2495.0 · 712.4 | 60.0 (59.0–71.8) · 922.2/1321.5/1398.9 · 146.7 |
| c_save_toggle | 1 | 22.2 (13.9–24.2) · 37.1/60.3/84.4 · 13.7 | 20.5 (19.9–22.2) · 45.5/61.7/75.0 · 15.9 |
| c_save_toggle | 16 | 26.8 (17.2–35.6) · 515.7/856.3/978.2 · 245.2 | 45.1 (44.6–55.0) · 304.4/491.9/547.5 · 63.7 |
| c_save_toggle | 64 | 33.0 (16.9–40.1) · 1649.2/2493.6/3109.1 · 805.9 ⚠1 5xx | 53.1 (50.9–54.8) · 1097.0/1404.0/1529.8 · 82.3 |
| c_shops_mine | 1 | 22.2 (17.4–31.0) · 36.4/62.3/93.6 · 14.3 | 23.5 (22.0–23.8) · 35.2/57.0/72.8 · 13.2 |
| c_shops_mine | 16 | 45.9 (32.5–46.5) · 321.7/473.5/568.0 · 169.6 | 48.2 (42.0–48.5) · 302.3/445.8/543.1 · 55.2 |
| c_shops_mine | 64 | 36.2 (34.2–38.6) · 1670.0/2411.4/3174.8 · 835.5 | 44.5 (44.2–48.0) · 1299.5/1569.8/1675.1 · 85.1 |
| c_orders | 1 | 42.1 (32.0–43.5) · 18.1/32.0/48.4 · 10.1 | 31.1 (31.0–33.4) · 23.8/40.0/56.5 · 12.7 |
| c_orders | 16 | 66.0 (60.1–67.4) · 217.7/336.2/456.2 · 135.6 | 71.0 (61.0–86.6) · 198.4/320.5/370.6 · 76.1 |
| c_orders | 64 | 51.9 (43.5–52.5) · 1139.6/1739.0/2034.8 · 615.3 | 48.8 (40.0–78.2) · 611.9/1082.0/1208.7 · 109.6 ⚠1 5xx |
| i_aois | 1 | 45.4 (32.9–46.5) · 17.9/25.9/35.8 · 10.7 | 33.4 (33.4–36.1) · 24.6/36.0/44.3 · 13.6 |
| i_aois | 16 | 69.2 (67.8–73.0) · 189.0/309.9/358.0 · 120.2 | 69.1 (68.8–78.5) · 205.4/334.5/380.9 · 161.8 |
| i_aois | 64 | 61.4 (55.1–63.9) · 749.0/1170.7/1263.2 · 199.7 | 52.9 (50.5–55.4) · 53.7/836.6/888.3 · 33.0 |
| i_bundle | 1 | 41.9 (31.1–46.1) · 14.7/23.3/33.6 · 11.0 | 35.1 (34.0–35.8) · 17.0/29.5/33.7 · 12.4 |
| i_bundle | 16 | 64.9 (45.5–76.2) · 191.4/305.7/343.6 · 169.9 | 75.9 (58.0–83.5) · 168.6/245.8/290.0 · 145.6 |
| i_bundle | 64 | 37.8 (33.4–45.8) · 38.2/409.2/433.6 · 27.1 | 45.1 (43.2–50.1) · 23.5/102.1/139.4 · 16.9 |
| i_bundle_304 | 1 | 49.2 (44.2–55.1) · 15.1/26.5/33.8 · 11.4 | 41.1 (38.4–41.2) · 20.9/29.4/33.4 · 15.4 |
| i_bundle_304 | 16 | 74.2 (66.2–84.9) · 196.6/324.8/405.2 · 178.0 | 85.1 (76.2–87.9) · 168.7/262.6/337.8 · 148.0 |
| i_bundle_304 | 64 | 55.2 (40.4–79.5) · 687.0/1005.6/1261.5 · 432.8 | 60.8 (32.1–80.4) · 44.9/996.4/1088.8 · 34.8 |
| i_buildings | 1 | 20.8 (16.2–21.2) · 42.0/60.8/79.1 · 10.4 | 17.6 (16.2–18.2) · 47.9/77.7/96.2 · 11.2 |
| i_buildings | 16 | 24.4 (23.1–25.5) · 577.7/787.0/929.1 · 107.5 | 35.8 (34.4–35.9) · 402.2/664.8/708.3 · 82.5 |
| i_buildings | 64 | 23.1 (19.0–26.9) · 2094.9/2833.0/3157.9 · 154.3 | 32.1 (30.6–39.4) · 1628.8/2317.0/2449.0 · 150.0 |
| i_buildings_date | 1 | 23.4 (17.2–24.8) · 36.8/57.8/76.2 · 10.7 | 19.6 (19.4–19.6) · 42.7/73.1/84.7 · 11.5 |
| i_buildings_date | 16 | 28.2 (25.0–28.4) · 492.6/656.0/737.5 · 101.4 | 44.8 (38.0–47.5) · 298.5/464.7/663.4 · 70.0 |
| i_buildings_date | 64 | 29.9 (22.9–30.6) · 1849.8/2174.8/2594.9 · 149.1 | 36.9 (29.6–42.4) · 1299.8/1742.3/1970.2 · 97.3 |
| i_timeseries | 1 | 31.5 (27.4–36.0) · 25.9/42.1/56.4 · 11.1 | 26.6 (26.1–33.9) · 30.2/51.5/61.1 · 12.3 |
| i_timeseries | 16 | 51.2 (24.9–51.4) · 259.2/379.2/451.1 · 86.5 | 63.1 (60.1–65.9) · 223.4/338.0/418.5 · 129.5 |
| i_timeseries | 64 | 46.8 (34.0–46.9) · 1090.5/1448.2/1553.3 · 183.6 | 53.5 (48.6–64.9) · 649.7/1070.2/1259.0 · 287.9 |
| i_risk | 1 | 26.4 (21.8–28.6) · 31.6/60.0/71.6 · 10.5 | 23.0 (20.9–28.6) · 35.0/61.8/88.1 · 10.9 |
| i_risk | 16 | 34.9 (31.1–36.5) · 390.8/548.3/608.2 · 109.9 | 53.2 (32.1–60.9) · 269.0/411.1/518.0 · 117.2 |
| i_risk | 64 | 35.6 (30.4–38.4) · 1338.0/1989.9/2076.8 · 220.6 | 43.2 (37.5–53.9) · 1215.3/1920.0/2092.0 · 467.9 |
| a_introspect | 1 | 78.2 (59.4–89.1) · 8.1/12.8/16.1 | 67.5 (61.5–91.1) · 9.1/15.4/20.1 |
| a_introspect | 16 | 93.1 (92.1–94.6) · 109.2/175.0/234.1 | 111.6 (106.4–113.0) · 94.0/161.6/196.3 |
| a_introspect | 64 | 73.4 (66.0–93.5) · 396.4/549.6/595.5 | 86.9 (73.4–96.1) · 409.0/554.7/633.2 ⚠1 5xx |


**Errors.** `82f980a`: 130 dropped connections (`RemoteProtocolError`) on the token mints at c64,
in all three rounds, plus one 503. Final: 2 client-side `ReadError`s in ~25,000 c64 requests
(keep-alive races under one-process overload), and no server 5xx.

**Resource profile, final** (compare §5):

| Journey | c | statements / req | pool checkouts | Weespas xacts / req | CPU ms / req |
|---|---|---:|---:|---:|---|
| `w_me` | 1 | **7.4** (9.6) | **2.5** (3.6) | **5.1** (7.0) | Weespas 24.6 (28.1) |
| `w_mint_commerce` | 1 | 6.9 (9.1) | 2.2 (3.3) | 4.4 (6.9) | Weespas **25.5 (72.8)** |
| `c_feed` | 1 | 7.0 | 1.0 | 2.0 | commerce 36.7 (41.4) |
| `i_buildings` | 1 | — | — | 2.0 | InSAR **89.8 (76.4)** — see below |
| `a_introspect` | 1 | 1.0 | 1.0 | 2.0 | Weespas 11.3 (9.5; same spread as above) |

InSAR uses *more* CPU per viewport query in the threadpool, while serving 47 % more at c16. DuckDB
now runs queries concurrently, each with its own intra-query parallelism. R2 (§14) removes most of
that cost at the source.



**Each change on its own** (cumulative, one round each except the end points; c16; `*` =
disturbed by foreign CPU, excluded). Single rounds on this laptop vary ~±20 % (the CPU-probe row);
read the step that moves, not the digits:

| journey @ c16 (rps · server p50 ms) | 82f980a ×3 | +1 jwk | +2 middleware | +3 InSAR threadpool | +4 autocommit | +5 SQL cache | +6–8 per-thread client, liveness, startup lock | final ×3 |
|---|---|---|---|---|---|---|---|---|
| `w_me` | 38 · 331 | 50 · 262 | 60 · 203 | 61 · 206 | 66 · 191 | 46 · 243 | 41 · 283 | 51 · 255 |
| `w_favorites` | 43 · 310 | 48 · 282 | 56 · 227 | 60 · 211 | 60 · 213 | 43 · 285 | 51 · 245 | 44 · 288 |
| `w_mint_commerce` | 12 · 1107 | 48 · 279 | 49 · 250 | 52 · 237 | 54 · 229 | 37 · 301 | 46 · 264 | 42 · 302 |
| `w_mint_insar` | 13 · 1015 | 48 · 278 | 55 · 224 | 52 · 249 | 54 · 234 | 49 · 248 | 40 · 300 | 51 · 246 |
| `c_feed` | 17 · 860 | 23 · 661 | 16 · 941 | 14 · 1018 | 15 · 855 | 22 · 698 | 17 · 863 | 23 · 653 |
| `c_saves` | 48 · 277 | 66 · 220 | 62 · 235 | 54 · 270 | 64 · 225 | 60 · 248 | 58 · 240 | 69 · 203 |
| `c_shop_profile` | 55 · 260 | 62 · 236 | 53 · 268 | 42 · 332 | 56 · 259 | 48 · 301 | 54 · 270 | 58 · 252 |
| `i_aois` | 69 · 189 | 86 · 157 | 55 · 232 | 66 · 215 | 81 · 181 | 75 · 193 | 64 · 221 | 69 · 205 |
| `i_buildings` | 24 · 578 | 26 · 521 | 20 · 637 | 33 · 438 | 39 · 369 | 27 · 534 | 26 · 475 | 36 · 402 |
| `i_timeseries` | 51 · 259 | 56 · 229 | 50 · 245 | 53 · 269 | 63 · 230 | 66 · 214 | 59 · 246 | 63 · 223 |
| `a_introspect` | 93 · 109 | 119 · 89 | 106 · 94 | 94 · 111 | 99 · 102 | 112 · 93 | 82 · 125 | 112 · 94 |

| CPU probe, median over the run's phases (ms; lower = faster CPU) | 24.9 | 20.3 | 22.2 | 23.1 | 31.1 | 22.5 | 23.8 | 26.1 |

The +4 column is a clean re-run: its first run was disturbed by foreign CPU and is kept as
`ablation-opt4-authority-autocommit-contaminated.json`. Its CPU probe varied 17–66 ms between
phases, the laptop throttling hard.

What moves at which step:
- +1: the token mints, 12–13 → ~48 rps.
- +2: Weespas' own routes, `/auth/me` 50 → 60 rps.
- +3: InSAR geospatial, viewport buildings 20–26 → 33 rps.
- +5: the commerce feed, 14 → 22 rps.
- +6–8: the authority wait under concurrency. Clearest in the 3-round runs above: commerce authz
  p50 at c16 166–323 → 55–77 ms.

Measured in isolation:
- Token mint: 46.6 → 1.24 ms CPU.
- `/auth/me`: 8 → 6 statements, 3 → 2 checkouts, 1 → 0 commits.
- Decision: 4 → 2 round trips.
- Feed / listing SQL: recompiled every request → cached.
- Vanished database: > 45 s → 2–8 s.
- Concurrent startup: 3 of 4 workers lost → 0.
- At 72 rps (1.45× this host's saturation throughput): goodput 8.4 → 49.9 rps.
- Sign-in during an outage: 500 → 503.
- Fast HTTP A/B (2 rounds each, the dedicated authority, `ab-authority-*`): 10–25 % less CPU per
  request.
  - Authority decision 5.3–11.5 → 4.8–8.8 ms.
  - `c_saves` c16 62–64 → 76 rps.
  - `/auth/me` c16 45–56 → 60 rps.
- The authorization decision on the dedicated authority, one process, c1, four runs: **server p50
  5.2–5.7 ms, p95 9.0–9.7 ms, p99 11.0–11.6 ms** (targets 25 / 50 / 100). At c16 on ONE process
  (16 decisions at once), p50 49–77 ms: that is queueing for one core, which production avoids by
  sizing authority workers (§9.2).

---

## 8. Nationwide workload model

**There is no adoption forecast in this repository** (the business documents carry pricing and
market facts — `commercial_model.md` §10 — not user numbers). Every input below is therefore an
**assumption**, labelled as such, chosen to be checkable and easy to replace. Kenya's population at
the 2019 census was 47.6 million (KNBS); nothing here assumes a share of it.

| Input (assumption) | Value | Why this value |
|---|---|---|
| Daily / monthly active users (DAU/MAU) | 0.30 | typical for a utility-type consumer app; Weespas has daily commerce use and occasional InSAR use |
| Sessions per daily user | 2 | morning / evening |
| Session length | 8 min | short mobile sessions |
| Share of a day's sessions in the busiest hour | 12 % | evening peak (19:00–21:00 EAT); 1/24 = 4 % would be flat |
| Busiest minute ÷ busiest-hour average | 1.5 | arrivals are bursty within the hour |
| API requests per active minute | 3 | the mix below: feed pages, profile taps, map pans, an InSAR viewport |

Peak requests/s = MAU × DAU/MAU × sessions × peak-hour share × (session min ÷ 60) × (req/min ÷ 60)
× minute factor. The model is **linear in every input**: an assumption off by 2× moves the peak by
2×. The robust output is the conversion — **≈ 1,389 MAU per request/second of sustainable
capacity** at these shape assumptions — so a real forecast can be dropped in later.

| Scenario | MAU (assumption) | Peak concurrent users | Design peak | Run for |
|---|---:|---:|---:|---|
| Initial national launch | 100,000 | ~960 | **72 rps** | 120 s |
| 2× peak | — | ~1,920 | **144 rps** | 120 s sustained |
| 5× burst | — | ~4,800 | **360 rps** | 30 s |
| Growth (more counties, merchants) | 1,000,000 | ~9,600 | **720 rps** | 20 s (this host) / sized below |

**The request mix** (`MIX` in `product_bench.py`, relative weights; per 51 requests): Weespas 10
(`/auth/me` 6, sign-in 1, token mints 1.5, favourites 1, device list 0.3, InSAR gate 0.5),
commerce 28 (feed 12, shop profile 5, search 3, saves 3, storefront 2, save toggle 1.5, seller
console 0.6, orders 0.6), InSAR 13 (viewport buildings 6, time series 3, at-date 1, risk 1, AOI
list 1, bundle 0.6 + revalidated bundle 0.6). Merchants are the seller-console share (≈ 2 %).
**Sign-ins**: there is no refresh token and the access token lives 60 minutes, so every user-hour
of use costs about one bcrypt sign-in — ~2 % of requests, but ~350 ms of CPU each.

**Geography in the model**: feed queries are drawn around six towns — Nairobi 45 %, Mombasa 15 %,
Kisumu 12 %, Nakuru 12 %, Eldoret 10 %, Garissa 6 % (an assumption about where users are, not a
forecast); the fixture's merchants are spread 52 / 13 / 11 / 10 / 10 / 4 % over the same towns.
**InSAR data exists for 5 AOIs only — four in Nairobi, one in Mombasa** (`demo.duckdb`). Nationwide
infrastructure reach is not nationwide data coverage: everywhere else the risk badge reads
"Not monitored — outside coverage" by design (`analysis_three.md`).

---

## 9. Capacity — scenarios, the sustainable limit, and what production needs

### 9.1 On this host

Open loop, the mixed workload, final code, production-shaped topology: 2 workers per service, the
dedicated authority ×2, fast HTTP. **Goodput** counts requests answered 2xx–4xx. A 503 is either
shed by admission control or a fail-closed refusal; neither admits anything.

**The sustainable limit at the premium targets on this host is 35 rps of the mix** (`ramp-x2-fine`,
30 s per step). That is ~49,000 MAU at the model's shape (§8), on one 4-core laptop that is also
running both databases and the load generator.

| Offered | Ordinary p50 / p95 / p99 | Errors | All targets and budgets |
|---:|---|---:|---|
| 30 rps | 41 / 198 / 389 ms | 0 | ordinary ✓; sign-in p95 just over its 1 s budget (few samples) |
| **35 rps** | **39 / 156 / 260 ms** | **0** | **✓ all** |
| 40 rps | 101 / 722 / 1526 ms | 9 × 503 shed | ✗ |
| 45 rps | 70 / 754 / 1223 ms | 5 × 503 shed | ✗ |

The coarser ramps:

| Configuration | Offered | Goodput | Ordinary p50 / p95 / p99 (ms) | Errors besides 503 | Probes / violations |
|---|---:|---:|---|---:|---:|
| 1 process each, authority in the main app | 25 | 24.4 | 68 / 211 / 457 | 0 | — |
| 1 process each, authority in the main app | 50 | **26.7** | 1643 / 6632 / 8639 | 129 + 329 × 503 | — |
| 1 process each + fast HTTP | 50 | 41.5 | 1290 / 6110 / 7163 | 162 | — |
| 2 workers + dedicated authority ×2 + fast HTTP, **admission on** | 25 | 24.4 | **48 / 155 / 267** ✓ | 0 | — |
| 〃 | 50 | 49.4 | 75 / 561 / 885 | 0 (5 shed) | — |
| 〃 | 75 | 63.1 | 298 / 1149 / 1790 | 0 (220 shed) | — |

At 25 rps every class is within its target (§1): sign-in p95 660 ms (budget 1000), InSAR geospatial
p95 150 ms (500), the bundle p95 31 ms (300).

**The national scenarios on this host** (same topology). Each scenario rate exceeds this laptop's
capacity, so these runs test *behaviour under overload*, not the latency targets:

| Scenario | Offered | Goodput **without** admission control | Goodput **with** it | Ordinary p95 with it | Not sent (load generator saturated) | Probes / violations |
|---|---:|---:|---:|---:|---:|---:|
| Launch, 120 s | 72 | **8.4** | **49.9** | 1127 ms | 1,967 | 30 / 0 |
| 2× peak, 120 s | 144 | 42.5 | 42.2 | 1028 ms | 11,579 | 31 / 0 |
| 5× burst, 30 s | 360 | 40.4 | 37.1 | 1090 ms | 9,654 | 10 / 0 |
| Growth, 20 s | 720 | 39.2 | 0 | — | 14,589 (all) | 4 / 0 |

From 2× upward, the **load generator** — Python, on the same 8 threads, with the host ~85 % busy —
could not send what it was asked to. Those rows show that nothing crashed, nothing cascaded and no
revoked session was accepted. They are not service throughput. On one host, valid service
measurements end at ~1.5× its capacity; a 2×/5× demonstration at the premium targets needs the
production-shaped environment of §13 and a separate load-generation host.

### 9.2 What production needs (from measured CPU per request)

Per mixed request (§6): **63.9 ms of CPU across all tiers** on this laptop's cores, measured at low
contention while the CPU-speed probe showed the laptop well below its top speed (39.9 vs 24 ms).
At ≤ 65 % sustained utilization:

| Scenario | Peak | CPU busy | Cores at 65 % | Weespas | authority | commerce | InSAR | PG auth | PG app |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Launch | 72 rps | 4.6 | **7.1** | 1.5 | 0.7 | 2.0 | 2.0 | 0.3 | 0.6 |
| 2× peak | 144 rps | 9.2 | **14.2** | 3.1 | 1.4 | 3.9 | 4.1 | 0.5 | 1.2 |
| 5× burst | 360 rps | 23.0 | 35.4 | 7.7 | 3.4 | 9.8 | 10.2 | 1.4 | 3.0 |
| Growth (1M MAU) | 720 rps | 46.0 | **70.8** | 15.4 | 6.8 | 19.5 | 20.4 | 2.7 | 5.9 |

Two application hosts of 8 vCPU (16 vCPU total) carry the launch peak at ~29 % and the 2× peak at
~58 %. A 5× burst is absorbed by admission control, refusing promptly what exceeds capacity, or by
autoscaling. The databases are small at every scenario: < 6 cores at the growth peak.

**The first resources to saturate, in order:**
1. commerce worker CPU — the feed;
2. InSAR worker CPU — geospatial queries;
3. Weespas CPU — sign-in bcrypt and the middleware stack;
4. **PostgreSQL connections, before PostgreSQL CPU.** At the growth scale, 30+ workers × up to 50
   connections each is far beyond `max_connections` 100. PgBouncer (§13) is required before
   horizontal scaling, not after.

Memory is not a constraint: PSS per worker is Weespas ~110 MB, authority ~80 MB, commerce
~100–170 MB, InSAR ~250 MB, and PostgreSQL 56–380 MB under load.

---

## 10. Geographic and network performance

**What was not possible: a geographic measurement.** No service is deployed anywhere, and no test
agent exists on a Kenyan network. So nothing here measures DNS resolution or real round-trip times
from Nairobi, Mombasa, Kisumu, Nakuru, Eldoret or Garissa. Do not read anything in this section as
"verified across Kenya". The plan that would verify it is §14, item 3.

**What was measured instead: the network's share of a user's wait, by emulation**
(`network_emulation.py`).
- An unprivileged network namespace runs `tc netem` with per-direction delay, jitter, loss and rate.
- A real TLS 1.3 HTTP/1.1 server serves byte-exact stand-ins for real responses (sizes measured from
  the services; JSON as compressible JSON, the bundle as incompressible binary).
- A raw-socket client times TCP connect, TLS, time to first byte and transfer, for a **cold**
  request (new connection) and a **warm** one (kept alive). 15 samples each, 3–5 for the largest
  payloads on slow links.
- The profiles are **assumptions standing for classes of link**, not measurements of Kenyan
  networks. DNS is excluded (one resolver round trip, usually cached).

p50 totals, **network only** (add the server time: ordinary p50 ~40 ms at the sustainable load,
§9.1):

| Profile (assumed: one-way delay ± jitter, loss, down / up) | TCP + TLS setup | `/auth/me` cold / warm | feed page cold / warm | map viewport, raw → gzip (warm) | whole AOI, raw → gzip (warm) | AOI bundle (warm) |
|---|---:|---:|---:|---:|---:|---:|
| **fibre_wifi** (10 ± 1 ms, 0.0 %, 50.0 / 20.0 Mbit/s) | 51 ms | 94 ms / 24 ms | 102 ms / 26 ms | 40 ms → 29 ms | 169 ms → 60 ms | 198 ms |
| **4g_good** (25 ± 5 ms, 0.1 %, 20.0 / 8.0 Mbit/s) | 124 ms | 236 ms / 56 ms | 237 ms / 61 ms | 98 ms → 67 ms | 417 ms → 148 ms | 492 ms |
| **4g_congested** (50 ± 15 ms, 0.5 %, 5.0 / 2.0 Mbit/s) | 255 ms | 480 ms / 116 ms | 490 ms / 134 ms | 270 ms → 156 ms | 1.5 s → 493 ms | 1.8 s |
| **3g_weak** (125 ± 30 ms, 1.0 %, 1.0 / 0.5 Mbit/s) | 586 ms | 1.2 s / 317 ms | 1.3 s / 394 ms | 1.1 s → 496 ms | 7.4 s → 2.2 s | 8.9 s |
| **2g_edge** (300 ± 60 ms, 2.0 %, 0.2 / 0.1 Mbit/s) | 1.5 s | 2.9 s / 694 ms | 3.4 s / 1.2 s | 5.5 s → 1.8 s | 36.3 s → 10.0 s | 44.2 s |

What this says for users across the country:
- **The network, not the server, is most of a mobile user's wait.** On congested 4G, a cold
  `/auth/me` costs ~480 ms of network for ~40 ms of server.
- **Connection reuse is worth ~4×:** warm 116 ms vs cold 480 ms on congested 4G. Keep-alive at the
  gateway, with a client keep-alive ≥ 60 s (nginx's default is 75 s), is the single largest lever.
  One finding from this run: uvicorn's 5 s keep-alive starts when the response is handed to the
  socket, so on a slow link it closed connections the client was still downloading on. That is
  another reason to terminate clients at the gateway, not at uvicorn.
- **gzip on JSON is decisive for the map**: the viewport 1.1 → 0.5 s on weak 3G; a whole AOI 7.4 →
  2.2 s on weak 3G and 36 → 10 s on 2G. Configured in the gateway (§7), not yet run on nginx.
- **The InSAR bundle is the biggest user-facing risk for the acquisition product on weak links**:
  ~0.5 s on good 4G, **8.9 s on weak 3G, 44 s on 2G** for a first visit (a returning visitor's 304
  costs one round trip). It does not compress (R4).
- **Distance to the hosting region multiplies all of this.** A cold request costs ~4 round trips
  here (TCP, TLS, and ~2 for the first byte with this Python TLS server; nginx should save one), so
  every 50 ms of extra RTT to an overseas region adds ~200 ms to each cold request. Measure before
  choosing the region (§13).

**Product coverage is not infrastructure reach.** The infrastructure serves any county equally;
the data does not. InSAR covers 5 AOIs (4 in Nairobi, 1 in Mombasa); everywhere else the badge reads
"Not monitored — outside coverage" by design. Commerce discovery is only as dense as the merchants
who join in each area. The fixture places them in six towns, and its density is not a forecast.

---

## 11. Security verification — zero-window revocation under load

**The test suites, on the final code** (this worktree), under the host lock. Infrastructure was
REQUIRED: with `WEESPAS_REQUIRE_AUTH_TESTS=1` and `WEESPAS_REQUIRE_PG_TESTS=1`, a missing Redis or
PostgreSQL fails instead of skipping.

| Suite | Command (abridged) | Result |
|---|---|---|
| Weespas — all, incl. real PostgreSQL (`tests/postgres/`: linearization, races, standby, timeouts, pool exhaustion, outage, migration, request-pool bounds, **the authority engine**) and real Redis | `WEESPAS_REQUIRE_AUTH_TESTS=1 WEESPAS_REQUIRE_PG_TESTS=1 REDIS_URL=<throwaway> pytest` | **805 passed, 0 skipped, 0 failed** (785 before this milestone + 20 new) |
| Commerce — all | `REDIS_URL=<throwaway> pytest` | **951 passed, 1 skipped** — the PostGIS test, which needs its own database: |
| Commerce — PostGIS proximity | `COMMERCE_TEST_PG_URL=<throwaway PostGIS> pytest tests/test_proximity_postgis.py` | **1 passed** |
| InSAR — all | `INSAR_CELERY_BROKER_URL=… INSAR_CELERY_RESULT_BACKEND=<throwaway> pytest` | **232 passed** |
| Cross-service E2E — revocation everywhere; a stale Redis snapshot restored at once; Redis down; every service restarted; account-wide, phone and password revocation; the authority database down and silent; Weespas frozen; lock pressure; mint races; SSE; worker independence; the M2 rollout fence | `downstream_revocation_e2e.py --with-m2` | **71 / 71 checks** |
| Browser — device sessions, account security, with commerce + InSAR | `run-auth-e2e.sh device-sessions.e2e.cjs account-security.e2e.cjs` (`E2E_DOWNSTREAM=1`) | **12 passed**, 4 skipped by design (mobile copies of desktop-only multi-device journeys) |
| A database vanishing under established connections | `unshare -rn … db_partition_check.py --service weespas / commerce` | **6 / 6** pools error in 2.1–7.7 s (on `82f980a`: 0 / 4, all > 45 s) |
| N workers starting at once | `concurrent_startup_check.py --workers 4 --trials 3` | **6 / 6** trials, every worker alive (on `82f980a`: 0 / 6, 3 of 4 died each time) |

New tests this milestone, all included above:
- Weespas: `test_token_signing.py`, `test_analytics_session_middleware.py`, `test_admission.py`;
  `tests/postgres/test_authority_engine.py`; additions to `test_request_pool_bounds.py` (liveness,
  sign-in 503); `test_internal_auth.py`.
- Commerce: `test_sql_cache.py`, `test_db_liveness.py`, `test_admission.py`; per-thread client tests
  in `test_session_authority.py`.
- InSAR: `test_event_loop_offload.py`, `test_admission.py`.
- Changed, not weakened: `test_unmeasured_buildings.py` calls the handlers as functions now that
  they are no longer coroutines — same assertions. The two authority fixtures reset the per-thread
  clients instead of the old shared client.

**Revocation probes ran inside every load phase** (`RevocationProbe`):
1. A fresh device signs in.
2. It is shown accepted by Weespas, commerce and InSAR.
3. It is signed out from a sibling device; every 5th probe is account-wide instead.
4. Immediately after the `DELETE` returns — that is, after the commit — its tokens are presented
   to all three services **concurrently**. Those are the first decisions after the commit.

A **violation** is any 200. **Legitimate-refused** is any 401 on a token that was *not* revoked:
cross-device interference.

| Where | Probes (account-wide) | Revoked tokens answered | Violations | Legitimate refused |
|---|---:|---|---:|---:|
| National scenarios, admission on — launch, 2×, 5×, 10× | 75 (14) | 218 × 401, 7 × 503 | **0** | 0 |
| National scenarios, admission off | 52 | 401 / 503 | **0** | not recorded ¹ |
| Failures under load at 72 rps (two runs) | 56 | 401 / 503 | **0** | not recorded ¹ |
| Failures under load at 35 rps | 51 (8) | 145 × 401, 8 × 503 | **0** | **0** (recorded explicitly) |

¹ These runs predate the explicit counter. The probes they flagged (two) were inspected: a fresh
token answered 503 / transport errors while a dependency was down, or under 10× overload — not a
401.

The decision path itself is unchanged in substance:
- one SQL statement on the primary, now in autocommit, which is the same snapshot semantics;
- no cache;
- 503 when undecidable;
- standby refused;
- admission control can only refuse.

`tests/postgres/test_authority_engine.py` re-proves the linearization point on the production
authority engine (§7).

---

## 12. Reliability and recovery

Failures injected **while the mixed workload runs** at 35 rps — this host's limit at the premium
targets, ~70 % of its saturation throughput (~50 rps):
production topology, admission on, revocation probes running. Each failure was held 6–8 s.
Recovery is the time from restoring the dependency until a signed-in device is answered 200 by all
three services.

| Failure | Recovery | During the failure | Worst wait | Probes / violations |
|---|---:|---|---:|---:|
| Authority PostgreSQL stopped (`-m immediate`) | **1.0 s** | 200 / 503 only | 0.5 s | 8 / 0 |
| Commerce PostgreSQL stopped | **1.6 s** | 200 / 503 only | 0.5 s | 12 / 0 |
| Redis killed | **0.3 s** | 3 × 503 (settlement denylist, fail-closed) | 0.6 s | 12 / 0 |
| Authority process tree killed (master + workers), restarted | **3.4 s** (≈ its import time) | 200 / 503 only | 0.5 s | 11 / 0 |
| `users` locked `ACCESS EXCLUSIVE` (DDL) | **1.1 s** | 200 / 503 only | 6.1 s (sign-in waits on the lock — R5) | 8 / 0 |

The same plan at 72 rps, which is overload on this host, showed recoveries of 2–47 s. Admission
control keeps shedding while the host is overloaded, including the recovery probe; those numbers
measure overload, not recovery. That plan's only non-503 server errors were the sign-in 500s now
fixed (change 10).

**Failure shapes beyond the plan:**
- **A database vanishing under established connections** (`db_partition_check.py`): every pool
  errors in 2.1–7.7 s. It was > 45 s on `82f980a`.
- **N workers starting at once** (`concurrent_startup_check.py`): all survive. On `82f980a`, 3 of 4
  died.
- **Pool exhaustion, lock pressure, statement timeouts and a hot standby**: the existing suites,
  all passing (§11).
- **Service restarts, Redis outage and recovery, account-wide revocation, mint races, SSE streams
  and the M2 rollout fence**: `downstream_revocation_e2e.py --with-m2`, **71 / 71**.

**Committed revocations survive.** A revocation is a committed row in the Weespas database (and its
`revocation_events` log). Every outage above restarted PostgreSQL with crash recovery
(`-m immediate`, fsync on), and the revoked probes stayed refused afterwards. In production, losing
the *primary* needs synchronous replication to keep that guarantee (§13).

**Recovery-time objectives** for the shared authentication service (targets; mechanisms in §13):
- 0 for a single process or host, with ≥ 2 instances behind the load balancer;
- ≤ 60 s for a database primary failover;
- 0 for Redis;
- RPO 0 for revocations (synchronous standby).

---

## 13. Production architecture for the national launch

Proportionate to the modelled workload: **one region, in or near Kenya, two of everything that
serves requests, a managed PostgreSQL primary with a synchronous standby, a CDN for static
assets.** No per-county deployments and no multi-region architecture: county-level reach is a
property of the network path to one well-placed region (§10), not of where servers sit.

**Hosting location.** Users' round-trip time to the region is added to every request (§10: one
cold request costs ~4 RTT before any server work). Prefer a Nairobi-hosted region or data centre
(sub-20 ms RTT for most Kenyan fixed and 4G users, before radio latency). If only an overseas cloud
region is available, expect the measured network cost to grow by roughly 4 × the extra RTT per
cold request. That needs measuring from Kenyan networks before committing (see "Geographic").

**Processes (per region, two availability zones / two hosts minimum):**

| Tier | Launch (≈ 72 rps peak, ×2 headroom) | Notes |
|---|---|---|
| Load balancer / TLS gateway | 2 (managed LB, or nginx pair + VIP) | gzip on JSON (`application/json`, GeoJSON) — not on the binary bundle; HTTP/2 to clients; upstream keep-alive |
| Weespas API | 2 hosts × N uvicorn workers | `uvicorn[standard]` (uvloop + httptools), `--workers` = cores; no `--reload` |
| Session authority (`authority_app`) | 2 hosts × N workers, internal network only | stateless; scale on decisions/s |
| Commerce | 2 hosts × N workers | the feed is its CPU budget |
| InSAR read API | 2 hosts × N workers | DuckDB data is read-only: every worker can serve every request |
| PostgreSQL (Weespas, the authority) | managed primary + synchronous standby in another zone + PgBouncer | `synchronous_commit=on` with the standby, so a committed revocation survives a failover |
| PostgreSQL+PostGIS (commerce) | primary + standby | separate failure domain from the authority |
| Redis | managed, with replica | not in any authorization decision; OTP and rate limits fail closed / open as designed |

N and the host count come from the CPU-cost-per-request figures (§9.2), sized for ≤ 65 % sustained
CPU at the 2× peak.

**Database connections.** Every Weespas worker can open 30 (request pool) + 20 (authority pool),
every commerce worker 30. PostgreSQL's default `max_connections` is 100: at two hosts × four workers
the Weespas database alone would need 400. Put **PgBouncer (transaction pooling)** in front of each
primary, size the per-worker pools to the measured peak in use (§9.2), and keep `max_connections`
for the real backends. The authority pool's autocommit decisions are a single statement each and
fit transaction pooling exactly.

**Failover and the zero-window guarantee.** A revocation takes effect at its COMMIT on the
primary. With asynchronous replication, a failover can lose the last committed transactions — a
revocation the user saw succeed could be undone. Therefore: synchronous replication to the standby
(`synchronous_standby_names`, `synchronous_commit=on`) for the Weespas database, and the authority
keeps refusing standbys at connect (already enforced). After a failover the services reconnect
within seconds (bounded connect, TCP liveness; §12), and the revocation log survives.

**Observability (missing today — required for 99.95 %).** No metrics, tracing or error reporting
exists in any service. Before launch: RED metrics per route (rate, errors, duration — the
Server-Timing attribution used by this benchmark is a ready template), the authority's decision
counters (already exposed on `/health/authority`), pool in-use / waits, PostgreSQL and Redis
exporters, structured logs to a central store, error reporting, and synthetic probes of the
critical journeys from at least one Kenyan network.

**Availability objective: 99.95 % per month** = 21.9 minutes of error budget. Measure it as the
share of good requests (non-5xx, under the latency SLO) on the critical journeys — sign-in,
`/auth/me`, the authority decision, feed, saves, AOIs, buildings. Alert on burn rate (e.g. 2 % of
the monthly budget in an hour). What it requires, and what this repository does not provide yet:
two instances of every tier behind a load balancer, database HA with automatic failover, zero-
downtime deploys (rolling, readiness-gated on `/health/authority`), the monitoring above, an
on-call rota, and a backup / restore drill. **A single-host deployment cannot reach 99.95 %**: one
reboot for a kernel patch spends the month's budget.

**Recovery-time objectives (shared authentication).**

| Failure | RTO target | Mechanism | Evidence |
|---|---|---|---|
| One API / authority process dies | 0 (no user impact) | ≥ 2 instances behind the LB, readiness probe on `/health/authority` | E2E restarts; outage plan (§12) |
| Authority database primary lost | ≤ 60 s | managed failover to the synchronous standby; bounded connect + TCP liveness turn the dead primary into 503 in seconds, then reconnect | db_partition_check (§12); outage plan |
| Redis lost | 0 for authorization | Redis is not in the decision | E2E, outage plan |
| Region lost | hours (DR) | restore from backups in another region | not built |
| Committed revocation lost | never (RPO 0) | synchronous replication; WAL archiving + PITR | requires the HA set-up above |

**Backups.** WAL archiving with point-in-time recovery for both databases (RPO ≤ 5 minutes
outside the synchronous pair), daily base backups kept 30 days, a restore drill before launch and
quarterly. The revocation log (`revocation_events`) is part of the Weespas database.

**Edge and caching.** The frontend's static build on a CDN. API responses are per-user and
authorized on every request — no CDN caching of authenticated API responses, and no cache of
authorization decisions (the guarantee). The InSAR bundle is the same bytes for everyone viewing an
AOI but is served behind authorization and metering; keep it origin-served with its ETag (a 304
costs one RTT and 0 bytes) unless a signed-URL design is adopted later.

---

## 14. Outstanding risks and recommendations

**Before launch (conditions):**
1. **No production environment exists.** Nothing in this repository deploys a service: no process
   manager, no load balancer, no second instance, no database HA, no backups. Every launch number
   above rests on the architecture in §13 being built.
2. **No observability.** No metrics, tracing or error reporting in any service. A 99.95 % objective
   cannot be operated, or even known, without it.
3. **Not measured from Kenya.** §10 is emulation. Before launch, measure DNS, TCP, TLS, TTFB and
   transfer from real mobile networks in at least Nairobi, Mombasa, Kisumu, Eldoret and Garissa
   (RIPE Atlas probes, a synthetic-monitoring vendor with Kenyan nodes, or test phones on
   Safaricom / Airtel / Telkom) against the chosen hosting region.
4. **No adoption forecast.** The model (§8) is assumptions. Replace them with the business's
   forecast and re-read §9.2: capacity is ≈ 1,389 MAU per sustainable rps at the modelled shape.
5. **PostgreSQL connections.** Without PgBouncer, horizontal scaling exhausts `max_connections`
   before CPU (§9.2).
6. **Synchronous replication for the Weespas database.** Without it, a failover can lose committed
   revocations (§13).

**Product-path recommendations, measured but not implemented (owners' decisions):**
- **R1 — commerce feed: two-phase candidate load.** Score the ≤ 500 candidates on the columns the
  score needs, then load the full rows of the page only. ORM hydration is ~27 % of the feed's CPU,
  and the feed is ~24 % of all requests and commerce's largest cost. It changes no ranking input,
  but it touches the ranking path, so it is out of this milestone's scope.
- **R2 — InSAR: materialise the "latest per building" view at startup**, as the bundles already
  are. Measured 26.3 → 4.2 ms per viewport query, with identical results. Trade-off: `/buildings`
  then sees a pipeline refresh at the next restart, as the bundles already do.
- **R3 — a statement timeout for the request pool's other queries** (a generous one, e.g. 15 s).
  Today only the authorization decision and the analytics write are bounded, so sign-in waits out a
  DDL lock on `users` (6.1 s measured). Admission control stops that from cascading.
- **R4 — the InSAR bundle (~0.8–1.1 MB) on slow links.** It does not compress (packed floats). On
  an emulated weak 3G link it costs ~8.9 s, on 2G ~44 s (§10). Consider a lighter first-paint payload, or quantised
  arrays — a data-format decision.
- **R5 — sign-in cost.** bcrypt-12 is ~350 ms of CPU per sign-in. There is no refresh token, so
  every user-hour costs one. Sign-in is ~2 % of requests but about **half of Weespas' own CPU**
  (1 in ~10 Weespas requests × ~350 ms, of ~71 ms average per Weespas request). Keep the
  cost; size for it. A refresh-token design would be an authentication change, a separate
  milestone.
- **R6 — `demo.duckdb` portability.** Its views hard-code absolute Parquet paths. Production InSAR
  data must be built on, or relative to, its host.

**Residual technical risks:**
- The admission bound is per worker (12 by default). Too low sheds below capacity; too high lets
  latency grow before shedding. It must be **set from production measurements per tier**. 12
  measured well here (no shedding at 35 rps; goodput held at overload).
- Every number is from one laptop that throttles (its CPU probe varied 2.5× between phases). The
  conclusions rest on comparisons and on CPU-per-request, not on absolute throughput.
- Beyond ~1.5× this host's capacity, the load generator was the bottleneck (§9.1). 2× and 5× at the
  premium targets are **not demonstrated**; they are sized.

---

## 15. Acceptance criteria and recommendation

| # | Criterion | Status | Evidence |
|---|---|---|---|
| 1 | Reproducible performance measurements of the current implementation | **PASSED** | §3 harness and commands; 3 interleaved rounds; raw JSON in `results/launch/` |
| 2 | The overall cost of authoritative revocation is understood | **PASSED** | Inherent: one PK read + one internal round trip (~1 ms PG CPU, sub-ms RTT). The rest was avoidable overhead, attributed (§2, §6); reproduced against `5653671` / `fe38240` / `82f980a`, 3 rounds (§4) |
| 3 | Avoidable bottlenecks identified and addressed where justified | **PASSED** | 10 changes, each measured before and after (§7); R1–R6 measured, not implemented (owners' decisions) |
| 4 | Capacity envelopes for Weespas, commerce and InSAR | **PASSED** | Per-tier CPU per request, sizing per scenario, first resource to saturate (§9) |
| 5 | A transparent nationwide traffic model | **PASSED** | §8: assumption-labelled, linear, with the MAU-per-rps conversion |
| 6 | Premium targets met at the forecast launch peak and at 2× | **NOT DEMONSTRATED — BLOCKED** | This host meets every target to **35 rps** (§9.1), half the 72 rps launch peak. Launch and 2× are **sized** (§9.2: 16 vCPU), not measured; that needs the §13 environment and a separate load generator |
| 7 | A credible path to much higher adoption without redesign | **PASSED** | Stateless tiers scale horizontally; growth (1M MAU, 720 rps) ≈ 71 cores at 65 %, before R1/R2; PgBouncer the prerequisite (§9.2, §13) |
| 8 | Geographic performance measured where possible; gaps documented | **NOT VERIFIED** (no Kenyan network was available; emulated only) | §10: the network's share of the wait under five emulated link classes; the measurement plan in §14, item 3 |
| 9 | Security, failure and recovery tests continue to pass | **PASSED** | 805 + 951 (+1) + 232 tests, E2E 71/71, browser 12/12, partition 6/6, startup 6/6 — nothing skipped that needed infrastructure (§11) |
| 10 | No optimization weakened per-device revocation | **PASSED** | Same decision; 234 probes under load, overload and failures, 0 violations, 0 legitimate refusals where recorded; every revocation suite passes (§11) |
| 11 | Production deployment requirements and operational risks documented | **PASSED** | §13, §14 |

### Recommendation: **READY WITH CONDITIONS**

The code and the architecture are suitable for a nationwide launch:
- One region.
- Stateless services that scale horizontally.
- Authoritative, zero-window revocation that held under every failure and overload measured.
- Bounded failure everywhere: no hang, no 500, no cascade.
- Per-request costs that size to a modest deployment (16 vCPU at the launch and 2× peak).

What does not exist yet is the platform to run it on. **Launch only after each condition below is
met and shown:**

1. **C1 — Build the §13 environment**, sized from §9.2: ≥ 2 hosts per tier behind a load balancer;
   PostgreSQL primary + **synchronous** standby with automatic failover; PgBouncer; Redis with a
   replica; backups with a tested restore.
2. **C2 — Demonstrate the premium targets there**, at the launch peak (72 rps) and at 2× (144 rps,
   sustained), with a separate load-generation host. Show the 5× burst shed promptly and recovered,
   with revocation probes running, as in this report.
3. **C3 — Observability**: RED metrics per route, authority decision counters, pool and database
   metrics, centralized logs, error reporting, alerts on the 99.95 % error budget's burn rate.
4. **C4 — Measure from Kenya**: DNS, TCP, TLS, TTFB and transfer from real mobile networks, in at
   least five regions, against the chosen hosting region (§14, item 3).
5. **C5 — Replace the workload assumptions** with the business's forecast; re-size with §9.2.
6. **C6 — Set the admission bound per tier** from the C2 measurements.
7. **C7 — Install the measured runtime dependencies** (`uvloop`, `httptools`) and run no
   `--reload` in production: N workers per host, verified alive after every deploy (§12).

---

# Appendix — M3 authorization benchmark (recorded 2026-11-05, `auth_bench.py`)

Kept as recorded. It measured three probe endpoints, with fsync **off** and one process per
service. It is superseded by the report above, which reproduces its comparison with fsync on, on
product journeys, in §4.


Produced by `dev/bench/auth_bench.py` (methodology in its docstring). Raw output is in
`results/`. The baseline was run from a pristine `git archive 5653671` with the same harness file.

### Environment and caveats

- One host: 8 vCPU WSL2 (Linux 6.6), PostgreSQL 14 (two clusters: Weespas / commerce), Redis
  6.0.16. One uvicorn process per service, as in `dev/`.
- **The load generator runs on the same machine** (Python asyncio + httpx), and so do every
  service and both databases. Absolute numbers are for comparison only; they are not production
  capacity.
- The Weespas and commerce venvs have no `httptools` / `uvloop`, so uvicorn runs its pure-Python
  HTTP stack. InSAR's venv has both.
- Repeating a run back to back varies by about ±20 %.
- Workload: 10 accounts × 3 devices. Closed loop, 15 s measured after a 2 s warm-up. Outage phases
  run 5 s, count every request, and use a 10 s client timeout.

### Steady state (c16 = 16 concurrent clients)

| Endpoint | Baseline `5653671` | M3, main app is the authority | M3, dedicated authority ×2 |
|---|---|---|---|
| Weespas `GET /auth/me` | 48.6 rps · p50 317 / p95 459 / p99 569 ms | 55.4 rps · 279 / 387 / 506 | 51.0 rps · 307 / 413 / 476 |
| commerce `GET /me/saves` | **120.1 rps · 128 / 195 / 238** | 64.9 rps · 222 / 432 / 557 | **75.1 rps · 204 / 314 / 396** |
| InSAR `GET /aois` | **151.5 rps · 99 / 149 / 178** | 81.1 rps · 189 / 292 / 324 | **93.5 rps · 168 / 238 / 266** |

Weespas database cost per downstream (commerce / InSAR) request:
- **Baseline:** about 0 transactions, plus about 1 Redis command (MGET).
- **M3:** about 2.0 transactions — the pool pre-ping, plus one transaction holding the single
  decision SELECT — and 3–10 rows read. No Redis.

Peak connections to the Weespas database during downstream load: 10 in the baseline (the idle
request pool), 26–29 with M3 (the request pool plus the fixed 20-connection authority pool).

### Under pressure (c64)

| Endpoint | Baseline | M3, main | M3, dedicated ×2 |
|---|---|---|---|
| Weespas `/auth/me` | **0 completed**: deadlock (below) | 54.1 rps, all 200, p50 1.1 s | 50.5 rps, all 200 |
| commerce `/me/saves` | 132 rps but **100 % 503** | 65.1 rps, all 200, p50 0.9 s | 69.1 rps, all 200 |
| InSAR `/aois` | 124 rps, **91 % 503** | 75.9 rps, all 200 | 49.3 rps, all 200, p95 3.3 s |

### Outages (c16)

| Condition | Baseline | M3 |
|---|---|---|
| Redis killed | commerce / InSAR **100 % 503** (no store, so no checkpoint); Weespas 200 | commerce / InSAR / Weespas **all 200**: Redis is not in the decision |
| Weespas database stopped | Weespas: **500s and dropped connections**; commerce / InSAR 503 | **503 everywhere**, clean (`authorization_unavailable`), p50 ≈ 115–170 ms |

### The authority alone (`--only-authority`: load `POST /internal/auth/introspect` directly)

| Authority topology | c16 | c64 |
|---|---|---|
| Main app, 1 process | 107 decisions/s · p50 145 ms | 73/s · p50 686 ms |
| Dedicated, 1 process | 142/s · p50 108 ms | 36/s · p95 4.6 s (thrashing) |
| Dedicated, 1 process, with the concurrency limiter (final code) | 146/s · p50 106 ms | 57/s · p50 738 ms |
| Main app, 1 process, with the limiter (final code) | 86/s · p50 183 ms | 70/s · p50 657 ms |
| Dedicated, 2 processes (before the limiter) | 219/s · p50 68 ms | 110/s · p50 368 ms |

Every row is 100 % 200. Each decision costs two Weespas transactions.

### What changed while optimizing, and why

1. **11 → 4 statements per decision.** The first M3 run (`results/m3-initial-before-fixes.json`)
   showed about 5.6 transactions per downstream request. Statement logging of 20 sequential
   introspections found two causes:
   - The endpoint rolled back before reading the decision's fields. That expired the ORM objects,
     which were then re-SELECTed in a second transaction.
   - An engine-level `isolation_level="READ COMMITTED"` sent a `SET` on every checkout. It was
     redundant: READ COMMITTED is PostgreSQL's default.

   Now each decision is pre-ping, BEGIN, the one decision SELECT, and ROLLBACK on return.
   Sequential latency went from 17.5 to 9.0 ms per call.
2. **A fixed-size authority pool** (`AUTHORITY_DB_POOL_SIZE=20`, `MAX_OVERFLOW=0`). SQLAlchemy
   closes an overflow connection when it is returned, so a 10 + 10 pool reconnected (a new
   PostgreSQL backend) for every request beyond 10 concurrent.
3. **A dedicated authority process** (`PE.weespas.authority_app`). On this host the main app's
   browser middleware stack costs about 3 ms per request, even on a skipped path. Sequential cost
   per decision dropped from 9.3 to 6.8 ms, and browser load no longer delays downstream
   decisions.
4. **A concurrency limiter** on the introspection endpoint (pool-size decisions at a time per
   process, the rest wait on the event loop). One process at c64 recovered from 36 to 57
   decisions/s.
5. **The analytics middleware's database write moved off the event loop.** This fixes the
   baseline's c64 deadlock. The deadlock happened because the blocking upsert ran on the event
   loop, so dependency teardown could not return pooled connections, and requests stalled until
   the 30 s pool timeout. In the baseline the stall also starved the in-process revocation
   worker, so the Redis checkpoint lapsed and commerce / InSAR answered 503 to everyone.

### The regression, stated plainly

At c16 with the recommended topology (dedicated ×2), commerce throughput is **−37 %** and p50
latency **+59 %** against the baseline. InSAR is −38 % / +69 %. Weespas' own routes are unchanged
(they already decided from the database).

The cause is inherent to the guarantee: every downstream request now waits for an HTTP round trip
plus one PostgreSQL primary-key read, where it used to read one Redis key. On this host the
authority also competes for the same 8 cores as the services and the load generator.

Under pressure and in failure the comparison reverses:
- the baseline loses Weespas entirely at c64, and commerce / InSAR with it;
- M3 keeps serving 200s;
- a Redis outage no longer takes commerce / InSAR down.

**What closes the gap without touching the guarantee:**
- **More authority processes** (scales roughly linearly: 142 → 219 decisions/s from 1 → 2
  processes at c16). The authority is stateless; each decision is a primary-key read on the
  primary.
- **`uvicorn[standard]`** (`httptools` + `uvloop`) for the Weespas, authority and commerce
  processes. Not installed here, so not measured.
- **A dedicated host** for the authority, separate from the load.

**Considered and rejected:** reading the authority's PostgreSQL directly from commerce / InSAR,
which saves the HTTP hop, would give database credentials to InSAR (SECURITY.md §11.12). Caching
positive answers would re-open the window this milestone closes.

---

# Appendix — Production Readiness Baseline (recorded 2026-11-07)

**Reused, not repeated.** Every result above (capacity, authorization latency, revocation under load,
recovery from outages) stands. The Production Readiness Baseline changes none of the measured request
paths' queries: the database role separation changes WHICH role runs the same statements (privilege
checks are per statement in PostgreSQL either way, on catalogue data cached per backend), start-up
verification runs once per process, and backups run in their own process. One change does sit on every
request: the request-correlation / metrics middleware (`ops/observability.py` `RequestContext`,
`weespas/core/metrics.py`) and the JSON access record. That is the only thing measured here.

**Method** (`dev/bench/observability_overhead.py`): one process, one app object, same SQLite database
and token; variant A = the shipped app with `RequestContext` removed from its middleware list, B = as
shipped. Full ASGI stack in-process (httpx `ASGITransport`, no sockets). Production logging (JSON to
stderr → /dev/null) in both. 3 000 measured requests per run after 200 warm-up, 3 runs per variant,
interleaved A B A B. Concurrency 1 and 8 (8 < the admission limit of 12; at 16 admission control shed
~25 % of requests in BOTH variants, confounding the first attempt). Host: the same WSL2 laptop as above
(i7-8665U, 8 threads), Python 3.10.12, load average 1.3–2.5 from other processes.

| Route, concurrency | A median / P95 ms | B median / P95 ms | P95 Δ | Throughput A → B | Δ | Errors |
|---|---|---|---:|---|---:|---:|
| `/health` c1 | 2.190 / 4.045 | 2.197 / 3.705 | −8.4 % | 407.5 → 414.9 | +1.8 % | 0 / 0 |
| `/health` c8 | 16.62 / 27.56 | 17.55 / 28.41 | +3.1 % | 424.2 → 397.9 | −6.2 % | 0 / 0 |
| `/api/v1/auth/me` c1 | 9.588 / 14.19 | 9.884 / 14.99 | **+5.7 %** (+0.81 ms) | 98.2 → 96.2 | −2.0 % | 0 / 0 |
| `/api/v1/auth/me` c8 | 129.6 / 197.3 | 136.8 / 206.7 | +4.8 % | 60.7 → 56.8 | **−6.4 %** | 0 / 0 |

**Run-to-run spread within ONE variant exceeds these differences**: `/auth/me` c8 throughput A
54.2–61.1, B 52.8–64.6 req/s; `/health` c8 P95 A 25.6–41.4 ms. The deterministic cost of the
middleware itself (`--micro`: 20 000 calls × 3 around a no-op ASGI app, metrics + one JSON access record
with redaction to /dev/null) is **69 µs per request** (60–73) — 0.7 % of the `/auth/me` median at c1.
Before two optimizations made during this measurement (skip the redaction regexes for text that cannot
contain a secret; a cheaper timestamp) it was 115–146 µs.

**Verdict against the proposed budgets (P95 ≤ +5 %, throughput ≤ −5 %, 0 new errors): NOT VERIFIED.**
0 new errors and 0 pool failures (MET). Two of eight indicators are nominally past 5 % and the other six
inside it, with the noise of this host larger than the effect; the measured per-request cost (69 µs)
predicts ≤ 1 % on authenticated routes. A conclusive answer needs a quieter, dedicated host (or ≥ 10
runs per variant) — recorded as an open item, not as a pass.

---

# Appendix — Backup credential hardening (recorded 2026-11-07)

**What changed on the backup path:** the backup role's access (pg_read_all_data → explicit grants,
BYPASSRLS), and `pg_backup` now (a) checks its credential before dumping, (b) records every large
object's SHA-256 and every sequence's state in the manifest. `pg_dump` / `pg_restore` invocations,
format and compression are unchanged.

**Method** (`dev/bench/backup_credential_bench.py`): one throwaway PostgreSQL 14.24 cluster (fsync on),
`pg_dump` 14.24, the same disk. Two databases with IDENTICAL deterministic content — the Weespas schema
plus 500 000 `search_logs` rows (fingerprint `500000:762841615608921381910` in both; `search_logs`
151 MiB, database 162 MiB) — `bench_pre` provisioned / installed by the previous release's own code
(`git archive c3493b4`; backup role member of `pg_read_all_data`), `bench_post` by this tree (no
membership). Pairs interleaved pre, post, …; each run: that release's own `pg_backup` as that database's
backup role (wall time; custom format, `--compress=6`, gpg AES-256), then decrypt + `pg_restore
--single-transaction --exit-on-error` into an empty database (timed separately), then every row count
and the content fingerprint compared. Host: WSL2 laptop, i7-8665U 8 threads, load average 1.9–3.4 from
other processes during the runs.

| Campaign | Metric | pre median (min–max) | post median (min–max) | post / pre |
|---|---|---|---|---:|
| A, 7 pairs | backup tool wall, s | 10.90 (8.36–12.81) | 12.30 (8.92–14.60) | **112.9 %** |
| | pg_dump only, s | 8.14 (5.03–8.30) | 8.03 (5.41–10.57) | 98.6 % |
| | restore (pg_restore), s | 8.08 (5.84–10.02) | 7.99 (6.27–9.87) | 98.9 % |
| | throughput, MiB/s (database size / backup wall) | 14.86 | 13.17 | 88.6 % |
| B, 15 pairs | backup tool wall, s | 11.05 (7.23–13.42) | 10.03 (7.61–14.39) | **90.7 %** |
| | pg_dump only, s | 7.50 (4.89–8.45) | 6.46 (4.94–10.26) | 86.1 % |
| | restore (pg_restore), s | 7.38 (4.27–9.18) | 6.69 (4.87–10.20) | 90.6 % |
| | throughput, MiB/s | 14.65 | 16.16 | 110.3 % |
| both | encrypted artifact, bytes | 27 950 677 | 27 950 942 | 100.0 % (+265 B: the GRANT entries) |
| both | integrity | 22 / 22 | 22 / 22 | row counts + fingerprint equal (44 / 44 restores) |

Campaign B per-pair differences (post − pre): backup median +0.18 s (post slower in 8 / 15 pairs),
pg_dump −0.23 s, restore +0.17 s; standard deviation within a variant ≈ 2 s (backup), 1.5 s (restore).
The deterministic cost the change adds — the credential check, timed directly — is 0.05 s warm,
0.47 s in a fresh process (SQLAlchemy import + ~20 catalog queries), fixed per run, independent of
database size. P95 not reported (15 observations per variant < 20).

**Verdict against the proposed budget (post median ≤ 110 % of pre):** restore **MET** in both campaigns
(98.9 %, 90.6 %); `pg_dump` itself unchanged (98.6 %, 86.1 %). End-to-end backup duration: 112.9 % in A,
90.7 % in B — the campaigns disagree in direction and the host's run-to-run spread (±25 %) is ~10× the
measured fixed overhead, so the backup-duration budget is **NOT VERIFIED** at ±10 % resolution here.
The attributable overhead (≤ 0.5 s per run) is ~4 % of this 162 MiB database's backup and shrinks with
size.

---

# Appendix — InSAR dataset generations (recorded 2026-11-07, baseline `f79a601`)

**Method** (`dev/bench/insar_dataset_bench.py`): the backend's current data (5 AOIs, 6 200 buildings,
148 800 time-series rows, 55 800 environmental rows, 9.9 MB), read-only. Three INTERLEAVED rounds of
baseline (`git archive f79a601`, legacy `data/demo.duckdb`) and current code, each round 10 DB builds,
10 cold API starts (fresh process: import + lifespan incl. every bundle; peak RSS = ru_maxrss), and a
uvicorn bundle load (1 client × 200, then 10 concurrent clients × 1 000 GET /aoi/{code}/bundle over the 5
AOIs after 50 warm-ups); plus 60 pointer publications alternating two prepared generations. Host:
i7-8665U 4C/8T, 7.6 GiB, WSL2 Ubuntu 22.04, Python 3.10.12, DuckDB 1.5.6. **Another session loaded the
host throughout (load average 6–14, peaks 32); rounds were interleaved so both builds saw it.**

| Metric | Baseline (3 rounds: per-round median) | After | Target | Verdict |
|---|---|---|---|---|
| DB build path, median ms | 268 / 358 / 303 (build_duckdb) | 1 006 / 1 116 / 1 109 total = Parquet validation 35–41 + DuckDB build 285–322 + manifest (counts, checks, SHA-256) 323–353 + full re-validation from disk 348–370 | ≤ +20 % | **NOT MET** (+~250 %; the DuckDB build itself is unchanged; the rest is the new validation, not weakened) |
| Pointer publication, ms | — | median 9–13, **P95 33–40**, max 47 (60 per round) | P95 ≤ 100 | **MET** |
| Cold start, median ms | 1 903 / 2 409 / 2 203 | 2 293 / 2 709 / 2 669 | ≤ +10 % | **NOT MET** (+~21 % median of rounds): startup now verifies every artifact checksum and the row evidence |
| Cold start P95 | n = 10 per round: not reported (needs ≥ 20); round maxima 2 126 / 3 052 / 2 580 vs 2 429 / 3 009 / 4 022 | | ≤ +10 % | **NOT VERIFIED** |
| Peak RSS, MiB | 299–300 | 315–320 | ≤ +15 % | **MET** (+6 %) |
| Bundles c10, P95 / P99 ms | 103 / 133, 118 / 161, 135 / 191 | 124 / 163, 107 / 149, 114 / 180 | P95 ≤ 100, P99 ≤ 250, ≤ +10 % P95 | P99 **MET**; P95 regression **MET** (median of rounds 118 → 114); P95 ≤ 100 **NOT MET** before or after on this loaded host |
| Bundles c10 errors | 0 / 3 000 | 0 / 3 000 | 0 % | **MET** |
| Single client P95 ms | 13.8 / 17.5 / 13.4 | 13.7 / 15.3 / 20.8 | — | recorded |

Two optimizations came from this measurement, both keeping every check: the database checks became
one grouped query per check instead of six per AOI (≈ 280 → 30 ms), and the API validates through its
serving connection instead of opening a second one.

---

# Appendix — InSAR dataset milestone: performance, scalability, integrity (recorded 2026-11-07, baseline `7d30e6f`)

**Status: PARTIAL.** Generation was measured at every scale (3 interleaved rounds). The API
cold-start campaign, the 3,000-request / 5-minute / 10-minute load runs and the 10× / 50× / 100×
scale tests were **not completed** (§F); the figures for them below are preliminary and labelled.

**Variants** — three backend trees, the same interpreter and libraries: `orig` = `f79a601` (no
dataset generations: `seed_synthetic.build_duckdb`), `base` = `7d30e6f` (generations, first
implementation), `new` = this change. **Host**: i7-8665U 4C/8T, 7.6 GiB, WSL2 Ubuntu 22.04, Python
3.10.12, DuckDB 1.5.6, pyarrow 25.0.1, shapely 2.1.2. Shared with other sessions: every run held the
host benchmark locks and was gated on < 1.3 foreign cores, re-run above 1.5 (none needed; foreign
cores per round in the table). The CPU-speed probe varied 19–73 ms between rounds (thermal / load).

**Fixtures** (`dev/bench/insar_fixture.py`; counts in `results/insar-dataset-milestone/fixture-x*.json`):
1× = the representative fixture, regenerated from code by `seed_synthetic` and **byte-identical,
table for table, to the legacy `backend/data/parquet`** the previous appendix used (checked). 10× /
50× / 100× are **SYNTHETIC BENCHMARK** sizes: K copies of every building per AOI (same 5 AOIs,
partitioning, 24 monthly / 9 quarterly / 24-epoch rows per building, ids + K·10⁶, footprints moved
≤ 4.5 m, deformation × [0.99, 1.01], coherence × [0.994, 1]). They are engineering stress sizes, not
Weespas coverage.

**Commands** (InSAR venv, repository root):

```bash
python dev/bench/insar_fixture.py --out $F --scales 1,10,50,100
python dev/bench/insar_scale_bench.py generation --fixtures $F --scales 1,10,50,100 --rounds 3 \
    --variant orig=$ORIG --variant base=$BASE --variant new=InSAR-Final-main/backend --out generation.json
python dev/bench/insar_scale_bench.py api        (same arguments) --endpoint-requests 200 --out api.json
python dev/bench/insar_load_bench.py --tree InSAR-Final-main/backend --variant new --data $DATA --warmup 300 \
    --phase requests:3000:16:18.6 --phase sustained:300s:16:18.6 --phase elevated:600s:32:37.1 \
    --phase capacity-c16:60s:16 --phase capacity-c32:60s:32 --out load-new.json
INSAR_SCALE_TEST_FACTORS=10,50,100 python -m pytest tests/test_scale_generation.py      # from backend/
python dev/bench/summarize_insar.py RESULTS_DIR                                          # these tables
```

Per repetition (generation): prepare a candidate, write every partition (zstd; "geoparquet"),
finalize, publish (`activate(validated=True)`), then time a stand-alone `validate_generation`
("validate", what `activate` / the CLI run). `orig`'s finalize = `build_duckdb` exactly as the
previous appendix measured it. 1×: 5 warm-ups + 30 measured per round; 10×: 2 + 10; 50× / 100×:
1 + 3 (the operation does not permit 30 at those sizes in this session). Peak RSS: VmHWM reset before
finalize; "before" is the process's RSS at that moment (it has just read the fixture). Raw:
`results/insar-dataset-milestone/generation.json` (`generation-superseded-run1.json` is a stopped
first run on code without the two scale fixes below; kept for transparency, not used).

### A. Generation per scale (median of per-round medians; rounds listed)

| Scale | Rows (b / ts / env / coh) | Parquet MB | Variant | finalize ms (rounds) | min–max | publish ms P95 | validate ms | end-to-end ms | finalize CPU s | peak RSS MiB (before → peak) | generation MB | peak extra disk MB | foreign cores |
|---|---|---:|---|---|---|---:|---:|---:|---:|---|---:|---:|---|
| 1× | 6,200 / 148,800 / 55,800 / 6,200 | 10 | orig | **367** (367 / 387 / 359) | 254–666 | — | — | 677 | 1.20 | 415 → 439 | 10.2 | 0.02 | 0.54 / 0.51 / 0.54 |
| 1× | 6,200 / 148,800 / 55,800 / 6,200 | 10 | base | **1,125** (1,125 / 1,116 / 1,165) | 770–2,086 | 70.1 | 359 | 1,457 | 4.17 | 416 → 465 | 10.5 | 0.00 | 0.56 / 0.58 / 0.57 |
| 1× | 6,200 / 148,800 / 55,800 / 6,200 | 10 | new | **455** (455 / 479 / 440) | 302–684 | 55.5 | 210 | 727 | 1.00 | 426 → 494 | 10.5 | 0.00 | 0.4 / 0.42 / 0.42 |
| 10× | 62,000 / 1,488,000 / 558,000 / 62,000 | 73 | orig | **261** (407 / 259 / 261) | 228–705 | — | — | 1,554 | 1.15 | 492 → 573 | 73.7 | 0.02 | 0.5 / 0.36 / 0.39 |
| 10× | 62,000 / 1,488,000 / 558,000 / 62,000 | 73 | base | **1,448** (1,448 / 1,489 / 1,413) | 1,339–1,753 | 38.4 | 599 | 2,694 | 5.04 | 482 → 546 | 73.9 | 0.00 | 0.48 / 0.44 / 0.44 |
| 10× | 62,000 / 1,488,000 / 558,000 / 62,000 | 73 | new | **747** (752 / 747 / 701) | 667–1,014 | 19.2 | 570 | 2,024 | 3.40 | 628 → 836 | 73.9 | 0.00 | 0.32 / 0.27 / 0.35 |
| 50× | 310,000 / 7,440,000 / 2,790,000 / 310,000 | 327 | orig | **283** (283 / 299 / 282) | 262–336 | — | — | 4,709 | 1.16 | 606 → 674 | 327.3 | 0.02 | 0.32 / 0.35 / 0.38 |
| 50× | 310,000 / 7,440,000 / 2,790,000 / 310,000 | 327 | base | **3,713** (3,713 / 3,635 / 3,752) | 3,625–4,017 | 9.4 (median) | 1,753 | 8,155 | 10.73 | 603 → 762 | 327.6 | 0.00 | 0.39 / 0.39 / 0.37 |
| 50× | 310,000 / 7,440,000 / 2,790,000 / 310,000 | 327 | new | **3,167** (3,145 / 3,167 / 3,614) | 2,987–3,823 | 13.4 (median) | 2,587 | 7,646 | 17.64 | 697 → 1,058 | 327.6 | 0.00 | 0.32 / 0.33 / 0.27 |
| 100× | 620,000 / 14,880,000 / 5,580,000 / 620,000 | 644 | orig | **333** (333 / 436 / 299) | 268–547 | — | — | 9,903 | 1.30 | 752 → 812 | 644.9 | 0.02 | 0.36 / 0.38 / 0.36 |
| 100× | 620,000 / 14,880,000 / 5,580,000 / 620,000 | 644 | base | **7,252** (8,131 / 7,252 / 6,921) | 6,803–8,301 | 8.6 (median) | 3,119 | 16,423 | 20.21 | 758 → 903 | 645.2 | 0.00 | 0.41 / 0.38 / 0.39 |
| 100× | 620,000 / 14,880,000 / 5,580,000 / 620,000 | 644 | new | **6,541** (6,541 / 6,245 / 6,643) | 6,229–7,121 | 14.7 (median) | 5,121 | 15,651 | 37.57 | 864 → 1,393 | 645.2 | 0.00 | 0.36 / 0.34 / 0.33 |

#### Stages of `new` finalize (median ms over all measured repetitions)

| Scale | parquet_validation | engine | database_build | database_validation | checksum_wait | manifest | verification | finalization | total | checksum_busy | verification_checksum | geoparquet | prep | publish |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1× | 21.1 | 23.2 | 148.1 | 127.8 | 0.0 | 52.1 | 50.6 | 4.9 | 449.2 | 29.6 | 26.8 | 199.5 | 1.2 | 33.4 |
| 10× | 21.6 | 20.3 | 86.0 | 448.4 | 0.1 | 32.2 | 109.8 | 3.7 | 737.1 | 80.6 | 86.5 | 1,088.3 | 1.5 | 12.7 |
| 50× | 37.3 | 21.6 | 109.5 | 2,550.9 | 0.0 | 58.0 | 396.6 | 14.8 | 3,166.0 | 2,089.5 | 375.8 | 3,727.7 | 1.3 | 13.4 |
| 100× | 56.4 | 22.2 | 144.6 | 5,286.4 | 0.0 | 58.3 | 821.0 | 14.9 | 6,540.3 | 4,788.6 | 802.6 | 7,686.0 | 1.2 | 14.7 |

#### Stages of `base` (7d30e6f) finalize (median ms)

| Scale | parquet_validation | database_build | manifest | generation_validation | total | geoparquet | publish |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1× | 40.2 | 363.8 | 326.4 | 372.5 | 1,135.4 | 226.0 | 48.7 |
| 10× | 32.9 | 229.0 | 606.6 | 567.1 | 1,447.4 | 1,060.0 | 20.0 |
| 50× | 43.6 | 220.3 | 1,769.5 | 1,687.9 | 3,713.2 | 3,664.7 | 9.4 |
| 100× | 64.6 | 230.9 | 3,465.3 | 3,278.3 | 7,083.4 | 7,717.3 | 8.6 |


**Reading it.**

* **The 1× regression is corrected relative to `7d30e6f`** — 1,125 → 455 ms (−60 %), with every check
  kept and more added — **but not to the ≤ 120 % target against `orig`**: 455 / 367 = **124 %**
  (run 2). The superseded run 1 (on the same `orig`, slightly different validation code) gave 391 /
  363 = 108 %. The difference is I/O, not CPU: `database_build` (128–172 ms) and `manifest`
  (21–52 ms) are dominated by the first fsyncs after 10 MB of Parquet was just written (ext4 ordered
  mode flushes it) — `orig`'s close pays the same flush inside its 367 ms. The previous appendix's
  268 / 358 / 303 ms baseline was **reproduced only approximately** (367 / 387 / 359 here, a
  different, write-then-build procedure and a hotter host); a bare repeated `build_duckdb` loop gave
  178–261 ms. The 364 ms threshold is therefore not used; the like-for-like ratio is.
* **Where `7d30e6f` lost its time** (profiled): loading DuckDB's `spatial` extension (~130 ms per
  instance) three times per finalize — build, manifest-stage checks, full re-validation — and every
  database check run twice. The checks themselves cost ~30 ms (database) + ~20 ms (evidence) +
  ~30 ms (SHA-256). `new`: no extension at all (§9 of docs/DATASETS.md), one engine, each check once,
  concurrent, hashing overlapped.
* **Scaling.** `orig` is flat (views only, no validation): it is no baseline above 1×. Against
  `base`, `new` is faster at every scale (−48 % at 10×, −15 % at 50×, −10 % at 100×) while checking
  far more (§7 evidence rules). Generation time is ~linear in rows above 10×; the longest stage is
  database validation, and in it the footprint validity pass (shapely creates geometry objects
  under the GIL: ~0.8 s per 310 k footprints). Disk: the generation is the Parquet + 0.3 MB; no
  extra temporary disk was observed (DuckDB never spilled).
* **Resources at scale — NOT MET.** Peak RSS of finalize exceeds `base` by +6 % at 1×, but +53 % at
  10×, +39 % at 50× and +54 % at 100× (absolute 494 / 836 / 1,058 / 1,393 MiB), and finalize CPU
  is 1.6–1.9× `base` above 10× (concurrent checks + the geometry pass). Stand-alone validation is
  also slower than `base` above 10× (2.6 s vs 1.8 s at 50×). Two scale fixes were already made from
  this measurement (the time-series grid check without a per-building DISTINCT: 1.35 s / +569 MiB →
  0.40 s / +103 MiB at 50×; geometry in parallel batches). A DuckDB memory limit does not reduce
  the peak (it is not DuckDB buffer memory). Next: profile the remaining peak (geometry batch size,
  per-thread allocator arenas of the concurrent checks), make the validation concurrency
  scale-aware, and validate only partitions whose checksums differ from an already-validated
  generation (carried-over AOIs are byte-identical).
* **Publication**: P95 55.5 ms at 1× (`base` 70.1 ms); 13–15 ms medians at scale (`base` 9–20 ms):
  four fsynced steps (intent, pointer, commit, clear) instead of two.

### B. API startup (1×) — preliminary, NOT VERIFIED (ad-hoc, 2–3 samples per variant)

Fresh process: `import app.main` + lifespan, TestClient (as the previous appendix). Before the
forked validator the in-process validation raised peak RSS to 343–409 MiB (+16–37 % over `orig`'s
292–300 MiB); validation in a forked child (docs/DATASETS.md §5) measured **322–327 MiB (+8–10 %)**,
lifespan 404–438 ms (`orig` 389–435 ms), import 1.32–1.38 s vs 1.17–1.25 s (spread, not attributable:
identical modules differed by ±0.1 s). Not enough samples for a ±10 % verdict: **NOT VERIFIED.**

### C. Load (1×, `new`, 2 uvicorn workers) — preliminary, NOT VERIFIED (short phases)

Normal load = the documented launch-peak InSAR rate: 72 req/s design peak × InSAR's 13.2 / 51.2
share of the launch mix = **18.6 req/s**, offered by 16 virtual users (the launch campaign's c16)
with exponential think times; elevated = 32 users at 37.1 req/s (the model's 2× peak). This is
**InSAR endpoints only** (no auth / session-authority call / rate limiter), not the whole-platform
35 req/s of §0. Mix and checks: `insar_load_bench.py` docstring (the launch campaign's InSAR
weights + `/health/dataset`; every bundle byte-compared, generation header checked).

| Phase | Requests | Achieved rps | P50 / P95 / P99 ms | Errors | 503 shed | Server RSS MiB start → end | CPU ms / req |
|---|---:|---:|---|---:|---:|---|---:|
| paced c16 → 18.6 req/s (400 requests, not 3,000) | 400 | 16.7 | 46.5 / 127.7 / 147.8 | 0 | 0 | 675 → 661 | 77 (mostly idle workers' baseline) |
| unpaced c16, 20 s (capacity) | 2,231 | 110.4 | 140.1 / 260.6 / 311.7 | 0 | 0 | 764 → 854 | 43.7 |

Per endpoint at the paced load (P50 / P95 ms): buildings 67 / 143, at-date 72 / 133, risk summary
52 / 94, time series 38 / 91, AOI list 19 / 66, bundle 40 / —, revalidated bundle 13 / 34, dataset
metadata 11 / 35. Saturation is CPU (5.5 of 8 hardware threads busy at c16): DuckDB thread count per
serving query mattered — 1 thread: 141 rps / P50 102 ms at c16 vs 101–112 rps with 2–8
(`INSAR_DUCKDB_THREADS`, default unchanged pending the full run).

### D. Integrity and provenance evidence (tests, all passing)

`tests/test_evidence_validation.py` (36: every unavailable / contradictory / packed-coherence case
rejected; partial observations accepted), `tests/test_generation_integrity.py` (36: file AND directory
permissions, 7 deliberate-tamper cases detected and refused at activation and API start, edited
manifest breaks the pointer pin, partition and manifest contradictions), `tests/test_publication_recovery.py`
(24: crash and I/O failure at every publication stage, recovery idempotence, concurrent publishers
and recoverers, legacy pointers), `tests/test_api_generations.py` (17: both validation modes,
validator crash / hang / error, pointer flips during serving), `tests/test_bundle_equivalence.py`
(bundles byte-identical to the previous builder), `tests/test_sustained_load.py`, `tests/test_scale_generation.py` (2×).

### E. Acceptance

| Target | Result | Status |
|---|---|---|
| Original-fixture generation ≤ 120 % of reproducible baseline | 455 ms vs `orig` 367 ms = 124 % (run 1: 108 %); `base` 1,125 ms | **NOT MET** (run 2), borderline; regression vs `7d30e6f` corrected (−60 %) |
| Original baseline reproduced | 367 / 387 / 359 ms vs recorded 268 / 358 / 303 | **NOT VERIFIED** (procedure + host differ; ratio used) |
| Cold API startup ≤ 110 % | ad hoc ~+8 % | **NOT VERIFIED** (campaign not run) |
| API P50 ≤ 75 / P95 ≤ 150 / P99 ≤ 250 ms (normal load) | 46.5 / 127.7 / 147.8 ms on 400 requests | **NOT VERIFIED** (3,000-request run not done) |
| 3,000 requests, 0 unexpected errors | 400 + 2,231 requests, 0 errors | **NOT VERIFIED** |
| Sustained normal ≥ 5 min | not run | **NOT VERIFIED** |
| Elevated 2× ≥ 10 min | not run (20 s capacity probe only) | **NOT VERIFIED** |
| Pointer publication P95 ≤ 100 ms | 55.5 ms (1×, n = 90) | **PASS** |
| Memory overhead ≤ 15 % | API startup ~+8–10 % (ad hoc); finalize +6 % at 1×, +39–54 % at 10–100× vs `base` | **NOT MET** at scale; startup NOT VERIFIED |
| 10× / 50× / 100× results | generation complete (above); API / endpoint latency at scale not run | **PARTIAL** |
| Provenance: unavailable / contradictory evidence rejected | 26 rejection cases + accepted partial cases | **PASS** |
| Tamper protection | 7 deliberate-modification cases detected; API refuses | **PASS** |
| Audit recovery | every stage, crash + I/O failure, idempotent | **PASS** |

### F. Not completed, and why

The full API / load / scale-test campaign was started and stopped twice to fix what it revealed (the
scale memory and time of validation), then not restarted: it needs ~2.5 hours of the shared host,
and an action of this session that killed processes by a broad name pattern (`uvicorn app.main`,
while stopping its own benchmark children) may have hit another session's processes — the session
stopped before running more host-wide load. To complete: run the commands above (stage order:
generation, api, load, scale tests).

---

# Appendix — InSAR memory amendment: measurement, baselines, admission (recorded 2026-11-08)

## A. Baselines, environment, boundary

| | Commit | Role |
|---|---|---|
| Historical regression baseline | `7d30e6fd4ab79b52d553d4c161a9df730bee11f8` | 115 % memory ceiling |
| Pre-optimization baseline ("selected A") | `aa139dbf37818940423acd9fbc818821c275516a` | 25 % reduction at 10× / 50× / 100×; performance regression |
| Candidate | this working tree on top of `aa139db` (not committed) | |

Recorded before any change (`results/insar-memory-amendment/environment.txt`): working tree clean
at `aa139db`; i7-8665U 4C/8T, 7.6 GiB RAM (3.8 GiB available at the start, other sessions running),
2 GiB swap, WSL2 kernel 6.6.87.2, Ubuntu 22.04.5, Python 3.10.12, DuckDB 1.5.6, pyarrow 25.0.1,
shapely 2.1.2, numpy 2.2.6, FastAPI 0.162.0, uvicorn 0.54.0; no cgroup memory limit (root cgroup).
Both baselines were extracted read-only with `git archive` and measured from those trees with the
same interpreter; no baseline was modified. Fixtures: regenerated by `dev/bench/insar_fixture.py`,
byte-for-byte checksums `fixture-x{1,10,50,100}.sha256` (row counts and sizes identical to the
committed `insar-dataset-milestone/fixture-x*.json`); every variant read the same files.

**Memory-accounting boundary — the fallback, not cgroup v2.** An unprivileged user cannot create a
cgroup here (cgroup2 root owned by root, no systemd user session, sudo needs a password). Every
official run is a FRESH process tree (the workload and all its descendants — forked validators,
concurrent validators, uvicorn workers) sampled every 20 ms (tree re-scanned every 100 ms) from
`/proc/<pid>/smaps_rollup`. **Unique memory = the sum of PSS**; the sum of RSS is reported separately
and labelled non-unique. Limitations: spikes shorter than 20 ms can be missed; kernel memory is not
available per process; OOM kills are read from the host-wide `/proc/vmstat oom_kill` (0 in every
run); swap per process (0 MiB in every run). Python-only allocation tracking (tracemalloc) was used
only in separate investigation runs; native memory was attributed by stage RSS/PSS deltas in
fresh processes (each scan alone; whole sequences), which include native allocations.
The previous appendix's absolute RSS figures (`ru_maxrss`, single process) are NOT comparable with
these and are not used for any verdict: both baselines were re-measured under this protocol.

**Procedure** (`dev/bench/insar_memory_bench.py`, commands in `campaign.sh.txt`): per run, a fresh
process copies the fixture into a candidate (prepare), finalizes it, publishes it
(`activate(validated=True)`), then runs a stand-alone `validate_generation`; stage markers on
CLOCK_MONOTONIC give per-stage entry / peak / increment / settled memory. Three interleaved rounds
(variant order rotated), every run gated on < 1.3 foreign cores, under the host benchmark locks.
1×: 2 discarded + 34 measured runs per round (102 per variant: P95 reported); 10×: 1 + 10; 50× and
100×: 1 + 3 (the operation's duration does not permit 30 per round here; P95 NOT VERIFIED there).
Every individual observation: `observations.md`.

## B. What was wrong and what changed

Measured on `aa139db` (each scan alone in a fresh process, then whole sequences): every scan ran
over the WHOLE dataset and up to 8 ran concurrently — peak whole-workload PSS grew from 274 MiB (1×)
to 1,031 MiB (100×), vs 226 → 374 MiB for `7d30e6f`. The largest single costs at 50×: environmental
duplicates with a LEFT JOIN (+183 MiB), footprint validity (+163), the time-series grid (+103),
Parquet validation (+105, of which ~100 the import of statsmodels/scipy/pandas). A DuckDB
`memory_limit` and lower allocator flush thresholds did not reduce the peak (DuckDB reports ~0 MiB
held after each scan: the retention is allocator-level).

Changes (docs/DATASETS.md §12; every check unchanged — `test_memory_admission.py` asserts identical
statistics under both plans; all evidence / integrity / dataset tests pass under both):

1. **ValidationPlan**: above 400,000 time-series rows every scan runs per AOI (partition-pruned
   `WHERE aoi_code = $aoi`), one at a time; small datasets keep grouped scans (2 workers).
2. Environmental / coherence duplicates without a join; orphan checks as ANTI JOINs.
3. DuckDB external file cache off, ≤ 4 DuckDB threads, footprints in 25,000-row batches, packed
   coherence streamed in 50,000-row batches, Arrow pool released between scans, 2 hashing threads.
4. Arrow schemas moved to `scripts/schemas.py` (re-exported by postprocess): validating or publishing
   no longer imports statsmodels / scipy / pandas (~100 MiB per process). Producers that import
   postprocess for their own work (seeding, joining) do not gain this part.
5. **Admission control** (§12): budget = MemAvailable (or cgroup headroom / override) × (1 − 0.20)
   − 512 MiB; every finalize / validation reserves its plan's estimate in a host-wide ledger; waits,
   then rejects; a rejection changes nothing.
6. API: the forked startup validator finishes before bundles are built (no overlapping peaks);
   Arrow pool + `malloc_trim` after each AOI bundle; the serving connection uses 2 DuckDB threads.
7. `MemoryError` propagates as a resource failure (never reported as a data defect).

## C. Results

#### Peak whole-workload memory (tree PSS, MiB) and verdicts

| Scale | 7d30e6f rounds (median) | selected A rounds (median) | candidate rounds | candidate max | ≤ 115 % of 7d30e6f | ≥ 25 % below selected A |
|---|---|---|---|---:|---|---|
| 1× | 226.6 / 225.8 / 226.4 (226.4) | 273.9 / 273.9 / 275.4 (273.9) | 177.8 / 176.8 / 179.6 | 184.3 | ≤ 260.3: **PASS** (79 % worst round) | n/a (1×: no improvement target) |
| 10× | 255.9 / 258.1 / 258.3 (258.1) | 420.5 / 420.8 / 420.6 (420.6) | 206.2 / 206.4 / 207.8 | 213.6 | ≤ 296.9: **PASS** (80 % worst round) | ≤ 315.4: **PASS** (−51 % worst round) |
| 50× | 321.2 / 328.0 / 328.2 (328.0) | 784.8 / 768.1 / 755.7 (768.1) | 292.0 / 284.2 / 281.4 | 298.1 | ≤ 377.2: **PASS** (89 % worst round) | ≤ 576.1: **PASS** (−62 % worst round) |
| 100× | 374.2 / 373.7 / 387.8 (374.2) | 1026.0 / 1037.0 / 1031.0 (1031.0) | 364.5 / 343.3 / 347.4 | 370.2 | ≤ 430.3: **PASS** (97 % worst round) | ≤ 773.2: **PASS** (−65 % worst round) |

#### Per stage (medians over all measured runs; MiB of tree PSS: entry → peak (+increment) → after)

| Scale | Variant | prepare | finalize | publish | validate | end-to-end peak | anon / file at peak | swap | OOM kills |
|---|---|---|---|---|---|---:|---|---:|---:|
| 1× | 7d30e6f | 14 → 15 (+1) → 15 | 15 → 226 (+211) → 207 | 207 → 207 (+0) → 207 | 207 → 225 (+18) → 208 | 226 | 126 / 101 | 0 | 0 |
| 1× | aa139db (selected A) | 16 → 16 (+0) → 16 | 16 → 261 (+246) → 218 | 218 → 218 (+0) → 218 | 218 → 274 (+56) → 230 | 274 | 190 / 84 | 0 | 0 |
| 1× | candidate | 13 → 14 (+2) → 14 | 14 → 170 (+155) → 143 | 143 → 143 (+0) → 143 | 143 → 178 (+35) → 150 | 178 | 117 / 61 | 0 | 0 |
| 10× | 7d30e6f | 14 → 15 (+1) → 15 | 15 → 258 (+243) → 220 | 220 → 220 (+0) → 220 | 220 → 255 (+36) → 220 | 258 | 157 / 101 | 0 | 0 |
| 10× | aa139db (selected A) | 16 → 16 (+0) → 16 | 16 → 408 (+392) → 237 | 237 → 237 (+0) → 237 | 237 → 419 (+182) → 265 | 421 | 336 / 85 | 0 | 0 |
| 10× | candidate | 12 → 14 (+2) → 14 | 14 → 196 (+182) → 150 | 150 → 150 (+0) → 150 | 150 → 206 (+57) → 152 | 206 | 146 / 61 | 0 | 0 |
| 50× | 7d30e6f | 12 → 15 (+2) → 15 | 15 → 327 (+312) → 233 | 233 → 233 (+0) → 233 | 233 → 319 (+90) → 233 | 327 | 227 / 101 | 0 | 0 |
| 50× | aa139db (selected A) | 16 → 16 (+0) → 16 | 16 → 691 (+676) → 292 | 292 → 292 (+0) → 292 | 292 → 768 (+481) → 304 | 768 | 683 / 85 | 0 | 0 |
| 50× | candidate | 13 → 14 (+1) → 14 | 14 → 267 (+253) → 165 | 165 → 165 (+0) → 165 | 165 → 284 (+117) → 170 | 284 | 223 / 61 | 0 | 0 |
| 100× | 7d30e6f | 14 → 15 (+1) → 15 | 15 → 378 (+363) → 237 | 237 → 237 (+0) → 237 | 237 → 374 (+134) → 238 | 378 | 278 / 101 | 0 | 0 |
| 100× | aa139db (selected A) | 16 → 16 (+0) → 16 | 16 → 1026 (+1010) → 284 | 284 → 284 (+0) → 284 | 284 → 1000 (+713) → 307 | 1031 | 947 / 85 | 0 | 0 |
| 100× | candidate | 12 → 14 (+2) → 14 | 14 → 322 (+308) → 162 | 162 → 162 (+0) → 163 | 163 → 337 (+172) → 175 | 347 | 287 / 61 | 0 | 0 |

#### Time (ms; all measured runs pooled; round medians in brackets)

| Scale | Variant | finalize | publish | validate (stand-alone) |
|---|---|---|---|---|
| 1× | 7d30e6f | median 1,707.0, min 1,595.9, max 2,109.4, n 102, P95 1,846.4 [1,737 / 1,686 / 1,700] | median 23.1, min 8.4, max 41.9, n 102, P95 37.3 [21 / 24 / 23] | median 240.7, min 212.7, max 341.9, n 102, P95 292.4 [248 / 235 / 242] |
| 1× | aa139db (selected A) | median 1,196.3, min 1,115.6, max 1,327.8, n 102, P95 1,273.0 [1,202 / 1,187 / 1,198] | median 27.5, min 10.7, max 72.6, n 102, P95 50.0 [26 / 30 / 28] | median 135.3, min 113.3, max 202.6, n 102, P95 174.3 [138 / 136 / 133] |
| 1× | candidate | median 665.3, min 600.3, max 772.0, n 102, P95 746.0 [674 / 655 / 670] | median 28.6, min 12.6, max 103.2, n 102, P95 49.4 [28 / 29 / 28] | median 116.3, min 96.2, max 178.7, n 102, P95 155.1 [115 / 117 / 116] |
| 10× | 7d30e6f | median 2,216.5, min 2,127.2, max 2,660.9, n 30, P95 NOT VERIFIED (n < 100) [2,185 / 2,230 / 2,227] | median 22.8, min 9.3, max 39.8, n 30, P95 NOT VERIFIED (n < 100) [24 / 24 / 20] | median 468.6, min 431.7, max 555.6, n 30, P95 NOT VERIFIED (n < 100) [459 / 468 / 493] |
| 10× | aa139db (selected A) | median 1,636.8, min 1,536.8, max 1,794.8, n 30, P95 NOT VERIFIED (n < 100) [1,591 / 1,631 / 1,654] | median 29.7, min 19.8, max 50.4, n 30, P95 NOT VERIFIED (n < 100) [30 / 30 / 29] | median 474.6, min 430.0, max 538.9, n 30, P95 NOT VERIFIED (n < 100) [482 / 459 / 479] |
| 10× | candidate | median 1,741.3, min 1,630.6, max 2,094.4, n 30, P95 NOT VERIFIED (n < 100) [1,706 / 1,743 / 1,761] | median 27.8, min 20.5, max 49.1, n 30, P95 NOT VERIFIED (n < 100) [29 / 28 / 27] | median 1,106.4, min 1,006.1, max 1,413.4, n 30, P95 NOT VERIFIED (n < 100) [1,124 / 1,080 / 1,066] |
| 50× | 7d30e6f | median 4,439.8, min 4,304.1, max 4,651.7, n 9, P95 NOT VERIFIED (n < 100) [4,359 / 4,405 / 4,471] | median 29.0, min 11.2, max 38.7, n 9, P95 NOT VERIFIED (n < 100) [24 / 30 / 29] | median 1,594.3, min 1,527.5, max 1,738.1, n 9, P95 NOT VERIFIED (n < 100) [1,601 / 1,596 / 1,547] |
| 50× | aa139db (selected A) | median 4,186.2, min 3,982.9, max 4,391.1, n 9, P95 NOT VERIFIED (n < 100) [4,204 / 4,165 / 4,186] | median 35.0, min 21.6, max 47.5, n 9, P95 NOT VERIFIED (n < 100) [28 / 40 / 35] | median 2,829.5, min 2,398.0, max 3,059.2, n 9, P95 NOT VERIFIED (n < 100) [2,903 / 2,838 / 2,616] |
| 50× | candidate | median 5,782.0, min 5,692.6, max 6,009.2, n 9, P95 NOT VERIFIED (n < 100) [5,726 / 5,891 / 5,782] | median 26.0, min 16.4, max 44.7, n 9, P95 NOT VERIFIED (n < 100) [37 / 26 / 24] | median 4,773.1, min 4,563.3, max 5,154.9, n 9, P95 NOT VERIFIED (n < 100) [4,603 / 4,794 / 4,773] |
| 100× | 7d30e6f | median 7,852.3, min 7,585.8, max 8,350.6, n 9, P95 NOT VERIFIED (n < 100) [7,890 / 7,954 / 7,669] | median 27.9, min 12.0, max 36.7, n 9, P95 NOT VERIFIED (n < 100) [28 / 20 / 29] | median 3,115.6, min 2,952.4, max 3,313.0, n 9, P95 NOT VERIFIED (n < 100) [3,116 / 3,132 / 2,989] |
| 100× | aa139db (selected A) | median 7,712.2, min 7,452.9, max 8,018.7, n 9, P95 NOT VERIFIED (n < 100) [7,856 / 7,712 / 7,466] | median 35.9, min 14.3, max 45.2, n 9, P95 NOT VERIFIED (n < 100) [21 / 37 / 36] | median 5,053.7, min 4,699.7, max 5,531.7, n 9, P95 NOT VERIFIED (n < 100) [5,517 / 5,005 / 4,924] |
| 100× | candidate | median 9,915.9, min 9,379.0, max 10,847.9, n 9, P95 NOT VERIFIED (n < 100) [9,916 / 10,486 / 9,609] | median 30.3, min 11.4, max 39.0, n 9, P95 NOT VERIFIED (n < 100) [34 / 30 / 26] | median 7,584.2, min 7,418.9, max 7,940.5, n 9, P95 NOT VERIFIED (n < 100) [7,486 / 7,582 / 7,611] |

#### Candidate finalize stages (ms, median) and plan

- 1×: parquet_validation 416, admission 1, engine 62, database_build 49, database_validation 88, checksum_wait 0, manifest 9, verification 26, finalization 4, total 665, checksum_busy 23, verification_checksum 15; plan: per_aoi=False, workers=2, estimate 104 MiB
- 10×: parquet_validation 421, admission 1, engine 63, database_build 56, database_validation 1,035, checksum_wait 0, manifest 22, verification 120, finalization 4, total 1,741, checksum_busy 129, verification_checksum 106; plan: per_aoi=True, workers=1, estimate 105 MiB
- 50×: parquet_validation 470, admission 1, engine 66, database_build 54, database_validation 4,551, checksum_wait 0, manifest 26, verification 602, finalization 14, total 5,782, checksum_busy 643, verification_checksum 586; plan: per_aoi=True, workers=1, estimate 142 MiB
- 100×: parquet_validation 485, admission 1, engine 64, database_build 52, database_validation 8,010, checksum_wait 0, manifest 33, verification 1,252, finalization 5, total 9,916, checksum_busy 1,600, verification_checksum 1,235; plan: per_aoi=True, workers=1, estimate 189 MiB

#### API cold start (fresh process tree: import + lifespan incl. the validator; PSS MiB / ms)

| Scale | Variant | peak tree PSS rounds (median) | ratio vs 7d30e6f | startup ms rounds (median) | ratio vs 7d30e6f | processes |
|---|---|---|---:|---|---:|---:|
| 1× | 7d30e6f | 282 / 283 / 281 (282) | 100 % | 1,999 / 1,990 / 2,019 (1,999) | 100 % | 1 |
| 1× | aa139db (selected A) | 319 / 307 / 322 (319) | 113 % | 1,932 / 1,924 / 1,944 (1,932) | 97 % | 2 |
| 1× | candidate | 270 / 268 / 265 (268) | 95 % | 2,009 / 1,978 / 1,998 (1,998) | 100 % | 2 |
| 10× | 7d30e6f | 506 / 481 / 507 (506) | 100 % | 4,104 / 3,833 / 3,914 (3,914) | 100 % | 1 |
| 10× | aa139db (selected A) | 604 / 594 / 628 (604) | 119 % | 3,097 / 3,000 / 3,030 (3,030) | 77 % | 2 |
| 10× | candidate | 392 / 394 / 384 (392) | 77 % | 3,584 / 3,668 / 3,617 (3,617) | 92 % | 2 |
| 50× | 7d30e6f | 1099 / 1085 / 982 (1085) | 100 % | 16,684 / 13,970 / 13,648 (13,970) | 100 % | 1 |
| 50× | aa139db (selected A) | 1444 / 1483 / 1499 (1483) | 137 % | 10,418 / 9,150 / 9,171 (9,171) | 66 % | 2 |
| 50× | candidate | 894 / 886 / 907 (894) | 82 % | 12,104 / 11,390 / 11,100 (11,390) | 82 % | 2 |
| 100× | 7d30e6f | 1749 / 1703 / 1813 (1749) | 100 % | 27,024 / 25,783 / 25,302 (25,783) | 100 % | 1 |
| 100× | aa139db (selected A) | 2167 / 2182 / 2148 (2167) | 124 % | 18,502 / 15,560 / 15,729 (15,729) | 61 % | 2 |
| 100× | candidate | 1471 / 1461 / 1454 (1461) | 84 % | 21,249 / 20,545 / 20,283 (20,545) | 80 % | 2 |

#### Memory stability (one long-lived process, 5 warm-up + 20 validations; settled tree PSS MiB)

| Run | cycles 6–10 median | cycles 16–20 median | growth | slope MiB / cycle | peak | settled per measured cycle |
|---|---:|---:|---:|---:|---:|---|
| cand 1× | 178.2 | 181.0 | +1.57 % | +0.222 | 211 | 179 180 175 176 178 176 181 179 182 181 182 181 177 182 181 180 182 180 179 183 |
| selA 10× | 364.8 | 420.2 | +15.19 % | +4.875 | 573 | 345 360 365 367 379 382 383 392 391 397 405 416 420 429 435 429 426 437 439 436 |
| cand 10× | 180.6 | 180.8 | +0.11 % | -0.005 | 244 | 180 181 181 181 181 182 181 181 181 181 181 181 181 181 181 181 181 181 181 180 |

#### Concurrent validations (one measured process tree)

| Run | n | budget env | peak tree PSS MiB | processes | outcomes | waited s | max running at once | wall s | OOM kills |
|---|---:|---|---:|---:|---|---|---:|---:|---:|
| concurrent-x10-n2 | 2 | detected | 351 | 3 | ok, ok | 0.001, 0.032 | None | 3.41 | 0 |
| concurrent-x10-n4-admission | 4 | INSAR_MEMORY_BUDGET_MB=910 INSAR_ADMISSION_WAIT_S=600 | 406 | 5 | ok, ok, ok, ok | 0.001, 2.008, 0.001, 2.018 | 2 | 4.16 | 0 |
| concurrent-x100-n2 | 2 | detected | 554 | 3 | ok, ok | 0.001, 0.002 | None | 12.46 | 0 |

#### API load (InSAR endpoints only; 2 uvicorn workers; identical client configuration)

| Variant | Phase | offered → achieved rps | sustained | requests | P50 / P95 / P99 ms | errors | 503 shed | server tree PSS MiB start → end (peak; first → last minute median; slope /min) | worker PSS peak | CPU ms/req | foreign cores |
|---|---|---|---|---:|---|---:|---:|---|---:|---:|---:|
| 7d30e6f | sustained-normal | 18.6 → 18.38 | yes | 5,562 | 71.315 / 168.355 / 203.702 | 0 | 0 | 491.7 → 546.3 (609.1; 530.85 → 591.0; 12.812) | 325.9 | 112.23 | 0.6 |
| 7d30e6f | elevated | 37.1 → 36.43 | yes | 22,015 | 70.64 / 188.732 / 249.817 | 1 | 0 | 592.9 → 568.4 (699.1; 631.05 → 667.4; 2.77) | 363.9 | 85.43 | 0.51 |
| aa139db (selected A) | sustained-normal | 18.6 → 18.57 | yes | 5,626 | 51.782 / 131.05 / 146.655 | 0 | 0 | 507.1 → 554.9 (622.6; 531.9 → 603.9; 16.537) | 314.7 | 91.76 | 0.48 |
| aa139db (selected A) | elevated | 37.1 → 36.89 | yes | 22,259 | 67.398 / 182.189 / 231.123 | 0 | 0 | 597.7 → 585.8 (712.0; 637.65 → 688.75; 3.144) | 354.0 | 85.41 | 0.48 |
| candidate | sustained-normal | 18.6 → 18.42 | yes | 5,605 | 42.469 / 117.601 / 140.786 | 0 | 0 | 480.8 → 549.8 (573.0; 511.05 → 552.75; 9.05) | 282.6 | 48.35 | 0.52 |
| candidate | elevated | 37.1 → 36.57 | yes | 22,073 | 44.503 / 121.235 / 144.773 | 0 | 0 | 584.4 → 659.5 (721.0; 613.25 → 694.6; 6.733) | 379.6 | 47.23 | 0.53 |
| candidate | capacity-c32 | unpaced → 133.0 | — | 8,011 | 233.662 / 414.991 / 501.066 | 0 | 101 | 783.4 → 820.3 (835.9; 804.6 → 804.6; 20.197) | 418.3 | 34.29 | 0.16 |

- 7d30e6f / sustained-normal per endpoint (P50 / P95 / P99 ms; NV = not verified, too few observations): aois 32.758 / 74.786 / NV (n 342); buildings 125.053 / 186.909 / 227.257 (n 2390); buildings_at_date 105.548 / 162.75 / NV (n 416); bundle 41.992 / 79.504 / NV (n 232); bundle_304 16.763 / 37.224 / NV (n 222); dataset_metadata 16.378 / 36.657 / NV (n 421); risk_summary 79.514 / 131.683 / NV (n 358); timeseries 54.37 / 99.31 / 126.046 (n 1181)
- 7d30e6f / elevated per endpoint (P50 / P95 / P99 ms; NV = not verified, too few observations): aois 35.818 / 99.83 / 142.014 (n 1612); buildings 114.721 / 214.868 / 280.845 (n 9153); buildings_at_date 95.192 / 191.742 / 251.59 (n 1515); bundle 41.733 / 95.675 / NV (n 955); bundle_304 18.398 / 57.384 / NV (n 938); dataset_metadata 17.388 / 51.871 / 85.363 (n 1576); risk_summary 76.19 / 155.618 / 201.934 (n 1563); timeseries 54.627 / 131.346 / 181.821 (n 4702)
- aa139db (selected A) / sustained-normal per endpoint (P50 / P95 / P99 ms; NV = not verified, too few observations): aois 27.008 / 51.224 / NV (n 389); buildings 85.048 / 140.133 / 159.484 (n 2356); buildings_at_date 71.14 / 120.098 / NV (n 398); bundle 34.032 / 55.719 / NV (n 265); bundle_304 14.343 / 26.979 / NV (n 232); dataset_metadata 14.112 / 29.23 / NV (n 369); risk_summary 60.467 / 95.538 / NV (n 437); timeseries 45.885 / 77.122 / 96.681 (n 1180)
- aa139db (selected A) / elevated per endpoint (P50 / P95 / P99 ms; NV = not verified, too few observations): aois 32.972 / 82.549 / 120.669 (n 1597); buildings 106.693 / 202.101 / 256.392 (n 9336); buildings_at_date 91.208 / 180.268 / 250.181 (n 1562); bundle 39.915 / 88.991 / NV (n 945); bundle_304 17.875 / 47.598 / NV (n 940); dataset_metadata 16.551 / 53.31 / 82.487 (n 1565); risk_summary 68.586 / 146.317 / 191.269 (n 1590); timeseries 52.85 / 119.482 / 163.557 (n 4724)
- candidate / sustained-normal per endpoint (P50 / P95 / P99 ms; NV = not verified, too few observations): aois 20.956 / 39.335 / NV (n 389); buildings 63.449 / 128.865 / 150.854 (n 2281); buildings_at_date 54.395 / 119.718 / NV (n 395); bundle 28.797 / 56.389 / NV (n 260); bundle_304 11.099 / 18.365 / NV (n 229); dataset_metadata 11.322 / 18.786 / NV (n 409); risk_summary 45.079 / 85.122 / NV (n 392); timeseries 32.621 / 62.964 / 84.603 (n 1250)
- candidate / elevated per endpoint (P50 / P95 / P99 ms; NV = not verified, too few observations): aois 20.294 / 46.311 / 65.267 (n 1587); buildings 67.796 / 133.984 / 154.339 (n 9438); buildings_at_date 56.343 / 118.467 / 140.933 (n 1560); bundle 26.631 / 59.972 / NV (n 892); bundle_304 11.765 / 27.224 / NV (n 916); dataset_metadata 10.779 / 26.44 / 37.634 (n 1552); risk_summary 43.911 / 96.607 / 114.456 (n 1525); timeseries 32.54 / 73.467 / 92.31 (n 4603)
- candidate / capacity-c32 per endpoint (P50 / P95 / P99 ms; NV = not verified, too few observations): aois 178.523 / 340.658 / NV (n 573); buildings 276.404 / 453.202 / 536.069 (n 3347); buildings_at_date 252.096 / 421.308 / NV (n 559); bundle 134.992 / 306.572 / NV (n 337); bundle_304 94.874 / 243.603 / NV (n 313); dataset_metadata 68.54 / 137.382 / NV (n 582); risk_summary 230.184 / 417.271 / NV (n 579); timeseries 216.464 / 371.292 / 453.207 (n 1620)



**Soak** (candidate, 30 min at 37.1 req/s offered, 32 users, 2 workers; `soak-cand.json`): 66,914
requests, 37.11 req/s achieved, 0 errors, 0 shed, P50 / P95 / P99 47.1 / 165.0 / 213.2 ms. Server
tree PSS 5-minute medians 623 → 673 → 684 → 690 → 679 → 696 MiB: after the first 10 minutes it stays
within 673–696 MiB (±2 %), threads stable at 30–35 per tree — growth follows the threadpool's
expansion to its bound (each new thread brings its own allocator arena), then stops. The same
pattern, at similar levels, appears on both baselines (sustained slopes 12.8 / 16.5 MiB/min for
`7d30e6f` / `aa139db`, 9.1 for the candidate).

## D. Acceptance

| Requirement | Result | Status |
|---|---|---|
| Peak whole-workload memory ≤ 115 % of `7d30e6f`, all 3 round medians, 1× | worst round 79 % | **PASS** |
| … 10× / 50× / 100× | 80 % / 89 % / 97 % | **PASS** (100× margin 3 %) |
| ≥ 25 % below `aa139db`, all 3 round medians, 10× / 50× / 100× | −51 % / −62 % / −65 % | **PASS** |
| API cold start memory (whole tree incl. validator) ≤ 115 % of `7d30e6f` | 95 % / 77 % / 82 % / 84 % (1/10/50/100×) | **PASS** |
| API cold start memory ≥ 25 % below `aa139db` at 10/50/100× | −35 % / −40 % / −33 % (median of rounds) | **PASS** |
| API cold start time ≤ 110 % of `7d30e6f` (1×) | 1,998 vs 1,999 ms (100 %) | **PASS** (vs `aa139db`: 103 %) |
| API memory under the same load vs `7d30e6f` (≤ 115 %) | median PSS 93 % (normal), 102 % (elevated) | **PASS** |
| Stability: settled memory, cycles 16–20 vs 6–10, ≤ 10 % | 1×: +1.6 %, 10×: +0.1 % (`aa139db` 10×: +15.2 %, rising every cycle) | **PASS** |
| Concurrent validations, no OOM, ≥ 20 % headroom | 2 × 10×: 351 MiB; 2 × 100×: 554 MiB; 0 OOM; budget-capped run: 406 MiB of a 910 MiB budget (55 % free) | **PASS** |
| Admission bounds concurrency | 4 launched, budget for 2: two admitted at once, two waited 2.0 s; never > 2 running | **PASS** |
| Memory-failure safety (injected) | `test_memory_admission.py`: 11 tests | **PASS** |
| Normal load 18.6 req/s, 5 min, ≥ 3,000 requests | candidate 18.42 achieved, 5,605 requests, 0 errors | **PASS** |
| P50 / P95 / P99 ≤ 75 / 150 / 250 ms at normal load | candidate 42.5 / 117.6 / 140.8 (`7d30e6f` 71.3 / 168.4 / 203.7; `aa139db` 51.8 / 131.1 / 146.7) | **PASS** |
| Elevated 37.1 req/s, 10 min, no errors | candidate 36.57 achieved (sustained), 22,073 requests, 0 errors | **PASS** |
| No unbounded memory growth under sustained load | plateau 673–696 MiB over 30 min (§C) | **PASS** |
| Performance vs `aa139db` — finalize | 1×: −44 %; 10×: +6 %; 50×: +38 %; 100×: +29 % | **NOT MET above 10×** (regression, the memory trade-off) |
| Performance vs `aa139db` — stand-alone validation | 1×: −14 %; 10×: +133 %; 50×: +69 %; 100×: +50 % | **NOT MET above 1×** |
| API cold start time vs `aa139db` at 10/50/100× | +19 % / +24 % / +31 % (still faster than `7d30e6f`) | **NOT MET** (sequential validation) |
| Maximum sustainable throughput (InSAR only, this host) | 133 req/s unpaced at c32, P50 234 ms, 101 controlled 503s | reported |

The performance regressions are the cost of the memory bounds: per-AOI scans run one at a time
(validation time ≈ the sum of the scans) and the API no longer overlaps validation with bundle
building. Both are configurable trades (`INSAR_VALIDATION_STREAM_ROWS`, `INSAR_VALIDATION_THREADS`,
`INSAR_STARTUP_OVERLAP`) that this run did not re-measure. Recommended next step: validate only
partitions whose checksums differ from an already validated generation (carried-over AOIs are
byte-identical), which removes most of the work rather than trading memory for time.

## E. Remaining limits

* No cgroup v2 here: the official boundary is process-tree PSS (above). The admission budget uses
  cgroup limits when they exist (`memory_budget`) — not exercised on this host.
* The admission estimate is a calibrated model (§12), not a hard limit; it covers every measured
  increment (1× / 10× / 50× / 100×), not datasets of a different shape (e.g. far more environmental
  periods per building).
* A validation's own process baseline (imports) is outside its reservation; it is visible to the
  next admission through MemAvailable.
* Memory peaks shorter than 20 ms may be missed by the sampler (all variants alike).
