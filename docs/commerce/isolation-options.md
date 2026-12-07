# Commerce tenant isolation — design spike: evidence, options and the decisions requested

> **Status (2026-12-04): evidence for the Project Owner.** *Update 2026-12-05: the Owner approved the direction
> (row-level security with a transaction-local context for private tenant data, the scoped application layer, one
> role per cross-shop purpose); what was built from it — and where it departs from the spike (a principal context
> with relationship-keyed policies instead of a business-id context; no scope column added to the financial tables)
> — is in [tenant-isolation.md](tenant-isolation.md).* The text below is the spike as delivered: WP-C7 (M7) —
> [15 §5](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md#5-wp-c7--m7-commerce-identity-foundation),
> acceptance criterion AC-C7-8. The prototypes live in `dev/bench/commerce_isolation_spike.py` and ran on a
> throwaway database.
>
> **Reading note, 2026-12-07 (documentation only).** Every "today" in §1 – §7 is **2026-12-04, before the M7
> isolation work**: "the database enforces no boundary", "one runtime role", "nothing selected", "not built" and
> "the decisions requested" describe that date and are kept as the spike's record. They are **not** the current
> state: row-level security is ENABLED and FORCED on every Commerce table since M7
> ([tenant-isolation.md](tenant-isolation.md)). How each requested decision stands now is in the note at the end of §7.

## 1. Summary

- **Today the database enforces no boundary between shops.** The one runtime role, `commerce_app`, read the orders
  of all 200 synthetic businesses and updated another business's orders; only the application's ownership checks
  prevent that. (Measured; consistent with PRIV-SHOP-06.)
- **PostgreSQL row-level security with a transaction-local context enforces the boundary and fails closed.** With
  the context of one business, the runtime role saw only that business's orders; an update or delete of another
  business's rows touched 0 rows; an insert for another business was refused (SQLSTATE 42501); with no context, an
  empty context or an unknown business it saw 0 rows and inserts were refused.
- **It is safe on the connection pool when the context is transaction-local, and unsafe when it is session-level.**
  2 000 interleaved transactions of two tenants on a pool of two connections: 0 inherited contexts and 0 foreign
  rows with a transaction-local context; with a session-level context 1 998 of 2 000 transactions inherited the
  previous tenant's context, and 199 transactions that "forgot" to set their own read rows through it.
- **The cost depends on the shape of the policy, not on RLS as such.** A policy that is one equality on a scope key
  stored on the row cost nothing measurable in the database (0.35 ms against 0.32 ms planning + execution); what
  remains is one extra statement per transaction to set the context (about 0.9 – 1.3 ms per transaction through the
  application pool on this loaded machine). A policy with a second branch for the buyer, or one that finds the tenant
  through a join because the row has no scope key, cost 1.6 – 2.5 ms in the database with the application's own
  predicate and 5.3 – 5.6 ms without it.
- **Public PostGIS reads are unaffected**: the proximity query under an "everyone may read" policy used the GiST
  index and cost the same (+0.03 ms median, within the noise).
- **An application-scoped repository layer is cheap and fails closed inside the ORM, but the database enforces
  nothing**: one textual SQL statement on the same session saw all 200 businesses and updated another business's 500
  orders.
- **Recommendation (for the owner's decision, not a selection):** row-level security on the private shop tables with
  a scope key on every such row and a transaction-local context set at every transaction begin, **plus** the
  repository layer as the first line in the application; separate, named database roles for the operations that must
  cross shops. §7 lists the exact decisions requested.

## 2. What was measured, and how

| | |
|---|---|
| Script | `dev/bench/commerce_isolation_spike.py` (spike only — imported by nothing; creates and removes its own PostgreSQL cluster) |
| Run of record | 2026-12-04 21:15 UTC, 419.4 s; 31 of 31 isolation expectations held; exit 0. It ran while the full Commerce suite was running on the same machine |
| Earlier run | 2026-12-04 21:01 UTC, 243.5 s, 31 of 31, at a lower load — by the script before it was reworked to take the server's URL and to hold every SQL statement as a literal; **the statements, the data and the method are identical**. Quoted below for comparison; kept under `spike/earlier-runs/` |
| Database | PostgreSQL 14.24, PostGIS 3.2.0 |
| Schema | the **real** Commerce schema, built as production builds it: roles provisioned by a superuser (`ops/db/privileges.py`), `create_tables()` run as the owner role through the migrator, grants applied, privilege audit clean. Every measurement and every isolation check ran as the restricted runtime role (`commerce_app` under a prefix) |
| Data | **synthetic**: 200 businesses, 600 shops, 24 000 listings, 100 000 orders |
| Pool | the application's own settings (`commerce/core/database.py`): `pool_size` 10, `max_overflow` 20, `pool_pre_ping` on; one transaction per checkout, as a request does |
| Machine | 8 cores, WSL2; **shared with four other workstreams' test runs** — load average 9.8 at the start and 20.2 at the end of the run of record (10.1 → 11.1 in the earlier run) |
| Server | a disposable PostgreSQL cluster with trust authentication, started for the run and removed; the script creates its own database and roles on it and drops them (usage in the script's header) |
| Evidence | `~/.local/share/pe-evidence/m7-eng-2026-12-04-s0bde277a/commerce/spike/isolation-spike.json` (every number of the run of record, every check, the feed's query plan) and `isolation-spike.console.log`; `spike/earlier-runs/isolation-spike-run2-before-script-rework.json` |

**Latency method.** 1 000 rounds. In each round every variant ran once — the same tenant, the same parameters, in a
shuffled order — as one transaction on a pooled connection. Because the machine was loaded, absolute times are not
reliable; the comparison is **paired**: a variant's overhead is the median over the 1 000 rounds of (its time − the
baseline's time in the same round). The database's own planning + execution time (`EXPLAIN ANALYZE`, 150 interleaved
runs per case) is reported separately; it contains no client, pool or network time. To compare "today" with each
policy in the same moment, the prototypes ran on **copies** of `orders` and `listings` (same rows, same indexes) with
the policy enabled; the original tables stayed as they are today.

**What these numbers are not.** They are not a performance target or an acceptance threshold, they are not from a
production-sized database, and they are from one loaded development machine. They show the *relative* cost of the
mechanisms and where that cost comes from.

## 3. The actual deployment, as found

| Aspect | Finding | Consequence for isolation |
|---|---|---|
| Connection pooling | SQLAlchemy `QueuePool` inside each process, 10 + 20 connections, `pool_pre_ping`; no external pooler (no PgBouncer anywhere in the repository) | a context must never outlive the transaction that set it. An external transaction-mode pooler, if one is ever added, is compatible with a transaction-local context and **not** with a session-level one |
| Session handling | one `SessionLocal()` per request (`get_db`), synchronous; services **commit and then `refresh()`** the row inside one request (`services/catalog.py`, `services/businesses.py`, `services/shops.py`) | a request spans several transactions. A context set once per request is gone after the first commit — measured: 500 rows visible before the commit, 0 after. The context has to be set at **every transaction begin** (a session `after_begin` hook: 500 before, 500 after) |
| Worker processes | uvicorn workers are separate processes with separate pools; the expiry sweeper is its own process (`services/expiry_sweeper.py`) | 4 processes × 300 transactions on rotating tenants: 0 inherited contexts, 0 foreign rows. Each background process needs its own identity (OD-28) |
| PostGIS queries | the feed uses `ST_DWithin` on a GiST-indexed geography column of `listings`; discovery reads are public | public tables need an explicit "read" policy or no RLS; a tenant policy on them would break the feed. Measured with a public read policy: same plan (GiST), same cost |
| Runtime privileges | one runtime role `commerce_app`: SELECT / INSERT / UPDATE / DELETE on every table (append-only tables excepted), no RLS (asserted by `test_privilege_separation_postgres.py`) | measured: it reads and writes every tenant's rows. The table **owner** role is not bound by RLS unless `FORCE ROW LEVEL SECURITY` is set; the **backup** role has `BYPASSRLS` by design |
| Scope keys on rows | `shops.business_id` exists since WP-C7. `listings` carry `shop_id`; **`orders`, `receipts` and `order_events` carry `seller_id` / `listing_id`, not a shop or business** | a policy on the financial tables must either join through `listings → shops` on every row, or those tables need a scope key (`shop_id` / `business_id`) added and backfilled first |
| Parties who are not members | an order is readable by its **buyer** as well as by the selling shop (`routers/orders.py`, `receipts.py`) | the policy has two dimensions — the shop context and the acting person — or buyers read through a separate path |
| Application-level isolation today | owner chain shop → seller → `user_uuid` from the token; uniform 404 for another owner's rows | in force and tested by the existing suite and the WP-C7 suites (cross-owner refusals on every new route) |
| Cross-shop operations that exist | proximity feed, search, trending, flash sales (public reads); shop ranking and the WeesStock credit profile (read **receipts across shops**); the expiry sweeper (updates orders of every shop); `building_references apply` (updates every shop); sponsored-cap administration (staff) | these are the operations OD-28 has to name: each needs either a public policy, or its own role with its own narrow policy |

## 4. Prototype A — row-level security with a transaction-local context

`SELECT set_config('pe.business_id', <business>, true)` at the start of the transaction (the function form of
`SET LOCAL`), policies of the form `scope_key = current_setting('pe.business_id', true)`.

**Isolation (all as the runtime role):**

| Case | Result |
|---|---|
| context of business 1: `SELECT` | only business 1's orders |
| context of business 1: `UPDATE` / `DELETE` of business 2's orders | 0 rows |
| context of business 1: `INSERT` for business 2 | refused, SQLSTATE 42501 |
| context of business 2: its own `INSERT` | succeeds |
| no context / empty context / a business that does not exist | 0 rows; `INSERT` refused (42501) — **fails closed** |
| context set outside a transaction (autocommit) | has no effect: 0 rows |
| public PostGIS feed on `listings` with a read-for-all policy, no context | works; GiST index used |
| write to another business's listing under the write policy | 0 rows |
| table owner role | sees every row (not bound without `FORCE`) |
| backup role | `BYPASSRLS` — sees every row, by design |
| a separate service role with its own `SELECT`-only policy | reads across tenants without a context; cannot write (42501); the runtime role cannot `SET ROLE` to it (42501) |

**Connection pool, attacked** (pool of 2 connections, 8 threads, 2 tenants alternating, 2 000 transactions each):

| Context kind | Transactions that inherited a context | Saw another tenant's rows | Transactions that set NO context (about 1 in 10, by design of the test) and still saw rows |
|---|---:|---:|---:|
| transaction-local (`set_config(…, true)`) | 0 | 0 | 0 |
| **session-level (`set_config(…, false)`) — the mistake** | **1 998** | 0 | **199** |
| session-level, but every transaction sets its own | 1 998 | 0 | — (none omitted it) |

The third row shows that always overwriting the context hides the leak; the second shows what one missed code path
then does. A transaction-local context cannot leak, whatever the code forgets.

**Cost — private read (the 20 latest orders of one business).** Run of record; the earlier, lower-load run in
brackets.

| Variant | Paired overhead per transaction, median (p25 … p75), ms | Database planning + execution, median, ms |
|---|---:|---:|
| today: predicate on `seller_id` | +0.04 (−2.00 … 1.84) [−0.02] | — |
| today: predicate on the business scope key (**baseline**) | 0 | 0.319 [0.306] |
| today + the context statement only (no policy) | +1.31 (−0.52 … 3.55) [+0.93] | — |
| RLS, scope key on the row, **one equality**, with the application's predicate | +1.40 (−0.32 … 3.97) [+0.96] | 0.352 [0.352] |
| the same, policy only (the application sends no predicate) | +1.37 (−0.42 … 3.78) [+0.96] | 0.332 [0.318] |
| RLS, scope key on the row **or the buyer's id** (two branches), with predicate | +3.79 (1.92 … 6.83) [+2.61] | 2.535 [2.392] |
| the same, policy only | +7.24 (4.81 … 12.06) [+5.07] | 5.572 [5.562] |
| RLS, **no scope key: join** `listings → shops`, with predicate | +2.92 (1.22 … 6.19) [+2.11] | 1.556 [1.540] |
| the same, policy only | +7.09 (4.94 … 12.17) [+5.04] | 5.341 [5.860] |

The database-side times agree between the two runs; the per-transaction overheads grow with the machine's load (the
context statement is one more round trip, and a round trip costs more on a busy machine). Absolute medians in the
run of record were 6.0 ms (baseline) to 13.4 ms per transaction, p95 20 – 43 ms; the JSON has all of them.

**Cost — other paths:**

| Path | Paired overhead, median (p25 … p75), ms |
|---|---:|
| proximity feed (PostGIS, public read policy, no context) | +0.03 (−2.04 … 1.69) [+0.006] |
| stock write on one's own listing (write policy through `shops`, with context) | +1.58 (−1.36 … 5.20) [+1.33] |

**Throughput** (8 threads, 3 alternating 4-second runs, the private read): today 479 / 390 / 388 transactions per
second (median 389.5) [earlier run: 472 / 512 / 607, median 511.5]; RLS with the two-branch policy and the context
statement 261 / 269 / 205 (median 261.2) [311 / 380 / 440, median 380.2]. The runs vary widely under the machine's
load; the direction (lower with the two-branch policy plus one more statement per transaction — about a quarter to a
third lower in both runs) is consistent, the size is not a reliable figure. The one-equality policy was not measured
for throughput.

**Reading.** RLS itself is not the cost. The extra statement that sets the context is about one round trip per
transaction. The policy is free when it is a single indexed equality on a key stored on the row; it becomes the
dominant cost when it has a second branch (the buyer) or has to find the tenant through a join — and markedly so
when the application does not also send its own predicate.

## 5. Prototype B — application-scoped repository layer

A SQLAlchemy session subclass that adds the tenant predicate to every ORM `SELECT` of a scoped entity
(`with_loader_criteria`) and raises before sending any SQL when it has no tenant.

| Case | Result |
|---|---|
| tenant business 1, an ORM query with no predicate of its own | only business 1's orders |
| no tenant | refused in the application before any SQL is sent — fails closed |
| textual SQL (`session.execute(text(…))`) or SQL on the session's connection | **bypasses it: all 200 businesses visible** |
| a cross-tenant `UPDATE` through the same session | **500 rows of another business updated** (rolled back by the spike) |
| cost against the same ORM query with a hand-written predicate | +0.21 ms median per transaction (2.26 against 2.05 ms over the SQL baseline) [earlier run: +0.18 ms, 1.60 against 1.42] |

It is a discipline, not an enforcement: it protects every query that goes through it and nothing that does not —
raw SQL, a model that was not registered as scoped, a bulk statement, a migration, another process.

## 6. Options

| Option | Enforced by | Fails closed on a missing context | Protects against a query that bypasses the application's scoping | Measured cost | Operational implications |
|---|---|---|---|---|---|
| (a) RLS on every shop-scoped table, transaction-local context | the database | yes | yes | one context statement per transaction (0.9 – 1.3 ms here); policy free if one equality on a row key, 1.5 – 5.9 ms in the database if joined or two-branch | scope keys must be added to `orders`, `receipts`, `order_events` (and later tables) and backfilled; the context must be set at every transaction begin; the owner role bypasses unless `FORCE`; public tables need explicit read policies; every cross-shop job needs a role and a policy; the existing test that asserts the **absence** of RLS is replaced (15 WP-C8) |
| (b) application-scoped repository layer only | the application | yes, inside the ORM | **no** | +0.2 ms | no database change; any raw SQL, script or new code path outside the layer is unprotected; cannot be audited from the database |
| (c) a database or schema per business | the database | yes | yes | not measured | one schema / database to migrate, back up and monitor **per business**; cross-shop discovery, the feed and ranking need a separate aggregate; pooling per tenant. Not prototyped: it does not fit a marketplace whose main read path is cross-shop |
| (d) (a) for private shop data + (b) everywhere | both | yes | yes for private tables | as (a) for private tables; public reads unchanged | as (a), limited to the private tables; the layer keeps application errors from reaching the policy as empty results |

**Risks common to RLS (a, d).** A context taken from client input instead of the server-resolved membership would
defeat it — the context must come from the session authority and the membership only. A session-level context leaks
(measured). A policy that is not a simple equality is slow (measured). Roles with `BYPASSRLS` or table ownership are
outside it and must stay few and audited. Errors surface as "no rows", which can hide a missing context as an empty
page unless the application layer catches it first (the reason for (b) alongside).

## 7. Recommendation, and the decisions requested of the owner

**Recommendation (technical; the decision is the owner's):** option **(d)** — row-level security on the *private*
shop tables, keyed by a scope key stored on each row and a transaction-local context that the server sets at every
transaction begin from the resolved membership; the repository layer as the first line in the application; public
catalogue and discovery tables readable through explicit read policies; one database role per cross-shop purpose.
Justification, from the measurements: it is the only prototyped mechanism that held when the application was
bypassed; it failed closed in every missing-context case; it was leak-free on the pool in the transaction-local form;
and its cost is controllable by policy design (≈ one statement per transaction, no measurable policy cost with a
single-equality policy).

**OD-27 — the decisions requested:**

1. **Mechanism.** Approve, or replace, option (d) as the tenant-isolation mechanism WP-C8 builds: (a), (b), (c) or (d).
2. **Tenant key.** Is the database tenant the **business** (`business_id`), the **shop location** (`shop_id`), or
   both (business-wide roles such as the Owner, shop-scoped roles such as Staff)? The spike keyed on the business;
   the agreement speaks of the shop as the tenant.
3. **Scope keys on the financial tables.** Approve adding a scope key (`shop_id` and / or `business_id`) to `orders`,
   `receipts` and `order_events` by an additive migration with backfill — the measured alternative (a join in the
   policy) costs 1.5 – 5.9 ms per read in the database. `receipts` and `order_events` are append-only for the runtime
   role, so the backfill runs as the migrator.
4. **Buyers.** How a buyer — a party to an order who is not a member of the shop — reads their own orders and
   receipts: a second policy branch on the acting person (measured: the costly shape), or a separate read path /
   role for the customer's own records.
5. **Privileged roles.** Whether `FORCE ROW LEVEL SECURITY` is applied so that the table owner is bound too; the
   backup role keeps `BYPASSRLS`.

**OD-28 — the decisions requested:**

6. **Service identities.** Which cross-shop operations get their own database role and purpose. The operations that
   exist today and cross shops are: the proximity feed, search, trending and flash sales (public reads); shop
   ranking and the WeesStock credit profile (read receipts across shops); the expiry sweeper (updates orders of every
   shop); `building_references apply` (updates every shop's building reference); sponsored-cap administration by
   staff. Options: one role per purpose (register recommendation (a)), or one service role with a recorded purpose.
7. **`commerce_app` after isolation.** Whether the per-request role keeps table-wide DML limited by the policies
   (what the spike prototyped), or its grants are also narrowed table by table.

**Not decided by this report, not built, and not blocking WP-C7:** all of the above. Latest safe point unchanged:
before WP-C8 builds database isolation in M8.

**Outcome, recorded 2026-12-07 (the paragraph above is the state of 2026-12-04).** Source: the Project Owner's
assignments of 2026-12-05 (M7 engineering hardening) and 2026-12-06 (M7 security hardening, §3 "Commerce authority"),
which direct engineering to "Preserve the Owner-approved OD-27/OD-28 tenant-isolation design: PostgreSQL RLS is
required for private Commerce data. Application-level authorization and scoped repositories remain in place. Missing
or invalid scope fails closed. The application role must not bypass RLS or acquire another tenant's authority. Buyer
access to their own orders, receipts and associated events must continue. Cross-shop service access remains limited
to explicitly authorised purposes. Do not create a general-purpose RLS bypass for commerce_app."

| Requested decision | Stands as | What is built |
|---|---|---|
| 1 Mechanism | **Owner-approved direction**: RLS for private data + scoped repositories, fail closed — option (d) | as approved (M7) |
| 4 Buyers | **Owner-approved direction**: buyers keep access to their own orders, receipts and events | a party branch in the policies |
| 2 Tenant key | not separately ruled — an engineering choice, open to review | policies derive business and shop from the verified principal and, since WP-C8, its memberships in force; no client-chosen key |
| 3 Scope keys on the financial tables | not separately ruled — an engineering choice, open to review | none added; the policy reaches the owner through `seller_id` / the order |
| 5 `FORCE ROW LEVEL SECURITY` | not separately ruled — an engineering choice, open to review | forced: the table owner is bound; an explicit all-rows policy serves migrations |
| 6 Service identities | **Owner-approved direction**: cross-shop access only for explicitly authorised purposes; the shape (one role per purpose, or one service role) not separately ruled | one role per purpose (five) |
| 7 `commerce_app` after isolation | **Owner-approved direction**: no general-purpose bypass; whether its grants are narrowed table by table not separately ruled | table-wide DML limited by the policies |

Nothing in this table is a new decision; the rows marked "not separately ruled" are not to be read as approved.

## 8. Limits of the spike

- Synthetic data at a small scale (100 000 orders); no production-sized measurement.
- One loaded development machine; absolute latencies and the throughput figures are noisy — the paired overheads and
  the database-side times are the usable numbers.
- The policies were prototyped on `orders` and `listings` only. `receipts`, `order_events`, engagement and viewer
  tables were not prototyped.
- The existing Commerce test suite was **not** run with RLS enabled: doing so needs the context wired into the
  request path, which is the WP-C8 implementation. NOT VERIFIED: the behaviour of the full suite under RLS.
- No external connection pooler was tested (none is deployed). NOT VERIFIED: PgBouncer in any mode.
- Membership-derived context, revocation reflected in policies, and the per-purpose roles themselves are WP-C8.
