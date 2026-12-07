# Commerce shop governance, permissions and tenant isolation — what is built (M8 / WP-C8)

> **Status (2026-12-06): IMPLEMENTED and TESTED by engineering — not accepted by the Project Owner, uncommitted.**
> Backend and database only; the seller-console screens are built afterwards against §4. Built on the M7
> foundations (the Weespas session authority, the database-verified principal, row-level security, the purpose
> roles) — none of them was rebuilt. **Policy in force: the safe minimum**, because OD-29 (the detailed permission
> grid) and the details of OD-30 (governance rules) are open — every such choice is listed in §6. Evidence and
> counts: [wp-c8-acceptance-record.md](wp-c8-acceptance-record.md). Generated reference:
> [permission-catalogue.md](permission-catalogue.md); the proposal for the Owner:
> [permission-grid-proposal.md](permission-grid-proposal.md) (not policy).
> **Reconciliation 2026-12-07 (documentation only).** Committed as `6934d44` ("uncommitted" above is the state of
> 2026-12-06); still not accepted by the Project Owner. Read this document in four layers: **implemented behaviour**
> (§2 – §5); **test evidence** (the acceptance record — AC-C8-3 NOT VERIFIED as written, AC-C8-7 proven on a probe
> route under a test-only grid); **proposed policy awaiting the Owner** (the generated grid proposal — a proposal, not
> "the grid", loaded by nothing); **unresolved Owner decisions** (OD-29; the details of OD-30 — §6). The safe minimum
> is an engineering default in force until the Owner decides; it is not a policy the Owner approved.

## 1. The rules (established — not re-decided here)

| Rule | Where it is enforced |
|---|---|
| Weespas is the only identity authority; a membership names a Weespas `user_uuid`; Commerce stores no credential | every acting person is the verified token `sub`; no route takes a person's identity from the request |
| A business role (Owner / Manager / Staff) is not a Weespas role; no staff / admin bypass | the engine reads `businesses.owner_user_uuid` and `memberships` only (`test_memberships.py::test_a_weespas_staff_or_admin_role_opens_nothing`) |
| `wsp_id` ≠ `business_id` ≠ `shop_id`; no building owner | unchanged from WP-C7; a membership is of a business, optionally of one shop location |
| The Owner appoints or replaces the Manager, under the applicable governance rules (OD-30, settled part) | Owner-only permissions `staff.manager.appoint` / `.remove`, fixed (no grid can change them); database: only the Owner inserts an invitation and revokes a membership. *(Clarified 2026-12-07: this row read "appoints, replaces and removes". What is established is "appoint or replace"; how a removal works — notice, hand-over, what happens to grants — is an open detail of OD-30, and what is built for it is the safe minimum of §6 nos. 7 and 8.)* |
| The Owner reads financial records read-only; a Manager cannot rewrite or delete financial history | `financial_read`: Owner only; `financial_write`: nobody; the financial tables' policies and append-only grants are unchanged (M7) |
| Staff are people with a duty profile — a named bundle, not a role | `memberships.role = 'staff'` + `duty_profile` (six names; a CHECK) |
| Nobody grants beyond their own authority | `memberships.grant_within_authority` + the Owner-only database policies |
| Nothing financial is delegable in WP-C8 | every `payments.*` permission and `staff.delegation.grant` is `financial_write`: denied for everyone, refused by `validate_grid` |

## 2. Data model

Five tables, created additively (`Base.metadata.create_all` — they are new tables; no existing table is altered,
no row is written by the upgrade). SQLite and PostgreSQL. Models: `commerce/models/governance.py`.

**The Owner is not a membership row.** The Owner authority stays `businesses.owner_user_uuid` — the column every M7
owner policy already reads. `memberships.role` admits `manager` and `staff` only (a CHECK): a second Owner authority
cannot be written, and a business that existed before this release keeps working with no data change. The API
presents the Owner beside the members (`role: "owner"`, `membership_id: null`).

| Table | Columns (key ones) | History rule |
|---|---|---|
| `memberships` | `id`, `business_id`, `shop_id` (NULL = the whole business), `user_uuid`, `role` (manager / staff), `duty_profile`, `invitation_id` (UNIQUE), `granted_by`, `granted_at`, `ends_at`, `revoked_by`, `revoked_at`, `revocation_reason` | never deleted; the only change is the revocation, once (guard). Created only as its accepted invitation offered it (guard). One membership in force per (business, scope, person); one **Manager** in force per scope |
| `membership_invitations` | `id`, `business_id`, `shop_id`, `business_name` (trading-name snapshot), `invitee_user_uuid`, `role`, `duty_profile`, `invited_by`, `created_at`, `expires_at`, `membership_ends_at`, `state` (pending / accepted / declined / revoked), `responded_at`, `revoked_by`, `revoked_at`, `revocation_reason` | never deleted; answered or revoked once; what was offered never changes; `accepted` only together with the invited person's membership (guard). No token column exists |
| `permission_approvals` | `id`, `business_id`, `shop_id`, `permission`, `operation_ref`, `operation_digest`, `operation_detail`, `requested_by`, `requested_membership_id`, `requested_at`, `expires_at`, `state` (pending / approved / rejected / cancelled / voided), `decided_by`, `decided_role`, `decided_membership_id`, `decided_at`, `decision_note`, `confirmation_method` (`in_app` only), `consumed_at` | never deleted; decided once by another person; used once (guard + unique index on the decision that used it) |
| `permission_decisions` | `id`, `created_at`, `actor_user_uuid`, `actor_role`, `duty_profile`, `membership_id`, `business_id`, `shop_id`, `permission`, `outcome`, `effect` (performed / refused), `reason`, `operation_ref`, `approval_id`, `approver_user_uuid`, `detail` | **append-only** for every role (grants + guard) |
| `service_purpose_records` | `id`, `purpose`, `operation`, `db_role`, `recorded_at`, `detail` | **append-only** for every role |

Upgrade: `python -m PE.commerce.scripts.db_migrate apply` (the existing path). Order as before: provision the role
model (`python -m PE.ops.db provision --service commerce`), migrate, start the release. A database without the new
tables, policies or guards is refused at production start-up (§5.4).

## 3. The permission engine

`commerce/core/permissions.py` — the catalogue (64 permissions in the nine areas of the agreement), the safe minimum,
the declaration every route carries; `commerce/services/authorisation.py` — authorising one action, approvals,
attribution; `commerce/core/shop_context.py` — the FastAPI dependency.

**Outcomes:** `allowed`, `denied`, `approval_required`.

**Safe minimum** (in force), by the kind of a permission:

| Kind | Owner | Manager | Staff |
|---|---|---|---|
| governance | allowed | denied | denied |
| operation | allowed | allowed (within the scope of the membership) | by duty profile — every bundle is **empty** until the grid is approved |
| approval (deciding) | allowed | allowed | denied |
| financial_read | allowed (read-only) | denied | denied |
| financial_write | denied | denied | denied |
| member (own authority, own requests) | allowed | allowed | allowed |

**An Owner-approved grid (OD-29)** — none exists; OD-29 is open — would be a JSON document (`{"approval_reference": …, "grid": {permission: {"manager" |
"staff:<profile>": outcome}}}`) named by `COMMERCE_PERMISSION_GRID_FILE`. It may change `operation` permissions for
Manager and for a duty profile, nothing else; a document without an approval reference, marked a proposal, or
touching a governance / approval / financial permission refuses the start. The proposal engineering prepared is
generated by `python -m PE.commerce.scripts.permission_docs` and is **not** loaded by anything.

**Every route declares its permission** — `@declare(...)` directly above the route function:

| Declaration | Meaning | Routes |
|---|---|---|
| `public` | no identity (health words) | 3 |
| `discovery` | any signed-in person, no shop context, published fields | 18 |
| `self` | the signed-in person's own records (a customer; an invited person) | 14 |
| `platform` | a Weespas platform-staff / service action on its own credential — not a business role | 3 |
| a catalogue key, `binding=membership` | the engine resolves the path's `shop_id` / `business_id` against the caller's membership **in force** and enforces the outcome | 12 |
| a catalogue key, `binding=owner-account` | an M7 route keyed on the caller's own seller account: the business Owner only (the owner chain, uniform 404). Opened to members when the operation is re-keyed to a shop (WP-C9 / WP-C10) | 42 |

An undeclared route fails `tests/test_permission_coverage.py` **and** stops the application at import
(`permissions.check_routes(app)` in `main.py`). The generated table of all 92 routes:
[permission-catalogue.md §4](permission-catalogue.md).

**Shop context.** A membership-bound route takes `Depends(authorised)`. The tenant is the path parameter; the
caller's authority there is resolved on the server from the business record and the caller's memberships in force
— on every request. No header, body field, query parameter or database setting carries a trusted scope
(`test_tenant_isolation_api.py::test_ac_c8_1_the_shop_in_the_path_is_resolved_never_asserted`). Not the Owner and
no membership in force → **404 `not-found`** (never a confirmation that the shop exists).

**Approval** (in-app; no PIN is built — `confirmation_method` admits `in_app` only):

1. a member attempts an operation whose outcome is `approval_required` → **403 `approval-required`** with
   `approval_id`. The refused attempt files the request: the server records the operation (`METHOD path`), the
   SHA-256 of method + path + query + body, and the body for the approver to read;
2. the Owner or a Manager whose membership covers the shop decides it — signed in as themselves
   (`POST …/approvals/{id}/decide`). Never the requester (403 `self-approval`), never Staff;
3. the member repeats the **same** request with the header `X-PE-Approval-Id: <approval_id>`. The approval must be
   approved, unexpired (`COMMERCE approval_ttl_minutes`, default 30), unused, of this person, shop, permission and
   exact operation — else 403 `approval-invalid`. It is used once;
4. the decision row records both persons (`actor_user_uuid`, `approver_user_uuid`, `approval_id`).

No production route is approval-required under the safe minimum: the mechanism is exercised by tests through a probe
route and a synthetic grid (`test_permission_engine.py`). A later package calls
`authorisation.authorise(db, authority, permission, operation_ref=…, digest=…, approval_id=…)` for its operations.

**Attribution.** Every sensitive action leaves a `permission_decisions` row: the acting person, the business and
shop, the permission used, the outcome, and the approver when one was required. Membership-bound routes: in the
action's own transaction. The M7 owner-account routes: written right after the successful action by a wrapper
(`services/attribution.py`) — see §7 limit 2. Refusals by the engine are recorded too (`effect: refused`).

## 4. API (prefix `/api/v1`; every route needs a Commerce bearer token)

Errors of these routes: `{"detail": {"code": "<word>", …}}`. Common: **401** bad / revoked token, **503** session
authority unavailable, **404 `not-found`** (not the Owner, no membership in force, unknown id — uniform),
**403 `permission-denied`** (`detail.permission` names it), **403 `approval-required`** (`detail.approval_id`),
**403 `approval-invalid`**, **422** FastAPI validation (`detail` is the usual list). Timestamps are ISO-8601 UTC.
A person is always a Weespas `user_uuid` — Commerce holds no name or phone of a member (the console resolves
display names through Weespas).

### 4.1 Introspection

| Method, path | Who | Response |
|---|---|---|
| `GET /permissions/catalogue` | any signed-in person | `CatalogueOut`: `policy`, `roles`, `outcomes`, `duty_profiles[] {key, title, permissions[]}`, `areas[] {key, title, permissions[] {key, title, kind, sensitive, planned, owner, manager, staff{profile: outcome}}}` |
| `GET /me/memberships` | self | `{user_uuid, authorities[]}`; `AuthorityOut`: `business_id`, `business_name`, `shop_id` (null = whole business), `role` (owner / manager / staff), `duty_profile`, `membership_id` (null for the Owner), `granted_at`, `ends_at`, `shops[] {shop_id, name}`. Only authority **in force** is listed |
| `GET /shops/{shop_id}/permissions/mine` | Owner / member of the shop | `PermissionsMineOut`: `business_id`, `shop_id`, `role`, `duty_profile`, `membership_id`, `policy`, `permissions {key: allowed / denied / approval_required}` (permissions in use) |
| `GET /businesses/{business_id}/permissions/mine` | Owner / any member of the business | same, `shop_id: null` |

### 4.2 Invitations

| Method, path | Who | Request → response | Errors |
|---|---|---|---|
| `POST /businesses/{business_id}/invitations` | Owner | `{invitee_user_uuid, role: "manager" / "staff", duty_profile?, shop_id?, expires_in_hours?, membership_ends_at?}` → **201** `InvitationOut` | 422 `duty-profile-required` (staff), `duty-profile-not-allowed` (manager), `invitee-invalid`, `invitee-is-owner`, `shop-not-in-business`, `expiry-invalid` (1 … 720 h; default 72), `membership-end-invalid` (must lie after the invitation's expiry); 409 `invitation-pending`, `membership-exists`, `manager-exists` |
| `GET /businesses/{business_id}/invitations?state=` | Owner | `{invitations[]}` | — |
| `POST /businesses/{business_id}/invitations/{invitation_id}/revoke` | Owner | `{reason?}` → `InvitationOut` | 409 `invitation-not-pending` |
| `GET /me/invitations?state=` | the invited person | `{invitations[]}` | — |
| `POST /me/invitations/{invitation_id}/accept` | **only** the invited person | → **201** `MemberOut` | 404 for anybody else (the Owner included); 409 `invitation-not-pending`; 410 `invitation-expired`; 409 `manager-exists`, `membership-exists`, `invitation-not-acceptable` |
| `POST /me/invitations/{invitation_id}/decline` | the invited person | → `InvitationOut` | 404; 409 `invitation-not-pending` |

`InvitationOut`: `invitation_id`, `business_id`, `business_name`, `shop_id`, `invitee_user_uuid`, `role`,
`duty_profile`, `invited_by`, `created_at`, `expires_at`, `membership_ends_at`, `state` (pending / accepted /
declined / revoked / **expired** — derived), `responded_at`, `revoked_by`, `revoked_at`, `revocation_reason`.
There is no invitation token: the invited person finds the invitation in `GET /me/invitations` after signing in.

### 4.3 Members

| Method, path | Who | Request → response | Errors |
|---|---|---|---|
| `GET /businesses/{business_id}/members?include_ended=false` | Owner | `{business_id, members[]}` — the Owner first, then memberships in force; `include_ended=true` adds expired and revoked ones | — |
| `POST /businesses/{business_id}/members/{membership_id}/revoke` | Owner | `{reason?}` → `MemberOut` | 409 `membership-not-active` |

`MemberOut`: `membership_id` (null for the Owner), `business_id`, `shop_id`, `user_uuid`, `role`, `duty_profile`,
`state` (active / expired / revoked), `invitation_id`, `granted_by`, `granted_at`, `ends_at`, `revoked_by`,
`revoked_at`, `revocation_reason`. A change of role, scope, duty profile or end date is a revocation followed by a
new invitation (history is never edited). A removed member is refused on their next request.

### 4.4 Approvals

| Method, path | Who | Request → response | Errors |
|---|---|---|---|
| `GET /shops/{shop_id}/approvals?state=&mine=` | Owner / covering Manager: the shop's requests; any other member: their own | `{shop_id, approvals[]}` | — |
| `GET /shops/{shop_id}/approvals/{approval_id}` | as above | `ApprovalOut` | 404 |
| `POST /shops/{shop_id}/approvals/{approval_id}/decide` | Owner / covering Manager, not the requester | `{decision: "approve" / "reject", note?}` → `ApprovalOut` | 403 `permission-denied` (Staff), 403 `self-approval`, 409 `approval-not-pending`, 410 `approval-expired` |
| `POST /shops/{shop_id}/approvals/{approval_id}/cancel` | the requester | → `ApprovalOut` | 404, 409 `approval-not-pending` |

`ApprovalOut`: `approval_id`, `business_id`, `shop_id`, `permission`, `operation_ref`, `operation_detail`,
`requested_by`, `requested_at`, `expires_at`, `state` (pending / approved / rejected / cancelled / voided /
**expired** / **used** — the last two derived), `decided_by`, `decided_role`, `decided_at`, `decision_note`,
`confirmation_method` (`in_app`), `consumed_at`. Requests are created by the refused attempt (§3), not by a route.

### 4.5 The decision log

`GET /businesses/{business_id}/permission-decisions?shop_id=&limit=100&before=<created_at>` — Owner. `DecisionOut`:
`decision_id`, `created_at`, `actor_user_uuid`, `actor_role`, `duty_profile`, `membership_id`, `business_id`,
`shop_id`, `permission`, `outcome`, `effect`, `reason`, `operation_ref`, `approval_id`, `approver_user_uuid`,
`detail` (a JSON string of identifiers). Newest first; `limit` ≤ 500.

## 5. The database boundary

### 5.1 Policies (`commerce/core/rls_governance.py`, installed by `rls.install`)

The principal is the database-verified assertion's (`commerce_principal()`), as in M7. A membership is **derived**,
never asserted: a policy joins the principal to `memberships` and counts a row only while it is in force — not
revoked, not past its end — judged at `statement_timestamp()`. So an ended or revoked membership opens nothing on
the **next statement**, inside a live Weespas session, inside an open transaction, on any pooled connection.

| Table | SELECT | INSERT | UPDATE | DELETE |
|---|---|---|---|---|
| `memberships` | the member (own rows); the business Owner | the invited person, for a pending invitation that names it (guard: exactly as offered) | the Owner: revocation only (guard) | nobody |
| `membership_invitations` | the invited person; the Owner | the Owner, as itself, pending | the Owner: revoke; the invited person: accept (only with its membership) / decline | nobody |
| `permission_approvals` | the requester; the Owner; a Manager whose membership in force covers the shop | an active member of that shop, as itself | Owner / covering Manager: decide (guard: another, verified person; not used at once); Owner: void; requester: cancel, use once | nobody |
| `permission_decisions` | the actor; the approver; the Owner | the actor, as itself, in a business it owns or a shop its membership in force covers (guard: a claimed approval is valid) | nobody | nobody |
| `service_purpose_records` | no runtime role | each purpose role: its **own** purpose under its real `session_user` | nobody | nobody |

Policies name `commerce_app` only; the purpose roles reach none of the governance tables.

### 5.2 Guards (registered in `ops/db/privileges.py` `COMMERCE.guards`; plain `plpgsql`, the caller's rights)

`trg_memberships_guard`, `trg_membership_invitations_guard`, `trg_permission_approvals_guard`,
`trg_permission_decisions_guard`, `trg_permission_decisions_append_only`,
`trg_service_purpose_records_append_only`. No `SECURITY DEFINER` function was added.

### 5.3 Roles

No role was added. `commerce_ranking` and `commerce_weesstock` — the two read-only purposes — moved from the model's
`readonly` to its `submitters`: they read exactly as before and may additionally INSERT into
`service_purpose_records`, where a policy admits their own purpose only (AC-C8-8). `commerce_app` cannot write or
read the purpose log.

**Purpose record (AC-C8-8).** `tenancy.purpose_session(purpose, operation=…)` writes one row on the purpose's own
connection before the operation runs (the sweeper: only for a tick that expired orders). Operations recorded:
`sponsored_cap.list_pending`, `sponsored_cap.decide`, `comment.moderate` (staff); `ranking.peer_signals`;
`market.list`, `market.detail` (WeesStock); `orders.expire_stale` (sweeper); `building_references <command>`
(references). A purpose whose record cannot be written does not run.

### 5.4 Readiness

`schema_check.verify_database` (production start-up) and `db_migrate status` refuse a database where: a governance
table or column is missing; row security is not ENABLED or not FORCED on one; a `commerce_app` policy of
`rls_governance.GOVERNANCE_POLICIES` is missing; one of the six guards is missing, disabled, on the wrong events or
calls another function; the runtime role may UPDATE / DELETE `permission_decisions` or `service_purpose_records`.

## 6. Safe-minimum choices awaiting the Owner

None of the rows below is a rule the Owner made or approved. Each is the most restrictive behaviour engineering
could build while the decision is open, so that nothing has to be taken back from anybody when the Owner decides;
each stays in force only until then. "Awaiting" names the open decision. *(Sentence added 2026-12-07; the rows are
those of 2026-12-06, with nos. 4 and 5 clarified.)*

| # | Choice made (most restrictive reading) | Awaiting | To change it |
|---|---|---|---|
| 1 | Every duty-profile bundle is empty: Staff hold only the member basics (own authority, own approval requests) | OD-29 | an approved grid file |
| 2 | No operation is approval-required | OD-29 | an approved grid file |
| 3 | A Manager is allowed every *operation* permission within the scope of the membership; nothing of governance, nothing financial | OD-29 | an approved grid may restrict cells for Manager |
| 4 | Only the Owner invites, assigns duty profiles and removes — a Manager manages no Staff. **This is narrower than the agreed direction** (register OD-30 "Agreed": "the Manager manages staff and their permissions; nobody grants beyond their own authority"; plan F-09): Manager-run staff management is **not implemented**, because who may grant which permission is open | OD-30 (grant rules), OD-29 | permission kinds + the two Owner-only database policies (a release) |
| 5 | A Manager cannot appoint a Manager | OD-30 — **open**: that the *Owner* may appoint or replace the Manager is settled; whether a Manager may appoint another Manager is not decided | — |
| 6 | One Manager in force per scope (the business as a whole; each shop location) | OD-30 | drop index `uq_memberships_active_manager` |
| 7 | Replacement is "remove, then invite": no notice period, no hand-over state | OD-30 | — |
| 8 | Approvals a removed Manager gave and that were not yet used are **voided**; used ones stand; memberships the Owner granted are unaffected (a Manager grants none) | OD-30 | `memberships.revoke_membership` |
| 9 | Who accepts a shop-building review: unchanged — the designated reviewer (existing OD-30 designation); neither the Owner nor a Manager confirms | OD-30 | — |
| 10 | Approval = in-app decision by the signed-in approver; no PIN | plan §6 ("PIN or in-app confirmation") | a confirmation factor bound to the approver's membership, never an identity |
| 11 | A member cannot leave by themselves; only the Owner ends a membership | not specified | a route + one policy |
| 12 | Invitation lifetime 72 h (1 … 720 h); approval lifetime 30 min | engineering bounds | `MEMBERSHIP_INVITATION_TTL_HOURS`, `MEMBERSHIP_INVITATION_MAX_TTL_HOURS`, `APPROVAL_TTL_MINUTES` |

## 7. Known limits (carried forward)

1. **Members cannot yet operate the M7 routes.** Catalogue, stock, promotions, orders, inquiries and the viewing
   card are keyed on the caller's own *seller account* (one per person), not on a shop: they admit the business
   Owner only. The engine, the shop context and the policies for members exist; re-keying each operation to a shop
   and routing it through the engine is the package that owns the operation (WP-C9 operations, WP-C10 money) —
   its AC-C9-5 is the permission-matrix test over those operations.
2. **Attribution of the M7 owner-account routes is not transactional.** Their services commit by themselves; the
   decision row is written right after, in the same request. If the database refuses that row the action stands and
   `attribution.failed` is logged at ERROR. The engine's own routes are transactional.
3. **An approval decided shortly before its approver's membership reached its end date** stays usable until the
   approval's own expiry (≤ 30 min): the acting member's session cannot see the approver's membership, by policy. A
   *revoked* approver's unused approvals are voided at once.
4. **Row policies do not hide columns** (as in M7): a member reading its own `memberships` row reads all of it.
   Members do not read `businesses` (it holds the private legal name and registration reference): the business name
   they see is the trading-name snapshot on their invitation.
5. **Public fields beyond the §14.2 list** existed before WP-C8 and were not removed (a customer-facing change):
   enumerated in `tests/test_public_discovery_fields.py` `BEYOND_14_2` and in the acceptance record.
6. **`service_purpose_records` grows** with every cross-shop operation; no retention is set (OD-24).
