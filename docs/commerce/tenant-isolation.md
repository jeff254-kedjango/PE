# Commerce tenant isolation — what is built (OD-27 / OD-28), and building-review authority (OD-30)

> **Status (2026-12-05): IMPLEMENTED and TESTED by engineering — not accepted by the Project Owner, uncommitted.**
> Built on the Owner-approved direction of 2026-12-05: transaction-local PostgreSQL row-level security for private
> tenant-scoped data, reinforced by application-level authorisation and a mandatory scoped session layer; one database
> role per cross-shop purpose; building-review decisions only by a reviewer the Project Owner designates. The evidence
> that chose the direction: [isolation-options.md](isolation-options.md). Not built here (WP-C8 and later): the
> Manager / Staff membership and permission catalogue, financial delegation, refunds, owner financial access,
> payments.
> **Update 2026-12-06 (M8 / WP-C8, engineering — not an owner acceptance).** Memberships, invitations, approvals,
> the permission-decision log and the purpose log are built and under this mechanism: [shop-governance.md](shop-governance.md).
> This document gained their rows in §2 and the purpose record in §3; nothing of the M7 mechanism was changed.
> **Reconciliation 2026-12-07 (documentation only).** "Uncommitted" above is the state of 2026-12-05 / 06: the M7
> mechanism is committed (`8fe34b3` … `7b1ace5`), the WP-C8 additions in `6934d44`. Still not accepted by the Project
> Owner. **What is the Owner's and what is engineering's:** the *direction* is Owner-approved — the Project Owner's
> assignments of 2026-12-05 and 2026-12-06 (§3) call it "the Owner-approved OD-27/OD-28 tenant-isolation design":
> PostgreSQL RLS for private Commerce data, application-level authorisation and scoped repositories kept, missing or
> invalid scope fails closed, the application role neither bypasses RLS nor acquires another tenant's authority,
> buyers keep access to their own orders, receipts and events, cross-shop service access only for explicitly
> authorised purposes, no general-purpose RLS bypass for `commerce_app`. **Engineering choices inside that direction,
> not separately ruled by the Owner and open to review** (they are described below as what is built, not as
> decisions): the tenant key (policies derive business and shop from the verified principal and its memberships —
> no client-chosen key); no scope column added to `orders` / `receipts` / `order_events`; `FORCE ROW LEVEL SECURITY`
> binding the table owner; one role per cross-shop purpose rather than one service role; `commerce_app` keeping
> table-wide DML limited by the policies. *One point is left unresolved for the Owner's confirmation:* the status line
> above (2026-12-05) lists "one database role per cross-shop purpose" inside the approved direction, while the
> Owner's written text quoted here says "explicitly authorised purposes" and does not name the number of roles; the
> register (2026-12-06) treats one-role-per-purpose as an engineering choice. Neither statement was altered.
> Corrections of this date are marked in place (§2 `order_events`, §4, §5 F-1 … F-3).

## 1. The mechanism

| Piece | Where | What it does |
|---|---|---|
| Context | `commerce/core/tenancy.py` | **Since the M7 security hardening (2026-12-06): a DATABASE-VERIFIED assertion.** The Weespas session authority returns, with a positive introspection answer, a short-lived RS256 assertion naming the account (`aud pe-db:commerce`, `pur tenant`), bound to this process's ephemeral presenter key. At the begin of **every** transaction of a bound session an `after_begin` listener calls `pe_auth.challenge()` and `pe_auth.establish(assertion, 'pe-db:commerce', proof)`; PostgreSQL verifies signature, issuer, audience, purpose, expiry, presenter credential and the proof for THIS transaction, and `commerce_principal()` reads `pe_auth.claims` (docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md). The custom setting `pe.principal` is read by nothing any more. Never from the request path, query or body. |
| Request binding | `tenancy.scoped_db` | Every route takes its session through it (route-inventory test). A request session that was never bound refuses every ORM statement (`ScopeMissing`, 500): a forgotten route fails closed and loud. A subject outside the context grammar is refused (401). |
| Scoped repository layer | `tenancy._scoped_orm` | On a bound session every ORM SELECT / UPDATE / DELETE of `orders`, `receipts`, `order_events`, `businesses`, `business_identity_events` carries the party / owner predicate — the same rule as the policy. The only row filter on SQLite; the first line (and a planner hint) on PostgreSQL. |
| Policies | `commerce/core/rls.py` | Every Commerce table: `ENABLE` + `FORCE ROW LEVEL SECURITY`; the owner role has an explicit all-rows policy (migrations), `commerce_app` has the principal's policies, `PUBLIC` the public-read ones, each purpose role its own. Plain SQL functions `commerce_principal()` / `commerce_view_session()` return NULL for a missing, empty or malformed setting: **fail closed**. |
| Aggregate views | `rls.VIEWS` | `listing_save_counts`, `shop_follower_counts`, `comment_like_counts`, `listing_inquiry_inbox_seq`: owner-owned views that expose counts only — what the feed, a profile, a comment thread, the ranking card and an asker's inquiry sequence need from rows that are private. |
| Guards | `rls.GUARD_DDL`, `ops/db/privileges.py` `COMMERCE.guards` | `trg_listings_party_write_guard`: a party that is not the listing's seller (the buyer settling) changes only `stock_qty`, by one unit. `trg_shops_business_immutable`: a shop never changes `business_id`, whoever writes. |
| Start-up refusal | `commerce/core/schema_check.py`, `scripts/db_migrate.py` | Production (`DATABASE_SCHEMA_STARTUP=verify`) refuses a database where a table lacks row security ENABLED or FORCED, a policy, a context function or a view (`rls.findings`), and checks every in-process purpose credential with `runtime_self_check`. `db_migrate apply` installs / repairs it (idempotent; catalog reads only when nothing changed). |
| Roles | `ops/db/privileges.py` `COMMERCE`, `COMMERCE_ROW_SECURITY` | `commerce_app` and the five purpose roles; none has BYPASSRLS, owns anything or can SET ROLE (audit / `runtime_self_check`). The backup role keeps BYPASSRLS (documented model: a dump is never silently partial). |

## 2. Every table: scope class and policy (`rls.POLICIES`)

`P` = the principal; *my sellers* = `sellers.user_uuid = P`; *my businesses* = `businesses.owner_user_uuid = P`;
*my shops* = shops of my sellers or my businesses. Policies named `app` apply to `commerce_app` only; a purpose role
gains nothing by setting a principal.

| Table | Scope class | SELECT | INSERT / UPDATE / DELETE |
|---|---|---|---|
| `sellers` | public-read | everyone | insert / update own (`user_uuid = P`) |
| `shops` | public-read, owner-written | everyone | insert: my seller **and** my business; update: own; references: update any (building reference); business never changes (guard) |
| `listings` | public-read, owner-written | everyone | insert / update / delete: my seller, my shop; buyer of a PRICE_LOCKED / SETTLING order: stock ±1 only (guard) |
| `reviews` | public-read | everyone | insert: reviewer = P, on an order P is party to |
| `listing_comments` | public-read | everyone | insert: author = P; update (hide): the listing's seller; staff role: any |
| `neighbourhoods` | not tenant data (reference) | everyone | owner (migration seed) only |
| `businesses` | private-business | owner | owner |
| `business_identity_events` | private-business (append-only) | owner; references role | owner's businesses; references role |
| `shop_building_reviews` | private-shop + service | shop owner; references role | shop owner: update (supersede on a location edit); references role: all |
| `shop_sponsored_cap_overrides` | private-shop (+ approved caps public to the app: the feed) | own shop's, or `approved` | owner: a `pending` request without decision only; staff role: read / decide |
| `shop_subscriptions` | user-scoped + shop owner reads followers | follower or shop owner | follower insert / delete; counts via `shop_follower_counts` |
| `shop_view_events` | visitor telemetry, shop-scoped | shop owner; the viewer; the visitor's own heartbeat session row (`pe.view_session`) | the visitor's own session row (cannot claim another viewer's id) |
| `boost_grants` | private-shop (+ LIVE grants readable: the sponsored lane) | own, or `started_at <= now() < expires_at` | own seller |
| `boost_allowances` | private-shop | own seller | own seller |
| `orders` | financial | buyer or seller party | buyer inserts; parties update; sweeper: pending → EXPIRED; ranking: SETTLED (read); WeesStock: consenting sellers (read) |
| `order_events` | financial (append-only), **join policy** through its order — the correlated form `EXISTS (SELECT 1 FROM orders o WHERE o.id = order_events.order_id)` (`rls._order_visible`; *corrected 2026-12-07: this cell named the first, uncorrelated `IN (SELECT id FROM orders)` form, which §8 records as replaced*) — visible exactly when its order is, for the same role | as the order | insert on a visible order (app, sweeper) |
| `receipts` | financial (append-only) | buyer or seller party; WeesStock: consenting sellers | insert on an order P is party to |
| `saved_listings` | buyer / user | own | own; counts via `listing_save_counts` |
| `comment_likes` | user | own | own; counts via `comment_like_counts` |
| `ranking_entitlements` | user | own | none for any runtime role (an administrative grant) |
| `idempotency_keys` | actor (`split_part(scope, ':', 2) = P`) | own | own |
| `listing_inquiries` | asker + the seller whose inbox it is | asker or seller; WeesStock: consenting sellers' count | asker inserts; seller marks read; the inbox's next sequence via `listing_inquiry_inbox_seq` |
| `building_reviewer_designations` | platform / service (OD-30), append-only, migration-only | references role | owner (migration credential) only; guard refuses UPDATE / DELETE / TRUNCATE for every role |
| `memberships` | governance (M8 / WP-C8) — history | the member (own rows); the business Owner | insert: the invited person, exactly as the pending invitation offered (guard); update: the Owner, revocation only, once (guard); no delete |
| `membership_invitations` | governance — history | the invited person; the Owner | insert: the Owner, as itself; update: the Owner revokes, the invited person accepts (with its membership) or declines — once (guard); no delete |
| `permission_approvals` | private-shop, **membership-derived** | the requester; the Owner; a Manager whose membership IN FORCE covers the shop | insert: an active member of that shop, as itself; update: Owner / covering Manager decide (another, verified person), Owner voids, requester cancels or uses once (guard); no delete |
| `permission_decisions` | private-business (append-only) | the actor; the approver; the Owner | insert: the actor, as itself, where it owns the business or its membership in force covers the shop; a claimed approval must be valid (guard) |
| `service_purpose_records` | platform / service (append-only; AC-C8-8) | no runtime role | insert: each purpose role, its own purpose under its real `session_user`; `commerce_app`: nothing |

**M8 / WP-C8 — memberships.** Besides *my sellers / my businesses / my shops* the policies above know a **membership
in force**: a row of `memberships` for the principal that is not revoked and not past its end at
`statement_timestamp()` — business-wide (`shop_id` NULL) or for one shop. It is derived by the policy on every
statement, never asserted and never cached in a setting: an ended or revoked membership opens nothing on the next
statement of an open transaction. Details, the API and the safe-minimum choices:
[shop-governance.md](shop-governance.md).

*Reconciliation 2026-12-15 (OD-30, decided by the Project Owner on 2026-12-08; the two table rows of `memberships`
and `membership_invitations` above are the state of 2026-12-06 and are kept).* A **Manager** now also reads the
**Staff** memberships and Staff invitations of the scope of its own Manager membership in force, inserts a Staff
invitation there as itself, revokes one, and revokes / deactivates / reactivates a Staff membership there — never a
Manager's row, never its own, never outside that scope. A membership in force is, in addition, **not deactivated**
(`suspended_at IS NULL`); a deactivated membership is hidden from its own holder, so every membership-derived policy
in this document fails closed for it. Two owner-owned, security-barrier, non-updatable views were added to the
aggregate-view pattern of §1 — `commerce_manager_scopes` and `commerce_acceptable_invitations` — each exposing only
facts about the verified principal's own rows; no `SECURITY DEFINER` function, role or grant was added. The policies,
the guard and the evidence: [shop-governance.md §8](shop-governance.md).

No denormalised scope column was added to a financial table: `orders.seller_id`, `receipts.seller_id` /
`buyer_uuid` and `order_events.order_id` reach the owner in one hop, which the measurement below shows is cheap
when the application also sends its predicate (it does: the scoped layer).

## 3. Cross-shop operations (OD-28) — inventory and identity

| Operation | Purpose | Tables · operations | Public / private | Identity | Policies / grants | Attribution / audit |
|---|---|---|---|---|---|---|
| Proximity feed, search, trending, flash sale, quick buys | public discovery | listings, shops, sellers, reviews, comments (read); live boost grants, approved caps (read, app); counts via views | public | `commerce_app` under the caller's principal — **no** service role needed | public-read policies; nothing financial is readable without the principal's own party | request log (`ops/observability.py`) |
| Shop ranking card | peers' settled sales for normalisation; only the caller's own numbers leave | orders (SETTLED, read), shops, reviews, views | private aggregate | `commerce_ranking` (LOGIN, `COMMERCE_RANKING_DATABASE_URL`) | readonly grants; `pe_ranking_select` on orders only | `application_name=commerce:ranking` |
| WeesStock market list / detail | investors read consenting sellers' credit profile | orders, receipts, listing_inquiries of `weesstock_listed` sellers (read) | private, consent-gated **by the database** | `commerce_weesstock` (`COMMERCE_WEESSTOCK_DATABASE_URL`) | readonly grants; `pe_weesstock_select` on the three tables | `commerce:weesstock` |
| Own credit profile | the seller's own numbers | own orders / receipts / inquiries | private (own) | `commerce_app` (principal) | principal policies | request log |
| Expiry sweeper | expire stale negotiations | orders (pending → EXPIRED), order_events (read / append) | private | `commerce_sweeper` (`COMMERCE_SWEEPER_DATABASE_URL`), own process | readwrite grants; `pe_sweeper_*` | `commerce:sweeper`; `expire` events, actor `system` |
| `building_references` export / apply / reviews / accept | the twin reference exchange; review decisions | shops (read; update building reference), shop_building_reviews, business_identity_events, designations (read) | private (shop) | `commerce_references` (`COMMERCE_REFERENCES_DATABASE_URL`), operator CLI | readwrite grants; `pe_references_*`; business never changes (guard) | append-only events with `recorded_by` (db login, OS account) and, for accept, the Weespas-verified reviewer + designation |
| Sponsored-cap admin; staff comment moderation | platform moderation | shop_sponsored_cap_overrides (read / decide), listing_comments (hide) | private (shop) | `commerce_staff` (`COMMERCE_STAFF_DATABASE_URL`), after `require_staff` / staff role | readwrite grants; `pe_staff_*` | `decided_by` = staff sub; `commerce:staff` |
| Demo seeders (`scripts/seed_*`, `services/trending_demo.py`, `viewer_demo.py`) | development data | all | — | development only (they refuse production); on a provisioned stack they need the owner / migration credential | owner policy | — |
| Reviewer designation | the Owner's decision (OD-30) | building_reviewer_designations (insert) | platform | migration credential (owner role) only | migration-only + append-only guard | `recorded_by` = db login, database time |

**Purpose record (M8 / WP-C8, AC-C8-8).** Besides `application_name`, every operation of the table above that runs
through `tenancy.purpose_session` now appends a row to `service_purpose_records` (purpose, operation, the database's
`session_user`, time) on the purpose's own connection before it runs — the sweeper only for a tick that expired
orders. A policy admits a purpose role's own purpose only; `commerce_app` can neither write nor read the log. For
that one INSERT the two read-only purposes (`commerce_ranking`, `commerce_weesstock`) became "submitters" of the role
model: they read as before and write nothing else. No role was added.

Production without a purpose's credential: that purpose is **refused** (API 503, CLI / sweeper exit 2 / no tick) —
never run as `commerce_app`. Development (single-role stacks, SQLite) uses the caller's session.

## 4. What the database guarantees, and what only the application does

**The database guarantees** (proven on PostgreSQL with the real roles: `commerce/tests/test_tenant_isolation_postgres.py`):

- no context, an empty, malformed or unknown principal → no private row is read and no private row written;
- a principal reads and writes only its own private rows, table by table; another tenant's rows are invisible to
  UPDATE / DELETE (0 rows) and an INSERT for another tenant is refused (42501);
- SQL that bypasses the application's layer (raw SQL, a forgotten predicate, a new code path) is bound the same way;
- a context lives exactly one transaction: no pooled connection carries one into the next (2 400 interleaved
  pooled transactions with rollbacks and errors: 0 inherited, 0 foreign rows);
- `commerce_app` cannot become a purpose role or the owner, switch row security off, change a policy or bypass it;
  a purpose role reaches only its purpose's rows; nobody but the migration credential designates a reviewer;
- a buyer changes nothing of a listing but one unit of stock of a listing it holds a locked order on; no role moves
  a shop to another business.

**Only the application guarantees** (residual risks; item 1 was closed at the database on 2026-12-06 and is kept
here as dated history — it is no longer an application-only guarantee):

1. **Who the principal is — CLOSED at the database by the M7 security hardening (2026-12-06).** Until then any holder
   of the `commerce_app` credential with arbitrary SQL could `set_config('pe.principal', <anyone>)` and act as that
   user (reproduced on 8fe34b3: `dev/security/reproduce_principal_forgery.py`). Now the session authority signs a
   short-lived assertion that PostgreSQL verifies, bound to the presenting process and transaction
   (`commerce/tests/test_principal_authenticity_postgres.py`). The verifier is the one reviewed SECURITY DEFINER path
   (owned by the NOLOGIN `commerce_verifier`, schema `pe_auth`, audited by `ops/db/assertions.py findings`).
   What remains: a compromised session authority can assert any account; a compromised Commerce process can act as
   a user whose assertion it currently holds for ≤ its lifetime (120 s by default); a revocation reaches the
   database when the assertion expires (the API refuses at once). Details:
   docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md §3.
2. **Columns.** Row policies do not hide columns. A public-read row (`listings.stock_qty`, `shops.seller_id`) is
   readable in full by `commerce_app`; which fields a response carries is the API schema's.
3. **The heartbeat session id** is client-chosen (as before): whoever knows another anonymous visitor's session id
   can overwrite that visitor's row (no tenant data; see §5 F-3). **Open defect (recorded 2026-12-06 in the
   [WP-C8 acceptance record](wp-c8-acceptance-record.md) §4 no. 2, not fixed):** on PostgreSQL a *signed-in*
   visitor whose heartbeat reuses a `session_id` another signed-in visitor already used for the same shop gets
   HTTP 500 — the other visitor's row is invisible under row security, the insert meets the unique index and the
   retry finds no row (`services/shop_views.py` `record_heartbeat`). Nothing leaks; the caller's own heartbeat fails.
   **Engineering correction, 2026-12-07 (after `fa1fc89`; the text above is kept as the record of 2026-12-06).**
   The session id is the *browser's* (localStorage): it survives a logout and the next person's login, so the same
   id legitimately arrives from two people, and from a signed-out visitor after a signed-in one (that variant
   failed with the same 500). The unique key was (shop, session id); it is now (shop, session id, viewer) —
   `ux_shop_view_events_shop_session_viewer` on `(shop_id, session_id, COALESCE(viewer_uuid, ''))`, the anonymous
   viewer counting as one more viewer. The policies of `shop_view_events` (§2) are unchanged, and so are the grants
   and roles: a visitor still reaches only the row of its session that is anonymous or its own, and now that row
   can always exist. What each party can observe: the second visitor gets exactly the answer of a first visit
   (`was_new_visit: true`, then refreshes) whether or not somebody else used the id — no error, no field and no
   difference in outcome reveals the other row; it cannot read, update or be attributed that row (PostgreSQL
   refuses; on SQLite the service applies the same predicate). The first visitor's row is untouched. The shop's
   owner sees one viewer per row, as before — two people on one session id are two viewers. Unchanged: a visit that
   began anonymously stays anonymous whoever signs in (the signed-in heartbeat refreshes the anonymous row, no new
   row); the anonymous-row overwrite of the first sentence. Considered and not chosen (measured on PostgreSQL 14):
   `INSERT … ON CONFLICT DO NOTHING` does not fail on the invisible row but records nothing — the second visitor
   would be answered "ok" and never counted; `ON CONFLICT DO UPDATE` is refused by row security, as it should be.
   Existing databases: the additive DDL (`core/database.py`) creates the new index — it cannot fail, the old key
   being narrower — and then drops `ux_shop_view_events_shop_session`; no row changes. Tests:
   `commerce/tests/test_heartbeat_session_collision_postgres.py` (SQLite and PostgreSQL passes).
4. **Purpose roles have broad table GRANTS** (the RoleModel's readwrite / readonly categories); their reach is
   their policies. Per-role table grants need a RoleModel extension in `ops/db/privileges.py` (generic code).
5. **Owner and backup** are outside the policies by design (owner: explicit all-rows policy for migrations;
   backup: BYPASSRLS, read-only, not used by any application process).

## 5. Public shapes (WP-C7 re-verification) — findings not changed here

| # | Finding | Why not changed here |
|---|---|---|
| F-1 | `GET /shops/{shop_id}/seller` returns the shop owner's Weespas `user_uuid` to any signed-in caller | consumed by Weespas (`weespas/services/commerce_read_client.py`, pair-radiate); an Owner decision whether the owner id is published |
| F-2 | `GET /sellers/{seller_id}/reviews` returns `reviewer_uuid` and `order_id` of each review to any signed-in caller | the frontend's type carries the fields; customer pseudonymous ids are customer data (§14.2) |
| F-3 | `GET /me/saves` returns other sellers' `stock_qty`, `low_stock_threshold` for the saved listings | §14.2 "never public: stock quantities" is defined for WP-C8 / C11 |

*Note 2026-12-07 on F-1 … F-3 (the rows above are the M7 record and are kept).* F-1 no longer describes the code: since
2026-12-05 `GET /shops/{shop_id}/seller` requires the service scope `resolve:shop-owner`
(`commerce/routers/sellers.py`: `require_scope(SHOP_OWNER_RESOLVE_SCOPE)`; a user's own session token does not carry
it — 403) and is declared `platform`, not discovery. Whether the owner id is published at all remains the Owner's
decision; today it is returned to the Weespas service credential only. F-2 no longer describes the code either:
the route answers with `PublicReviewOut` (`commerce/schemas/review.py`), which has no `reviewer_uuid` and no
`order_id`, and `tests/test_public_discovery_fields.py` pins that field set. **F-3 still stands:**
`GET /me/saves` returns the full `ListingOut` of each saved listing, including another seller's `stock_qty` and
`low_stock_threshold`. The route is declared `self`, so it is **outside** the 18 discovery routes that the AC-C8-3
test covers; "never public: stock quantities" is therefore proven for the discovery routes only. Not changed
(a customer-facing response); it needs the Owner's ruling with the other public fields of
[WP-C8 acceptance record](wp-c8-acceptance-record.md) §3 (AC-C8-3 is **NOT VERIFIED as written**).

No response returns a registration reference, a legal name, `businesses.owner_user_uuid` or a financial figure of
another business (`test_business_identity.py`, `test_shops_by_property.py`).

## 6. OD-30 — building-review reviewer designation

Design: an **append-only, migration-only table** (`building_reviewer_designations`), the pattern of the twin's
`identity_operation_authority` — not an environment list — because the Owner's decision then has a history (who
designated whom, under which approval reference, when, withdrawn when — all in database time), no runtime role can
write it, and a production start-up refuses a database whose guard is missing. Written by
`building_references designate-reviewer | withdraw-reviewer` with the migration credential. Default: empty —
everybody is refused. The reviewer is the subject Weespas verified from the operator's own Commerce token
(`--token-file`; signature, expiry, scope, session authority). Staff / admin / any role: nothing without a
designation. A refusal is recorded (`shop_building_review_refused`). The WP-C7 contract defines no "reject"; only
acceptance exists and is gated.

**Enforced by the database as well (post-checkpoint hardening, 2026-12-06, on `85389df`; uncommitted, awaiting
review — *committed since, in `7b1ace5`*).** Until then the designation was checked by the application only, and a holder of the
`commerce_references` credential could write an acceptance with plain SQL. Now: the session authority issues a
`building_review` assertion for the reviewer's own token (key profile `commerce-review`, presenter
`commerce_references` only); `accept_review` presents it in the acceptance's transaction; the guards
`trg_shop_building_reviews_acceptance` and `trg_business_identity_events_acceptance` (role-model guards: start-up
refuses a database without them) refuse a review that becomes `accepted`, and an acceptance event not attributed to
the verified reviewer, unless that subject's latest designation row is a `designate` in force. Nothing about the
designation process, the reviewer's powers or the review states changed. Evidence:
`commerce/tests/test_od30_database_enforcement_postgres.py` (the defect reproduced with the guard off; refused with
no / forged / altered / expired / misdirected assertions, another subject, no designation, a withdrawn or
not-yet-effective one, another credential; a designated reviewer accepts once, attributed, `business_id` unchanged).
Residual by design of OD-28: the same credential applies twin reference results to shops and can therefore still
write a shop's building reference directly (docs/production-readiness/DATABASE_IDENTITY_ASSERTIONS.md §3).

## 7. Upgrade and operations

- `python -m PE.commerce.scripts.db_migrate apply` installs everything above, additively and idempotently, under the
  schema advisory lock (concurrent start-ups serialise). A fresh install and an upgraded database end identical.
- **Order:** provision the five new roles first (`python -m PE.ops.db provision --service commerce`, with
  passwords), then migrate, then start the release. Instances of the previous release still running after the
  migration fail **closed** (they set no context: no private row, no private write) until replaced.
- New settings: `COMMERCE_SWEEPER_DATABASE_URL`, `COMMERCE_REFERENCES_DATABASE_URL`, `COMMERCE_STAFF_DATABASE_URL`,
  `COMMERCE_RANKING_DATABASE_URL`, `COMMERCE_WEESSTOCK_DATABASE_URL` (same TLS policy as `DATABASE_URL`).
- Release outcome of `building_references apply`: `status: complete` → exit 0; `status: partial` (stale entries
  not applied) → exit 3; refused → exit 2.

## 8. Measurements (2026-12-05, shared CI-class machine, load average 25 – 28 on 8 cores)

**Pool** (`test_no_context_leaks_across_2000_interleaved_pooled_transactions…`): 2 400 transactions, 8 threads, a
pool of 2 connections, two tenants alternating; ~10 % set no context, 239 rolled back, 208 raised inside the
transaction: **0** inherited a context, **0** saw another tenant's rows, **0** context-free transactions saw a row.

**Policy cost** (`test_policy_cost_is_measured_bounded`; 20 000 orders / events / receipts, 100 sellers; EXPLAIN
ANALYZE planning + execution, median of 60 interleaved runs, ms):

| Read | owner (all-rows policy) | `commerce_app`, app predicate + policy | `commerce_app`, policy only |
|---|---:|---:|---:|
| a seller's 20 latest orders (one-hop seller policy) | 1.18 | 1.79 | 2.20 |
| a buyer's 20 latest orders (two-branch party policy) | 0.44 | 0.85 | 12.66 |
| one order's events (join policy through `orders`, correlated `EXISTS`) | 0.18 | 1.13 | 1.14 |
| a seller's 20 latest receipts | 0.28 | 0.78 | 2.06 |

As the spike found, the two-branch and join policies are where cost appears — and the application's own predicate
(the scoped layer sends it for every ORM read of these entities) removes most of it. A first `order_events` policy
of the form `order_id IN (SELECT id FROM orders)` cost 22.2 ms for the same read; the correlated form is in place.
No scope column was added to a financial table: the measured cost does not require one.

## 9. The PostgreSQL test pass (what it proves, and its two harness aids)

`COMMERCE_TEST_DB=postgres` runs the whole suite as `commerce_app` on databases built with the production policies.
Two aids exist in `commerce/tests/conftest.py` only — never in the production DDL or code paths: (1) a policy
`ct_test_fixture` on the TEMPLATE database lets the shared `db_session` seed rows of many users while **no**
principal is bound (no production path does that); as soon as a request binds its principal the flag is off and the
request runs under the real policies; (2) a service function the suite calls *directly* on that fixture session
runs on it (sees the uncommitted seed); through a request, a purpose always runs on its own role. Isolation itself is
proven without either aid: `test_tenant_isolation_postgres.py` builds its own database with no harness policy.
