# Privacy requirements — traceability record

The record of where every requirement of the [platform privacy policy](README.md) stands: implemented, tested,
deferred to its workstream, or awaiting approval. It is updated in the same change that touches the functionality.

**Reading it.**
- **Status** is one of: `IMPLEMENTED` (code and tests exist, cited) · `PARTIAL` (part exists; the gap is named) ·
  `GAP` (required, not implemented) · `FUTURE` (belongs to functionality not built yet) · `AWAITING APPROVAL` (an
  owner or legal decision is needed first).
- **Workstream** is an existing milestone or work area. No milestone number is invented; where the roadmap has no
  numbered milestone for a Weespas or Commerce work area, the area is named and its scheduling is part of OD-22.
- **Evidence** was read in the code on 2026-12-01. "Executed" means the cited suite was run on the integrated tree
  (commit `82017e2`, 2026-12-01) and its result — counts, command, evidence path — is in the
  [engineering acceptance register](../insar-city-digital-twin/engineering-acceptance-register.md) §4 and §6
  (PRIV-01 … PRIV-09). The Weespas PostgreSQL suite (`weespas/tests/postgres`) completed later the same day: 542 / 542 at
  `160e4ba` (register SUITE-04). The sequencing direction of 2026-12-01 (the full-scale M5.1 population follows the
  engineering phase) defers a **data population**. It defers no privacy requirement of this phase: the rows below keep
  their status.
- Nothing here marks planned functionality as implemented, and a `GAP` is not closed by hiding it in an interface.

Owner decisions referenced: [M5.2 register](../insar-city-digital-twin/m5-2/owner-decision-register.md) (OD-12,
OD-15, OD-21, **OD-22 … OD-25** added with this policy) and
[M5.1 register](../insar-city-digital-twin/m5-1/owner-decisions.md) (D-5, D-6).

## Dwelling-level records (OD-12)

> **Read with the owner clarification of 2026-12-02** ([policy §2.3](README.md)): building and dwelling *information*
> — layouts, floor plans, the arrangement of dwellings — is not private merely because it describes a dwelling; its
> owner chooses who sees it (PRIV-PROP-02). The rows below are about the twin's dwelling-level *records* and their
> database protection (OD-12 — a different entry from M5.1's D-12, which is about sealing imported evidence). Their
> state is unchanged by that clarification; what it leaves to decide is recorded in the owner register (OD-12 update
> of 2026-12-02).

The immediate exception of the policy (§5). Workstream: **twin M5.2 Workstream 1 (current)**.

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-DWL-01 | Public and ordinary users have no access to individual dwelling records; a reviewer reads one only with an explicit grant, a stated reason and an audit record | `twin/api/app.py` `_restricted_gate` (same 404 as a missing asset; reviewer needs `X-Access-Reason`; `restricted_access_audit` row written **before** data is returned); production accepts only an explicit grant (`twin/api/config.py`) | `twin/tests/test_dwelling_access_matrix.py` (every actor × operation, added with this policy), `test_twin_api_hardening.py`, `test_twin_api_residual_hardening.py` — **executed** | none at the API | every actor without a grant gets the answer of a non-existent identifier on all gated routes; a granted read leaves exactly one audit row; a withdrawn grant and a revoked session are denied | IMPLEMENTED (application level) | — |
| PRIV-DWL-02 | Real dwelling records are not admitted until the database-level access policy is approved, implemented and independently tested | **Database:** migration `0012` — `trg_asset_real_dwelling_gate` refuses every dwelling asset that does not rest on simulation, for every caller; registered as a guard, so a database without it is not ready (`ops/db/privileges.py`). **Application:** `twin/identity/hierarchy.py` `register_unit` | `test_database_privilege_boundary.py::test_the_database_refuses_a_real_dwelling_record_whatever_the_application_passes` (direct SQL, `COPY`, every real origin, no runtime credential can disable it, start-up check reports its absence) and `::test_a_real_dwelling_record_is_refused_until_the_owner_decides` — **executed**. The M5.1 evidence import creates no asset, cross-reference, admission or ledger entry: 0 rows of each after 3 imports, 2 repeats, 3 replays and a killed-and-resumed import of the 120k real-data sample at `9703103` (register M51-ENG-07) — **executed** | the migration that implements OD-12 replaces the gate | 0 real dwelling rows can be created by any runtime credential | IMPLEMENTED (prohibition); it is the safe default, **not** the access policy | OD-12, D-6 for lifting it |
| PRIV-DWL-03 | Dwelling records are protected against direct database queries: service accounts have no unrestricted dwelling access | **None.** `twin_api`, `twin_reviewer`, `twin_worker` hold table-level `SELECT` on the 11 relations that hold or expose a dwelling; no row-level security, no column grants. The audit and the read are separate statements on separate credentials | the gap is pinned: `::test_KNOWN_GAP_the_api_hides_a_dwelling_and_its_read_credential_reads_it_from_the_database`; the fix is prototyped on a test database only: `::test_PROTOTYPE_row_security_closes_the_gap_…` — **executed** | recommended option (b): row-level security with `FORCE` on the seven dwelling-bearing tables, an audited `SECURITY DEFINER` read path for the reviewer, `SELECT` on the audit table revoked from `twin_reviewer`, start-up credential check extended, `KNOWN_GAP` test replaced by the prototype's assertions | all 11 read paths return 0 rows to `twin_api`; a reviewer read without an audit row is impossible in the database; public rows unaffected; latency measured against the baseline below | **GAP — AWAITING APPROVAL** | **OD-12** (who may read; second-person approval; who reads the audit trail; whether existence is restricted) |
| PRIV-DWL-04 | Dwelling records carry nothing about a person | `hierarchy.py` stores structural attributes only and refuses owner, tenant, occupant, phone, email, national-id and similar | `test_property_hierarchy.py::test_no_legal_ownership_tenure_or_personal_data_is_stored` — **executed** | — | refused attributes stay refused | IMPLEMENTED | D-5 (hierarchy / ownership), D-6 (DPIA) before any personal attribute |

Baseline of the gate's latency (a measurement, not a target): register entry **PRIV-PERF-01**.

## Data ownership and user rights (PRIV-OWN)

Workstream: **Weespas — user accounts, profiles and contact management**.

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-OWN-01 | A user can view the personal information held about them | `GET /auth/me`, `/me/*` (profile, device sessions), `GET /policy/me` (`weespas/routers/me.py`, `policy.py`) | `weespas/tests` (me / sessions suites) — **executed** (suite) | a complete view (contact submissions, analytics identifiers, Commerce records keyed by the account) | the view lists every category of the data inventory | PARTIAL | — |
| PRIV-OWN-02 | A user can correct inaccurate information | profile patch; OTP-gated phone and email change (`me.py`) | weespas suite — **executed** | — | — | IMPLEMENTED | — |
| PRIV-OWN-03 | A user decides whether optional personal information is shared, and can withdraw it | one setting, `users.is_public_profile` (default `False`), stored and returned; **no code path consults it** before releasing phone or email (`UserPublicResponse` is defined and unused) | none for enforcement | field-level sharing settings enforced wherever another party reads a profile; withdrawal effective at once | a withdrawn permission is denied on the next read; new settings default to private | GAP | OD-25 (which disclosures exist at all) |
| PRIV-OWN-04 | A user can request a copy or export | none (no export endpoint) | none | an export of the categories of the data inventory, to the account holder only, audited | export contains only the requester's data; cross-user export denied | GAP | OD-24 (scope of an export follows the inventory) |
| PRIV-OWN-05 | A user can request deletion where retention is no longer authorised or required | `DeletionRequest` (self request; staff request + admin approval); approval hard-deletes the account; the request row keeps a name snapshot | `weespas/tests/test_deletion_requests.py` — **executed** (suite) | category-specific handling (anonymise vs delete vs restrict), propagation to Commerce and the twin, search indexes, caches, backups | per the retention schedule | PARTIAL | OD-24 |
| PRIV-OWN-06 | Rights to object to or restrict processing | none | none | a restriction flag honoured by processing paths | — | FUTURE | OD-22 (legal basis per purpose) |
| PRIV-OWN-07 | Documents do not claim an unlimited property right over every record | policy §2.1 states the distinction | — | applied when user-facing terms are written | — | IMPLEMENTED (documentation) | OD-22 |

## Privacy by default (PRIV-DEF)

Workstream: **Weespas — accounts, profiles, contact; listings**.

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-DEF-01 | Phone, email and contact details are private by default | account phone and email are returned only to the account itself, to staff and admin (`staff.py`, `admin.py`), and — phone only — to Commerce over the service bridge; `is_public_profile` defaults to `False` | `weespas/tests/test_users_lookup_bridge.py`, `test_rbac.py` — **executed** (suite) | see PRIV-STAFF-01 and PRIV-3P-02 for the two disclosures that do not consult the owner | — | PARTIAL | OD-25 |
| PRIV-DEF-02 | Exact location and street address of a listing are not public by default | public responses carry fuzzed coordinates; `POST /reveal/{listing_id}` releases the exact location and street address to a signed-in user inside an entitlement window (`weespas/routers/reveal.py`) | `weespas/tests/test_reveal_endpoint.py`, `test_geo_fuzz.py` — **executed** (suite) | the reveal is a product rule ("released under entitlement"); the policy asks for the owner's authorisation or another lawful basis, and an access record | reveal denied when the owner has not authorised it; each reveal recorded | PARTIAL | OD-25 |
| PRIV-DEF-03 | Registering, using a feature, uploading a property or contacting a realtor does not publish private information | no such automatic publication found; `POST /contact` stores name, email, phone and IP with no read endpoint | — | retention for contact submissions (PRIV-RET-02) | — | IMPLEMENTED (no publication) | — |
| PRIV-DEF-04 | New sharing settings default to private | the only setting (`is_public_profile`) defaults to `False`; Commerce `weesstock_listed` defaults to `false`; property documents: no choice ⇒ nothing stored and `private` offered as the default (2026-12-02) | Commerce: `test_weesstock_endpoint.py` — **executed** (suite); `test_property_documents_upload.py` | every new setting: server-side default private + a test | absent value ⇒ private | IMPLEMENTED for existing settings | — |
| PRIV-DEF-05 | Agents' contact details | `GET /agents/public` returns each active agent's business phone and email without authentication (`weespas/routers/agents.py`) | — | confirm that the agent contact fields are business contact data published with the agent's agreement, or add a per-agent setting | — | AWAITING APPROVAL | OD-25 |

## Property information and ownership (PRIV-PROP)

Workstream: **Weespas listings; twin M5 property hierarchy (M5.2 Workstream 2), M12**.

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-PROP-01 | Only the owner (or an authorised representative) manages a property | `verify_property_ownership`: the owning agent, or an administrator | `weespas/tests/test_rbac.py` (`test_owner_agent_may_modify`, `test_non_owner_agent_blocked`) — **executed** (suite) | resource-level grants for representatives (delegates) | cross-owner update and delete denied | PARTIAL (no delegate model) | — |
| PRIV-PROP-02 | Document-level visibility chosen by the owner: **public / private / interested users only** (owner clarification of 2026-12-02, [policy §2.3](README.md)); nothing published without the owner's choice; publishing a listing does not publish documents; the owner is told the consequences before confirming | **Built 2026-12-02 (backend; uncommitted, awaiting owner review).** Weespas property documents: tables `property_documents` + `property_document_events` (Alembic `a0b1c2d3e4f5`), files in a private directory outside the public `/uploads` mount (start-up refuses a private directory inside it), `routers/property_documents.py`, one access rule `services/property_document_service.py::can_access` used by the list and the download. Owner = the listing's owning agent, **no administrator or staff bypass**. A write without a choice or without `acknowledged=true` stores nothing and returns 409 `confirmation_required` with the three choices explained in plain language (private pre-selected). Refusals to non-owners are the same 404 as a document that does not exist. "Interested" = signed in and has saved the listing **or** holds an active location unlock for it (`is_interested`, one function) — the established rule (owner register, reconciliation of 2026-12-02). **History protected in the database (2026-12-02):** `property_document_events` is append-only in PostgreSQL (Alembic `b0c1d2e3f4a5`; row trigger against UPDATE / DELETE, statement trigger against TRUNCATE, UPDATE / DELETE revoked from the API and worker roles, both triggers guards of the role model that production start-up requires); only the actor reference of a row can be cleared, when that account is erased; a document row with history cannot be deleted, nor its listing. Existing listing photos and videos are unchanged (public with the listing) | `weespas/tests/test_property_documents_upload.py` (41), `…_access.py` (101: visibility × caller × listing state, list and download), `…_availability.py` (36), `…_sweep.py` (31), `…_migration.py` (5); **on PostgreSQL, as each runtime role:** `weespas/tests/postgres/test_property_document_events_guard.py` (17 cases: 47 tampering statements refused per role, the application path under the API credential, the retention job under the worker credential, upgrade of an unguarded installation); real processes: `dev/e2e/ws2_identity_e2e.py` (documents section, 34 checks). Results and commands: the handover of 2026-12-02 | the owner-facing screens (choice, confirmation, document list) in the Weespas frontend; backup / restore of the private directory (`ops/backup` covers `UPLOAD_DIR` only); confirmation of the remaining details (the two reminder lead times, OD-26 b; c – g) in [owner register OD-26](../insar-city-digital-twin/m5-2/owner-decision-register.md) | every visibility × actor cell has an explicit allow or deny with a test; absent choice ⇒ nothing stored, private offered; a change takes effect at once in both directions | IMPLEMENTED (backend) — frontend and backup integration NOT BUILT | owner review; OD-26; Q-05 (ownership verification) unchanged |
| PRIV-PROP-03 | Only verified owners manage access | ownership is the listing's agent; ownership verification is an open question (07 Q-05) | — | with M5.2 Workstream 2 / M12 | — | FUTURE | Q-05 |
| PRIV-PROP-04 | An administrator does not bypass ownership without a record | `verify_property_ownership` returns for an administrator **with no audit record** (`weespas/services/auth_service.py`) | `test_rbac.py::test_admin_bypasses_ownership` pins the bypass | an audit record (who, which property, why) for every administrative change to a property the administrator does not own; or the exceptional-access process of PRIV-STAFF-03 | every bypass leaves a record; none is silent | GAP | OD-23 |
| PRIV-PROP-05 | Which permanent building a listing is in (its `wsp_id`) is as private as the listing's exact location (PRIV-DEF-02) | M5.2 Workstream 2 (**uncommitted, not accepted**): Weespas returns it to the owning agent only (`GET /properties/{id}/building-identity`, no administrator bypass) and never in a public listing response or a shops-on-map pin; the twin API shows `weespas.property` references, their resolution and their lineage events to identity reviewers only; bundle and result files are mode 0600 and refused inside the repository. **Not protected at the database level:** `twin_api` / `twin_reviewer` read `asset_xref` with SQL (the PRIV-DWL-03 gap, OD-12 — unresolved); in Weespas every service role reads `listing_building_identity` as it reads `addresses` (PRIV-ENF-02) | `twin/tests/test_identity_references.py`, `weespas/tests/test_building_identity_privacy.py`, `test_shops_near_identity.py`, `test_shops_by_building.py` — status in the Workstream 2 handover (a test that was not executed proves nothing) | acceptance of Workstream 2; the database-level restriction with OD-12; a decision on the pre-existing listing id ↔ InSAR building pairing returned by `GET /insar/shops/near` | no caller other than the owning agent (Weespas) or an identity reviewer (twin) obtains a listing's `wsp_id` through any interface | IMPLEMENTED (interface level) — NOT ACCEPTED; database level: GAP (OD-12) | owner review of Workstream 2 |

## Realtor and professional access (PRIV-RLT)

Workstream: **Weespas agents / listings**.

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-RLT-01 | A realtor has no automatic access to users' phone, email, addresses, documents or finances | the `agent` role opens no user directory: `/staff/*` and `/admin/*` require staff or admin; Commerce finances are party-only | `test_rbac.py::test_require_staff_blocks_agent`; Commerce isolation tests — **executed** (suites) | — | agent denied on every user-directory and financial route | IMPLEMENTED | — |
| PRIV-RLT-02 | Access scoped to client, property, assignment or transaction; revoked when it ends | not modelled (no assignment or client relation) | — | with realtor client functionality | a withdrawn assignment is denied on the next check | FUTURE | — |

## Shop ownership and financial privacy (PRIV-SHOP)

Workstream: **trading layer — Commerce**.

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-SHOP-01 | A shop's orders, receipts and settlement are readable only by its owner and the customer party | `commerce/routers/orders.py`, `receipts.py`: party-only (buyer or seller), otherwise a uniform 404; lists filtered by the caller | `test_settlement.py::test_non_party_cannot_view_order`, `test_receipts.py::test_non_party_cannot_view_receipt` — **executed** (suite) | — | zero cross-party reads | IMPLEMENTED (application level) | — |
| PRIV-SHOP-02 | Isolation between shop owners | ownership chain shop → seller → account on every seller write and read (`_owned_shop`, `_owned_shop_or_404`) | `test_weesstock_endpoint.py::…::test_one_seller_never_sees_another_sellers_numbers`, `test_shop_views_endpoint.py`, `test_catalog_write.py`, `test_boost.py` — **executed** (suite) | — | zero cross-owner reads or writes | IMPLEMENTED (application level) | — |
| PRIV-SHOP-03 | Staff and administrators have no automatic read of shop finances | `require_staff` is used only for the sponsored-cap override (list and decide) and comment moderation; no staff or admin route reads orders, receipts or the ledger | Commerce suite — **executed** | keep it so; any future support access goes through PRIV-STAFF-03 | no staff/admin financial route without the exceptional-access process | IMPLEMENTED | OD-23 for any exception |
| PRIV-SHOP-04 | The owner decides WeStock listing; publishing does not publish confidential finances | `seller.weesstock_listed` (default `false`); unlisted and unknown both 404. A **listed** seller's market detail returns the same credit profile the seller sees, to any signed-in user | `test_weesstock_endpoint.py`, `test_weesstock_market.py` — **executed** (suite) | confirm with the owner which figures a listing publishes (aggregates vs the full credit profile) | published fields = the agreed list | AWAITING APPROVAL | OD-25 |
| PRIV-SHOP-05 | Financial delegates and shop managers by explicit, revocable grant | none: one seller per account | — | resource-level grants (shop manager, inventory manager, sales operator, financial delegate) | a delegate reads exactly its scope; a revoked delegate is denied | FUTURE | — |
| PRIV-SHOP-06 | Protection at the database level | one runtime role `commerce_app` for all shops; no row-level security (asserted by `test_privilege_separation_postgres.py`); service isolation from Weespas and the twin is enforced and tested | `commerce/tests/test_privilege_separation_postgres.py` — **executed** (suite) | a decision whether per-shop database enforcement is required, or whether service-level isolation plus application checks is the accepted control | — | AWAITING APPROVAL | OD-22 |
| PRIV-SHOP-07 | A viewer's phone reaches a shop owner only with the viewer's authorisation | Commerce withholds the phone unless the viewer follows the shop (`commerce/services/live_viewers.py`); Weespas sends the phone to Commerce unconditionally over the service bridge (`weespas/routers/commerce.py`). "Follows the shop" stands in for consent | `test_live_viewers.py`, `weespas/tests/test_users_lookup_bridge.py` — **executed** (suites) | an explicit user setting; Weespas withholds the phone at the source unless it is set | no setting ⇒ no phone leaves Weespas | PARTIAL | OD-25 |

## Staff and administrators (PRIV-STAFF)

Workstream: **Weespas staff / admin; twin M13 ("general audit log in use")**.

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-STAFF-01 | Staff access only what an assigned responsibility needs | every staff account reads every active user's email and phone (`GET /staff/users`, searchable); `_privacy_filter` always returns both | `test_rbac.py` (role gates) | job-specific scopes (customer support, property verification, content moderation, commerce support, privacy administration) as permissions on the existing `staff` role | a staff account without the scope is denied the directory | GAP | OD-25 |
| PRIV-STAFF-02 | Administrators manage the platform without automatic access to confidential content | admin reads all users' email and phone including inactive accounts; hard-deletes accounts; bypasses property ownership — none of it recorded. No admin route reads Commerce finances or twin dwellings (the twin requires an explicit grant, PRIV-DWL-01) | twin: `test_dwelling_access_matrix.py` (admin without a grant is denied) — **executed** | PRIV-STAFF-03 | — | PARTIAL | OD-23 |
| PRIV-STAFF-03 | Exceptional access: recorded reason, minimum necessary, approval, time limit, audit | implemented for twin dwellings only (reason + audit row; grant is explicit; no approval step or time limit) | twin suites — **executed** | a platform exceptional-access process and a general, append-only audit record in Weespas (06 §4 records "general audit log absent") | every exceptional read has reason, approver, expiry and an audit row; denied attempts are recorded | GAP (Weespas) / PARTIAL (twin) | **OD-23** |
| PRIV-STAFF-04 | Role grants and privilege changes are auditable | role changes go through `PATCH /admin/users/{id}/roles` (admin only); one log line; no durable audit row | — | durable audit of role grants and revocations | — | GAP | OD-23 |
| PRIV-STAFF-05 | Human roles are distinct from database identities | application roles never map to PostgreSQL roles; per-service owner / migrator / runtime / backup roles; no runtime role is a superuser or an owner | `weespas/tests/postgres/test_privilege_separation.py`, `commerce/tests/test_privilege_separation_postgres.py`, `twin/tests/test_database_privilege_boundary.py`, `test_privileges.py` — **executed** (suites) | — | — | IMPLEMENTED | — |

## Data contribution (PRIV-CONTRIB)

Workstream: **M13 extended, real-world evaluation phase, M16 (ADR-0014; OD-21)**.

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-CONTRIB-01 | Every contribution has contributor, authority record, declared purpose, provenance, validation, access and permitted-use class | provenance and generation model, validate-then-register pattern (twin); no upload path | twin provenance tests | ADC-01 … ADC-07 | per ADR-0014 | FUTURE | OD-21 |
| PRIV-CONTRIB-02 | Publication and use for training or calibration are separate permissions | recorded as a requirement in ADR-0014; nothing built | — | two independent permissions per contribution, each default "no" | a contribution without the training permission is never read by a calibration job | FUTURE | OD-21, OD-22 |
| PRIV-CONTRIB-03 | Accepted data reaches downstream services only within its restrictions | rainfall: a crop is used by the InSAR consumer only while a PASS validation names it (`fetch_env_context.rainfall_crops`, added in this change); layers carry licence and distribution status | `InSAR-Final-main/backend/tests/test_rainfall_context.py` — **executed** | the general mechanism with the contribution platform | — | PARTIAL (pattern exists for rainfall) | OD-21 |

## Security and access enforcement (PRIV-ENF)

Workstream: **every service; ops**.

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-ENF-01 | Each service holds only the privileges it needs; no service reads another's database | per-service PostgreSQL roles and databases (`ops/db/privileges.py`); cross-service isolation tested | `weespas/tests/postgres/` (incl. `test_backup_credential.py`), `commerce/tests/test_privilege_separation_postgres.py`, `twin/tests/test_provisioning.py::test_isolation_from_other_service_databases` — **executed** (suites). The M5.1 importer runs as `twin_worker` behind the readiness gate; the twin privilege matrix (48 objects × 4 roles, 0 mismatches; 131 refusal probes) — **executed** (register §3.2 C4, M51-ENG-07) | — | — | IMPLEMENTED | — |
| PRIV-ENF-02 | Sensitive records protected at the database level, not only in the interface | table-level privileges per service role. Within a service, row-level protection does not exist: `weespas_app`, `weespas_worker` and `weespas_authority` read all of `users`; `commerce_app` reads all shops; twin: PRIV-DWL-03 | privilege suites pin the current model | per category: decide where row- or column-level enforcement is required (dwellings first — OD-12) | — | PARTIAL | OD-12, OD-22 |
| PRIV-ENF-03 | Cross-service requests are authenticated and revocable | RS256 tokens verified with the public key only; every signed-in request to Commerce, InSAR and the twin is checked with the Weespas session authority; Mobility verifies offline | Commerce / InSAR / twin suites, `ci/test-cross-service.sh` — **executed** (see register XSV-*) | Mobility revocation | a revoked session is refused by every consumer | PARTIAL (Mobility) | OD-15 |
| PRIV-ENF-04 | Sensitive access, denials, privilege changes and consent changes are auditable; audit records hold no secret or unnecessary personal data | twin: `restricted_access_audit` (append-only, server-stamped) and the JSON audit line; Weespas: notification audit chain and payment ledger only | twin: `test_dwelling_access_matrix.py` asserts the audit columns and that no token or credential is stored — **executed** | the general audit record (PRIV-STAFF-03) | — | PARTIAL | OD-23 |
| PRIV-ENF-05 | Exports, downloads and background jobs obey the same restrictions | no export endpoint exists for personal data; Celery tasks run on `weespas_worker` Property documents (2026-12-02): the download route and the retention job use the same access and availability rules as the list; the public static mount cannot serve them | — | applied when an export is built (PRIV-OWN-04) | — | FUTURE | — |

## Retention, deletion and inactivity (PRIV-RET)

Workstream: **Weespas account lifecycle; M16 (production hardening)**. Schedule: [retention-schedule.md](retention-schedule.md).

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-RET-01 | A documented, category-specific retention schedule | 06 §5 (provisional, twin-scoped); the recommended platform schedule is now written down | — | approval, then implementation per category | — | AWAITING APPROVAL | **OD-24** (owner and counsel) |
| PRIV-RET-02 | Information with no continuing purpose is deleted, erased or anonymised | no retention job for contact submissions, visitor-session IP addresses, search logs or view events; the revocation log has an operator-run pruning helper **One job exists since 2026-12-02:** `documents.retention_sweep` (daily; `weespas/services/property_document_tasks.py`) deletes a floor plan that was never available to users in the six months after its upload — file removed, row kept with the reason, owner notified — and nothing else ([R-13](retention-schedule.md)) | `weespas/tests/test_property_documents_sweep.py` (deleted exactly at six months and not one second earlier; never when it was ever available; other document kinds untouched; no visibility changed) | per-category jobs after OD-24; never a table-wide sweep | each job deletes only its category past its period; legally retained records untouched | GAP | OD-24 |
| PRIV-RET-03 | 24-month inactivity **review**, not deletion | nothing implemented (correct: no automatic deletion exists) | — | a review workflow (notify, grace period, then the category's action) | no financial, tax, transaction, audit or dispute record is removed by inactivity | AWAITING APPROVAL | OD-24 |
| PRIV-RET-04 | Deletion reaches indexes, caches, downstream copies and backup expiry | account deletion cascades in the Weespas database; no propagation to Commerce or the twin; backups follow the disaster-recovery retention (`ops/README.md`) | — | propagation events and a backup-expiry statement per category | — | GAP | OD-24 |

## Third-party sharing (PRIV-3P)

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-3P-01 | Personal information is not sold or disclosed for unrelated commercial purposes | no such path exists; outbound integrations are SMS (Africa's Talking, OTP), the M-Pesa rail (stub locally) and map tiles | `pe_forbid_live_providers` keeps tests off live providers | a register of processors when one is contracted | — | IMPLEMENTED (no path) | OD-22 |
| PRIV-3P-02 | Publishing a property or shop does not disclose the owner's contact details | Commerce exposes a seller's account identifier (not contact details) to signed-in users (`test_shop_seller.py::test_only_seller_uuid_crosses`); agent business contact is public (PRIV-DEF-05) | Commerce suite — **executed** | — | — | PARTIAL | OD-25 |

## Accountability (PRIV-ACC)

| ID | Requirement | Existing implementation | Tests | Required implementation | Acceptance criteria | Status | Approval |
|---|---|---|---|---|---|---|---|
| PRIV-ACC-01 | Every role and permission has an accountable owner | database roles: documented per service (`ops/README.md`); application roles: granted by an administrator; the twin review grant names subjects (none named for production — OD-3) | — | an owner per role in this record once OD-22 names them | — | PARTIAL | OD-3, OD-22 |
| PRIV-ACC-02 | Periodic review of roles, privileges, grants, consent, database access, retention, audit and exceptional access | database privilege audit exists as a command (`python -m PE.ops.db … audit`) and as tests; no scheduled review | privilege suites | a review cadence and its record | — | GAP | OD-22 |

## Summary

| Status | Requirements |
|---|---|
| IMPLEMENTED | PRIV-DWL-01, -02, -04 · PRIV-OWN-02, -07 · PRIV-DEF-03, -04 · PRIV-RLT-01 · PRIV-SHOP-01, -02, -03 · PRIV-STAFF-05 · PRIV-ENF-01 · PRIV-3P-01 |
| PARTIAL | PRIV-OWN-01, -05 · PRIV-DEF-01, -02 · PRIV-PROP-01 · PRIV-PROP-02 (backend built 2026-12-02; frontend and backup integration not built) · PRIV-SHOP-07 · PRIV-STAFF-02, -03 (twin) · PRIV-CONTRIB-03 · PRIV-ENF-02, -03, -04 · PRIV-3P-02 · PRIV-ACC-01 |
| GAP | PRIV-DWL-03 (awaiting OD-12) · PRIV-OWN-03, -04 · PRIV-PROP-04 · PRIV-STAFF-01, -03 (Weespas), -04 · PRIV-RET-02, -04 · PRIV-ACC-02 |
| FUTURE | PRIV-OWN-06 · PRIV-PROP-03 · PRIV-RLT-02 · PRIV-SHOP-05 · PRIV-CONTRIB-01, -02 · PRIV-ENF-05 |
| AWAITING APPROVAL | PRIV-DEF-05 · PRIV-SHOP-04, -06 · PRIV-RET-01, -03 |

Implemented in the change that introduced this record (2026-12-01): PRIV-DWL-02 at the database level (migration
`0012`), the dwelling access matrix and its latency baseline (PRIV-DWL-01), and the validation gate on rainfall crops
(PRIV-CONTRIB-03). Everything else above is the state that was found, recorded so that it is fixed where it belongs.
