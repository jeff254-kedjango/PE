# 18 — M7 security hardening, engineering completion and acceptance evidence (2026-12-06)

Starting checkpoint `8fe34b3d9e25b04241b1c39cffeda0dfb0a67b70` ("2 Promote M7 engineering hardening implementation"),
branch `main`, equal to `origin/main`, clean; the Project Owner's stash `stash@{0}: On main: pre-sync-backup` present.
Everything below is **uncommitted** engineering work on that checkpoint, returned unstaged. **Nothing here is an Owner
acceptance**; no Owner decision was taken by engineering. Labels: **PASS** (executed, evidence named) · **FAIL** ·
**NOT RUN** · **BLOCKED** · **NOT VERIFIED**. Evidence root: `~/.local/share/pe-evidence/m7-security-hardening-2026-12-06/`
(outside the checkout).

## 1. Root causes found and fixed (each reproduced on the checkpoint first)

| # | Area | Defect as reproduced on 8fe34b3 | Root cause | Fix | Regression evidence (fails on 8fe34b3) |
|---|---|---|---|---|---|
| S1 | Commerce tenant principal | `commerce_app` ran `set_config('pe.principal','bob',true)` and read *Bob's private business*, updated it, and read buyer Carol's order (`principal-forgery/checkpoint-8fe34b3.json`) | `commerce_principal()` trusted a caller-settable custom setting; `current_user` proves the credential, not the user | PostgreSQL verifies an RS256 assertion of the Weespas session authority, bound to the presenting process (proof of possession per transaction) — `ops/db/assertions.py`, `commerce/core/rls.py`, `commerce/core/tenancy.py`, `weespas/routers/internal_auth.py` | `commerce/tests/test_principal_authenticity_postgres.py` (38), `dev/security/reproduce_principal_forgery.py` (checkpoint: reproduced; hardened tree: closed) |
| S2 | Weespas documents — user impersonation, unlock forgery, listing-state escalation, retention escalation | `weespas_app` / `weespas_worker` set `weespas.doc_*` and became any active account, any unlock, any listing's state, the retention purpose | the same: four custom settings read as identity / purpose | Alembic `d2e3f4a5b6c7`: the principal functions read `pe_auth.claims`; API and workers each sign with their own key, registered for their purposes and credential only; listing state bound to one listing and its new state; a deferred guard checks the state at COMMIT | `weespas/tests/postgres/test_document_principal_authenticity.py` (incl. `test_upgrading_a_database_of_the_previous_release_closes_the_impersonation`: the attack works on c1d2e3f4a5b6's SQL, closed after `db_migrate upgrade`) |
| S3 | Weespas listing history | a `listing_state` writer could append a withdrawal for a listing that stayed active — removing "available" time, so R-13 could later treat an available floor plan as never available | nothing tied the event to the listing's actual state | `trg_property_document_events_listing_state` (DEFERRABLE INITIALLY DEFERRED): the recorded state must equal the listing's state at COMMIT | `…authenticity.py::test_a_listing_state_assertion_reaches_one_listing_and_records_only_the_real_change` (23514 at COMMIT) |
| S4 | Twin restricted read attribution | `twin_restricted_read(…, p_subject, p_role, …)` recorded any subject/role; `twin_reviewer` INSERTed audit rows naming anyone (`checkpoint-8fe34b3.json`: accepted) | identity taken from arguments; direct INSERT privilege | twin `0021`: subject/role from the authority's verified assertion; Owner designation required (`twin_operator_designation`, empty); 0018's reader DROPPED; reviewer's INSERT on the audit revoked (role model + migration) | `twin/tests/test_verified_reviewer_identity.py` (incl. `test_upgrading_a_version_20_database_…`), `test_dwelling_row_security.py` (rewritten contract) |
| S5 | Twin audit vs rollback | a direct caller rolled back the read: data kept, audit row lost (0018's stated residual) | audit row and data in one transaction | a COMMITTED request (`twin_restricted_read_request`, xid recorded) is required before the read (`pg_xact_status` = committed); the read still writes its own row | `test_a_read_needs_a_committed_request_so_a_rollback_cannot_erase_who_asked` |
| S6 | Twin decisions / contributions attribution | `adjudication_request.reviewer_subject`, `contribution_submission.contributor_subject` were the caller's | column values trusted | `trg_*_verified_reviewer / _contributor` (0021): row must name the verified subject and role, designated for the capability | `test_a_decision_cannot_be_filed_in_another_reviewers_name`, `test_a_contribution_cannot_be_filed_in_another_contributors_name` |
| S7 | Twin reference provenance (0020 residual) | a pre-0020 `independent_reference` with `created_by` forged to the migrator reads `real_reference` on version 20 (reproduced) | `created_by` was caller-settable before 0020 | 0021 snapshot `match_label_set_legacy`: every independent reference existing at 0021 reads `runtime_declared_unverified` until a reviewed migration attests it (fail closed) | `test_a_legacy_independent_reference_with_a_forged_author_is_not_trusted_after_0021` |
| S8 | Verifier arithmetic (found while building it) | numeric `/` rounds at scale 0 → the Barrett constant was `floor+1` about half the time → intermittent refusal of VALID signatures; `power()` carried a fractional scale → an infinite loop | PostgreSQL numeric semantics | exact `div()`; integer `os2ip`; bounded reductions (refuse, never loop) | `weespas/tests/postgres/test_document_principal_authenticity.py::test_the_verifiers_rsa_arithmetic_matches_python_for_random_keys` (48 modexp vs Python `pow`, 2048–4096 bit) |
| C1–C4 | Weespas Celery (§12) | pool children shared the parent's DB connection (3/40 rows lost); a retry was swallowed by its own dedup lock; the beat leader lease was never renewed (duplicate beats); SIGTERM orphaned 16 workers | fork after a pooled connection; lock without task id; lease taken by a process that exited; no signal forwarding | `weespas/core/celery_app.py`, `services/insar_verify_tasks.py`, `scripts/beat_leader.py`, `scripts/run_workers.sh` | `test_celery_fork_safety.py`, `test_insar_verify.py`, `test_beat_leader.py`, `test_run_workers_launcher.py` |
| I1–I7 | InSAR mosaic / clip (§10) | no build lock (3 of 4 concurrent builders failed); NaN / ±inf reached products; band-count / pixel-type mismatches accepted; GDAL sidecars outside the input identity; processing / threshold changes left products "current"; symlink / foreign destinations replaced; clip currentness by mtime only | — | `InSAR-Final-main/backend/scripts/mosaic_slices.py` (`/3`), `clip_to_common_grid.py` | `test_mosaic_hardening_gdal.py`, `test_publication_process_death.py` (real GDAL, real SIGKILL / EFBIG / EACCES) |

## 2. The database identity assertion design and its threat model

Full text: [`docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md`](../production-readiness/DATABASE_IDENTITY_ASSERTIONS.md).
In short: issuers hold private keys outside the database (session authority → Commerce / twin; Weespas API → user,
listing state; Weespas workers → retention, listing state); PostgreSQL holds only public keys (`pe_auth.issuer_key`,
registered with the superuser credential per profile, audience, purposes and presenting role) and verifies RS256 in
PL/pgSQL; each assertion is bound to an ephemeral presenter key (`cnf`) and proven per transaction against
`pe_auth.challenge()` (backend pid + transaction id), so a copy seen in `pg_stat_activity`, logs or dumps is useless
elsewhere; the verified claims live in a per-transaction binding no runtime role can write; every service policy reads
`pe_auth.claims`. The verifier is owned by a NOLOGIN `<svc>_verifier` role that owns nothing else; four SECURITY
DEFINER functions with pinned `search_path`. It does **not** protect against a compromised issuer process, a
compromised presenter during an assertion's lifetime (≤ 120 s), the issuer's own facts (the Redis unlock), superusers,
the table owner or the BYPASSRLS backup role — stated in §3 of that document.

## 3. Migrations

| Service | Migration | What | Upgrade from the previous release | Fresh-install parity | Downgrade |
|---|---|---|---|---|---|
| all | `python -m PE.ops.db provision` (superuser) | creates `<svc>_verifier`, installs / upgrades `pe_auth` | re-run provisioning (idempotent) before the service migration | `assertions.findings` = [] in `P.audit` | n/a (provisioning) |
| Commerce | row security (`core/rls.py install`, `db_migrate apply`) | `commerce_principal()` reads `pe_auth.claims`; refuses without the verifier | `test_tenant_isolation_postgres.py::test_the_installation_is_idempotent…` (second migration over the first) | same | no downgrade path in Commerce's migrator (forward-only, as before) |
| Weespas | Alembic `d2e3f4a5b6c7` (new; `c1d2e3f4a5b6` untouched) | verified principal functions, listing-state binding, deferred listing-state guard; refuses without the verifier | `test_upgrading_a_database_of_the_previous_release_closes_the_impersonation`; `test_an_upgraded_database_equals_a_fresh_install_and_a_downgrade_keeps_the_protection` | asserted byte-equal SQL (model ↔ migration) and identical catalog definitions | **retains** the protection (previous release fails closed for signed-in documents), logged |
| Twin | `0021_verified_reviewer_identity.sql` (new; 0001–0020 and checksums untouched) | designation table, verified session, two-step audited read, filer triggers, 0018 reader dropped, reviewer audit INSERT revoked, legacy reference snapshot | `test_upgrading_a_version_20_database_closes_the_spoofing_and_keeps_every_audit_row`; `test_an_0017_database_…` (17 → latest = fresh) | `schema_lines(upgraded) == schema_lines(fresh)` | twin migrations are forward-only (as before) |

<!-- RESULTS-PLACEHOLDER -->

## 9. Owner decisions — what changed, what is still the Owner's

No Owner decision was taken. Engineering consequences the Owner should know:

| Item | Status | What the Owner needs to do (if anything) |
|---|---|---|
| **R-13 "conflict"** (doc 17 §3) | **Resolved — there is no conflict.** The canonical rule (retention-schedule R-13, privacy README §2.3: a floor plan never available in its six months is deleted; one available for some time but < 4 months is not deleted, the owner is warned) and this assignment's text ("a document that has previously been available must not be misclassified as never available") say the same thing. Implementation verified against it: availability computed from the event history only (the `visibility` column is never consulted, `property_document_service.availability`), the database's own `weespas_doc_retention_due` requires a non-empty history and no public/interested interval with the listing active; a forged withdrawal can no longer remove available time (S3). Executed under a real Celery worker: never-available deleted, one-day-available kept, not-yet-due kept, other kinds untouched | none |
| OD-27 / OD-28 "signed principal — defer" (doc 17 §3) | **Implemented** as engineering hardening within the approved direction (RLS kept, application authorisation kept, no RLS bypass): the defect was in scope of this assignment (§4) | approve the operating model: per-environment keys, provisioning order, 120 s assertion lifetime, and that a small deployment's main Weespas app holds the authority key (DATABASE_IDENTITY_ASSERTIONS.md §3–4) |
| **Twin reviewer / contributor designations** (new mechanism, OD-12 / CSV contributor authority) | `twin_operator_designation` exists and is **EMPTY**; production restricted reads, identity decisions and contributions are refused by the database until the Owner designates accounts (fail closed). The API's own grants (TWIN_IDENTITY_REVIEWER_SUBJECTS / TWIN_CONTRIBUTOR_SUBJECTS) remain and are also required | name the reviewer and contributor accounts per environment (the same decision doc 17 already asked for), recorded with the migration credential |
| OD-30 building-review acceptance | unchanged design; still enforced by the application, not by the database assertion mechanism (residual R4 below) | none (an engineering follow-up, not a decision) |
| OD-6 / OD-16, D-3, ward licence, P-07/P-08 reference device, project-held record keys, InSAR records per building | unchanged from doc 17 §3 | as doc 17 §3 |

## 10. Remaining defects, risks, failures, blockers and NOT VERIFIED items

| # | Item | Label | Detail |
|---|---|---|---|
| R1 | Production database contains a pre-0020 forged independent reference? | **NOT VERIFIED** | No production database was available to engineering. Exposure if one exists: a forged label set could have backed a `real_reference` evaluation and a production promotion. Remediation implemented: 0021 classifies every pre-existing independent reference as `runtime_declared_unverified` (fail closed) and refuses to migrate if a production configuration operates on a non-real reference (it must be rolled back first) |
| R2 | Compromised issuer process | accepted residual (documented) | the session authority can assert any Commerce/twin account; the Weespas API any Weespas account and unlock; workers retention / listing state |
| R3 | Revocation latency at the database | accepted residual (documented) | ≤ assertion lifetime (120 s default) for database bindings; APIs refuse at once |
| R4 | OD-30 acceptance under `commerce_references` | residual, engineering follow-up | the database does not verify the reviewer of an acceptance; design for the fix in DATABASE_IDENTITY_ASSERTIONS.md §3 |
| R5 | Heartbeat session ids (Commerce `pe.view_session`) | unchanged residual | client-chosen bearer of an anonymous visitor's own telemetry row (doc 17) |
| R6 | Column-level minimisation | unchanged residual | row policies do not hide columns (Commerce public rows; Weespas file name / uploader of a visible document) |
| R7 | Verifier cost | measured, accepted | ≈ 2–5 ms per new assertion, one extra round trip and one RSA proof per presenting transaction; one UNLOGGED write per binding (assigns an xid to read-only transactions) |

<!-- TAIL-PLACEHOLDER -->
