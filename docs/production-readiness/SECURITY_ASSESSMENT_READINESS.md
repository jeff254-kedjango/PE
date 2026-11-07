# Independent security assessment — readiness package

> **Status: BLOCKED — INDEPENDENT ASSESSMENT NOT YET PERFORMED.** Everything in this document was
> prepared and verified **internally** (by the engineering team with an AI coding assistant). An
> internal review is not an independent assessment, and Weespas must not be described as
> independently assessed until an external assessor has tested it and issued verifiable results.

Companion documents: [`REPORT.md`](REPORT.md) (gap register, evidence), [`../../SECURITY.md`](../../SECURITY.md)
(controls as designed), [`../../ops/README.md`](../../ops/README.md) (operations),
[`../../ci/SECURITY_BASELINE.md`](../../ci/SECURITY_BASELINE.md) (dependency / static-analysis baselines).

## 1. System and service inventory

| Component | Code | Exposure | Data store | Credentials it holds |
|---|---|---|---|---|
| Weespas API | `weespas/main.py` (FastAPI) | public via gateway (`deploy/insar-gateway.conf`), `/internal/` and `/metrics` blocked at the gateway | PostgreSQL `weespas` (as `weespas_app`), Redis (OTP, rate limits, cache) | `SECRET_KEY` (HS256 access tokens, OTP HMAC), RS256 private key (cross-service tokens), M-Pesa, SMS, introspection secrets, `METRICS_TOKEN` |
| Session authority | `weespas/authority_app.py` | internal network only | PostgreSQL (as `weespas_authority`, SELECT only) | introspection secrets |
| Weespas workers / beat | `weespas/core/celery_app.py` | none (consume Redis broker) | PostgreSQL (as `weespas_worker`), Redis | as the API |
| Commerce API | `commerce/main.py` | public | PostgreSQL + PostGIS `commerce` (as `commerce_app`), Redis (denylist) | RS256 **public** key, introspection secret |
| InSAR read API / control API / pipeline | `InSAR-Final-main/backend` | read API public; control API admin-token | DuckDB file, Redis (Celery) | RS256 public key, admin token |
| Mobility | `mobility/` | public (early stage) | Redis | — |
| Frontends | `weespas-frontend/`, `InSAR-Final-main/frontend` | public static | — | none (build-time origins only) |
| Migration / provisioning / backup jobs | `weespas/scripts/db_migrate.py`, `commerce/scripts/db_migrate.py`, `ops/` | operator hosts only | PostgreSQL as migrator / superuser / backup | migration, admin, backup credentials, backup passphrase |
| Probe | `ops/monitoring/probe.py` | outbound only | Redis (read) | webhook URLs |

## 2. Architecture and threat model

Trust boundaries: (1) internet ↔ gateway ↔ public APIs; (2) Commerce / InSAR ↔ session authority
(`X-Service-Secret`, per-caller, audience-bound); (3) application processes ↔ PostgreSQL (role model);
(4) operators ↔ migration / backup / provisioning credentials; (5) backup storage.

| # | Threat (STRIDE) | Assets | Controls in place | Verified by | Residual |
|---|---|---|---|---|---|
| T1 | Stolen **application DB credential** used to disable guards, rewrite the ledger / audit chain, un-revoke sessions (T, E) | payments ledger, legal audit chain, revocation state | role separation: runtime roles own nothing, cannot ALTER / TRUNCATE / CREATE / SET ROLE; append-only by privilege + trigger; start-up refuses an over-privileged credential | `test_privilege_separation.py` (91 prohibited operations × 4 credentials), commerce matrix | DML within its grants (e.g. mass-UPDATE of `users.name`) remains possible: inherent to an application credential |
| T2 | Stolen **owner / migrator credential** (E) | all | migrator NOINHERIT (needs explicit SET ROLE), used only by migration jobs, absent from serving environments (preflight refuses it) | `test_migrations_refuse_the_runtime_credential`, preflight test | an owner can disable guards — by design; needs secret-store access control + audit logging (hosting) |
| T3 | Token forgery / replay across services (S) | sessions | RS256 with private key only in Weespas; audience-bound scopes; per-request authority decision | SECURITY.md §11, existing suites | key storage (hosting) |
| T4 | Revoked session still accepted (S, E) | accounts | authoritative decision on the primary; DB invariants (revoked stays revoked, epoch only rises) — now unbypassable by the runtime role | M3 suites, matrix rows `unrevoke-session`, `lower-auth-epoch` | — |
| T5 | Credential / token leakage in logs (I) | tokens, passwords | redaction filter on every record; no raw paths/query strings in access records; uvicorn access log lowered | `test_credentials_never_reach_the_log_output` (7 forms) | third-party library logs at DEBUG; log pipeline access control (hosting) |
| T6b | Stolen **backup credential** used to read other databases or modify data (I, T) | every database of the cluster | per-database backup role: member of no role (was `pg_read_all_data`: cluster-wide reads), SELECT on its own database only, no write / LO creation / grant option / ownership; BYPASSRLS confers no access | `test_backup_credential.py` (both identities, both directions; control with the old membership reads the other tenant's rows) | it reads all of its OWN database (its purpose); pg_hba restriction per database recommended (hosting) |
| T6 | Backup theft (I) | full database | GPG AES-256 with a passphrase from the secret store; dumps never written unencrypted to the backup directory (0700); backup role read-only | `test_the_backup_is_encrypted_checksummed_and_snapshot_consistent` | passphrase management, off-host storage ACLs (hosting) |
| T7 | Tampered backup restored (T) | integrity | SHA-256 of ciphertext and clear dump in the manifest; drill refuses a mismatch before touching any database | `test_a_tampered_or_undecryptable_backup_is_refused…` | manifest itself is not signed (an attacker who can rewrite both file and manifest is not detected) |
| T8 | Restore overwriting production (D) | production DB | drill refuses an existing database and the source cluster | `test_the_drill_refuses_to_overwrite…` | operator error on a fresh host is still possible |
| T9 | Monitoring blind spots → prolonged outage (D) | availability | readiness endpoints, heartbeat, backlog, backup freshness, webhook alerting | `test_ops_monitoring.py`, alert drill | hosted delivery not verified |
| T10 | Metrics endpoint leaking internals (I) | operational data | off unless `METRICS_TOKEN`; bearer, constant-time compare; gateway blocks `/metrics` | `test_metrics_are_off_without_a_token…` | — |
| T11 | Vulnerable dependencies (E) | all | OSV gate blocks NEW critical/high | `ci/security.sh deps` | **133 pre-existing advisories (12 critical, 63 high)** — open |
| T12 | Supply chain / CI tampering (T) | builds | actions pinned by SHA, locked Python environments, verified tool binaries | `ci/security.sh workflows` | branch protection not configured; hosted CI never run |

## 3. Attack surface summary

* **Public HTTP**: Weespas `/api/v1/*` (auth, listings, payments callback `POST /api/v1/billing/mpesa/callback`
  with optional IP allow-list, media uploads, SSE), Commerce `/api/v1/*`, InSAR read API, Mobility.
  Health endpoints (`/health`, `/health/ready`, `/health/authority`) are public through the gateway
  and disclose dependency status words and exception TYPE names only.
* **Internal HTTP**: `/internal/auth/introspect` (service secret), InSAR control API (admin token),
  `/metrics` (bearer).
* **Data stores**: PostgreSQL (two databases), Redis (no AUTH configured in the templates — hosting
  must restrict network access or set a password), DuckDB file, `uploads/` directory.
* **Operator paths**: migration, provisioning, backup, restore drill, `bootstrap_admin`.
* **Browser**: CSP image policy, token storage in the SPA (SECURITY.md §11.7, §12–13).

## 4. Database role and privilege matrix (verified on PostgreSQL 14.24)

| Operation (on protected objects) | owner | migrator (no SET ROLE) | app / worker | authority | backup |
|---|:-:|:-:|:-:|:-:|:-:|
| SELECT | ✔ | ✘ | ✔ | ✔ | ✔ |
| INSERT / UPDATE / DELETE ordinary tables | ✔ | ✘ | ✔ | ✘ | ✘ |
| INSERT append-only tables | ✔ | ✘ | ✔ | ✘ | ✘ |
| UPDATE / DELETE append-only tables | trigger refuses (P0001) | ✘ | ✘ 42501 | ✘ 42501 | ✘ 42501 |
| Un-revoke a session / lower an epoch | trigger refuses | ✘ | trigger refuses 23514 | ✘ 42501 | ✘ 42501 |
| TRUNCATE any table | ✔ (append-only: trigger refuses) | ✘ | ✘ | ✘ | ✘ |
| ALTER / DROP table, DISABLE / DROP trigger, replace guard function | ✔ | ✘ | ✘ | ✘ | ✘ |
| CREATE in schema / database, TEMP, extensions | ✔ | ✘ | ✘ | ✘ | ✘ |
| SET ROLE owner / SESSION AUTHORIZATION / GRANT role to self / ALTER ROLE attributes | — | SET ROLE owner ✔ | ✘ | ✘ | ✘ |
| COPY to/from server files or programs | ✘ | ✘ | ✘ | ✘ | ✘ |
| sequences: read state / `nextval` / `setval` | ✔ | ✘ | ✔ / ✔ / ✘ | ✔ / ✘ / ✘ | ✔ / ✘ 42501 / ✘ 42501 |
| large objects: create / read / write / unlink | ✔ | ✘ | ✘ / ✘ / ✘ / ✘ | ✘ | ✘ 42501 / ✔ / ✘ 42501 / ✘ 42501 |
| rows hidden by row-level security | owner: yes unless FORCE | ✘ | filtered | filtered | read (BYPASSRLS), its own database only |
| any read in ANOTHER database of the cluster | ✘ | ✘ | ✘ | ✘ | ✘ (was ✔ under `pg_read_all_data`) |

Source of truth: `ops/db/privileges.py`; every cell above is an executed assertion in
`weespas/tests/postgres/test_privilege_separation.py` / `commerce/tests/test_privilege_separation_postgres.py`.

## 5. Security verification evidence (internal)

See REPORT.md §E for commands, counts and outcomes. Highlights: 383 + 1 Weespas privilege tests,
61 + 1 Commerce privilege / drill tests, the full Commerce PostgreSQL suite (952) as `commerce_app`, the
PR-tier browser suite (47) against API / authority / Commerce running as runtime roles, 7 backup /
restore / PITR tests, 18 monitoring tests.

## 6. Unresolved findings (internal review, at this commit)

| ID | Severity | Finding | Status |
|---|---|---|---|
| PRB-51 | **Critical/High** | 133 known dependency advisories (12 critical, 63 high) pinned before CI existed; OSV gate stops only NEW ones | NOT FIXED — owner disposition pending; release blocker |
| PRB-50 | High | No independent assessment | BLOCKED |
| PRB-41 | High | No off-host backup storage / WAL archive in a hosting environment | BLOCKED (hosting) |
| PRB-52 | High | Branch protection / required checks not configured; hosted CI never executed | BLOCKED (repository admin) |
| PRB-53 | Medium | Database and Redis connections are not required to use TLS / authentication in the templates | NOT FIXED — hosting decision |
| PRB-09 | Medium | Deleting a user with payment history fails on the append-only ledger (retention vs erasure policy undecided) | NOT FIXED — product / legal decision |
| PRB-04b | Low | Commerce append-only tables are protected by privilege only (no trigger): the owner role could still rewrite them | NOT FIXED — recommended trigger migration |
| PRB-07b | Low | Backup manifest is not signed | NOT FIXED — sign with the backup key in hosting |

## 7. Proposed independent assessment scope

1. **Application penetration test** (black + grey box) of Weespas, Commerce, InSAR read API through the
   gateway: authentication (OTP, password, step-up), session / device revocation across services,
   authorization of every role (`agent`, `staff`, `admin`, `engineer`…), IDOR / cross-tenant existence
   oracles, payment callback forgery, media upload handling, SSE.
2. **Service-to-service**: session authority introspection (secret handling, audience binding, replay),
   InSAR control API.
3. **Database**: attempt to escalate from each runtime credential (given to the assessor) to owner;
   tamper with append-only data; verify the privilege matrix independently.
4. **Infrastructure / hosting** (once it exists): network segmentation (`/internal/`, Redis,
   PostgreSQL not public), TLS configuration, secret store access, backup bucket ACLs and encryption,
   logging pipeline access.
5. **Operational**: restore a backup with the runbook (observed), credential rotation exercise.
6. **Source review** of `weespas/services/auth_service.py`, `session_authority.py`, `otp_service.py`,
   `billing_service.py`, `routers/internal_auth.py`, `ops/db/privileges.py`.

**Access the assessor needs**: a staging deployment equal to production; test accounts for every role;
runtime DB credentials (for T1 testing) on staging; repository read access; this package; a named
contact. **Out of scope** unless agreed: social engineering, physical, DoS against shared hosting.

## 8. Remediation tracking template

| ID | Source (assessor ref) | Title | Severity (CVSS 3.1 / assessor) | Component | Owner | Found | Target date | Fix (PR / commit) | Verified by (test / retest) | Status (Open / Fixed / Accepted / False positive) | Risk acceptance (who, until) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| | | | | | | | | | | | |

Rules: Critical — fix before launch, no exception; High — fix before launch or a written, time-boxed
risk acceptance by the founder; every fix carries a regression test that failed before it.
