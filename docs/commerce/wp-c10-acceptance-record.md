# WP-C10 — orders to money: acceptance record (engineering)

> **2026-12-15. Engineering record — not an acceptance by the Project Owner, and M10 is not "complete". The work is
> uncommitted**, on `10b4fa9` (`main`). Backend and database only. Work package: plan 15 §8 (F-26 … F-39,
> AC-C10-1 … AC-C10-7). The design and the HTTP contract: [financial-records.md](financial-records.md); the WeeStock
> contract: [weestock-financial-record-contract.md](weestock-financial-record-contract.md). Statuses use only PASS /
> FAIL / BLOCKED / NOT RUN / NOT VERIFIED / PASS WITH LIMITATIONS; PASS only with an executed test of this record,
> and every status names its **kind of evidence**. Evidence directory:
> `~/.local/share/pe-evidence/2026-12-15-m9-m10/wp-c10/` (one log and one JUnit XML per run).
>
> **Every pass below is software verification on synthetic fixtures** — disposable PostgreSQL 14 + PostGIS
> clusters and in-memory SQLite, cash and a fake rail, fake notification providers. No real account, membership,
> money or message was created or sent; the real `commerce` and `commercial` databases were neither written nor
> read; no provider was contacted; the application stack was not started. None of it is an accuracy or acceptance
> claim.
>
> **Four Owner decisions are open — OD-31, OD-32, OD-33, OD-34 — and none was taken.** §5 gives, for each: what was
> built without it, the safe default in force, the alternatives with their technical consequences, and when it
> blocks acceptance.

## 0. Status at a glance — four things kept apart

| Kind | What it covers here | Where |
|---|---|---|
| **Implemented behaviour** | append-only, hash-chained financial records of a shop order (payment, settlement, refund, reversal, correction, chargeback, adjustment) with a payment state machine separate from fulfilment; a FINANCIAL engine beside the permission engine; time-bounded, scoped, revocable delegation checked on every use by the server and the database; the receipt of a shop-order sale; a transactional receipt outbox with an idempotent dispatcher; a Weespas consumer that files one inbox notification per receipt; channel adapters behind one interface; the contract `pe-commerce-financial-record/1`; the NOT A TAX INVOICE label and an eTIMS adapter interface | [financial-records.md](financial-records.md) |
| **Passing test evidence** (engineering; not an Owner acceptance) | AC-C10-1 … AC-C10-7: see §1 — each with its limits | §1, §3 |
| **Policy in force** | **default deny**: no financial authority is approved, so no Manager holds a financial write, no delegation can be granted, and **no payment can be recorded in production**. The Owner is read-only on finances (fixed in code and in the database). External receipt channels off; eTIMS off; delegation limits off | §4 |
| **Unresolved Owner decisions** | **which financial writes a Manager holds** (the financial authority — without it M10 does nothing in production); **OD-31, OD-32, OD-33, OD-34**; whether commission applies to shop-order sales as recorded; who besides the Owner reads financial records; the engineering choices of §6 | §4, §5, §6 |

Not built here: any frontend (payment, refund, delegation, receipt and preference screens — plan §8 item 9 "UI");
a live payment rail; an FCM, SMS-receipt or WhatsApp client; an eTIMS client; a store of receipt-channel consent or
device tokens; platform-wide delegation ceilings; reports and statements beyond the record list; retention jobs
(OD-24); exceptional (support) access to finances (OD-23 — none exists, none was added).

## 1. Acceptance criteria

| Criterion | Recorded status | Kind of evidence | Tests |
|---|---|---|---|
| **AC-C10-1** As `commerce_app` (and every non-migrator role), UPDATE / DELETE / TRUNCATE of a financial record fails at the database (trigger and grant), tested per role | **PASS** | disposable PostgreSQL, a database provisioned and installed as production | `test_financial_records_append_only_postgres.py::test_ac_c10_1_…` — seven tables × (six roles; `commerce_app` as no principal, Owner, Manager, Staff, customer) × three statements: refused by **grant**; the owner of the tables refused by **trigger**; `commerce_app` with the privilege granted by mistake still refused by trigger |
| **AC-C10-2** A refund of a settled sale creates a new linked record; the original and its hash chain are unchanged; totals reconcile | **PASS** | SQLite and disposable PostgreSQL (the suite's second pass, restricted runtime role); the database's own verification of the chain on PostgreSQL | `test_refunds_linked.py` (3); `test_financial_records_append_only_postgres.py::test_the_database_refuses_a_forged_…` |
| **AC-C10-3** A delegation used 1 s after its expiry, or after revocation, is refused while the staff session is live; every use links to its record; a wider or an onward grant is refused | **PASS for the engine, under TEST-ONLY financial authorities**; in production no delegation can be granted at all (default deny) — so "allowed within the window" is proven on a synthetic authority only | SQLite and disposable PostgreSQL; controllable clock at the server, the database's own clock for the database refusal | `test_financial_delegation.py` (7); `test_financial_records_append_only_postgres.py::test_ac_c10_3_…`, `::test_the_database_holds_grants_…` |
| **AC-C10-4** Exactly one receipt and one inbox notification per completed sale under 100 injected delivery failures and retries; every channel attempt has a status | **PASS WITH LIMITATIONS** | Commerce: SQLite and disposable PostgreSQL, a FAKE consumer with the real one's contract; Weespas: SQLite, the real consumer and the real inbox table | `test_receipt_outbox.py` (6); `weespas/tests/test_commerce_receipt_consumer.py` (5). **Limits:** the two halves were tested separately — no test ran the Commerce dispatcher against the running Weespas service (the stack was not started; the cross-service suite was not extended); the Weespas consumer was tested on SQLite only; no receipt screen exists in `weespas-frontend`, so "reachable in the customer's Weespas account" is the inbox notification and the Commerce API, not a page |
| **AC-C10-5** No message preview carries amount, items or payment details (test on every template) | **PASS** | SQLite (Weespas), every template of every channel rendered against a hostile event | `weespas/tests/test_preview_disclosure.py` (10) |
| **AC-C10-6** WeeStock consumes only contract-listed fields; a contract change without a version change fails a test | **PASS for the consumable set; the "protected" set is an engineering proposal awaiting the Owner (OD-32)** | static (the readers' source), the policy set, and disposable PostgreSQL for the role's reach | `test_weesstock_contract.py` (4); `test_financial_records_append_only_postgres.py::test_each_principal_and_each_role_…` |
| **AC-C10-7** A receipt states that it is not a tax invoice; with eTIMS disabled no eTIMS call is made | **PASS** | SQLite and disposable PostgreSQL; a transport that fails if called | `test_etims_disabled.py` (3) |

Plan §8 item 11 names seven test files; all exist — `test_financial_records_append_only_postgres.py` (the
repository keeps PostgreSQL suites beside the others with a `_postgres` suffix, not in a `postgres/` directory),
`test_refunds_linked.py`, `test_financial_delegation.py`, `test_receipt_outbox.py`,
`weespas/tests/test_notification_channels.py`, `weespas/tests/test_preview_disclosure.py`,
`test_weesstock_contract.py` — plus `test_financial_records.py`, `test_financial_permissions.py`,
`test_etims_disabled.py` and `weespas/tests/test_commerce_receipt_consumer.py`. **Not done:** "cross-service suite
(Weespas + Commerce) extended".

## 2. What was built

### 2.1 Files

Commerce, new: `models/finance.py`; `core/financial_authority.py`, `core/financial_context.py`,
`core/financial_contract.py`, `core/rls_financial.py`; `services/financial_records.py`,
`services/financial_delegation.py`, `services/shop_receipts.py`, `services/receipt_outbox.py`, `services/etims.py`;
`schemas/finance.py`; `routers/finance.py`; tests `finance_support.py`, `test_financial_records.py`,
`test_refunds_linked.py`, `test_financial_delegation.py`, `test_receipt_outbox.py`, `test_etims_disabled.py`,
`test_weesstock_contract.py`, `test_financial_permissions.py`, `test_financial_records_append_only_postgres.py`.

Commerce, changed: `core/permissions.py` (the financial entries; the FINANCIAL binding), `core/rls.py` (the
financial policies and guards join the policy set and the installer), `core/config.py`, `main.py`,
`models/__init__.py`, `schemas/receipt.py` and `routers/receipts.py` (the label on the legacy receipt payload),
`services/receipts.py` (the legacy receipt's outbox event). `ops/db/privileges.py` (COMMERCE: seven append-only
tables, eleven guards, seven row-secured tables).

Weespas, new: `services/receipt_channels.py`, `routers/internal_commerce.py`; tests `receipt_support.py`,
`test_commerce_receipt_consumer.py`, `test_notification_channels.py`, `test_preview_disclosure.py`. Changed:
`main.py` (the route).

`weespas-frontend`: unchanged — it renders no receipt.

### 2.2 API

22 routes (`routers/finance.py`), every one declaring its permission: 11 FINANCIAL-bound (7 financial writes, 4
delegation), 5 membership-bound (4 financial reads, 1 "my financial authority"), 6 self. Weespas: one
service-to-service route. The contract: [financial-records.md](financial-records.md) §4 – §8.

### 2.3 Database

Seven tables, one view, four guard functions, eleven triggers and their policies; nothing existing is altered.
[financial-records.md](financial-records.md) §9, §10. **No new database role; no Weespas schema change.**

### 2.4 Permission declarations

Activated (were `planned="WP-C10"`): `payments.payment.take`, `payments.cash.record`, `payments.refund.issue`,
`payments.reversal.issue`, `staff.delegation.grant`, `records.statement.read`. Added: `payments.correction.record`,
`payments.adjustment.record`, `payments.chargeback.record` (plan §8 item 5 names the five correction kinds, and a
delegation lends "exact actions": they must be told apart), `staff.delegation.revoke`, `staff.delegation.read`
(ending and reading a delegation are not "granting"). Still planned, with no route: `payments.settlement.manage`,
`records.invoice.issue`, `records.report.read`. `docs/commerce/permission-catalogue.md` and the grid proposal were
**not** regenerated by this work.

## 3. Test evidence

Runs of 2026-12-15. Every run is a targeted pytest of named files, one process at a time, under the CI guard (no
skips); the full suites were not run by this workstream.

| Run (log + JUnit in the evidence directory) | Database | Result |
|---|---|---|
| `c10-append-only-postgres` — `test_financial_records_append_only_postgres.py` | disposable PostgreSQL 14 + PostGIS, provisioned and installed as production (no harness policy), the application on `commerce_app` | **24 passed**, 0 failed, 0 skipped. Printed per table: "36 prohibited operations refused: 30 by grant, 6 by trigger" (seven tables) |
| `c10-suites-sqlite` — `test_financial_records.py` (9), `test_refunds_linked.py` (3), `test_financial_delegation.py` (7), `test_receipt_outbox.py` (6), `test_etims_disabled.py` (3), `test_weesstock_contract.py` (4), `test_financial_permissions.py` (5); and the legacy flow, unchanged: `test_receipts.py` (12), `test_settlement.py` (17), `test_order_integrity.py` (6) | in-memory SQLite | **72 passed**, 0 failed, 0 skipped |
| `c10-app-suites-postgres` — the same seven minus the contract file, plus `test_receipts.py`, `test_settlement.py`, with `COMMERCE_TEST_DB=postgres` | disposable PostgreSQL, a fresh database per test, the restricted runtime role, production row-level security | **62 passed**, 0 failed, 0 skipped |
| `c10-permissions-pins-sqlite` — `test_financial_permissions.py`, `test_weesstock_contract.py`, and the existing suites whose pins this work extended: `test_permission_coverage.py`, `test_permission_engine.py`, `test_tenant_isolation_api.py`, `test_api_disclosure.py`, one test of `test_operation_permissions.py` | in-memory SQLite | **133 passed**, 0 failed, 0 skipped. (Run before two later edits that SQLite does not execute — the literal spelling of the PostgreSQL policy text and one log line; `test_financial_permissions.py` and `test_weesstock_contract.py` ran again afterwards in `c10-suites-sqlite`) |
| `c10-existing-suites-pins` — existing PostgreSQL suites: `test_tenant_isolation_postgres.py`, `test_db_readiness_postgres.py`, `test_privilege_separation_postgres.py`, `test_location_revision_migration.py`, the two "classified, guarded, role model clean" tests of the governance and operations isolation suites, `test_permission_coverage.py`, `test_permission_engine.py` | disposable PostgreSQL / SQLite | 272 passed, **3 failed** — all three in `test_business_migration.py`, a pin of "tables new since M7" that did not know the seven financial tables. Pin extended; re-run below |
| `c10-existing-suites-pins-2` — `test_schema_postgis.py` (its pinned trigger list extended by the eleven M10 triggers), `test_business_migration.py`, `test_governance_migration.py` (both pins extended) | disposable PostgreSQL / SQLite | **19 passed**, 0 failed, 0 skipped |
| `c10-weespas` — `weespas/tests/test_commerce_receipt_consumer.py` (5), `test_notification_channels.py` (9), `test_preview_disclosure.py` (10); and `test_authority_coverage.py` (1), `test_db_readiness_unit.py` (29), `test_notifications.py` (6), `test_api_docs_exposure.py` (3) | in-memory SQLite (Weespas) | **63 passed**, 0 failed, 0 skipped |

Commands: `PE_CI_GUARD=1 … python -m pytest -p pytest_pe_guard -p no:cacheprovider -rfEs -q --junitxml=… <files>` from
`commerce/` (venv `.ci-work/venvs/commerce`) or `weespas/` (venv `.ci-work/venvs/weespas`), with
`COMMERCE_TEST_PG_URL` naming a throwaway PostgreSQL 14 cluster started for this work in the session scratchpad and
`REDIS_URL` a throwaway Redis (both stopped afterwards). Static checks on the new and changed Python files: `ruff`
(the CI selection E9, F63, F7, F82) clean; `bandit` no finding in a new file.

**Not run by this workstream:** the full `commerce`, `commerce-postgres`, `weespas` and `weespas-postgres` suites
(the coordinator runs them); any browser journey; any cross-service run; anything against a real database. Intermediate
runs made while the code was being written (with failures that were then fixed) were removed from the evidence
directory; the runs listed are those of the final state of the files, except where a row says otherwise.

Pins extended in existing tests (each because the model legitimately grew; none loosened):
`weespas/tests/test_db_readiness_unit.py` (COMMERCE.append_only: + 7 tables);
`weespas/tests/test_authority_coverage.py` (SERVICE: + the consumer route);
`commerce/tests/test_tenant_isolation_postgres.py` (PRIVATE_ZERO: + 7 tables);
`test_schema_postgis.py` (trigger list: + 11); `test_governance_migration.py`, `test_business_migration.py` (new
tables since the baseline: + 7); `test_tenant_isolation_api.py` (path values for `receipt_id` / `delegation_id`;
FINANCIAL-bound routes held to the same uniform 404 as membership-bound ones; four customer routes added to the
refused set; two read-by-id routes without a fixture row excluded from the Owner counter-proof);
`test_api_disclosure.py` (the receipt of an unpaid order is 404 by design: excluded from the "every customer GET
answers 200" sweep); `test_permission_coverage.py`, `test_permission_engine.py`, `test_operation_permissions.py`
(the pins that said "payments.* is only planned" now say "in use, FINANCIAL-bound, denied by the general engine";
`payments.settlement.manage` carries the "still planned" assertions).

## 4. Policy in force, and what it means

1. **Nobody can record a payment in production.** A financial write is denied to every role by the general
   engine; the financial engine admits a Manager only by an Owner-approved financial authority, and none exists.
   The seven payment routes and the delegation routes answer 403 until the Owner approves which financial writes a
   Manager holds (and which it may lend). This is the brief's "where an outcome is not established, default deny" —
   and it means M10 changes nothing a business can do until that approval.
2. **The Owner never writes a financial record** — in the engine, in the insert policy and in a trigger. The Owner
   reads everything, and may end a delegation.
3. **Financial reads are the Owner's** (`financial_read`, WP-C8, unchanged): a Manager who recorded a payment gets
   the record in the response and cannot list the shop's records afterwards. Not changed here; flagged in §6.
4. **External channels off, eTIMS off, delegation limits off**, each by a default that a deployment cannot switch
   on usefully: no provider, no adapter, no value exists.

## 5. The four open decisions

### OD-31 — delegation caps, transaction limits, shifts, extra approvals

- **Built without it:** delegation bounded by scope (one shop), exact actions, a window, the granting Manager's own
  authority and both memberships; revocation; every use linked. The limits mechanism: per-grant
  `max_amount_cents_per_use`, `max_uses`, `max_total_cents`, `shift`, `requires_approval`.
- **Safe default in force:** the mechanism is **off** (`FINANCIAL_DELEGATION_LIMITS_ENABLED=false`); a grant that
  carries a limit is refused; no value exists anywhere.
- **Alternatives:** (a) *no caps beyond scope and time* — what is in force once a financial authority exists; no
  change. (b) *optional per-grant caps set by the Manager* — switch the flag on; no schema change; the Owner should
  say whether a Manager **may** or **must** set them (a "must" needs one validation rule). (c) *platform-wide
  ceilings plus (b)* — not built: it needs the Owner's values, a place to record them (a setting, or per business:
  a small table) and a rule for which wins; about a day of work once the values exist.
- **Blocks acceptance when:** delegation is to be used with real money. It does not block the mechanism's tests.

### OD-32 — WeeStock protected source records and immutable fields

- **Built without it:** the contract `pe-commerce-financial-record/1` with the consumable set taken from WeeStock's
  readers; the version / fingerprint test; all M10 records append-only by grant and trigger.
- **Safe default in force:** receipts and order events stay append-only as before; WeeStock reads exactly what it
  read; it reaches no M10 row.
- **Alternatives:** (a) *the Owner points to WeeStock's authoritative definition* — §4 of the contract is replaced,
  the version becomes /2; if that definition protects a field Commerce does not make immutable today, a guard is
  added. (b) *engineering's proposal is confirmed* — the proposal becomes the contract as written; one gap would
  then be worth closing: `receipts` and `order_events` are append-only by **grant only** (no trigger — unchanged by
  M10); adding the trigger is a two-line guard and a readiness entry.
- **Also the Owner's, raised by this work:** whether shop-order sales enter WeeStock's figures (they do not in /1:
  it would change published credit profiles), and whether the role should be restricted by column at the database.
- **Blocks acceptance when:** AC-C10-6's "protected fields" are to be accepted — today that half is a proposal.

### OD-33 — receipt channel precedence, retry and fallback

- **Built without it:** the in-app notification, always, exactly once; adapters for push, SMS and WhatsApp behind
  one interface with consent and enablement checks; both precedence options; bounded retries of the in-app delivery.
- **Safe default in force:** **in-app only.** The three external channels are disabled; with more than one enabled
  and no mode chosen, none is attempted. Retry: 8 attempts, 30 s doubling to 1 h — engineering defaults for the
  in-app channel, not a channel policy.
- **Alternatives:** (a) *in-app + the customer's single preferred external channel, SMS after N failed pushes* —
  `first_success` with an order exists; **missing:** a recorded per-customer channel preference and receipt
  consent, FCM device tokens, the providers, "N", and external-channel retries (today a failed external attempt is
  recorded and not retried once the in-app notice is delivered). (b) *in-app + every enabled channel* — `all`
  exists; the same missing pieces minus the preference. Either needs a **Weespas schema change** (consent /
  preference and device tokens — an Alembic migration, not prepared: nothing would use it yet), procurement, and
  vendor prices re-checked.
- **Blocks acceptance when:** any external channel is to be switched on. In-app delivery does not wait for it.

### OD-34 — KRA eTIMS applicability and integration

- **Built without it:** the label on every receipt; the adapter interface, the hand-over point after a sale, the
  link table and the `statutory_invoice` field.
- **Safe default in force:** eTIMS disabled — the only configuration; `ETIMS_ENABLED=true` refuses the start. No
  request is made; no legal or tax rule is encoded.
- **Alternatives:** (a) *businesses bring their own eTIMS and enter / link the reference* — a route to record a
  reference (who may: a permission and an insert policy on `receipt_statutory_references`), validation of its
  format per advice; small. (b) *Commerce integrates on the business's behalf* — an adapter and a transport,
  per-business onboarding and credentials, retries and reconciliation (the outbox pattern would be reused); large,
  and only after advice. (c) *label only* — what is in force.
- **Blocks acceptance when:** go-live for a business that eTIMS applies to. The design does not wait.

## 6. Engineering choices open to review, and outstanding issues

1. **Recording a payment completes the sale** — payment, settlement, receipt and event in one transaction; one
   payment per order, for exactly its total. Part payments and a second payment after a reversal are not supported.
2. **Commission on shop-order sales.** The settlement record splits the payment with the existing
   `commission_bps` (3 %, the legacy formula), as an obligation figure — nothing is collected. Whether the 3 %
   model applies to a sale recorded at a shop's counter was taken from "the 3 % settlement model stays" and is the
   Owner's to confirm. Commission is not recomputed after a refund (no rule exists).
3. **A correction records a fact; it moves no money.** The rail seam has no refund call and none was invented.
4. **The M9 order payload still says `financial_state: "none"`** (a constant of `services/shop_orders.py`, not
   owned here). The financial state is on the routes of this package. A one-line follow-up for that file's owner.
5. **The dispatcher uses the existing background credential** (`commerce_sweeper`), which gains two narrow
   policies, rather than a sixth database role. A dedicated role is the stricter alternative: it needs a superuser
   `provision` on every cluster and changes a dozen role pins. `docs/commerce/tenant-isolation.md` (not owned
   here) still describes that role as "pending orders → EXPIRED only".
6. **The financial authority document** is a new, small policy artefact beside the permission grid, because the
   grid is forbidden to touch financial permissions (WP-C8, kept). The Owner may prefer one document.
7. **Financial reads stay the Owner's.** A Manager and a delegate cannot read the shop's records or receipts; they
   see what their own write returns. Whether a Manager reads financial records is not established.
8. **Classification:** recorded as `confidential` (plan §8 item 7). Document 06 §2 has no class letter for it.
9. **SQLite** has neither the policies nor the triggers of these tables; the scoped ORM layer
   (`core/tenancy.py`) was not extended to them — the services filter by shop and by person themselves.
10. **Not verified:** real concurrency of two financial writes on one order (the order row is locked and the
    unique `(order, seq)` is the backstop — no concurrent test was written); the dispatcher under a real Weespas;
    behaviour at volume (the `due` query is not indexed for a large backlog).

## 7. Applying it

Nothing was applied to a real database. The step, when the Owner approves it — Commerce only:

```
export COMMERCE_MIGRATION_DATABASE_URL=…commerce_migrator…/commerce     # the migration credential
python -m PE.commerce.scripts.db_migrate apply      # additive, idempotent; exit 0 = compliant
python -m PE.commerce.scripts.db_migrate status
```

Until then **Commerce refuses to start against the real `commerce` database** (readiness is fail-closed: the seven
tables are missing). Proven on disposable PostgreSQL, including the upgrade of a baseline database holding rows
(`test_the_m10_upgrade_is_additive_idempotent_and_leaves_a_baseline_database_untouched`). Weespas: no migration.
Twin: untouched (schema version 25 in the real database).

## 8. Reconciliation 2026-12-15 (second engineering pass on `e2b7e038`) — engineering record, not Owner acceptance

The header of this record says the work was "uncommitted, on `10b4fa9`": it was published as **`e2b7e038`**. The
work below is on the working tree after `e2b7e038`, **uncommitted**. Evidence: `~/.local/share/pe-evidence/
2026-12-15-m9-m10/wp-c10/` — **only** the files listed in `coordinator/r2-lead-evidence-index.md`; other `r2-*` files
there come from a separate session's isolated worktree and are not evidence for this tree.

### 8.1 Confirmed defects fixed

| Defect | Fix | Proving test (evidence) |
| --- | --- | --- |
| PostgreSQL admitted any in-scope Manager financial write (`pe_writer_insert`) and any delegation (`pe_manager_insert`) without an approved action; app and DB used different policy sources | One source: `owner_decisions` + view `commerce_financial_authority_in_force`, read by policies, guards (every writer) and the application (`fa.current`) — [financial-authority](financial-authority.md) | `test_financial_authority_postgres.py` 01–13, agreement matrix (`r2-c10-authority-postgres-final`) |
| `financial_authority.validate()` trusted any non-empty `approval_reference` | Authority only from a decision PostgreSQL verified under a `pe-project-owner` key (pe_auth); file setting retired (refuses start) | `test_an_owner_decision_needs_…_signature`, `test_revoking_the_owner_key_…` |
| A different permission name could be written on a record | Guard: permission must be the one its record type / method is written under | test 12 |
| Staff use stayed valid in the DB after the Manager's authority was withdrawn | Guard: action must be lendable under the authority in force at every statement | test 03, P1 after withdrawal |
| Manager revocation not tied to grant authority in the DB | Guard + policy | `test_the_database_holds_grants_and_revocations_to_their_rules` |
| New shop-order sales inherited the legacy 3 % commission | `commission_status='not_assessed'`, 0 deducted, no rail commission call; legacy flow unchanged | `test_a_shop_order_sale_does_not_inherit_the_unapproved_legacy_commission` |
| (found in review) With two Owner keys in force, a claimed `okid` could name the non-signing key | A decision is recorded only while exactly one Project-Owner key is in force | revocation test, two-key case |

### 8.2 Test evidence of this pass (this working tree only)

| Run | Engine / role | Count | Status |
| --- | --- | --- | --- |
| `r2-c10-authority-postgres-final` — new direct-SQL authority module + existing append-only module | disposable PostgreSQL 14.24, production role model, real `commerce_app` (not superuser, no BYPASSRLS), migrator | 43 / 43, 0 skipped | **PASS** |
| `r2-c10-financial-sqlite-try1` — records, delegation, permissions | SQLite | 22 / 22 | **PASS** |
| `r2-c10-suites-postgres` — records, delegation, permissions, refunds, outbox, eTIMS, WeeStock contract, memberships | PostgreSQL mode | 76 / 76, 0 skipped | **PASS** |
| `r2-c10-suites-sqlite-and-pins` — same + schema / privilege / tenant / governance isolation pins | SQLite + disposable PG | 313 passed, 6 failed (pins listing tables/triggers, missing `owner_decisions`) | FAIL → corrected |
| `r2-c10-pins-rerun` — the two pin modules after correction | disposable PG | 65 passed, 1 failed (pool-checkout timeout under host load ≈ 7; isolation invariants held) | FAIL (environmental) |
| `r2-c10-pool-leak-rerun` — that one test alone | disposable PG | 1 / 1 (2400 / 2400 transactions, 0 leaks) | **PASS** |
| `r2-integration-{sqlite,postgres,-2}` — Commerce dispatcher → real Weespas consumer (in-process transport) | SQLite; PostgreSQL with `commerce_sweeper` | 6 / 6 each | **PASS WITH LIMITATIONS** (in-process, not separate processes) |
| `r2-receipt-ui-*` — customer receipt screen | tsc; vitest (component, mocked) | 0 errors; 100 / 100 | PASS (mocked) |
| Browser journey for receipts | — | — | **BLOCKED**: no Owner key / authority can exist in the e2e stack, so no sale can be recorded |

Integrated-flow measurements (identical on both engines): 30 sales → 30 receipts, 30 events, 30 in-app
notifications; **151 injected transport failures** (+4 consumer-side), 185 attempts, 26 duplicate deliveries
answered `duplicate`; 0 events at the retry bound; terminal case: 3 events × 8 attempts → `failed`, 0
notifications; failed transaction → 0 records / receipts / events; 0 amounts, items, payment details or
"commission" in any preview; 0 real HTTP calls; 0 eTIMS calls; 0 statutory references.

### 8.3 Upgrade and runbook (Commerce; not applied anywhere real)

Order: back up and verify the backup (`pg_restore --list` succeeds; row counts recorded) → read-only preflight:
`SELECT count(*) FROM financial_records; SELECT count(*) FROM shop_receipts; SELECT to_regclass('owner_decisions');
SELECT kid, issuer, in_force FROM pe_auth.key_status('pe-db:commerce');` → code at this pass's commit →
`python -m PE.commerce.scripts.db_migrate apply` (migration credential) → `db_migrate status` (exit 0) → start the
service (`verify` readiness) → `python -m PE.commerce.scripts.owner_decision status` (expect: no decision, no key,
nothing in force). Expected after upgrade: `owner_decisions` exists and is empty; `ck_*_commission_status` present
(NOT VALID on an upgraded database); existing financial rows and hashes unchanged (proven:
`test_the_upgrade_from_the_first_m10_release_…`, two idempotent runs). **Stop immediately** if readiness reports any
finding, if any existing `row_hash` changes, or if a `pe-project-owner` key is present that the Owner did not
register. Recovery: restore the verified backup; the change is additive (new table, nullable columns, NOT VALID
CHECKs, replaced functions/policies) — no data rewrite to reverse.

### 8.4 Still open (NEEDS OWNER DECISION)

Owner signing key; Manager financial authority; OD-31 ([proposal](od-31-od-32-proposals.md)); OD-32 (idem);
OD-33 channels ([receipts-and-notifications](receipts-and-notifications.md)); OD-34 eTIMS (disabled); shop-order
commission; financial visibility; applying the Commerce upgrade to the real database.

## 9. 2026-12-16 — the three reproduced C10 defects corrected (baseline `00be017`; engineering record, not Owner acceptance)

Baseline: `00be017` ("Promote selected M9 M10 and Commerce C9 C10 implementation"), clean and equal to `origin/main`
at the start. The corrections below are on the working tree, **uncommitted**. Evidence:
`~/.local/share/pe-evidence/2026-12-16-c10-seed-m11/c10/` (a new directory — nothing of another session is in it).
All database tests: DISPOSABLE PostgreSQL 14.24 clusters started by `ci/lib.sh`, production role model, the real
application as `commerce_app` (not superuser, no BYPASSRLS) with database-verified principals; direct SQL as
`commerce_app` and as the migration credential. No standing database was touched.

| Defect | Correction | Where |
| --- | --- | --- |
| **1A** An Idempotency-Key replayed a previous financial operation when reused for another order, amount, currency, method or correction | Canonical request fingerprint (`pe-fin-idem/1`: operation, order, exact integer cents via `Decimal` — floats refused —, currency upper-cased and defaulted to the order's, method; for corrections the resolved original record, resolved amount, normalised direction and reason) stored in `idempotency_keys.request_fingerprint`; replay only on an equal fingerprint, else `409 idempotency-key-reused`; a financial key without a fingerprint (pre-upgrade row) is never assumed identical (`409 idempotency-key-unverifiable`). The key is now checked **under the order lock**, so a concurrent identical retry replays (previously it met `409 already-paid`) and a concurrent mismatched reuse is refused, also on the unique-violation path. Database: CHECK `ck_idempotency_financial_fingerprint` (every `fin-*` key carries a 64-hex fingerprint; NOT VALID on upgraded databases), trigger `trg_idempotency_keys_financial_guard` (a financial key's scope / key / resource / fingerprint / status cannot be re-pointed by any writer, the table owner included; registered in readiness). Optional `currency` on `PaymentIn` (must equal the order's). | `services/financial_records.py`, `services/operations.py`, `models/order.py`, `core/rls_financial.py`, `core/database.py`, `ops/db/privileges.py`, `schemas/finance.py`, `routers/finance.py` |
| **1B** A valid Manager `approval_required` financial write was refused by the database (approval consumed at `before_commit`; record flushed earlier) | `authorisation.consume_approvals_now`: flush the decision while the approval is approved and unused → mark the approval used and flush → insert the record → settlement, receipt, outbox → commit. One transaction; a rollback undoes the consumption. Guards unchanged. | `services/authorisation.py`, `services/financial_records.py` |
| **1C** The database accepted a settlement authored by another writer than its payment | `financial_records_guard`: a settlement's `actor_user_uuid`, `actor_role`, `permission`, `delegation_id` must equal the linked payment's — for every writer | `core/rls_financial.py` |

**Tests** (`commerce/tests/test_c10_defects_postgres.py`, new — 11 tests):

| Case | Result |
| --- | --- |
| 1A reuse with another order / amount / currency / method → 409; identical and equivalent spellings (currency named, lower-case) → replay | PASS |
| 1A refund (amount, reason), correction (target, direction, amount), adjustment (direction) reuse → 409; whitespace-equivalent reason → replay | PASS |
| 1A same key text, another actor / another shop → three independent operations | PASS |
| 1A 6 concurrent identical payments → 6 × 201, 1 performed + 5 replays, 1 payment, 1 receipt, 1 key row | PASS |
| 1A concurrent mismatched reuse (two orders; one order two methods) → one 201, one 409 | PASS |
| 1A direct SQL as `commerce_app`: fin key without / with malformed fingerprint refused (CHECK); no UPDATE reach; as table owner: re-pointing refused (trigger) | PASS |
| 1A upgraded database: a pre-fingerprint financial key → 409 unverifiable, nothing written | PASS |
| 1B approval-required Manager payment → 201; approval consumed once; 1 performed decision; failure in the receipt step → full rollback, approval unused; second use and use on another operation → 403 `approval-invalid` | PASS |
| 1B direct SQL without a consumed approval → refused (guard not weakened) | PASS |
| 1C settlement by another Manager / another role / another permission / another Staff delegation → refused (as `commerce_app` and as table owner); invalid role (CHECK) and missing actor refused; NOT NULL verified in the catalogue; the payment's own writer → accepted; no mismatched pair exists | PASS |
| Earlier protections spot-check (no authority → refused; append-only; Owner writes none) | PASS |

| Run | Scope | Count | Status |
| --- | --- | --- | --- |
| `r2-c10-defects` (earlier `-try1/2/3` failed on test assertions only, kept as history) | the 11 tests | 11 / 11, 0 skipped, 57 s | **PASS** |
| `r2-c10-final-pg-roles` | defects + authority + append-only + schema / privilege / tenant pins (disposable PG) + the 9 financial / receipt / membership suites (SQLite) | 280 / 280, 0 skipped, 531 s | **PASS** |
| `r2-c10-final-pg-mode` | the 9 financial / receipt / membership suites, PostgreSQL mode | 88 / 88, 0 skipped, 286 s | **PASS** |

Earlier regression runs `r2-c10-regression-pg-roles` / `-pg-mode` failed on (a) the upgrade test's baseline
simulation (it dropped the new guard function without its trigger — corrected: the baseline is now written first and
reduced to the previous release's shape, and the one intended baseline-table change — `idempotency_keys` gains the
nullable column and its trigger — is asserted explicitly; `r2-c10-upgrade-rerun5` PASS) and (b) a 500 from the
in-progress WP-C11 route `/discovery/compare/{shop_id}`, caught by the existing financial-leak test and fixed by that
workstream (not a C10 defect).

**Preserved:** Owner-signed authority and default deny; forced RLS; guards; append-only + hash chain; atomic payment /
settlement / receipt / outbox; receipt snapshot integrity; bounded retries and consumer dedup (delivery pipeline
unchanged — the 2026-12-15 fault-injection result is **historical**, not rerun); commission `not_assessed`; eTIMS
disabled; "NOT A TAX INVOICE". OD-31 limits remain off.

**Known residual (not a regression):** an *identical retry* of an approval-required payment after it succeeded
returns `403 approval-invalid` (the approval is single-use and is checked before the idempotent replay) instead of
the replay. Safe (nothing is written twice); a client must treat the first 201 as final.

**Upgrade runbook additions** (Commerce, not applied anywhere real): the same `db_migrate apply` path adds the
nullable `idempotency_keys.request_fingerprint`, the NOT VALID CHECK and the trigger. Preflight:
`SELECT count(*) FROM idempotency_keys WHERE scope LIKE 'fin-%';` — those rows stay without fingerprint and become
non-replayable (a retried financial request with such a key answers 409; a new key is needed). Stop if readiness
reports the trigger missing after the upgrade.

## 10. 2026-12-16 (round 3, baseline `8199009`) — running-services receipt verification (engineering record, not Owner acceptance)

The criterion left open by §8 — the dispatcher and the Weespas consumer tested only in-process — is now executed with
**separate running processes**. Work uncommitted on `8199009`. Evidence: `~/.local/share/pe-evidence/2026-12-16-r3/c10/`.

Stack (`ci/test-receipt-cross-service.sh`, module `commerce/tests/test_receipt_cross_service_processes.py`, fault
proxy `commerce/tests/receipt_cross_service_proxy.py`): disposable PostgreSQL with the production Commerce role
model; Commerce API (uvicorn) as `commerce_app`, schema `verify`; **two** dispatcher processes
(`python -m PE.commerce.services.receipt_outbox`) as `commerce_sweeper`; a loopback fault proxy between dispatchers and
Weespas; the Weespas API (uvicorn, `APP_ENV=test`, receipt external channels off) + Redis; real Weespas sign-ups
(NDC 199 test numbers, codes from the test outbox). Run inside a **loopback-only network namespace** (`unshare -rn`;
interfaces `["lo"]`, external probe errno 101). The financial authority is the existing test-only synthetic Owner
decision in that disposable database; default deny was observed first (403).

| Item | Result | Evidence |
|---|---|---|
| Running-services receipt verification | **PASS** — 5/5, 0 skipped, exit 0, 237.9 s (earlier identical run `xs-netns`: 5/5) | `xs-netns-2.{meta,runner.log}`, `xs-netns-2/` |
| ≥ 100 injected failures, exactly one receipt and one notification per sale | 118 injected failures over 40 sales (reset 11, hang 7, 503 19, garbage-before 13, lost 15, 502-after 10, garbage-after 13, truncated-after 24, refused 6), all recovered within ≤ 6 of 8 attempts; 48 sales → 48 receipts, 48 outbox events, 47 notifications (1 deliberate terminal failure → 0), never > 1 per sale; 38 duplicate deliveries absorbed | `xs-netns-2/receipt-cross-service.json` |
| Per-channel status, idempotency, terminal behaviour | 197 attempts recorded (in_app delivered 9 / duplicate 38; transport failed 150; push/sms/whatsapp disabled 9 / not_attempted 38 each); 25 proxied + 8 concurrent direct replays all `duplicate`; wrong secret 401; undeliverable event `failed` after 8, never retried (0 attempts in 6 s after); `--status` → `{"pending":0,"delivered":47,"failed":1}`; receipt still readable by the customer | same |
| Recovery from process failure | both dispatchers SIGKILLed with 6 sales committed, Weespas stopped (Commerce fails closed 503 while its session authority is down) → after restarts 6/6 delivered once | same |
| Previews / eTIMS / external messages | preview "Your receipt from <shop>" only — no amount, item, payment method or hash in any proxied body or inbox item (41 inbox notices read over HTTP); 0 eTIMS calls, 0 statutory references; 0 external messages | same |
| C10 suites (13 files incl. the defect tests, a new deterministic unique-violation test `test_c10_regression_postgres.py` and the cross-service module) | **PASS** — 110/110 SQLite mode, 110/110 PostgreSQL mode, 0 skipped | `c10-suite-{sqlite,postgres}.*` |
| In-process integration (`test_receipt_integration_weespas`) | **PASS** — 6/6 SQLite, 6/6 PostgreSQL | `receipt-integration-inprocess-*` |

Not verified: Weespas ran as the disposable superuser (not its production role split); Commerce `COMMERCE_ENV=
development`; production TLS database links; real providers (none exist; channels disabled); the receipt flow was
driven over HTTP, not through the browser. No app code changed; no defect found. Default deny, append-only, hash
chain, fingerprint-bound idempotency (pe-fin-idem/1), approval ordering (`consume_approvals_now`), commission
`not_assessed`, eTIMS disabled and "NOT A TAX INVOICE" are unchanged.
