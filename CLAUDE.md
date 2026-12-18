# PE — operating manual for every session

Short, factual, binding. Detail lives in the documents linked here; **status lives only in
[`docs/insar-city-digital-twin/milestones/STATUS.md`](docs/insar-city-digital-twin/milestones/STATUS.md)**
(generated) — never restate milestone status by hand in any other file.

## 1. Layout

| Path | What |
|---|---|
| `weespas/` · `weespas-frontend/` | Weespas backend (FastAPI, Alembic, session authority) and its SPA (React, vitest, Playwright `e2e/`) |
| `commerce/` | Commerce service (businesses, shops, catalogue, orders, financial records, discovery); SQLite + PostgreSQL |
| `twin/` | Digital-twin spatial core (PostGIS, numbered SQL migrations `twin/migrations/`, identity registry, `twin/e2e/`) |
| `InSAR-Final-main/` | InSAR backend and the Twin web client (`frontend/`: MapLibre + deck.gl) |
| `mobility/` · `ops/` · `deploy/` | mobility service · database roles / privileges / preflight (`ops/db`) · deployment |
| `ci/` | the one way suites run (`ci/lib.sh`: disposable PostgreSQL / Redis, virtualenvs in `.ci-work/venvs`, `pytest_pe_guard`) |
| `dev/` | launchers, `dev/seed` (development seeder), `dev/env`, benches, **`dev/audit` (the self-audit tool)** |
| `docs/insar-city-digital-twin/` | roadmap (07), specifications, per-milestone records, `engineering-acceptance-register.md`, **`milestones/`** |
| `docs/commerce/` · `docs/product/` · `docs/privacy/` | Commerce design + WP-C acceptance records · product vision, roadmap M13 – M23, two-tap rule, capability register · privacy |

Services import each other as `PE.<service>`: run Python from the directory that **contains** the checkout
(`python -m PE.dev.seed`, `python -m PE.ops.db`, `python -m PE.dev.audit`), or use the `ci/` scripts and
`dev/audit/pe-audit`, which set the import root. Integration services run on the Python of `ci/python-version`
(3.12); the system `python3` may be older.

## 2. The two-tap rule (Owner direction, 2026-12-17) — [`docs/product/two-tap-data-pathways.md`](docs/product/two-tap-data-pathways.md)

- The complete software side is built and exercised on **synthetic development data**; real data comes later. The
  tap is each service's existing environment setting (`COMMERCE_ENV`, `TWIN_ENV`, Weespas `APP_ENV`) — no new mode.
- **Development tap:** development building identities (a `wsp_id` issued in a development database for a genuine
  M4 candidate footprint, non-real origin class) make building-linked features work; every surface labels them
  "Development data". Do not stop a development capability because real data, identities or approvals are absent.
- **Production tap:** only genuine, active, admitted, real-data identities; development / synthetic records are
  refused or excluded server-side regardless of flags. Nothing synthetic is ever presented as genuine.
- Never: fabricate footprints / boundaries / addresses; present a candidate id as a `wsp_id`; write development
  data into a production database; create Owner decisions, keys or approvals; make simulated sales look like
  payments; count synthetic activity in genuine ratings.
- Evidence follows the taps: development-pathway evidence satisfies **engineering** criteria only; real-data
  criteria stay separate and open.

## 3. Databases

- **Standing** local databases (cluster 14/main, `127.0.0.1:5433`: `weespas`, `commerce`, `twin`): read-only
  inspection only (`PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=60000'`). A session never
  writes, migrates or seeds them — it prepares the command and the Owner runs it. Never use backup credentials.
- **Every** write, migration, role, seed, multi-service or browser test runs on **disposable** clusters:
  `ci/lib.sh` (`pe_start_pg`, `pe_pg_createdb`, `pe_start_redis`, `pe_venv`), `twin/tests/conftest.py`,
  `twin/e2e/stack.py`, `weespas-frontend/e2e/run-auth-e2e.sh`, `ci/test-receipt-cross-service.sh`.
- Schema changes are additive with tested upgrade paths (Commerce: SQLite + PostgreSQL; Weespas: Alembic; Twin:
  numbered SQL). Never weaken a guard, RLS policy, validation or existing test to obtain a pass.
- No real external calls (SMS, WhatsApp, FCM, e-mail, TURN, payment, eTIMS, scanners): fake adapters only.

## 4. Running tests and keeping evidence

- The host is shared. Run every test / build / browser / stack command under the shared lock:
  `flock "${PE_TEST_LOCK:-/tmp/pe-test.lock}" <cmd>` (never wrap the lock wait in a short timeout). `PE_TEST_LOCK`
  names the lock file every session on the host must share; when it is unset the lock is `/tmp/pe-test.lock`.
  Targeted files, not full suites, unless asked. **Never wrap `dev/audit/pe-audit run` or `pe-audit selftest` in `flock`:** `run` takes the same lock itself
  (and hashes the tree after it holds it) and refuses to start under an outer `flock` on that file; `selftest`
  needs no lock (throwaway directories, its own lock file).
- Skips are not passes (`PE_CI_GUARD=1` + `-p pytest_pe_guard`). Component / mocked tests are never "browser" or
  "integration" evidence. Fixture or development identities are never "genuine linked-shop" evidence.
- Evidence goes outside the repository, new files only: `~/.local/share/pe-evidence/<date>-<topic>/<area>/` with
  `.log`, `.junit.xml`, `.meta` (exact command, cwd, tree = HEAD + changed paths, env, database class, exit code,
  collected / passed / failed / skipped, duration). The audit tool writes
  `~/.local/share/pe-evidence/<date>-audit/M<N>/`.
- Statuses, exactly: `PASS`, `FAIL`, `NOT RUN`, `BLOCKED`, `NOT VERIFIED`, `PASS WITH LIMITATIONS`,
  `NEEDS OWNER DECISION`. Never claim a test that was not run.

## 5. Git and scope

- Never stage, commit, amend, rebase, push, reset, stash or discard unless the Owner asks. The working tree is
  usually uncommitted — that is why audit results are bound to file content, not to a commit.
- No orphaned backend capability: backend → API → permission → screen → user action → observable result → a test
  of the journey. Reuse existing identity, permission, media, document and financial authorities.
- Engineering never marks Owner acceptance, never records an Owner decision as taken, never invents a threshold.
  Open decisions get a decision record, the safe default implemented, and stay open.

## 6. Milestones: one source of truth — [`docs/insar-city-digital-twin/milestones/README.md`](docs/insar-city-digital-twin/milestones/README.md)

- `milestones/M<NN>.toml` — definition: sources, dependencies, work packages, documents that must stay in step, and
  every acceptance criterion (the specification's own ids) with class, gate, check, threshold and `paths`.
- `milestones/results/M<NN>.json` — recorded results; **written only by the tool**. `milestones/STATUS.md` —
  generated. Editing either by hand is drift (`sync` detects it).
- The **development standard**: a milestone's engineering threshold is met when every `engineering` + `blocking`
  criterion is PASS / PASS WITH LIMITATIONS **on the current tree** (content-hash; otherwise `STALE`), `sync` is
  clean, and everything else is a real-data / Owner-decision / external criterion with its safe default recorded.
  Engineering threshold ≠ Owner acceptance ≠ real-world validation.

```
dev/audit/pe-audit sync M12       # drift between design files, records, milestone file, results, code (exit 1 + what to fix)
dev/audit/pe-audit status M12     # read-only table: state now, STALE, missing evidence, verdict
dev/audit/pe-audit run M12        # execute what is not a current pass (--only-stale | --failed | --all | --criterion ID)
                                  #   takes the shared lock itself — never `flock … pe-audit run`
dev/audit/pe-audit gate M12       # PROCEED (0) / HARDEN (1) / BLOCKED (2)
dev/audit/pe-audit render         # regenerate STATUS.md
dev/audit/pe-audit record M12 --criterion ID --status … --evidence <file>   # result of a long external run only
dev/audit/pe-audit selftest       # the tool's own tests (no lock; never under flock)
```

(`pe-audit` = `python -m PE.dev.audit` on a Python ≥ 3.11, selected from `.ci-work/venvs`.)

## 7. THE PROTOCOL — "Evaluate the implementation condition of M<N> against our development standards; if it passes continue to M<N+1>, otherwise keep hardening"

1. `dev/audit/pe-audit sync M<N>` — fix every drift line it prints (a missing criterion, a dead path, a record that
   no longer mentions the milestone, a stale generated document). Fix the document or the milestone file to match
   the **specification**; never delete a criterion to make drift disappear.
2. `dev/audit/pe-audit status M<N>` — read what is PASS, STALE, HISTORICAL, NOT RUN, FAIL on the current tree.
3. `dev/audit/pe-audit run M<N> --only-stale`, then `dev/audit/pe-audit run M<N> --failed` after fixing — the tool
   takes the shared lock, uses disposable databases, keeps evidence and updates results and `STATUS.md`.
4. `dev/audit/pe-audit gate M<N>`:
   - **HARDEN** → work the listed criteria in the order given (each line carries the command that reproduces it):
     fix the implementation (never the test, guard or threshold), rerun that criterion, and go back to step 1.
     Repeat until the gate changes. If a criterion cannot be met by engineering, say so — do not reclassify it
     to get past the gate; reclassification needs the specification (and usually the Owner).
   - **BLOCKED** → stop and report exactly what is needed and from whom (the gate names it). Do not start M<N+1>.
   - **PROCEED** → (a) `dev/audit/pe-audit render` and confirm `sync M<N>` is clean; (b) add the dated entry to
     `docs/insar-city-digital-twin/engineering-acceptance-register.md` (tree, commands, counts, evidence paths,
     limitations, what stays gated and for whom — copied from the gate output); (c) start M<N+1> **from its
     milestone file**: `dev/audit/pe-audit status M<N+1>`, read its `[[sources]]`, wire each criterion's check as
     the implementation appears (`planned` → `targets`), and run this protocol on it.
5. Always, in every report: the gate decision verbatim, what remains gated (Owner decisions, real data, external),
   and the sentence that the engineering threshold is not Owner acceptance. Never mark Owner acceptance. Never
   edit `results/*.json` or `STATUS.md` by hand. Never commit unless asked.

When another model or reviewer reports on a milestone, check its claims against `pe-audit status` / `gate` and the
evidence files before acting on them: a claim without a reproducible command and an evidence path is not a result.

When a specification changes (a new criterion, a new hardening round), change the specification document **and**
the milestone file in the same change; `sync` fails until both agree.
