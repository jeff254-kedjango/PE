# M5.1 — browser-testing readiness for M5.2

> M5.1 has no user-facing deliverable and adds no frontend, no mock-up and no browser test. This report states
> what exists for browser testing, what this execution environment can and cannot do, and what M5.2 must set up
> before it may claim end-to-end acceptance. Inspection only: nothing was installed and no global configuration
> was changed. Inspected at commit `68b03bf`, 2026-11-27.

## Summary

| Question | Answer | Status |
|---|---|---|
| Is Playwright Test already the project's browser-test infrastructure? | Yes — `ci/test-e2e.sh`, `weespas-frontend/e2e/`, pinned in `ci/e2e-tools/` | VERIFIED (files read) |
| Is it installed in this environment? | No `node_modules` anywhere in the checkout; no Playwright package on disk | VERIFIED (absent) |
| Are browser binaries present? | No `~/.cache/ms-playwright`; no Chromium, Chrome or Firefox Linux binary | VERIFIED (absent) |
| Can the coding-agent runtime control a browser? | **NOT VERIFIED — not demonstrated.** No Playwright package and no browser binary exist to launch; installing them was outside this assignment | NOT VERIFIED |
| Does any existing browser test touch the Twin database or identity? | No — there is no Twin API yet | NOT APPLICABLE |

## 1. Existing frontend test tools and versions

| Tool | Version | Where | Use |
|---|---|---|---|
| vitest | `^1.6.0` (locked 1.6.1) | `weespas-frontend/package.json`, `package-lock.json` | unit tests, `ci/test-frontend.sh` |
| jsdom / @testing-library/react / jest-dom / user-event | 24.1.3 / 14.3.1 / 6.9.1 / 14.6.1 | same | unit test environment |
| vite | 5.4.21 | same | build, preview server for e2e |
| `@playwright/test` | 1.64.1 (exact) | `ci/e2e-tools/package.json` | end-to-end runner |
| `@axe-core/playwright` | 4.14.0 (exact) | `ci/e2e-tools/package.json` | accessibility checks in e2e |
| playwright (library only) | `^1.60.0` (locked 1.60.0) | `InSAR-Final-main/frontend` | manual probe scripts (`scripts/*.mjs`), not a test suite |
| Node / npm on this machine | v22.23.2 / 12.1.0 | `/usr/local/bin/node` | — |

The InSAR frontend has no unit-test framework. Commerce has no frontend package; `commerce/e2e/*.js` are
Playwright scripts against a persistent development stack (`ci/TEST_INVENTORY.md`).

## 2. Playwright configuration

- Config: `weespas-frontend/e2e/playwright.config.cjs` — `testMatch: *.e2e.cjs`, 1 worker, 0 retries, JSON
  reporter. Projects: `desktop` (Desktop Chrome, 1280 × 800) and `mobile` (Pixel 5).
- Specs: 6 files (auth, account-security, device-sessions, downstream, image-privacy, map-popup-xss). The
  recorded floors are 47 tests (`e2e-pr`) and 94 (`e2e-release`) in `ci/baselines/test-floors.json`.
- Gate: `ci/scripts/playwright_gate.py` fails the run on any failed, flaky or non-allowlisted skipped test and on
  an empty report; `ci/skip-allowlist.txt` allows two mobile-only skips.
- Stack started by `weespas-frontend/e2e/run-auth-e2e.sh` (via `ci/test-e2e.sh pr|release`): a private Redis, a
  throwaway PostgreSQL cluster with `weespas_e2e` and `commerce_e2e` (PostGIS) and provisioned roles, the
  Weespas API (uvicorn, 2 workers), the Commerce API, the InSAR read API on a fixture copy of the DuckDB file,
  the InSAR SPA (vite dev server) and a production build of `weespas-frontend` under `vite preview`.
  **No Twin database and no Twin service is part of that stack.**

## 3. Browser binaries and system dependencies

- Not present: `~/.cache/ms-playwright`, `PLAYWRIGHT_BROWSERS_PATH`, any `chromium-*` directory; `chromium`,
  `chromium-browser`, `google-chrome`, `firefox` are not on PATH. A Windows Chrome exists under `/mnt/c/…`; it
  is not a Linux binary and its use from WSL was not tested (NOT VERIFIED).
- `ci/install-system-deps.sh` installs PostgreSQL 14, PostGIS 3, the client, redis-server, iproute2, gnupg and
  python3-gdal — no browser libraries. Browser libraries come from `playwright install --with-deps chromium`
  when `PE_PLAYWRIGHT_WITH_DEPS=1` (`ci/test-e2e.sh`, `.github/workflows/_pipeline.yml`).
- Already installed here (dpkg): libnss3, libatk-bridge2.0-0, libgbm1, libasound2, libcups2, libxdamage1,
  libxkbcommon0, libpango-1.0-0, fonts-liberation. Whether that set is complete for Chromium is NOT VERIFIED.

## 4. Can the agent runtime access and control a browser?

**NOT VERIFIED.** A launch was not attempted because both prerequisites are absent (a Playwright package to
drive a browser, and a browser binary). No MCP browser tool and no Playwright CLI is available in this session.
Nothing here is evidence that it would work once installed.

## 5. What M5.2 must set up, and prove, first

| Step | Command / change | State here |
|---|---|---|
| Service virtualenvs | `pe_setup_venv weespas`, `commerce` (pip, needs network) | only `twin` and `insar` exist in `.ci-work/venvs` |
| Node dependencies | `npm ci` in `ci/e2e-tools`, `weespas-frontend`, `InSAR-Final-main/frontend` | not done; needs network |
| Browser | `ci/e2e-tools/node_modules/.bin/playwright install chromium` (downloads to `~/.cache/ms-playwright`); system libraries via `PE_PLAYWRIGHT_WITH_DEPS=1` if the launch fails | not done |
| Existing suite green | `ci/test-e2e.sh pr` | not run |
| Prove agent control | launch headless Chromium from the pinned `@playwright/test`, load a page, read the DOM, save a screenshot and a trace; record command, exit status and artefact paths | not done |
| Twin in the e2e stack | a throwaway `twin` database provisioned and migrated to version 7, evidence imported from the artificial M4 fixture (`twin/tests/identity_support.py: build_m4_run`), the M5.2 Twin API started beside the others | belongs to M5.2 |
| Evidence kept per run | screenshots, traces (`trace: 'retain-on-failure'` at least), the JSON / HTML report, console errors and failed network requests collected in the spec and attached to the report; uploaded from `.ci-work/reports/` | the reporter exists; trace / console / network capture must be added to the config and helpers |
| First browser-to-database test | browser → frontend → Twin API → Twin database: resolve a location to a candidate or an asset and show its provenance, asserting against rows imported for the test | belongs to M5.2 |

Prerequisites already in place on this machine: PostgreSQL 14 + PostGIS 3, redis-server, `tc`, `gpg`, `curl`,
Python 3.10, `dev/keys`. The e2e script seeds `InSAR-Final-main/backend/data/demo.duckdb` when it is absent,
which writes inside the repository checkout (gitignored).

M5.2 must not report end-to-end acceptance until the "prove agent control" and "first browser-to-database test"
rows have a recorded, successful run.
