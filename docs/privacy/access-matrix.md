# Access matrix

Who may do what, per data category, **as the code enforces it on 2026-12-01** — with the authorisation rule that is
accountable for each sensitive operation and the test that proves the outcome. It records the state found; where that
state falls short of the [policy](README.md), the cell says so and names the requirement in the
[traceability record](privacy-traceability.md).

**Scope.** Section 1 is the matrix of the current milestone (twin M5.2 Workstream 1: dwelling-level records). It is
complete — every actor × operation has an explicit outcome and a test — and is the one the acceptance criteria of
policy §6 apply to. Sections 2 and 3 map the existing Weespas and Commerce controls; they are a baseline for the
workstreams that own them, not a claim that those services meet the policy.

Legend: **allow** · **deny** · **n/a** (the operation does not exist) · ⚠ (allowed today, contrary to the policy:
a recorded gap).

## 1. Dwelling-level records (twin) — current milestone

Authorisation rule: `twin/api/app.py` `_restricted_gate` + `twin/api/auth.py` `review_grant` (explicit grant in
production) for the API; `ops/db/privileges.py` `TWIN` role model and migration `0012` for the database.
Evidence: `twin/tests/test_dwelling_access_matrix.py::test_every_actor_and_operation_on_a_dwelling_record_has_an_explicit_outcome`
(set `TWIN_DWELLING_ACCESS_MATRIX_OUT` to keep the measured matrix as JSON) and
`twin/tests/test_database_privilege_boundary.py`. The record is a **synthetic** dwelling: no real one can exist.

| Actor | Read by identifier (5 routes) | List / spatial search | Hierarchy of the building | Create | Update | Delete | Publish / share | Reveal | Export | Administrative |
|---|---|---|---|---|---|---|---|---|---|---|
| Public / unauthenticated | deny (401) | deny (401) | deny (401) | deny | deny | deny | n/a | n/a | n/a | deny |
| Ordinary user | deny (404, as a missing record) | not included | not disclosed | deny | deny | deny | n/a | n/a | n/a | deny |
| Realtor / agent | deny (404) | not included | not disclosed | deny | deny | deny | n/a | n/a | n/a | deny |
| Professional | deny (404) | not included | not disclosed | deny | deny | deny | n/a | n/a | n/a | deny |
| Property owner | deny (404) — no ownership relation to a dwelling is modelled (D-5) | not included | not disclosed | deny | deny | deny | n/a | n/a | n/a | deny |
| Shop owner | deny (404) | not included | not disclosed | deny | deny | deny | n/a | n/a | n/a | deny |
| Staff, no explicit grant | deny (404) | not included | not disclosed | deny | deny | deny | n/a | n/a | n/a | deny |
| Administrator, no explicit grant | deny (404) — the role alone opens nothing | not included | not disclosed | deny | deny | deny | n/a | n/a | n/a | deny |
| Explicitly granted reviewer (the delegated user) | **allow with a stated reason; every read audited.** Without a reason: deny (400) | not included | allow with a reason; audited | deny (no API operation) | deny | deny | n/a | n/a | n/a (no export exists) | deny |
| The same reviewer after the grant is withdrawn | deny (404) | — | — | deny | deny | deny | n/a | n/a | n/a | deny |
| The same reviewer after the session is revoked | deny (401) | deny (401) | deny (401) | deny | deny | deny | n/a | n/a | n/a | deny |
| Service identity `twin_api` (database) | ⚠ **allow — KNOWN GAP, OD-12** (PRIV-DWL-03) | ⚠ allow | ⚠ allow | deny | deny | deny | n/a | n/a | deny (`COPY … TO PROGRAM`) | deny |
| Service identity `twin_reviewer` (database) | ⚠ allow — the same gap | ⚠ allow | ⚠ allow | deny (inserts requests and audit rows only) | deny | deny | n/a | n/a | deny | deny (cannot rewrite the audit) |
| Service identity `twin_worker` (database) | allow (it writes them) — to be decided by OD-12 | allow | allow | **simulated only**; a real dwelling is refused by the database (PRIV-DWL-02) | status / validity only | deny | n/a | n/a | deny | deny (cannot disable the gate) |
| `twin_backup` | allow (backup; `BYPASSRLS`) | — | — | deny | deny | deny | n/a | n/a | backup only | — |
| `twin_migrator` → `twin_owner` | schema owner: migrations only; never a runtime credential | | | | | | | | | the only identity that can change the gate or a policy |

Measured outcomes for this matrix (twin suite of 2026-12-01 at commit `82017e2`, 584 / 584 passed; register PRIV-01 …
PRIV-07): 13 actors and 100 asserted cells; unauthorised reads or writes that succeeded through the API — **0**;
cells without an explicit outcome — **0**; granted reads without an audit row — **0**; revoked-grant and
revoked-session reads that succeeded — **0**; real dwelling rows any runtime credential could create — **0**.
Database read restriction — **not in place** (⚠, OD-12): register PRIV-05 records it as a FAIL against the policy
target, pinned by a test, with the implementation blocked on the owner's decision.

## 1a. Which building a listing is in (M5.2 Workstream 2) — uncommitted, not accepted

Authorisation rules: Weespas `verify_property_owner_only` (owner agent, no administrator bypass); twin
`RESTRICTED_REFERENCE_SOURCES` in `twin/api/queries.py` (identity reviewers only). Evidence: the tests named in
PRIV-PROP-05; their execution status is in the Workstream 2 handover. Only synthetic records were used.

| Actor | Read a listing's `wsp_id` (Weespas) | Listing reference of a building (twin `/xrefs`, `/lineage`) | Resolve a listing id (twin `/xrefs/resolve`) | Shops of a building by `listing_id` | Create / change a reference |
|---|---|---|---|---|---|
| Public / unauthenticated | deny | deny (401) | deny (401) | deny | deny |
| Ordinary user, professional | deny | not included | answered as an identifier that refers to nothing | answered as an unknown listing | deny |
| Agent who does not own the listing | deny (403) | not included | as above | answered as an unknown listing | deny |
| Owning agent | **allow** | not included (no twin role) | as above | allow | deny (the export / apply commands are operator tools) |
| Staff / administrator (Weespas) | deny — no bypass | — | — | answered as an unknown listing | deny |
| Identity reviewer (twin) | — | allow | allow | — | deny (no API write) |
| `twin_worker` | — | — | — | — | allow: the only writer (`link-references`) |
| `twin_api`, `twin_reviewer` (database) | — | ⚠ allow with SQL — the OD-12 gap, unresolved | ⚠ allow | — | deny |
| Weespas service roles (database) | ⚠ allow — they read `listing_building_identity` as they read `addresses` (PRIV-ENF-02) | — | — | — | `weespas_app` writes it |

## 1b. Documents an owner uploads to a listing (floor plans, building plans) — built 2026-12-02, awaiting owner review

Authorisation rule: `weespas/services/property_document_service.py::can_access` (the one rule behind the list and
the download) and `verify_property_owner_only` (owner = the listing's owning agent; no administrator bypass) for
every write. Evidence: `weespas/tests/test_property_documents_access.py` (every cell below, for the list and for the
download, with the listing active and withdrawn) and, over real processes, `dev/e2e/ws2_identity_e2e.py`.
The owner chooses the column per document and is told the consequences before confirming ([policy §2.3](README.md)).

| Actor | Document **public** | Document **interested users only** | Document **private** | Upload / change the choice / delete | Deleted document, or listing withdrawn |
|---|---|---|---|---|---|
| Public / unauthenticated | **allow** (list, download) | deny — 404, as a document that does not exist | deny (404) | deny | deny (404) |
| Ordinary user | allow | deny (404) | deny (404) | deny | deny (404) |
| **Interested user** — signed in and has saved the listing, or holds an active location unlock | allow | **allow** | deny (404) | deny | deny (404) |
| Another agent | allow | deny (404) unless interested as a user | deny (404) | deny (403) | deny (404) |
| Staff, administrator | allow | deny (404) unless interested as a user — **no bypass** | deny (404) — **no bypass** | deny (403) | deny (404) |
| **Owner** (the listing's owning agent) | allow | allow | **allow** | **allow** — a choice is applied only with the consequences acknowledged | sees the record of a deleted document (no file); full access while the listing is withdrawn |
| Retention job (`documents.retention_sweep`) | — | — | — | deletes only a floor plan never available in its six months; changes no choice | — |
| Weespas service roles (database) | ⚠ read the rows (titles, choices, history) as they read every Weespas table (PRIV-ENF-02); the files are on disk, mode 0600 | | | `weespas_app`, `weespas_worker` write | |
| …on the history table `property_document_events` (database, since 2026-12-02) | `weespas_app`, `weespas_worker`: **SELECT, INSERT only** — UPDATE, DELETE, TRUNCATE denied (privilege and trigger); `weespas_authority`, `weespas_backup`: SELECT only; no runtime role can disable, drop or replace the guard, or delete a document row that has history | | | | evidence: `weespas/tests/postgres/test_property_document_events_guard.py` |

A non-owner is shown, per document: its id, kind, title, type, size and whether it is public or interested-only —
never the uploader, the original file name, the storage location or the existence of a private document.

## 2. Weespas (accounts, contact, listings) — baseline for its workstreams

| Data category | Operation | Public | User | Agent | Staff | Admin | Service identity | Authorisation rule | Evidence |
|---|---|---|---|---|---|---|---|---|---|
| Own profile, phone, email | read / update | deny | allow (self) | allow (self) | allow (self) | allow (self) | — | `get_current_user`; OTP for phone / email change (`routers/me.py`) | weespas suite |
| Another user's phone and email | read | deny | deny | deny | ⚠ allow — every active user, no scope, no record (PRIV-STAFF-01) | ⚠ allow — incl. inactive, no record (PRIV-STAFF-02) | Commerce bridge: phone, shared secret (PRIV-SHOP-07) | `require_staff`, `require_admin`; `X-Service-Secret` | `tests/test_rbac.py`, `test_users_lookup_bridge.py` |
| Account | delete | deny | request only | request only | request (admin approves) | ⚠ allow — hard delete, no record | — | `require_admin`; `DeletionRequest` | `tests/test_deletion_requests.py` |
| Roles | grant / revoke | deny | deny | deny | deny | allow (no durable record — PRIV-STAFF-04) | — | `require_admin` | `tests/test_rbac.py` |
| Listing (property) | create / update / delete | deny | deny | allow — own listings only | allow as agent | ⚠ allow — any listing, no record (PRIV-PROP-04) | — | `require_agent` + `verify_property_ownership` | `tests/test_rbac.py` |
| Listing documents (floor plans, building plans) | read | see §1b | | | | | — | `can_access` | `tests/test_property_documents_access.py` |
| Listing exact location, street address | reveal | deny | allow inside an entitlement window (PRIV-DEF-02) | same | same | same | — | `routers/reveal.py` entitlement | `tests/test_reveal_endpoint.py` |
| Agent business contact | read | ⚠ allow (PRIV-DEF-05, awaiting OD-25) | allow | allow | allow | allow | — | none (public route) | — |
| Contact-form submissions | create / read | create only | create only | no read route | no read route | no read route | — | none for create; no read endpoint exists | — |
| Device sessions (IP, user agent) | read / revoke | deny | allow (self) | allow (self) | allow (self) | allow (self) | session authority: read | `routers/me.py`, `sessions.py`; `weespas_authority` (SELECT) | weespas + weespas-postgres suites |
| Personal data | export | n/a | n/a (PRIV-OWN-04) | n/a | n/a | n/a | n/a | — | — |

## 3. Commerce (shops, finances) — baseline for its workstream

| Data category | Operation | Public | User (buyer) | Shop owner | Another shop owner | Agent | Staff / admin | Service identity | Authorisation rule | Evidence |
|---|---|---|---|---|---|---|---|---|---|---|
| Shop and catalogue | manage | deny | deny | allow — own shop | deny (uniform 404) | deny | deny | — | `require_scope("create:trades")` + `_owned_shop` | `tests/test_catalog_write.py`, `test_shop_views_endpoint.py` |
| Order | read | deny | allow — own orders | allow — orders of own shop | deny (404) | deny | deny (no route) | — | `require_settlement_principal` + `_require_party` | `tests/test_settlement.py::test_non_party_cannot_view_order` |
| Receipt (gross, commission, net) | read | deny | allow — own receipts | allow — own shop's | deny (404) | deny | deny (no route) | — | party-only (`routers/receipts.py`) | `tests/test_receipts.py::test_non_party_cannot_view_receipt` |
| Credit profile / financial performance | read | deny | deny unless the shop is listed | allow — own | deny unless the shop is listed | deny unless listed | deny unless listed | — | self-only; WeStock: `weesstock_listed` (PRIV-SHOP-04) | `tests/test_weesstock_endpoint.py`, `test_credit_score.py` |
| WeStock listing | publish / withdraw | deny | deny | allow — own shop (default: not listed) | deny | deny | deny | — | `POST /weesstock/me/listing` (self) | `tests/test_weesstock_endpoint.py` |
| Sponsored-cap override | decide | deny | deny | request | deny | deny | allow | — | `require_staff` | `tests/test_boost_cap.py` |
| Live viewers of a shop | read | deny | deny | allow — own shop; a viewer's phone only if the viewer follows the shop (PRIV-SHOP-07) | deny | deny | deny | Weespas bridge supplies names and phones | owner check + followers rule | `tests/test_live_viewers.py` |
| Financial delegate / manager | any | n/a (PRIV-SHOP-05) | | | | | | | — | — |
| All shops' rows | read at the database | | | | | | | `commerce_app` reads every shop (PRIV-SHOP-06); other services: none | `ops/db/privileges.py` `COMMERCE` | `tests/test_privilege_separation_postgres.py` |

## 4. Operations not yet mapped

Mobility (rides) holds no durable personal store today (Redis dispatch state); its token revocation is OD-15. InSAR
serves building-level screening data, not personal data; its publication rules are in `SECURITY.md` §2 (the optional
`wsp_id` it now returns names a building, never a listing or a person). Both are
added here when their functionality that touches personal information is built.
