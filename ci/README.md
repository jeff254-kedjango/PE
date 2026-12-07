# CI — automated regression and release gates

Every check is a script in this directory and runs on the local development machine. **Development and verification
are local** (owner decision of 2026-11-30): a change is verified by running these scripts locally (`ci/verify.sh
<tier>` runs a whole tier exactly as the workflows define it), and the results are recorded in
[`../docs/insar-city-digital-twin/engineering-acceptance-register.md`](../docs/insar-city-digital-twin/engineering-acceptance-register.md).
GitHub is the remote repository only. The workflow files in `.github/` describe the same gates declaratively.
Development does not depend on GitHub Actions or on hosted runs, and their absence is not a blocker. Nothing in a
workflow file does work that a local command cannot reproduce.

| Document | Contents |
|---|---|
| this file | how to run it, the tiers, the release policy, what an administrator must configure |
| [`TEST_INVENTORY.md`](TEST_INVENTORY.md) | every suite: service, purpose, dependencies, command, tier |
| [`SECURITY_BASELINE.md`](SECURITY_BASELINE.md) | secret / dependency / static-analysis baselines and dispositions |
| [`VERIFICATION.md`](VERIFICATION.md) | measured evidence: runs, counts, durations, repeatability, open items |

## Running it locally

Requirements: **Python 3.12.16** (exactly — `ci/python-version`; every virtualenv is built on it — the helper scripts run on any `python3`), Node 22, PostgreSQL 14 server +
PostGIS 3, `redis-server`, `tc` (`ci/install-system-deps.sh` checks and prints the install command). Nothing else:
virtualenvs, `node_modules` and test data are built by the scripts.

### Python and shared packages (one integration environment)

Every service's lock (`ci/constraints/<svc>.txt`) is generated for ONE Python and says which in its first line.

| Services | Python | Why |
|---|---|---|
| **Weespas, Commerce, twin** — the services that run together (cross-service tier, browser tier, WS2 identity) | **3.12.16**, the patch release in `ci/python-version` | one interpreter for one environment. CPython 3.12 is in its security-fix phase until **2028-10**. Chosen on 2026-12-02 over 3.13 (security fixes until 2029-10) and 3.14 (2030-10): it is the newest supported release on which the project's pinned database layer works. Checked on a real 3.13.18: `SQLAlchemy 2.0.23` does not import there, and `psycopg2-binary 2.9.9`, `uvloop 0.19.0` and `httptools 0.6.1` publish no wheel for 3.13 or 3.14 — every other pin of the three locks does. Going further therefore means replacing the ORM and the database driver of all three services in the same step as the interpreter and the web stack; this change moved the interpreter and the web stack only. **Follow-up (not done): upgrade those four packages, then move to 3.14 — well before 2028-10** |
| InSAR | 3.12 (its own entry in `ci/lib.sh pe_python_version`) | moved off 3.10 (end of life 2026-10-01) on 2026-12-02. Every pin of its lock as it stood on 3.10 installs unchanged on 3.12, so only the interpreter moved (the lock lost the three 3.10 backports `async-timeout`, `exceptiongroup`, `tomli`). Not 3.14: `numpy 2.2.6` and `scipy 1.15.3` publish wheels for 3.10–3.13 only — 3.14 means changing the numerical stack as well. 3.13 was not tried |
| mobility | 3.12 (its own entry) | moved on 2026-12-02 together with its web / token stack (`mobility/requirements.txt`: fastapi 0.162.0, PyJWT 2.15.1, cryptography 50.0.2, anyio 4.16.0, pytest 9.2.0 … — the versions Commerce and the twin run, but mobility is NOT under the shared-pin rule below). Its offline token contract is pinned in `mobility/tests/test_token_contract.py` |
| tools (bandit, ruff) | 3.12 (its own entry) | moved on 2026-12-02; same package versions as on 3.10 |

Python publishes no "LTS" releases; the status of each version is the official lifecycle table
(<https://devguide.python.org/versions/>).

**Shared packages have one version.** A package that more than one of Weespas, Commerce and the twin uses is pinned to
the same version in all three `requirements.txt` files and resolves to the same version in all three locks
(`fastapi`, `starlette`, `pydantic`, `uvicorn`, `httpx`, `anyio`, `cryptography`, `SQLAlchemy`, `psycopg2-binary`,
`pytest`, … — the full table is printed by the check). `ci/scripts/check_shared_pins.py` enforces it: `pe_setup_venv`
runs it for these services, so no suite starts on diverging locks, and `ci/tests/test_shared_pins.py` runs it with the
gate self-tests. To change a shared pin: change it in the three requirements files, regenerate the three locks
(`ci/lock-python.sh <svc> --seed <the lock that already has the new version>`), run the suites.

The scripts find `python3.12` on `PATH` (hosted CI installs it), `$PE_PYTHON`, or a project-local
interpreter under `$PE_WORK/python/`. For the three integration services a 3.12 with another patch release is refused
(and a virtualenv built on one is rebuilt). On a machine without 3.12.16, without touching the system:

```bash
pip install uv && UV_PYTHON_INSTALL_DIR="$HOME/.local/share/pe-python" uv python install 3.12.16
# uv links ~/.local/bin/python3.12 to it; or: export PE_PYTHON="$HOME/.local/share/pe-python/cpython-3.12.16-linux-x86_64-gnu/bin/python3.12"
```

(An interpreter under the checkout's ignored `.ci-work/python/` works too, but that directory is disposable: every
virtualenv that points into it breaks when it is cleaned.)

The development RS256 key pair (`dev/keys/`) is NOT created by the scripts on a developer machine (only on a CI
runner, or with `PE_ALLOW_DEV_KEYGEN=1`). Mobility, **Commerce** (its tests sign tokens with it at import), the
cross-service checks and the Weespas browser suites need it; the twin suites make their own keys.

What a clean checkout on this machine needed before every suite could run (2026-12-01), in order: the project-local
Python 3.12.16 above (the Weespas, Commerce and twin virtualenvs point at it; without it `weespas`, `weespas-postgres`, `commerce`, `twin`, the cross-service
checks, the browser suite and `security.sh config` cannot start); the key pair; and nothing else. Two defects that the
missing key pair had hidden were fixed the first time the suites ran: the real-process checks of `dev/e2e` chose "the
highest `/usr/lib/postgresql/*/bin`" — a client-only PostgreSQL 18 directory here — instead of a directory that holds
a server (now `PE_PG_BIN`, else the newest directory with `initdb`, `pg_ctl` and `postgres`: `dev/e2e/pgbin.py`,
`ci/tests/test_e2e_pg_bin.py`); and `test-cross-service.sh` / `test-e2e.sh` seeded the InSAR dataset without
publishing it, so the InSAR app had no active generation to serve (now the same rule as `test-backend.sh insar`).

A third defect surfaced once those two were out of the way, and it was in the product, not the harness: the
dedicated session-authority process (`PE.weespas.authority_app`) could not start at all — a route function named
`health` shadowed the imported `core.health` module, so its startup hook raised `AttributeError`. Only
`test-cross-service.sh` starts that process for real; the unit test used a `TestClient` outside a `with` block and
never ran the startup hook. Fixed 2026-12-01 (`weespas/authority_app.py`), with a test that starts the app
(`test_the_dedicated_authority_process_starts_and_reports_readiness`). Lesson kept: a suite that cannot run hides
whatever it alone exercises — the cross-service check had been unable to run since the key pair went missing.

Evidence that must outlive a checkout does not belong in `.ci-work/`: it is ignored by Git and is gone with the
checkout (the M5.1c acceptance contract and Stage I evidence were lost that way). Keep it under
`~/.local/share/pe-evidence/` and name the path in the acceptance register.

Disk-heavy suites are serial by design: `twin` and `weespas-postgres` take the shared benchmark lock and one is
refused (exit 75) while the other runs — run them one after the other. On this host that lock (`/tmp/…`) and `pgrep`
do not reach another engineering session (separate `/tmp` and PID namespaces); measured M5 runs therefore also hold
a host lock every session sees (`dev/m5/host_lock.py`).

```bash
ci/verify.sh pr              # the whole PR tier exactly as CI runs it, in a clean snapshot
ci/verify.sh release         # the release tier
ci/verify.sh pr weespas      # one job of a tier

ci/test-backend.sh weespas            # weespas | weespas-postgres | commerce | insar | mobility | twin
ci/test-frontend.sh weespas-frontend  # weespas-frontend | insar-frontend
ci/test-e2e.sh pr                     # pr (desktop) | release (desktop + mobile)
ci/test-twin-e2e.sh                   # the twin identity-review workbench in a browser (throwaway twin stack)
ci/test-cross-service.sh release      # release | extended
ci/security.sh                        # secrets deps sast config workflows (any subset)
ci/repeat.sh 3 weespas commerce       # N consecutive runs, no retries
```

`ci/verify.sh` clones this repository with its full history into `/tmp`, overlays the working
tree (tracked + new files, never ignored ones), reads the tier's jobs from
`.github/workflows/_pipeline.yml` (`ci/scripts/pipeline_jobs.py`), runs them one after another, and
applies the same gate CI requires. Evidence lands in `.ci-work/verify/<tier>-<time>/`.

Running a single script in your own checkout works too, but two things differ from CI: an
existing `InSAR-Final-main/backend/data/demo.duckdb` is reused rather than reseeded
(`PE_INSAR_RESEED=1` rebuilds it), and the scripts **refuse to run** if `weespas/.env`,
`commerce/.env` or `mobility/.env` exists. The services' settings read those files, so a real
one would put live credentials under the tests.

## Weespas database: install, upgrade, downgrade

**Production uses separated database roles** ([`ops/README.md`](../ops/README.md)): a NOLOGIN owner,
a migrator that reaches it only by `SET ROLE`, and restricted runtime roles for the API, workers and
the session authority. In production the application never changes the schema: start-up only
**verifies** it (`DATABASE_SCHEMA_STARTUP=verify`, the default with `APP_ENV=production`) and refuses
to serve when the schema is not at this release, a guard is missing or disabled, or its credential
can own, create, alter, truncate or assume the owner. Schema changes go through the migration process
with its own credential; Alembic refuses to fall back to `DATABASE_URL` outside development / test.

| Situation | Procedure | Proven by |
|---|---|---|
| fresh install | `python -m PE.ops.db provision --service weespas --database <name>` (superuser), then `python -m PE.weespas.scripts.db_migrate install` (migrator: create_all + `alembic stamp head` as `weespas_owner`, grants, audit). (`alembic upgrade head` on an EMPTY database does not work: the baseline revision assumes the legacy tables exist.) | `test_privilege_separation.py`, `tests/postgres/test_fresh_install.py` |
| an existing single-role database | `provision --legacy-role OLD`, `db_migrate upgrade --legacy-role OLD`, deploy, `retire-legacy` (ops/README.md §2.2) | `test_a_previous_release_database_moves_into_the_model` |
| every deployment onto an existing database | back up, `db_migrate upgrade`, `python -m PE.ops.preflight`, roll the release | `test_migration_upgrade.py`, `test_append_only_lifecycle.py`, `test_migrations_refuse_the_runtime_credential` |
| rollback | `alembic downgrade <revision>` with the migration credential. Downgrading below `e8f9a0b1c2d3` deliberately keeps the append-only guards (it logs that it does) | `test_append_only_lifecycle.py` |
| development / test stacks | `APP_ENV=development` / `test`: start-up runs `create_all` as the connecting role, as before | the PR suites |

**Required once on every existing database: `alembic upgrade head` to `e8f9a0b1c2d3`** (now through
`db_migrate upgrade`). A database installed by the fresh-install procedure before `af132e7` has no
append-only guard on `notification_audit` or `payment_ledger`. This revision installs or repairs both
guards and leaves correct ones untouched; a production start-up now refuses to serve without them.

The guards bind every role that does not own the tables. Under the separated model no serving process
owns them, so a stolen application credential can no longer disable a trigger, replace a guard
function or truncate a protected table (`test_privilege_separation.py`: the full prohibited-operation
matrix, as each non-owner credential, on PostgreSQL 14).

## What every run guarantees

* **No silent skips.** Every pytest suite loads `ci/pytest_pe_guard.py`. A skipped or xfailed test
  fails the run unless `ci/skip-allowlist.txt` lists it with a justification. The backend
  allowlist is empty. The browser gate (`ci/scripts/playwright_gate.py`) applies the same rule, and
  it also refuses a test that passed only on a retry.
* **No silent loss of tests.** Each suite must execute at least its recorded number of tests
  (`ci/baselines/test-floors.json`). A deleted, deselected or uncollected test fails the run until
  the floor is lowered in a reviewed change. No coverage tool is in the locked environments yet,
  so this floor, plus the route-authorization coverage tests, is the guard against unexplained
  reductions in security and business-logic coverage.
* **The code under test is this checkout's.** The services import `PE.<service>` from `sys.path`.
  The guard stops the run if any `PE.*` module was loaded from outside the checkout (for example a
  stray `PE/` directory next to it).
* **Real engines.** PostgreSQL 14 + PostGIS 3 and Redis are throwaway instances on free localhost
  ports (`ci/lib.sh`). `WEESPAS_REQUIRE_AUTH_TESTS=1`, `WEESPAS_REQUIRE_PG_TESTS=1` and
  `E2E_REQUIRE_POSTGRES=1` turn a missing engine into a failure. SQLite results are reported as
  SQLite results and never stand in for PostgreSQL.
* **No real provider.** No payment or SMS credential may be set. The Daraja host is forced to
  `127.0.0.1:9`. SMS codes go to the test outbox (pytest: `sms_outbox`; browser:
  `SMS_PROVIDER=test_outbox`).
* **Reproducible dependencies.** Python environments are installed from `requirements.txt` plus
  the exact lock `ci/constraints/<svc>.txt`, then checked: every installed distribution must be
  pinned at exactly its installed version (`ci/scripts/check_python_lock.py`). npm projects install
  with `npm ci`. Tool binaries (gitleaks, OSV-Scanner, actionlint) are pinned and SHA-256 verified.
  GitHub Actions are pinned to commit SHAs.
* **Diagnosable failures.** Each step keeps its full log. Each suite writes JUnit (pytest, vitest)
  or JSON (Playwright) and lists its 15 slowest tests. Every job uploads `.ci-work/reports` as the
  artifact `reports-<tier>-<job>`, pass or fail, and appends a summary table to the job page.

## Tiers

No job is path-filtered. The services share identity, dependencies and helpers, so a change
anywhere can break any of them, and every tier runs every job it lists.

| Job (`_pipeline.yml`) | Command | PR | Release | Extended |
|---|---|:-:|:-:|:-:|
| `static` | `ci/security.sh sast config workflows` | ✔ | ✔ | ✔ |
| `secrets` | `ci/security.sh secrets` (whole history + working tree) | ✔ | ✔ | ✔ |
| `dependencies` | `ci/security.sh deps` | ✔ | ✔ | ✔ |
| `weespas` | `ci/test-backend.sh weespas` | ✔ | ✔ | ✔ |
| `weespas-postgres` | `ci/test-backend.sh weespas-postgres` | ✔ | ✔ | ✔ |
| `commerce` | `ci/test-backend.sh commerce` (SQLite + PostgreSQL/PostGIS passes) | ✔ | ✔ | ✔ |
| `insar` | `ci/test-backend.sh insar` | ✔ | ✔ | ✔ |
| `mobility` | `ci/test-backend.sh mobility` | ✔ | ✔ | ✔ |
| `twin` | `ci/test-backend.sh twin` (M3 QA unittest, the M3 downloader's network-policy tests, then the twin suite on PostgreSQL / PostGIS) | ✔ | ✔ | ✔ |
| `weespas-frontend` | `ci/test-frontend.sh weespas-frontend` | ✔ | ✔ | ✔ |
| `insar-frontend` | `ci/test-frontend.sh insar-frontend` | ✔ | ✔ | ✔ |
| `browser-e2e` | `ci/test-e2e.sh pr` / `release` | desktop | desktop + mobile | desktop + mobile |
| `twin-e2e` | `ci/test-twin-e2e.sh` | ✔ | ✔ | ✔ |
| `cross-service` | `ci/test-cross-service.sh release` / `extended` | — | ✔ | ✔ + M2 fence, 3 trials, DB partition |
| `repeatability` | `ci/repeat.sh 3 <suite>` per backend suite | — | — | ✔ |
| **`gate` — "Required checks"** | `ci/scripts/gate.py <tier>` | ✔ | ✔ | ✔ |

* **PR tier** (`ci.yml`) runs on every pull request, on every push to `main`, in the merge queue
  (`merge_group`) and on demand.
* **Release tier** (`release.yml`) runs on `v*` tags, on pull requests into `release/**`, and on
  demand. It is the complete designated regression suite. A green PR tier does not replace it.
* **Extended tier** (`extended.yml`) runs nightly at 02:30 UTC (05:30 Nairobi) and on demand. A red
  run opens an issue labelled `ci-extended-failure` with the run link, or comments on the open one.
  The next green run closes it. The run itself also stays red on the Actions page.

The `gate` job runs `if: always()` and passes only if **every** job its tier requires concluded
`success`. A skipped, cancelled, missing or unknown job fails it. `ci/security.sh workflows`
(`pipeline_jobs.py --check`) fails if any workflow job is missing from the gate's `needs`, or if
the gate's per-tier expectations differ from the jobs that actually run.

## Release policy

The rules below are written for GitHub's branch protection, should hosted runs be used. Under the local-only policy,
the same gates are applied by running `ci/verify.sh pr` (before merging into `main`) and `ci/verify.sh release`
(before a release) locally, and their recorded results are the evidence.

### Required before merge into `main`

Exactly one required status check: **`PR / Required checks`**. That is the PR-tier `gate` job:
the reusable-workflow check name is `<caller job> / <called job>`. Requiring the gate alone is
deliberate. Branch protection that lists individual jobs is satisfied by a job that was *skipped*,
whereas the gate is not.

### Required before release

**`Release / Required checks`** must be green on the exact commit being released:
* protect `release/**` branches and require `Release / Required checks` on pull requests into them;
* or run *Release verification* (`workflow_dispatch`) on the commit, or let the `v*` tag push run it.
  The deployment that follows (out of scope here) must consume a green run. Configure that with a
  GitHub Environment whose deployment protection rules require it.

### Scheduled

*Extended verification* nightly. Failures are tracked as `ci-extended-failure` issues, which a
maintainer triages within one working day. GitHub disables scheduled workflows after 60 days with
no repository activity, so re-enable it from the Actions page if that happens.

### Administrator configuration (not done by this change; nothing here can enforce it)

1. **Settings → Rules → Rulesets → New branch ruleset** targeting `main` (the default branch):
   * Require a pull request before merging (≥1 approval; dismiss stale approvals).
   * Require status checks to pass: add **`PR / Required checks`**. Enable *Require branches to be
     up to date before merging*, or use the merge queue (the workflow already listens to `merge_group`).
   * Block force pushes; restrict deletions.
   * Leave the bypass list empty (or admins only, audited).
2. A second ruleset for `release/**` requiring **`Release / Required checks`**.
3. A tag ruleset for `v*` restricting tag creation to release managers.
4. **Settings → Actions → General**: allow GitHub-owned actions only (every action used here is
   `actions/*`, pinned by SHA); set workflow permissions to *read repository contents*.
5. Make sure Issues are enabled (the nightly failure tracker needs them).
6. Optionally, a `production` Environment whose protection rules require a green release run.

Until the rulesets exist, these checks report results but **do not block** merges or releases.

## Maintaining it

| Change | How |
|---|---|
| a Python dependency | edit `requirements.txt`, then `ci/lock-python.sh <svc> --seed <svc>/.venv` and review the lock diff |
| an npm dependency | `npm install` in the project, then commit `package-lock.json` (CI uses `npm ci`) |
| a new advisory blocks CI | upgrade the package, or record it in `ci/security/vulnerability-baseline.json` with evidence and a disposition (`SECURITY_BASELINE.md`) |
| a verified secret false positive | in the working tree: a content-bound allowlist in `.gitleaks.toml` (one rule AND one file AND the exact matched text); in history: its commit-bound fingerprint in `.gitleaksignore` — both with the evidence in a comment |
| a reviewed bandit false positive | `# nosec B###  # <reason>` on its line (ids only before the second `#`: bandit reads every word up to it as a rule id or rule NAME, so a reason there can widen the suppression — `sast-nosec-audit` refuses any other form), and the (file, rule) pair with a `REVIEWED: <conclusion>` disposition in `ci/security/nosec-inventory.json` (`sast-nosec-audit` fails otherwise) |
| fixed lint / bandit / ruff findings | rerun the ratchet with `--write` (`ci/scripts/ratchet.py`) to tighten the baseline |
| a test that genuinely cannot run in CI | do not skip it: provide its dependency. Only a property of the test itself (e.g. one viewport) goes into `ci/skip-allowlist.txt` |
| a new CI job | add it to `_pipeline.yml`, to the `gate` job's `needs`, and to `ci/scripts/gate.py` `TIERS` (the parity check enforces all three) |
