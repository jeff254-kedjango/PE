# Weespas Backend — Current State (authoritative)

_Last reconciled: 2026-06-22; corrected 2026-11-30 (routers, schema management, runtime, tests, direction). Application overview: [`README.md`](README.md)._

This is the single source of truth for what the backend **actually is today**.
The older docs (`README_V2.md`, `BACKEND_ARCHITECTURE.md`, `MIGRATION_GUIDE.md`,
`IMPLEMENTATION_SUMMARY.md`, `CHANGELOG_V2.md`, the various `*_Audit.md`) are
**historical** — they describe earlier phases and are kept for context, not as a
description of the running system.

## What it is
A FastAPI + SQLAlchemy property-marketplace API for the Kenyan market
(~13.8k LOC). Far beyond the "6 models / 9 endpoints" the original README
describes.

## Architecture
- **Layers:** `models/` · `schemas/` · `services/` · `routers/` · `middleware/`
  · `core/`.
- **25 routers** (`main.py`): properties, auth, contact, agents, admin, staff, media, analytics, favorites,
  dismissals, sessions, me, saved_searches, role_applications, billing, metering, notifications, policy,
  reveal, commerce, insar, insar_telemetry, structural_flags, flag_reviews and internal_auth (the
  service-to-service session introspection, `POST /internal/auth/introspect`, SECURITY.md §11.12).
- **Database: PostgreSQL is the live DB.** `core/config.py` → `core/database.py`
  builds a SQLAlchemy engine from `DATABASE_URL` (e.g.
  `postgresql://…@localhost:5432/commercial`), pool_size=10, max_overflow=20.
  Schema: **Alembic** (`migrations/versions/`, 18 revisions, `25fdd2cab350` baseline → `b0c1d2e3f4a5`).
  `f9a0b1c2d3e4` adds `listing_building_identity` (M5.2 Workstream 2): the twin-issued permanent building
  identity (`wsp_id`) of a listing, written only by `python -m PE.weespas.scripts.building_references apply`
  from a twin result (`export` writes the reference bundle, mode 0600, outside the repository). The `wsp_id` is
  as private as the listing's exact coordinates — owner-only (`GET /properties/{id}/building-identity`, no admin
  bypass), absent from every public listing response. Tests are written; they and the PostgreSQL suite are
  still to be run.
  `a0b1c2d3e4f5` adds `property_documents` and `property_document_events`: floor plans and other building
  documents uploaded by a listing's owning agent, who chooses who may open each one (public / private /
  interested users only); files are kept in `PRIVATE_DOCUMENT_DIR`, outside the public `/uploads` mount, and
  a daily Celery sweep (`documents.retention_sweep`) sends the owner's reminders and deletes a floor plan
  never made available to users in the six months after upload. Verified on SQLite (the `weespas`
  suite) and on PostgreSQL 14 (`weespas-postgres`: fresh install, upgrade of a previous release, legacy adoption,
  privilege separation, backup and restore — 2026-12-02). Backup / restore of the private directory is not integrated.
  `b0c1d2e3f4a5` makes `property_document_events` append-only in PostgreSQL (row trigger: no UPDATE / DELETE;
  statement trigger: no TRUNCATE; UPDATE / DELETE revoked from `weespas_app` / `weespas_worker`; both triggers are
  guards the production start-up requires). Only the actor reference of a row can be cleared, when that account
  is erased. Proven as each runtime role in `tests/postgres/test_property_document_events_guard.py`.
  Start-up behaviour is `DATABASE_SCHEMA_STARTUP`: `create` (development / test: `create_all`) or `verify`
  (the default with `APP_ENV=production`: refuses to serve unless the schema is at this release). In production
  the schema changes only through `python -m PE.weespas.scripts.db_migrate` with its own credential
  (`ci/README.md`, `ops/README.md`). The legacy `weespas.db` SQLite file has been removed (was unused).
- **Auth:** access tokens are JWT (HS256, `PyJWT` — `python-jose` until 2026-12-02) + bcrypt (`passlib`); the tokens other services
  verify (Commerce, InSAR telemetry) are RS256, verified there with the public key only. Every signed-in
  request is checked against the session authority (per-device sessions, SECURITY.md §11.12). OTP login via
  Africa's Talking SMS. Helpers in `services/auth_service.py`.
- **RBAC:** roles user/agent/staff/admin; `require_agent/staff/admin`
  dependencies + `verify_property_ownership` (admins bypass). Multi-role via the
  `user_roles` table with fallback to `users.role`.
- **Async stack:** Celery + Redis (broker/result on DB index 1), Flower; each
  offload is behind a per-feature `CELERY_*` flag (default off) with a
  synchronous fallback. Analytics caching uses stale-while-revalidate.
- **Analytics:** per-visitor session middleware, GeoIP (MaxMind), engagement /
  heatmap / funnel aggregations.

## Direction — adaptive, multi-purpose data contribution (agreed principle; not implemented)

Weespas is to become a platform where authorised professionals contribute datasets for declared purposes, and
accepted data flows automatically, traceably and reversibly to the services that use it:
- survey, ground control, footprints, infrastructure, reference labels, training and validation data, rainfall;
- automated purpose-specific validation, quarantine, registration with provenance, automatic downstream availability
  and refresh;
- gated, versioned recalibration or retraining with rollback.

Decision, requirements ADC-01 … ADC-12 and their status:
[`../docs/insar-city-digital-twin/decisions/ADR-0014-adaptive-data-contribution.md`](../docs/insar-city-digital-twin/decisions/ADR-0014-adaptive-data-contribution.md).
Nothing of the upload, validation or adaptation path exists in this backend yet. The proposed milestone is M13
(extended), pending owner decision OD-21.

## Privacy and data access (cross-cutting requirement; partly implemented)

The platform policy is [`../docs/privacy/README.md`](../docs/privacy/README.md). It keeps this backend's role model
(`user` / `agent` / `staff` / `admin`, multi-role through `user_roles`, `verify_property_ownership`) and builds on it
with resource-scoped grants rather than new global roles. What this backend does and does not yet do for each
requirement is in [`privacy-traceability.md`](../docs/privacy/privacy-traceability.md) (PRIV-OWN, PRIV-DEF, PRIV-PROP,
PRIV-RLT, PRIV-STAFF, PRIV-RET) and the [access matrix](../docs/privacy/access-matrix.md) §2. No privacy change was
made to this backend on 2026-12-01: the gaps are recorded for the work that next touches each area, and the
decisions they need are OD-22 … OD-25.

## Configuration (env-driven)
Settings load via `pydantic-settings` from `.env` (git-ignored). See
`.env.example` for the full contract.

- **Required (app won't start without them):** `DATABASE_URL`, `SECRET_KEY`.
  These were previously hard-coded in `core/config.py`; they are now mandatory
  env vars so no usable secret lives in source.
- Other vars: `ALGORITHM`, `ACCESS_TOKEN_EXPIRE_MINUTES`, `DEBUG`,
  `COOKIE_SECURE`, `AT_USERNAME`/`AT_API_KEY`/`AT_SENDER_ID`, `GEOIP_DB_PATH`,
  `REDIS_URL`, `CELERY_*`.

## Run
Python **3.12** (Pillow 13.0.0 needs ≥ 3.11). Imports are rooted at `PE.weespas`, so run through the launcher:
```bash
cd weespas
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env        # then fill in DATABASE_URL + SECRET_KEY
../dev/weespas-backend.sh   # uvicorn PE.weespas.main:app on :8000; docs at /docs, health at /health
```

Seed data: `seed.py` → `seed_expanded.py` → `seed_stats.py` (see `setup_db.sh`);
analytics demo data: `seed_analytics_edges.py`, `seed_heatmaps.py`.

## Test
```bash
ci/test-backend.sh weespas            # main suite (≥ 787 tests; SQLite file + private Redis)
ci/test-backend.sh weespas-postgres   # tests/postgres (≥ 468 tests; real PostgreSQL)
```
See `tests/README.md`.

## Known follow-ups (not done — tracked for later)
1. ~~**Migrations.**~~ **Done:** Alembic is in use (baseline `25fdd2cab350`); production schema changes go
   through `scripts/db_migrate.py`. Still open: the 12 older ad-hoc `add_*.py` / `backfill_*.py` /
   `migrate_*.py` scripts are still in the directory and have not been retired.
2. **Secret rotation.** The values now in `.env` are the previously-leaked ones.
   Rotate the Postgres password and regenerate `SECRET_KEY` before any shared
   deploy (rotating `SECRET_KEY` logs all users out).
3. **Dev seed credentials.** `add_roles.py`, `add_staff_roles.py`,
   `seed_stats.py` contain hard-coded passwords (`admin123`, `agent123`,
   `WeespasAdmin2024!`) for local seeding — not for production. Since 2026-10-19
   an account these scripts create is **unverified** (`phone_verified_at` NULL) and
   cannot hold a session until it completes one phone-code sign-in, so a seeded
   admin with a known password is no longer usable on its own. Still remove them.
4. ~~**Admin seeding.**~~ **Done (2026-10-19).** Startup no longer promotes any
   account (the hard-coded-email seed in `main.py` is removed). The first admin is
   created by an operator with `python -m PE.weespas.scripts.bootstrap_admin
   --email <address> --phone-last4 <DDDD>` against an account that already signed
   up and verified its phone; later admins are granted by an admin in the admin panel. See
   `SECURITY.md` §11.
5. **Production CORS.** Origins come from `CORS_ORIGINS` (default: the local Vite ports) — set it to the real
   frontend origin(s) in production; `main.py` still allows `allow_methods=["*"]` / `allow_headers=["*"]`.
6. ~~**Test depth.**~~ Two CI suites now run (≥ 787 + ≥ 468 tests), including HTTP-layer journeys
   (`tests/README.md`).
