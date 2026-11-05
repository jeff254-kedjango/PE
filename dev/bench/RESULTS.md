# Authorization benchmark: pre-M3 (Redis markers) vs M3 (session authority)

Produced by `dev/bench/auth_bench.py` (methodology in its docstring). Raw output is in
`results/`. The baseline was run from a pristine `git archive 5653671` with the same harness file.

## Environment and caveats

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

## Steady state (c16 = 16 concurrent clients)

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

## Under pressure (c64)

| Endpoint | Baseline | M3, main | M3, dedicated ×2 |
|---|---|---|---|
| Weespas `/auth/me` | **0 completed**: deadlock (below) | 54.1 rps, all 200, p50 1.1 s | 50.5 rps, all 200 |
| commerce `/me/saves` | 132 rps but **100 % 503** | 65.1 rps, all 200, p50 0.9 s | 69.1 rps, all 200 |
| InSAR `/aois` | 124 rps, **91 % 503** | 75.9 rps, all 200 | 49.3 rps, all 200, p95 3.3 s |

## Outages (c16)

| Condition | Baseline | M3 |
|---|---|---|
| Redis killed | commerce / InSAR **100 % 503** (no store, so no checkpoint); Weespas 200 | commerce / InSAR / Weespas **all 200**: Redis is not in the decision |
| Weespas database stopped | Weespas: **500s and dropped connections**; commerce / InSAR 503 | **503 everywhere**, clean (`authorization_unavailable`), p50 ≈ 115–170 ms |

## The authority alone (`--only-authority`: load `POST /internal/auth/introspect` directly)

| Authority topology | c16 | c64 |
|---|---|---|
| Main app, 1 process | 107 decisions/s · p50 145 ms | 73/s · p50 686 ms |
| Dedicated, 1 process | 142/s · p50 108 ms | 36/s · p95 4.6 s (thrashing) |
| Dedicated, 1 process, with the concurrency limiter (final code) | 146/s · p50 106 ms | 57/s · p50 738 ms |
| Main app, 1 process, with the limiter (final code) | 86/s · p50 183 ms | 70/s · p50 657 ms |
| Dedicated, 2 processes (before the limiter) | 219/s · p50 68 ms | 110/s · p50 368 ms |

Every row is 100 % 200. Each decision costs two Weespas transactions.

## What changed while optimizing, and why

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

## The regression, stated plainly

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
