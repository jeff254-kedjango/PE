# Weespas disaster recovery — acceptance-gap closure (follow-up to `4230c70`)

Baseline: `4230c703d4a39cdabc7b198234fd1674e02003ac` ("Implement complete database and media disaster
recovery"), HEAD of branch `hfi/af7fc6a6-…/elm`, clean working tree at the start. All changes below are
**uncommitted**. Machine-readable evidence of this follow-up: [`disaster-recovery/followup/`](disaster-recovery/followup/);
the evidence of `4230c70` in [`disaster-recovery/`](disaster-recovery/) is unchanged.

Every number here is a measurement on the host of §B.1 unless labelled otherwise. **Bottom line: the
benchmark lock, the Commerce boundary, the resource-safety gaps and the runbook gaps are closed; the
media throughput targets (backup ≥ 50 %, verify ≥ 60 %, restore ≥ 60 % of native) are still FAILED on
this host — they were investigated, an optimisation was built and measured and then REMOVED because it
did not help, and the bottleneck is documented. This milestone is therefore NOT fully complete.**

## 1. Audit of the baseline (what was valid, what was not)

| Area | Finding at `4230c70` (verified in source / evidence) | Action |
|---|---|---|
| Benchmark lock | `dr_bench.py` only *documented* `/tmp/weespas-disaster-recovery-benchmark.lock`: no `fcntl`, no `flock`, no test. Runs had been serialized by an external wrapper script that is not in the repository | **gap → implemented (A)** |
| Report / run directory | run directory created and `--out` overwritten before any check; `env` wrote a 1 GiB probe file without any lock | **gap → fixed (A, D)** |
| Storage preflight | `SpaceGuard` watched only the run directory's filesystem, had no up-front peak + reserve refusal and no periodic sampling during long steps (fixture generation, native copies) | **gap → fixed (D)** |
| Run-directory removal | `rmdir` by name, no identity check | **gap → fixed (D)** |
| Media throughput | 9/9 ratios below threshold (reported in the brief; confirmed in the JSON) | **investigated (B) — still FAIL** |
| Archive reader | tarfile `r|gz` inflates each 1 MiB block with no `max_length`: one hostile block could expand to ~1 GiB in memory | **defect found → fixed (B, security)** |
| Benchmark method | native reference measured once, first, single-threaded and short; candidates measured afterwards under sustained multi-core load — on this laptop identical work later costs up to 65 % more CPU time (thermal) | **method corrected: interleaved natives (B)** |
| RSS sampler | scanned every `/proc/*/stat` every 20 ms (1.27 ms CPU per sample) | **corrected: walks only the measured tree (0.04 ms)** |
| Commerce references | not checked anywhere; README listed them as "not supported" without the reason | **boundary established + cross-set checker (C)** |
| Runbook writers | missing two operator scripts that write under `UPLOAD_DIR`; quiescence check had no process-level test | **corrected (E)** |
| Test flake | `test_a_change_while_a_file_is_being_read_is_detected` (committed) asserted a failure that is not observable when a same-size rewrite AHEAD of the read position lands in the same coarse timestamp tick (the archive then holds the file's exact final content); failed 1× in a full run, 10/10 in isolation | **test made deterministic, with the stronger property (E)** |
| Database-only path, encryption, TLS, connection security, restore safety, drill phases | valid; not modified (`pg_backup.py`, `pg_restore_drill.py`, `app_check.py`, `ops/db/*` byte-identical to `HEAD`) | evidence reused (§B.5) |

## A. Shared host-wide benchmark lock — implemented and enforced

`ops/backup/benchmarks/bench_lock.py` (new): `LOCK_PATH = /tmp/weespas-disaster-recovery-benchmark.lock`,
one path for every worktree and process. Exclusive **non-blocking** `flock(LOCK_EX | LOCK_NB)` on a
descriptor held for the whole protected operation; released by closing it (success, exception,
SIGTERM → `SystemExit`, and — kernel semantics — crash / SIGKILL). Opened `O_RDONLY | O_CREAT |
O_NOFOLLOW | O_CLOEXEC`: a symlink is refused (`ELOOP`), never followed; the object must be a regular
file with exactly one link and the path must still name the locked inode after locking. Never unlinked.
No `fcntl`, `ENOLCK` or an unsupported filesystem → `LockUnavailable`: callers fail closed.

| Entry point | Covered | When taken | Refusal |
|---|---|---|---|
| `dr_bench probe` / `media` (W1–W3) / `drills` / `dbonly` | yes (`HEAVY_COMMANDS`) | first statement after argument parsing — before the run directory, fixtures, databases, restore destinations or report; held through cleanup and the atomic report publication | exit **75**, JSON diagnostic (stdout + stderr) naming the lock; no run directory; `--out` neither created nor overwritten. No flock: exit **69** |
| `pytest weespas/tests/postgres` (incl. `ci/test-backend.sh weespas-postgres`) | yes | session fixture `_shared_benchmark_lock` (autouse; `pg_cluster` depends on it) — before any throwaway cluster | `pytest.exit(…, returncode=75)` — no cluster created |
| `dr_bench env`, `dr_bench plan` | no (light: read system facts, write a small report; the 1 GiB throughput probe moved to the locked `probe` command) | — | — |
| ordinary unit tests | no | — | — |

Documentation corrected: `dr_bench.py` module contract (it used to say runs "are meant to be started
through a disk guard"), ops/README.md §3.4.9 ("The shared benchmark lock (implemented and enforced)").

Evidence: `weespas/tests/test_bench_lock_unit.py`, 25 tests, real separate processes, isolated lock
paths (never the production one); every production run report in `followup/` records
`"lock": {"path": "/tmp/weespas-disaster-recovery-benchmark.lock", "acquired": true}`; 2 real SIGTERM
interruptions of W3 runs (`w3-media-run{1,2}-interrupted-*.json`): `status: INTERRUPTED`,
`run_dir_removed: true`, `cleanup_errors: []`, lock free afterwards.

## B. Media performance

### B.1 Host and method

Same host as `4230c70` (environment.json): Intel i7-8665U (4 cores / 8 threads, laptop part), 7.8 GiB
RAM, WSL2 kernel 6.6.87.2, one ext4 filesystem (`/dev/sdd` at `/`) for repository, `$TMPDIR`
(`/tmp/pe-elm2.*`), PostgreSQL clusters, fixtures, archives and restored media; Python 3.10.12,
PostgreSQL 14.24, GnuPG 2.2.27 (AES256, S2K SHA512 × 65 011 712, MDC, media without gpg compression),
gzip level 0. Warm / mixed page cache (cannot be dropped without root); the host is shared with the
other trajectory (serialized by the lock) and VS Code.

Method changes in this follow-up (workloads, iteration counts and thresholds unchanged):

1. **Native references interleaved.** Measured on this host: identical work costs up to 65 % more CPU
   time after a few minutes of sustained multi-core load (file-hash thread: 1.23 s → 2.03 s for the same
   384 MiB, back to back). The `4230c70` method measured the 3 native references FIRST, then ~5 min of
   candidate runs. Now a native read+SHA-256 runs immediately before every backup and every verify
   iteration, and a native copy+SHA-256 (fresh destination) before every restore iteration; ratios =
   median(candidate) / median(the 5 or 10 interleaved natives); per-pair ratios are in each JSON
   (`per_pair_ratios`). The native read turned out stable (W1: 251–300 MiB/s across all 10 pairs), so
   this did not flatter the results.
2. `os.sync()` outside the timed region before every iteration: the restore's mandatory `syncfs`
   flushes only its own writes, not earlier iterations' dirty pages.
3. RSS sampler walks only the measured process tree (`/proc/<pid>/task/*/children`; 0.04 ms per sample
   instead of 1.27 ms for all of `/proc`).

### B.2 Investigation (profiling before changes, then measured attempts)

Stage decomposition, 512 MiB / 4 350-file W1 subset, before any change (MiB/s): native read+SHA 223;
`create_archive` to a null sink 122; gpg encrypt alone 82; full backup 79.6; gpg decrypt alone 159;
Python verification of the clear text (no gpg) 104; native copy+SHA 77.5; restore 28 (extract 10.8 s +
`syncfs` 7.1 s). Primitive ceilings, one thread: AES-256-CFB (OpenSSL) ~400, SHA-256 ~370, SHA-1 ~836,
zlib level-0 "stored" ~409, tarfile stream parsing ~315 MiB/s / ~2 500 members/s.

What the candidate must do per byte, beyond the native reference's single read + SHA-256: a second
SHA-256 (clear-text archive), AES-256 + SHA-1 MDC (gpg), gzip framing + CRC-32, tar framing / parsing,
pipe or queue hand-offs — and, for restore, a write, a re-read + SHA-256 from disk and a durability
flush (`syncfs`) that the native copy does not do. None of that may be dropped (immutable requirements).

Attempts, each measured on the full W1 fixture before keeping or removing it:

| Change | Micro / stage result | Full W1 result | Decision |
|---|---|---|---|
| In-process OpenPGP (OpenSSL AES-CFB + SHA-1 MDC, gpg-compatible, 46 interop/tamper tests passed) | encrypt 128 → 285, decrypt 154 → 291 MiB/s (alone) | **A/B, alternating, same pipeline (`crypto-ab-w1.json`)**: backup gpg 73.5 vs in-process 64.1; verify gpg 85.4 vs in-process 86.8 | **removed** — no benefit; slower backup (gpg runs outside the GIL in its own process); not worth new security-sensitive code |
| Writer rework: deflate stored blocks without zlib, lean tar emitter, CRC-32 / per-file SHA-256 / archive SHA-256 in separate threads, coalesced small writes | `create_archive` to null 122 → 151–196 | with gpg (A/B gpg arm): 73.5 MiB/s = 25.1 % of that run's native 293; committed writer (final run): 66.0 = 23.8 % of 277 — within run-to-run noise (`4230c70`: 22.8–28.9 %), never measured interleaved against the committed writer | **removed** — no demonstrated gain; the committed, verified writer stays |
| Reader: read / SHA-256 (+tee) / BOUNDED inflate in three threads, tar parse on the main thread, per-file SHA-256 in a fourth | cleartext verify 104 → 127–153 | verify 87.3 vs 79.9–93 at `4230c70` | **kept** — performance-neutral, fixes the unbounded-inflation defect (§1) |
| GIL switch interval 5 ms / 1 ms / 0.2 ms | no consistent effect (backup 69–136, verify 67–104 with every setting) | — | not changed |
| Early writeback (`sync_file_range`) during restore (`4230c70` attempt) | — | slower | already removed in `4230c70` |

Per-thread CPU accounting (W1 subset, aged fixture): backup's main thread (walk, read, tar) uses
2.5–3.8 s CPU of a 3.9–5.9 s run; the pipeline reaches only ~1.85 cores (child `cpu_util` 1.83–1.92 in
every W1 backup iteration), verify ~1.65 (1.64–1.68). The work is CPU-bound in a single Python
process: the GIL serializes the Python-level parts, and under sustained load this laptop's cores slow
down (above). **Measured bottleneck: total CPU work per byte (≈ 3× the native reference's) on a
GIL-bound, thermally limited 4-core host; for restore, additionally the device-bound durability flush.**
Reaching 50 % / 60 % would need the hashing and encryption spread over processes (not threads) — e.g.
per-file SHA-256 in worker processes and gpg in its own process, as now — which is a redesign beyond
this follow-up and was not attempted.
### B.3 Final measurements (final code; `followup/w{1,2,3}-media.json`; 5 iterations per operation; interleaved natives)

Ratio = median(candidate) / median(interleaved natives) — the method declared before these runs. All
restored trees passed per-file verification in every iteration (15/15 runs: `sha256_verified = files`).

| Workload | Operation | Candidate median (min–max) MiB/s | Native median MiB/s | Achieved | Threshold | Status |
|---|---|---|---|---|---|---|
| W1 1 GiB / 10 000 | backup | 66.0 (59.5–68.3) | read+SHA 277.2 | 23.8 % | ≥ 50 % | **FAIL** |
| W1 | verify | 87.3 (86.4–90.0) | read+SHA 277.2 | 31.5 % | ≥ 60 % | **FAIL** |
| W1 | restore | 56.0 (49.1–65.4) | copy+SHA 101.5 | 55.2 % (per pair 0.52–0.60) | ≥ 60 % | **FAIL** |
| W2 5 GiB / 10 000 | backup | 29.9 (28.8–32.4) | read+SHA 156.4 | 19.1 % | ≥ 50 % | **FAIL** |
| W2 | verify | 86.8 (83.4–98.0) | read+SHA 156.4 | 55.5 % (per-pair median 0.668 — not the declared metric) | ≥ 60 % | **FAIL** |
| W2 | restore | 34.1 (31.7–34.9) | copy+SHA 35.7 | 95.5 % | ≥ 60 % | **PASS** |
| W3 1 GiB / 50 000 | backup | 26.7 (23.7–28.6) | read+SHA 172.4 | 15.5 % | ≥ 50 % | **FAIL** |
| W3 | verify | 31.5 (29.5–32.6) | read+SHA 172.4 | 18.3 % | ≥ 60 % | **FAIL** |
| W3 | restore | 16.4 (14.0–18.0) | copy+SHA 37.3 | 44.0 % | ≥ 60 % | **FAIL** |
| W3 | restore files/s | 801 (685–879) | 1 822 | 44.0 % | ≥ 60 % | **FAIL** |

Against `4230c70` (same workloads, non-interleaved natives): W1 backup 22.8 → 23.8 %, verify 30.5 →
31.5 %, restore 52.3 → 55.2 %; W2 backup 13.6 → 19.1 %, verify 38.0 → 55.5 %, restore 57.7 → 95.5 %;
W3 backup 14.9 → 15.5 %, verify 19.5 → 18.3 %, restore 45.1 → 44.0 %, files/s 44.9 → 44.0 %. The W2
changes are mostly the reference itself: 5 GiB exceed the page cache and the interleaved native read /
copy (156 / 36 MiB/s) are device-bound like the candidate. **No change in this follow-up is claimed as a
throughput improvement**; W2 restore is the only throughput target met.

Memory (process tree = CLI + gpg, VmRSS summed, 20 ms samples): W2 verify+restore peak **85.7 MiB —
PASS (≤ 256 MiB)**; W1 → W2 **−23.3 MiB (109.0 → 85.7) — PASS (≤ +32 MiB)**. The reader's bounded queues
raised W1's peak from 61 to 109 MiB; the bound does not grow with archive size (W2 is lower). W3 (50 000
files): 162 / 177 MiB — O(file count) bookkeeping, as documented.

### B.4 Full recovery (final code; `followup/w1-drills.json`)

Recovery code changed (the archive reader used by the drill's `artifacts` and `media` phases), so the
drill was re-run: **13 / 13 independent full drills PASS** (3 consecutive functional + 10 performance),
fresh database + fresh media directory each, `--drop-after`. Every run: media artifact `verified`,
archive SHA-256 = the verified retained artifact, 10 000 / 10 000 files SHA-256-verified after
extraction, 6 758 / 6 758 local references resolved beneath the restored root (0 missing, 0 escapes,
0 SHA-256 mismatches), 9 files read back through `GET /uploads/…`, `mount_is_restored_root: true`,
`/health/ready` 200, integrity checks 0, destination removed after its identity check. RTO median
**37.8 s** (10 performance runs; 33.8–56.5), phases: artifacts 14.9, provision 0.11, restore 0.37,
model 0.24, data 0.06, media 17.6, app 4.4 s. P95: NOT VERIFIED (< 20 observations). Plus 3 consecutive
drills in `test_media_recovery.py::test_three_consecutive_full_recovery_drills` (§5). W2 / W3 drills
were not repeated on the final code (13 / 13 each at `4230c70`); measured, not production RTOs.

### B.5 Database-only regression

Not re-measured, deliberately: `pg_backup.py`, `pg_restore_drill.py`, `app_check.py` and `ops/db/*` are
byte-identical to `HEAD` (`git diff --quiet HEAD -- …`, recorded in `evidence/code-freeze.txt`), and
`pg_backup` does not import `media_archive` on a database-only run (test
`test_the_database_only_path_does_not_import_the_media_code`). The 30-pair result of `4230c70`
(`disaster-recovery/dbonly-regression.json`: backup +3.37 %, verify +2.38 %, restore −3.10 %) therefore
measures the current database-only code path. P95: NOT VERIFIED (30 < 100 observations).

### B.6 Disk and resource evidence of this follow-up

Single filesystem `/dev/sdd` ext4 at `/` (1 081 101 176 832 B); free at start 974 843 863 040 B.
Every disk-heavy run held the shared lock (`"lock": {"acquired": true}` in each report) and recorded
per-filesystem samples every 2 s:

| Run (`followup/`) | Peak estimate | Free at start → minimum | Used at peak | Reserve kept | Outcome / cleanup | Space samples |
|---|---|---|---|---|---|---|
| w1-media | 6 GiB | 974.6 → 970.1 GB | 4.46 GB | yes | PASS, run dir removed, 0 cleanup errors | 932 on `/` |
| w3-media | 6 GiB | 974.6 → 969.6 GB | 5.05 GB | yes | PASS, removed, 0 errors | 2 439 |
| w2-media | 22 GiB | 974.6 → 953.0 GB | 21.64 GB | yes | PASS, removed, 0 errors | 7 649 |
| w1-drills | 6 GiB + 2 GiB PG | 974.6 → 970.0 GB | 4.61 GB | yes | PASS, removed, 0 errors; 13 DBs dropped, 13 media dirs removed (inode-checked) | 1 530 |
| w3-media-run1 (SIGTERM) | 6 GiB | 974.1 → 971.9 GB | 2.24 GB | yes | INTERRUPTED, removed, 0 errors | 44 |
| w3-media-run2 (SIGTERM) | 6 GiB | 974.1 → 972.2 GB | 1.87 GB | yes | INTERRUPTED, removed, 0 errors | 33 |

Task-owned paths: `/tmp/pe-elm2.txdn1q` (this session's `$TMPDIR`, recorded at creation, removed at the
end by literal path) and the session scratchpad. Nothing else was created or deleted. No workload was
deferred for storage.

## C. Database → media reference coverage

| Service / domain | Database | Reference table.column | Media storage root | In this recovery set? | Reference check |
|---|---|---|---|---|---|
| Weespas property images | weespas | `property_images.url` (+ `file_size`), `.thumbnail_url` | Weespas `UPLOAD_DIR/images/` | **yes** (weespas set: dump + media) | backup (snapshot vs inventory) **and** drill `app` phase: resolve beneath restored root, size, SHA-256, HTTP |
| Weespas property videos | weespas | `property_videos.url` (+ `file_size`), `.thumbnail_url`, `.streaming_url` | `UPLOAD_DIR/videos/` | **yes** | same |
| Weespas avatars | weespas | `users.avatar`, `agents.agent_profile_picture` | `UPLOAD_DIR/avatars/` | **yes** | same |
| Weespas category icons | weespas | `property_categories.icon_url` | (external URLs in seed data) | **yes** (DB) | same; http(s) → counted `external`, never a local path |
| Commerce listing media | **commerce** (separate PostgreSQL database) | `listings.media_urls` — JSON array of URLs in a `Text` column | Weespas `UPLOAD_DIR/trade/images`, `trade/videos` | **files yes, references no**: the commerce DB is a separate set (`pg_backup --service commerce`) | **cross-set**: `python -m PE.ops.backup.media_refs check --service commerce` (new) against a restored commerce DB + restored Weespas root; malformed JSON = finding |
| Commerce shop avatars / banners | commerce | `shops.avatar_url`, `shops.banner_url` | Weespas `UPLOAD_DIR/trade/images` | files yes, references no | same cross-set check |
| External media (seed photos, a `MEDIA_ORIGINS` CDN) | both | any of the above holding http(s) | none (remote) | **no** — unsupported, reported as `external` | classified, never resolved as a path |
| Remote object storage | — | — | — | **no** — not implemented, not claimed | — |

Established from code, not inferred: Commerce writes no files and deletes none under `UPLOAD_DIR`
(no `unlink`/`remove`/`rmtree` in `commerce/routers`, `commerce/services`); its URLs are created by
Weespas `POST /api/v1/media/trade` (`routers/media.py`, no Weespas row). `media_refs.COMMERCE_COLUMNS`
lists the three columns; a drift guard (`test_every_commerce_media_column_is_checked`) parses
`commerce/models/*.py` with `ast` (commerce has its own virtualenv) and fails on any unlisted
media-looking column. **Commerce media recovery is not claimed as part of a Weespas recovery**: the two
sets have different recovery points, so the cross-set check can legitimately report references to
uploads made after the Weespas set (ops/README.md §3.4.11).

Results within the Weespas recovery scope (39 + 3 + the drills of §B.4): 100 % of local references
examined and resolved beneath the restored root, 0 missing, 0 escapes, external URLs counted and never
resolved. Commerce checker tests: 10 (resolve, external, missing, `..`, backslash, malformed JSON ×2,
symlink out of the root, CLI exit 0 / 1 / 2, Weespas columns unchanged).

## D. Resource safety

* **Preflight before anything is created** (`dr_bench.preflight`): free bytes on every filesystem the
  run uses — `--work`, `$TMPDIR` (PostgreSQL clusters), the report's directory — grouped by device,
  each compared with what it will receive (`PEAK_ESTIMATE[workload]` + `PG_ESTIMATE`) + 10 GiB; refused
  → `NOT VERIFIED` report, exit 74, no run directory (test `test_insufficient_space_refuses_before_creating_anything`).
* **Sampling during the run**: a `SpaceGuard` thread samples all of those filesystems every 2 s
  (fixture generation and native copies included, previously unsampled); after any sample below the
  reserve, every later `check()` raises — no new iteration starts (test
  `test_the_space_guard_stops_new_steps_after_a_reserve_breach`). Each report has `space.filesystems[]`
  with mount, initial / minimum free bytes and sample count.
* **Ownership**: the run directory's (device, inode) is recorded at creation and it is `rmdir`-ed
  (never recursive) only if still that inode; children only through `Owned` (recorded identity, owner
  check, no symlink followed — `remove_tree_at`). Tests: replaced directory, foreign path, symlink
  swapped in, non-empty run directory — sentinels survive, failures reported. Any cleanup failure turns
  the run into `FAILED` (it used to be recorded but the status could stay `PASS`).
* **Reports** are published atomically (`O_EXCL` temp + `os.replace`) and only by a run holding the lock.
## E. Backup consistency and operational boundaries

Re-inspected the upload / delete lifecycle (unchanged since `4230c70`):

| Operation | Code | File vs. row ordering | Atomic? |
|---|---|---|---|
| property image upload | `routers/media.py upload_images` | write files, then `db.commit()` rows | no |
| property image / video delete | `delete_image`, `delete_video` | `unlink` file, then delete row + commit | no |
| property video upload | `upload_video` | write file, then commit row | no |
| trade media upload | `upload_trade_media` | files only (no Weespas row; Commerce stores the URL later in its own DB) | n/a |
| avatar upload / replace | `routers/me.py upload_avatar` | write file, sweep (delete) older `{user}-*` files, commit `users.avatar` (+ `agents`) | no |
| derivatives | Celery `media` queue: `process_property_image(s)`, `process_property_video` (ffmpeg thumbnail), `process_avatar_image` (WebP; may delete a source) | file, then row update | no |
| operator scripts | `scripts/backfill_avatar_downscale.py` (rewrites avatars in place), `commerce/scripts/seed_trade_videos.py` (renders MP4s into `uploads/trade/videos`) | files | n/a |

No write-freeze or maintenance mode exists, so an atomic database + filesystem snapshot is still not
achievable; the documented quiescence procedure is preserved (ops/RUNBOOKS.md "consistent-media-backup")
and was corrected: the two operator scripts were missing from its writer table, and the confirmation
step now checks processes on every host (`pgrep -af 'PE.weespas.main|uvicorn.*weespas|celery.*media|
backfill_avatar_downscale|seed_trade_videos'`) as well as recent file changes (`find "$UPLOAD_DIR"
-newermt '-2 minutes'`). All media Celery tasks are routed to the `media` queue (verified in
`core/celery_app.py` `task_routes` and the `queue="media"` decorator), so cancelling that consumer
stops every worker writer.

Enforcement in code (unchanged, re-tested): start / per-file / end stat views + recently-modified
re-hash → `SourceChanged` (tests: 7 change kinds + the corrected in-read test, 2 variants); snapshot
references vs inventory → "not one recovery point"; manifest published only after complete verification
(hidden `.pending` name until then) — `test_a_reference_without_its_file_fails_the_backup_and_publishes_nothing`,
`test_a_media_change_during_the_backup_fails_it_and_publishes_nothing` (postgres suite, §5).

## 5. Tests (final code)

| Command (from `weespas/`, venv `.ci-work/venvs/weespas`, `PYTHONPATH=<root with PE→repo>:ci`) | Collected | Passed | Failed | Skipped | Exit |
|---|---|---|---|---|---|
| `pytest -p no:cacheprovider -W ignore -rs tests/test_bench_lock_unit.py tests/test_media_reader_unit.py tests/test_media_archive_unit.py tests/test_media_refs_unit.py tests/test_media_refs_commerce_unit.py tests/test_backup_verification_unit.py tests/test_connection_security_unit.py tests/test_db_readiness_unit.py tests/test_uploads_static_mime.py tests/test_trade_media_upload.py tests/test_media_policy.py tests/test_health.py` | 468 | 468 | 0 | 0 | 0 |
| `WEESPAS_REQUIRE_PG_TESTS=1 pytest -p no:cacheprovider -W ignore -rs tests/postgres/test_backup_hardening.py tests/postgres/test_backup_restore.py tests/postgres/test_backup_credential.py tests/postgres/test_backup_verification.py tests/postgres/test_tls_connections.py tests/postgres/test_media_recovery.py` (takes the shared lock) | 70 | 70 | 0 | 0 | 0 |

Per module: bench_lock 25 (new), media_reader 8 (new), media_archive 102, media_refs 18,
media_refs_commerce 10 (new), backup_verification_unit 39, connection_security_unit 38,
db_readiness_unit 29, uploads_static_mime 4, trade_media_upload 5, media_policy 187, health 3;
backup_hardening 9, backup_restore 7, backup_credential 18, backup_verification 9, tls_connections 7,
media_recovery 20. JUnit: `followup/evidence/final-{unit,pg}.junit.xml`. Production-path refusal on the
REAL lock (`evidence/demo-*`): with the lock held, `pytest tests/postgres/…` exited 75 (1.04 s incl.
interpreter start) and `dr_bench media --workload W1` exited 75 in 0.06 s; the existing report file and
`$TMPDIR` were unchanged.

Environmental limitations: WSL2 laptop shared with another trajectory; page cache could not be dropped
(warm / mixed cache); PostgreSQL 14 only; not run: the rest of `weespas/tests` (unaffected modules) and
the commerce suites (commerce code not modified).

## 6. Acceptance matrix

| Requirement | Threshold | Measured / evidence | Status |
|---|---|---|---|
| Benchmark lock | every covered disk-heavy run takes the exact shared lock | `bench_lock.py`; runner + postgres conftest; every report `lock.acquired` | **PASS** |
| Concurrent admission | 0 second runs admitted | 4 runner commands + postgres session refused (tests, real-path demo) | **PASS** |
| Contention response | refusal < 1 s | runner 0.06 s (real path); `main()` < 1 s asserted in 4 tests | **PASS** |
| Side effects on refusal | 0 artifacts / fixtures / DBs / overwritten outputs | tests assert empty work dir + unchanged report; demo: `$TMPDIR` unchanged | **PASS** |
| Lock recovery | acquisition after exit / crash / exception | tests: normal exit, SIGKILL, exception, SIGTERM, third process | **PASS** |
| Backup throughput | ≥ 50 % native read+SHA | W1 23.8 %, W2 19.1 %, W3 15.5 % | **FAIL** |
| Verification throughput | ≥ 60 % native read+SHA | W1 31.5 %, W2 55.5 %, W3 18.3 % | **FAIL** |
| Restoration throughput | ≥ 60 % native copy+SHA | W1 55.2 % FAIL, W2 95.5 % PASS, W3 44.0 % FAIL | **FAIL** (1 of 3) |
| W3 small-file restoration | ≥ 60 % native files/s | 801 / 1 822 = 44.0 % | **FAIL** |
| W2 peak process-tree RSS | ≤ 256 MiB | 85.7 MiB | **PASS** |
| W1 → W2 peak RSS growth | ≤ 32 MiB | −23.3 MiB | **PASS** |
| Database-only median regression | ≤ 5 % backup / verify / restore | +3.37 / +2.38 / −3.10 % (reused: code path byte-identical, §B.5) | **PASS** |
| Database-only P95 | ≥ 100 observations | 30 | **NOT VERIFIED** |
| Local media-reference coverage (Weespas set) | 100 % of supported references | 10 281 refs / 6 758 files per W1 drill, all examined | **PASS** |
| Commerce references | in scope or boundary documented | separate set; cross-set checker + 10 tests; not claimed as recovered | **PASS** (boundary) |
| Missing referenced media | 0 | 0 in all 13 + 3 drills | **PASS** |
| Path escapes | 0 | 0; escape / symlink / backslash tests fail as required | **PASS** |
| Disk reserve | ≥ 10 GiB throughout | minimum 953.0 GB (W2) | **PASS** |
| Unowned cleanup | 0 unrelated paths removed | identity-checked removal; tests with sentinels | **PASS** |
| Full recovery reliability | 3 consecutive successful drills | 13 / 13 (W1, final code) + 3 / 3 (postgres suite) | **PASS** |
| Concurrency tests | 100 % pass | 25 / 25 | **PASS** |
| Security regression tests | 100 % of applicable | 538 / 538 (no skips) | **PASS** |
| Quiescence runbook | every writer, pause method, executable confirmation | RUNBOOKS corrected (2 writers added, process check) | **PASS** |

**Definition of done: NOT met** — 7 of the 10 media throughput criteria (9 ratios + W3 files/s) remain
FAIL. The lock, resource-safety, Commerce boundary and runbook gaps are closed; memory, database-only
and recovery-reliability targets hold.

## 7. Files (all uncommitted)

New: `ops/backup/benchmarks/bench_lock.py`; `weespas/tests/test_bench_lock_unit.py`,
`test_media_reader_unit.py`, `test_media_refs_commerce_unit.py`; this report;
`docs/production-readiness/disaster-recovery/followup/` (machine-readable results, evidence, the removed
in-process OpenPGP attempt kept for review under `removed-inprocess-openpgp-attempt/` — not imported).

Modified: `ops/backup/benchmarks/dr_bench.py` (lock-first protocol, preflight, sampler thread,
identity-checked run directory, atomic report, `probe` command, interleaved natives, tree sampler,
`os.sync` hygiene); `ops/backup/media_archive.py` (reader pipeline with bounded inflation, threaded
per-file hashing, regex path check — the writer is unchanged); `ops/backup/media_refs.py` (Commerce
columns, JSON-array kind, `check` CLI); `ops/backup/benchmarks/summarize.py` (pairing / lock fields);
`weespas/tests/postgres/conftest.py` (session lock); `weespas/tests/test_media_archive_unit.py` (flaky
test made deterministic); `ops/README.md` (§3.4.2, §3.4.8, §3.4.9 lock, §3.4.11 Commerce);
`ops/RUNBOOKS.md` (writers, quiescence check).

Unchanged (verified): `ops/backup/pg_backup.py`, `pg_restore_drill.py`, `app_check.py`, `ops/db/*`,
application code.
