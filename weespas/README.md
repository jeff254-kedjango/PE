# weespas — the front door: identity, listings, structural flags, and the data-contribution platform to come

Weespas is the platform's front door. It owns identity and sessions, roles, the property marketplace (listings, media,
agents), the verification badge, structural-flag intake from engineers and authorities, billing, and notifications.
It is the **session authority** that Commerce, InSAR and the twin API ask about every signed-in request.
FastAPI + SQLAlchemy on PostgreSQL, Celery + Redis, **Python 3.12**.

- Current backend state, in detail: [`STATE.md`](STATE.md).
- Security model: [`../SECURITY.md`](../SECURITY.md).
- Project overview: [`../README.md`](../README.md).
- [`README_V2.md`](README_V2.md) and the other v2.0 documents are historical.

## Status

| Area | State |
|---|---|
| Accounts, phone-code and password sign-in, per-device sessions, roles (user / agent / staff / admin), first-admin bootstrap (`routers/auth.py`, `sessions.py`, `me.py`, `admin.py`, `scripts/bootstrap_admin.py`) | **Implemented and verified** |
| Session authority for the other services (`routers/internal_auth.py`, `POST /internal/auth/introspect`; one credential per caller: Commerce, InSAR, the twin API) | **Implemented and verified** |
| Listings, media, agents, favourites, saved searches, analytics (`routers/properties.py`, `media.py`, `agents.py`, `favorites.py`, `saved_searches.py`, `analytics.py`) | **Implemented and verified** |
| Structural flags and their review (`structural_flags.py`, `flag_reviews.py`) and the InSAR bridge (`insar.py`, `insar_telemetry.py`, RS256 telemetry tokens) | **Implemented and verified** |
| Billing and metering (`billing.py`, `metering.py`): the no-wallet settlement rule (`../billing_architecture.md`); M-Pesa STK callback | **Implemented**; the provider is exercised only against a local stub in tests |
| Notifications (`notifications.py`, append-only `notification_audit`) | **Partially implemented**: delivery to owners, authorities and tenants (work_flow §5, P4c / P4d) is **not implemented** |
| Database roles and schema | **Implemented and verified**: `weespas_owner` / `weespas_migrator` / `weespas_app` / `weespas_worker` / `weespas_authority`; Alembic (17 revisions, head `a0b1c2d3e4f5`); verify-only start-up in production (`ops/README.md`) |
| Listing → InSAR building resolution (`services/insar_resolver.py`) | **Implemented** as a geometric rule; unchanged by M5.2 Workstream 2 (the row below sits beside it) |
| Listing → permanent building identity, M5.2 Workstream 2 (`models/building_identity.py`, `services/building_reference_service.py`, `scripts/building_references.py export / apply`, `GET /properties/{id}/building-identity`, `GET /insar/shops/by-building`, the identity guard in `GET /insar/shops/near`) | **Implemented and tested** — SQLite and PostgreSQL suites, and the cross-service check over real processes (2026-12-02); not accepted. The twin issues the `wsp_id`; Weespas exports references and applies the twin's result, never guesses one. A listing's `wsp_id` is as private as its exact coordinates: owner-only, in no public response, never logged; bundle / result files are mode 0600 and outside the repository |
| Documents an owner uploads to a listing — floor plans, building plans (`models/property_document.py`, `services/property_document_service.py`, `routers/property_documents.py`, `services/property_document_tasks.py`): the owner chooses **public / private / interested users only** per document and confirms after being shown the consequences; files in a private directory (`PRIVATE_DOCUMENT_DIR`, never under the public `/uploads` mount) served only through the authorised route; availability history; daily `documents.retention_sweep` (a floor plan never available to users in its first six months is deleted; inbox reminders). Privacy policy §2.3, `docs/privacy/` | **Backend implemented and tested** (SQLite, and over real processes in `dev/e2e/ws2_identity_e2e.py`); awaiting owner review. **Not built:** the frontend screens; backup / restore of the private directory; a database-level append-only guard on the history table. Details awaiting the owner: register OD-26 |
| **Adaptive multi-purpose data contribution** (below) | **Planned for a future milestone**: architectural principle agreed (ADR-0014); **not implemented** |

**Real-world matching accuracy and performance evaluation are deferred until completion of the software engineering
phase. They will require independently labelled reference data and approved performance targets.** For Weespas this
covers the listing-to-building resolution and, later, any model the contribution platform adapts. Engineering
performance (API latency, admission bounds, pool limits) is measured now: see the project acceptance register.

## Direction: Weespas as an adaptive, multi-purpose geospatial data platform

Weespas must not become a place where files are uploaded for storage. Authorised professionals will contribute
datasets for declared purposes:
- engineers, surveyors, geospatial analysts and other authorised contributors;
- field survey measurements, ground-control points, footprints, infrastructure and asset data;
- independently labelled reference, validation and training data;
- environmental and rainfall data.

The platform will then:
1. identify each dataset's purpose, source, format, CRS and metadata;
2. run automated integrity, structure and purpose-specific quality checks;
3. reject or quarantine what fails, without contaminating operational data;
4. register what passes, with provenance, ownership, version and intended use;
5. make it automatically available to the services and pipelines that subscribe to that purpose;
6. refresh dependent indexes and products;
7. where appropriate, drive controlled, versioned recalibration or retraining. Every candidate passes measurable
   quality and safety gates before promotion; a failed candidate is held back and the previous version stays in
   service; and every step is traceable, reproducible and reversible.

This is a core architectural principle, not a file-upload feature:
- **Decision:** [ADR-0014](../docs/insar-city-digital-twin/decisions/ADR-0014-adaptive-data-contribution.md),
  requirements ADC-01 … ADC-12 and the implementation status of each.
- **Milestone (proposed):** M13 extended, subject to owner decision OD-21
  ([07 §2](../docs/insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md#2-milestone-mapping)).
- **What already exists:**
  - the provenance and generation model of the twin database;
  - the validate-then-register pattern of the M3 and rainfall pipelines;
  - the field-observation schema;
  - the empty reference-label tables of M5.1.

## Interfaces and dependencies

- **Issues to Commerce:** `commerce_trade` RS256 tokens.
- **Issues to InSAR:** `insar_telemetry` RS256 tokens. The development key pair is in `dev/keys/`.
- **Introspection:** answers `POST /internal/auth/introspect` for Commerce, InSAR and the twin API.
- **Infrastructure:** PostgreSQL, Redis (cache `/0`, Celery `/1`), Africa's Talking SMS (OTP), and M-Pesa through
  ngrok in development.

## Run and test locally

```bash
dev/weespas-backend.sh                 # :8000 (Python 3.12 venv weespas/.venv; uvicorn PE.weespas.main:app)
dev/weespas-celery.sh                  # async tasks, billing reconcile
ci/test-backend.sh weespas             # main suite, SQLite file + private Redis (floor 787)
ci/test-backend.sh weespas-postgres    # real PostgreSQL 14: privileges, migrations, authority races (floor 468)
ci/test-frontend.sh weespas-frontend   # the shared React frontend (floor 1593)
ci/test-e2e.sh pr                      # browser journeys against a throwaway stack (floor 47)
```

## Limitations

- The production runtime must be Python 3.12 (CI and development: exactly 3.12.16, `ci/python-version` — the same
  interpreter as Commerce and the twin). Pillow 13.0.0 does not install on 3.10, which is end-of-life since
  2026-10-01. This is owner decision OD-19.
- 12 older ad-hoc schema scripts (`add_*.py`, `migrate_*.py`, `backfill_*.py`) remain in this directory; under the
  role model they fail with *permission denied* by design.
- `main.py` allows all CORS methods and headers; restrict them in production (`STATE.md`).
- The dedicated session-authority process (`PE.weespas.authority_app`, the `weespas_authority` credential) could not
  start until 2026-12-01: a route function named `health` shadowed the `core.health` module its startup hook uses.
  Fixed (`authority_app.py`), with a test that starts the app; `ci/test-cross-service.sh release` exercises the real
  process (61 / 61 revocation checks).
- **Privacy (platform policy, `../docs/privacy/`).** Weespas holds the accounts and contact data the policy is
  mostly about. What exists: per-account roles with a property-ownership check, private-by-default
  `is_public_profile`, fuzzed public coordinates with an entitlement-gated reveal, self-service profile and device
  sessions, a deletion-request workflow, service-level database roles. Recorded gaps, to be closed in this
  application's own work, not yet implemented: no general audit record; an administrator changes any listing and
  reads or deletes any account with no record; every staff account reads every user's phone and email (no job
  scope); `is_public_profile` is stored but consulted nowhere; no data export; no retention jobs. Requirement by
  requirement: [`privacy-traceability.md`](../docs/privacy/privacy-traceability.md); decisions needed: OD-22 … OD-25.
