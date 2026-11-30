# Backend tests

Two pytest suites. The main suite (`tests/`, 60 files) uses a throwaway SQLite file and a private Redis;
`tests/postgres/` (17 files) needs real PostgreSQL. CI requires at least **787** and **468** executed tests
respectively (`ci/baselines/test-floors.json`). The table below lists the main files, not every file.

Weespas runs on **Python 3.12** (Pillow 13.0.0 needs ≥ 3.11; `ci/lib.sh pe_python_version`). The reliable way
to run either suite is the CI script, from the repository root:

```bash
ci/test-backend.sh weespas            # tests/ without postgres/
ci/test-backend.sh weespas-postgres   # tests/postgres/
```

For a quick local run of the main suite in an existing Python 3.12 virtualenv:

```bash
cd weespas
pip install -r requirements.txt -c ../ci/constraints/weespas.txt
pytest --ignore=tests/postgres
```

`conftest.py` sets `DATABASE_URL` (a throwaway SQLite file) and `SECRET_KEY`
before the app imports, so tests never connect to the live Postgres
`commercial` database.

| File | Covers |
|---|---|
| `test_health.py` | App boots; `/health` and `/` respond via `TestClient` |
| `test_auth_security.py` | bcrypt hash round-trip; JWT sign/verify; wrong-secret rejection |
| `test_rbac.py` | `require_agent/staff/admin` allow/deny; ownership check + admin bypass |
| `test_otp_service.py` | One-time codes against a real Redis: CSPRNG, hashed at rest, expiry, single use, attempt limit across codes and across worker processes, send limits, fail-closed, sealed Celery delivery, SMS providers, boot guard |
| `test_auth_flows.py` | HTTP journeys: two-step sign-up, phone-code and password sign-in, unverified and deactivated accounts, admin-only reactivation, phone/email change, no code in any response or log |
| `test_media_policy.py` | Which media URLs a client may store (`core/media_policy.py`): cases shared with the frontend and commerce, `MEDIA_ORIGINS` parsing and fail-fast settings, `PATCH /auth/me` avatar through HTTP (needs Redis, like the auth tests), legacy rows left untouched, the read-only audit and the config-drift check |
| `test_admin_bootstrap.py` | Startup grants nothing; admin endpoints refuse non-admins; `scripts/bootstrap_admin.py` preconditions and CLI |
| `test_device_sessions.py` | Per-device sign-out enforced for Weespas AND (through the introspection endpoint) commerce / InSAR; forced races, uncertain commits, an unavailable authority (503), Redis having no say, the SSE stream re-decided per frame, the session fence on credential changes (SECURITY.md §11.12) |
| `test_internal_auth.py` | `POST /internal/auth/introspect`: per-caller credentials, audience binding, genuine tokens only, fail closed when unconfigured |
| `test_token_signing.py` | RS256 commerce / InSAR token minting: verifies with the public key; the parsed key is reused, not rebuilt per token; a rotated key signs from its first token |
| `test_analytics_session_middleware.py` | The analytics session row: created with a cookie, presence written at most once a minute, the anonymous → signed-in link written at once, the id reported without a re-read |
| `test_admission.py` | Admission control (`middleware/admission.py`): within the bound served; beyond it a prompt 503 + Retry-After; health never shed; no slot leaked after a burst; 0 = off |
| `test_authority_coverage.py` | Every route on the real route table is authorized by the session authority or explicitly public |
| `postgres/` | Real PostgreSQL (+ Redis where relevant): the linearization point and races (`test_authority_concurrency.py`), standby / timeouts / pool exhaustion / outage (`test_authority_failures.py`), Weespas' own routes bounded on the request pool — a silent primary, locks, outage and recovery, TCP liveness, sign-in 503 (`test_request_pool_bounds.py`), the linearization point and stress on the production authority engine — autocommit — and its statement log (`test_authority_engine.py`), the M2 → M3 upgrade with M2's own code (`test_migration_upgrade.py`), the fresh install (`create_all` + `alembic stamp head`) and its parity with an upgraded database, append-only guards included (`test_fresh_install.py`). The append-only guards across the whole lifecycle, existing pre-guard databases repaired by migration `e8f9a0b1c2d3` (`test_append_only_lifecycle.py`); the `relink_eunice.py` maintenance script on a disposable database (`test_relink_eunice.py`). Set `WEESPAS_REQUIRE_PG_TESTS=1` in CI |

### Authentication tests need Redis

`test_otp_service.py`, `test_auth_flows.py`, `test_admin_bootstrap.py` and `test_media_policy.py` exercise
the production Lua scripts, so they run against a real Redis rather than a fake:

- by default they start a private `redis-server` on a unix socket in pytest's temp
  directory (nothing shared, no TCP port) and stop it afterwards;
- or set `WEESPAS_TEST_REDIS_URL` to a disposable Redis database you provide;
- with neither available they are **skipped** (pytest reports the reason) — a run
  that shows these as skipped has NOT tested authentication. Set
  `WEESPAS_REQUIRE_AUTH_TESTS=1` (do this in CI) to turn that skip into a failure.

No SMS is ever sent: delivery is replaced by an in-memory recorder (`sms_outbox`
in `conftest.py`). The browser-level journeys live in
`weespas-frontend/e2e/` (Playwright).

## In CI

`ci/test-backend.sh weespas` (see `ci/README.md`) runs the main suite with `WEESPAS_REQUIRE_AUTH_TESTS=1` and a
private Redis behind `REDIS_URL` for the event bus. `ci/test-backend.sh weespas-postgres` runs `tests/postgres/`
with `WEESPAS_REQUIRE_PG_TESTS=1` and `WEESPAS_REQUIRE_AUTH_TESTS=1`, PostgreSQL 14 (`PE_PG_MAJOR`) and the full
git history. Both load `ci/pytest_pe_guard.py`, which fails the run on any skip not listed in
`ci/skip-allowlist.txt` (none is listed for Weespas), so `test_event_bus.py` and the git-history migration tests
cannot quietly not run.

## Worth adding next
- Property CRUD ownership enforcement through the HTTP layer, as a dedicated test file (sign-up, sign-in and
  protected-route journeys are already covered by `test_auth_flows.py` and `test_authority_coverage.py`).
