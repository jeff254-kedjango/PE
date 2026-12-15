# Orders to money (M10 / WP-C10) — design and HTTP contract

> **2026-12-15. Engineering document — not an acceptance by the Project Owner; uncommitted, on `10b4fa9` (`main`).**
> Work package: plan 15 §8 (F-26 … F-39, AC-C10-1 … AC-C10-7). Backend and database only. What was tested and what
> waits for the Owner: [wp-c10-acceptance-record.md](wp-c10-acceptance-record.md). The WeeStock contract:
> [weestock-financial-record-contract.md](weestock-financial-record-contract.md).
>
> **Four Owner decisions are open and none was taken here: OD-31 (delegation limits), OD-32 (WeeStock protected
> fields), OD-33 (receipt channels), OD-34 (eTIMS).** For each, the "proceeds meanwhile" of the register is what is
> built, plus the mechanism, switched off. **In production nobody can record a payment yet:** which financial writes
> a Manager holds is not established, so the outcome in force is deny (§3).
>
> **No live money, no provider.** The payment rail is the inert stub it was (`COMMERCE_PAYMENT_RAIL=stub`); push,
> SMS and WhatsApp are disabled and no client for them exists; there is no eTIMS connection. Every test uses cash,
> a fake rail and fake providers on synthetic fixtures.

## 1. Conventions

As in [shop-operations.md](shop-operations.md) §1: base `/api/v1`; a Weespas-minted Commerce token; errors are
`{"detail": {"code": "<word>", …}}`; money is integer cents; `shop_id` is one shop location of a `business_id`;
every `*_user_uuid` is a Weespas subject. Every financial **write** needs an `Idempotency-Key` header (a retry with
the same key returns the first record and writes nothing) and accepts `X-Correlation-Id` (the server makes one
otherwise); every record of one action carries the same correlation id, and so does the action's attribution row
(`permission_decisions`).

## 2. The model in one page

An M9 **shop order** (`shop_orders`) is a fulfilment aggregate — it is not money and M10 adds **no column** to it.

| Table (`commerce/models/finance.py`) | What it is | Changes |
|---|---|---|
| `financial_records` | every financial fact of a shop order: `payment`, `settlement`, `refund`, `reversal`, `correction`, `chargeback`, `adjustment` — one row each, hash-chained per order | append-only |
| `financial_delegations` | a Manager's grant of exact payment actions to one Staff member, in one shop, for a window, with a reason | append-only |
| `financial_delegation_revocations` | the one revocation of a grant: who, when, why | append-only |
| `shop_receipts` | the receipt of a completed shop-order sale: one per order, a frozen snapshot, hashed, bound to the chain | append-only |
| `receipt_outbox` | the transactional outbox: one `commerce.receipt.issued` event per receipt | append-only |
| `receipt_delivery_attempts` | one row per delivery attempt and channel: status, failure code | append-only |
| `receipt_statutory_references` | a statutory invoice reference linked to a receipt (empty; no runtime role may write it) | append-only |

**Two state machines, kept apart.** `shop_orders.fulfilment_status` says where the goods are. The **financial
state** says where the money is: it is the `state_after` of the last row of the order's chain (no row: `none`) —
derived, never stored on the order. An order can be collected and unpaid, or paid and not yet accepted; paying moves
no fulfilment state and a fulfilment move writes no record.

```
none ──payment──▶ paid ──settlement──▶ settled ──refund / chargeback / adjustment / correction──▶ partially_refunded
                                          │                                                            │
                                          │ reversal (the whole, untouched payment)                    ▼
                                          ▼                                                         refunded
                                       reversed
```

The M9 order payload (`ShopOrderOut.financial_state`) still says `"none"` — it is a constant of
`services/shop_orders.py`, which this package does not own. **The financial state is read from the routes of §5.**
Replacing the constant by `financial_records.state_of(...)` is a one-line follow-up for the owner of that file.

**The legacy flow is unchanged**: a single-listing order still settles through `services/settlement.py` (stub rail,
3 % commission, one receipt). Two additive things touch it: its receipt payload carries the NOT A TAX INVOICE fields
(§8), and its receipt gets an outbox event in the settlement's own transaction (§7). The locked trade decisions
stand: no wallet, zero float, the 3 % settlement model.

**Classification.** Financial records and delegation grants are **confidential** (plan 15 §8 item 7; the privacy
policy's "confidential financial information"). The class is recorded on each row (`classification`, fixed by a
CHECK) and for all seven tables in `core/rls_financial.py` `CLASSIFICATION`. Document 06 §2 has no class letter for
a shop's financial records (its C0 … C5 are the twin's): none was invented, and the coordinator is told.

## 3. Who may write — the policy in force, and the engine

Established (plan 15 §2.2, §8, §14.3; register OD-30 note of 2026-12-04, OD-31 item 1) and **fixed in code**:

| | Financial write | Financial read |
|---|---|---|
| **Owner** | **never** — read-only on finances; refused by the engine, by the insert policy and by a trigger | all of the business's records, receipts, delegations |
| **Manager** | only what an **Owner-approved financial authority** names — **none is approved: denied** | none (`financial_read` is the Owner's, WP-C8, unchanged) — except the shop's delegations, when it may grant |
| **Staff** | never by role or duty profile; **only under a delegation in force** for exactly that action | its own delegations and their uses (`/me`) |

What is **not** established is *which* financial writes a Manager holds ("permitted finance", plan 15 F-09). So the
outcome in force is **deny**: no financial authority is configured, no Manager can record a payment or grant a
delegation, therefore nobody can. The engine was proven under **test-only** authorities (never policy). An approved
authority is a JSON document (`COMMERCE_FINANCIAL_AUTHORITY_FILE`, `core/financial_authority.py`):

```json
{"approval_reference": "<where the Owner approved it>",
 "manager":   {"payments.cash.record": "allowed", "staff.delegation.grant": "allowed"},
 "delegable": ["payments.cash.record"]}
```

It may name Manager outcomes of the eight keys a Manager can hold and which payment actions a Manager may lend; it
cannot give the Owner or Staff anything, cannot make a delegation key lendable, and a document marked a proposal or
naming no approval refuses the start.

**The FINANCIAL binding.** A financial route declares `@declare(<key>, binding=FINANCIAL, scope=shop)` and depends
on `financially_authorised` (`core/financial_context.py`). The general engine (`authorised`) denies a financial
write to every role and can never be its gate (`declare` refuses the combination; tests). For each request the
financial engine resolves the caller in the path's shop exactly as the general one (the uniform 404 for anybody
else), decides as in the table — a Staff member's delegation is **looked up on every request** — and hands the
outcome to the existing `authorisation.authorise`, so the attribution row commits with the action, a refusal is
recorded, and `approval_required` uses the existing in-app approval.

Permission keys (catalogue `core/permissions.py`):

| Key | Kind | State |
|---|---|---|
| `payments.cash.record`, `payments.payment.take`, `payments.refund.issue`, `payments.reversal.issue` | financial_write | planned → **in use** |
| `payments.correction.record`, `payments.adjustment.record`, `payments.chargeback.record` | financial_write | **added** (plan §8 item 5 names the five correction kinds; a grant lends "exact actions") |
| `staff.delegation.grant` | financial_write | planned → **in use** |
| `staff.delegation.revoke` (governance), `staff.delegation.read` (financial_read) | | **added**; their outcome on a FINANCIAL-bound route is the financial engine's |
| `records.statement.read` | financial_read | planned → **in use** |
| `payments.settlement.manage`, `records.invoice.issue`, `records.report.read` | | still planned: no route (settlement is automatic; invoices wait for OD-34; reports are not in §8) |

## 4. Financial writes — `POST /shops/{shop_id}/shop-orders/{shop_order_id}/…`

All return **201** `FinancialWriteOut`: `{record, settlement|null, receipt|null, financial, replayed}`. There is
**no route that updates or deletes** a financial record, a receipt or a delegation.

| Route | Permission | Body | Effect |
|---|---|---|---|
| `…/payments/cash` | `payments.cash.record` | `{amount_cents}` | the cash the shop received — **must equal the order's total**. Completes the sale |
| `…/payments/rail` | `payments.payment.take` | `{amount_cents}` | the same through the payment rail seam (the inert stub: no money moves) |
| `…/refunds` | `payments.refund.issue` | `{amount_cents, reason}` | a refund of (part of) the payment, ≤ the current net |
| `…/reversals` | `payments.reversal.issue` | `{reason}` | reverses the whole payment — only while nothing was taken back |
| `…/corrections` | `payments.correction.record` | `{original_record_id, amount_cents ≥ 0, direction, reason}` | corrects **any** record of the chain; 0 records a fact and moves nothing |
| `…/adjustments` | `payments.adjustment.record` | `{amount_cents, direction, reason[, original_record_id]}` | moves the net up or down within `0 … payment` |
| `…/chargebacks` | `payments.chargeback.record` | `{amount_cents, reason}` | a chargeback of a **rail** payment |

**A payment completes the sale, in one transaction:** the `payment` record (`none → paid`), the `settlement` record
(`paid → settled`: gross, `commission_cents = gross × commission_bps // 10 000`, `net_to_shop_cents`), the receipt
(§6) and its outbox event (§7), the attribution row and the idempotency row. All commit, or none does. Recording a
payment moves no money: for `cash` nothing is called; for `rail` the stub's `record_obligation` and
`collect_commission` are called as the legacy settlement calls them, and a failure writes nothing (502
`rail-failed`).

**A correction is a new linked record.** It names the record it corrects (`original_record_id`) and the payment
(`payment_record_id`), and carries actor and role, business and shop, time, amount, currency, reason (mandatory),
order, correlation id, the permission used and — for a Staff member — the delegation. `effect_cents` is signed, and
at every row `net = paid − refunded − reversed − charged back ± adjustments = SUM(effect_cents)`, `0 ≤ net ≤ paid`.
A correction records the fact; it moves no money (the rail seam has no refund call and none was invented).

`RecordOut`: `id, shop_order_id, shop_id, business_id, seq, record_type, method, original_record_id,
payment_record_id, amount_cents, effect_cents, currency, commission_cents, net_to_shop_cents, rail_ref, reason,
actor_user_uuid, actor_role, permission, delegation_id, correlation_id, state_before, state_after, classification,
prev_hash, row_hash, created_at`.

Errors: 403 `permission-denied` (role) · 403 `delegation-required | delegation-not-started | delegation-expired |
delegation-revoked | delegation-granter-ended | delegation-wider-than-authority | delegation-limit-exceeded` (a Staff
member) · 403 `approval-required` (+ `approval_id`) · 404 `not-found` (not a member of this shop) · 404
`order-not-found` / `original-not-found` · 409 `already-paid`, `not-paid`, `order-cancelled`, `order-changed`,
`exceeds-net`, `exceeds-payment`, `reversal-needs-untouched-payment`, `already-reversed`, `reversed`,
`chargeback-needs-rail-payment` · 422 `amount-mismatch`, `amount-invalid`, `reason-required`,
`idempotency-key-required`, `correlation-id-invalid` · 502 `rail-failed`.

## 5. Financial reads

| Route | Permission | Returns |
|---|---|---|
| `GET /shops/{shop_id}/shop-orders/{shop_order_id}/financial` | `records.statement.read` | the financial state, the totals (`reconciles`), `chain_verified`, every record |
| `GET /shops/{shop_id}/financial-records?record_type=&limit=&cursor=` | `records.statement.read` | the shop's records, newest first |
| `GET /shops/{shop_id}/shop-receipts[/{receipt_id}]` | `records.receipt.read` | the shop's receipts, with commission, net and the delivery record |
| `GET /shops/{shop_id}/financial-authority` | `staff.membership.read_own` | what the **caller** may do with money here now: each financial permission's outcome, the reason when denied, its delegations |
| `GET /me/shop-orders/{shop_order_id}/financial` | self (the buyer) | `financial_state, paid_cents, returned_cents, net_cents`, records as `{record_type, amount_cents, currency, at}` |

A customer never receives who at the shop acted, why, under which delegation, the correlation id, hashes of the
chain rows, or the shop's commission (response models `MyFinancialOut`, `MyShopReceiptOut`).

## 6. Delegation (F-31, F-32, PRIV-SHOP-05)

| Route | Permission | |
|---|---|---|
| `POST /shops/{shop_id}/financial-delegations` | `staff.delegation.grant` | `{staff_user_uuid, actions[], expires_at[, starts_at], reason[, limits]}` → 201 `DelegationOut` |
| `POST /shops/{shop_id}/financial-delegations/{delegation_id}/revoke` | `staff.delegation.revoke` | `{reason}` — the Owner, or a Manager who may grant |
| `GET /shops/{shop_id}/financial-delegations[?state=]`, `…/{delegation_id}` | `staff.delegation.read` | the shop's grants; one grant **with every use** |
| `GET /me/financial-delegations` | self | the grants the caller received, with its own uses |

A grant names the granting Manager and the membership it acted under, the Staff recipient and that membership, the
business and the shop, the **exact** actions, the start and the expiry, and the reason. It is never edited: it ends
by its expiry or by one revocation row (who, when, why). **Every use is the financial record it produced**
(`financial_records.delegation_id`; `uses`). States: `scheduled`, `active`, `expired`, `revoked`.

Rules — each checked by the server on every use **and by the database on every insert** (§9):

- only a **Manager** grants: never the Owner (no financial write to lend), never Staff — a delegate cannot grant, and
  a delegation key cannot be an action of a grant (**no onward delegation**, 403 `onward-delegation-refused`);
- **never wider than the granting Manager's own authority**: each action must be one the Manager holds outright and
  may lend — when granted (403 `delegation-wider-than-authority`) and again at each use; the shop is one its
  membership covers (404 otherwise); the window does not outlast its membership;
- the recipient is a **Staff** member whose membership in force covers the shop (422 `recipient-not-staff`);
- **refused after expiry or revocation inside a live session**: nothing about a grant is in the token, the session
  or a setting; the same token keeps working for everything else;
- a grant of a Manager whose membership has since ended lends nothing (`delegation-granter-ended`) — the safe
  reading of the open detail "what happens to the grants of a removed Manager" (register: recommendation (b)).

**OD-31 — caps, transaction limits, shifts, extra approvals: built, OFF, without values.**
`FINANCIAL_DELEGATION_LIMITS_ENABLED=false`: a grant that carries `limits` is refused (422 `limits-not-enabled`), so
no grant has any, and no value is configured anywhere. Switched on (tests only), a Manager may bound its own grant:
`max_amount_cents_per_use`, `max_uses`, `max_total_cents`, `shift {weekdays, from, to}` (the shop's timezone),
`requires_approval` (the existing approval engine). Platform-wide ceilings (option (c)) are not built.

## 7. Receipts and notifications (F-33 … F-38)

| Route | |
|---|---|
| `GET /me/shop-receipts`, `GET /me/shop-receipts/{receipt_id}` | the caller's receipts (`MyShopReceiptOut`) |
| `GET /me/shop-receipts/{receipt_id}/text` | the receipt as plain text |
| `GET /me/shop-orders/{shop_order_id}/receipt` | the receipt of the caller's order |

The **receipt** is issued by the payment's transaction — never by a client: one per order (unique), a snapshot of
shop, lines and money split, `chain_tip_hash` = the settlement record's hash, `receipt_hash` over its content. A
refund does not change it; its read model shows `financial_state` and `returned_cents` beside the unchanged receipt.

**The outbox is transactional.** `receipt_outbox` gets one event per receipt, in the transaction that writes the
receipt (for a legacy order: the settlement transaction). The event id is `<kind>:<receipt id>` — a receipt cannot
have two. It carries: recipient, receipt, the shop's name, when, an in-app link. **Not** the amount, the items or
the payment.

**Delivery** (`services/receipt_outbox.py`; a standalone process like the expiry sweeper:
`python -m PE.commerce.services.receipt_outbox [--once | --status]`): each undelivered event is POSTed to Weespas —
`POST /internal/commerce/receipt-issued`, `X-Service-Secret` = Commerce's own service secret
(`WEESPAS_INTROSPECTION_SECRET` here, `COMMERCE_INTROSPECTION_SECRET` in Weespas), not routed from the internet.
Weespas (`weespas/routers/internal_commerce.py`, `weespas/services/receipt_channels.py`) files **one** inbox
notification per event id — the notification's primary key is derived from it, so a repeated or racing delivery is
answered `duplicate` — and answers with the status of **every** channel. Commerce appends one
`receipt_delivery_attempts` row per channel per attempt (`delivered | duplicate | failed | disabled | no_consent |
not_attempted`, with a failure code); an attempt that reached nobody is a `transport` row. Delivery state is derived:
`delivered` (in-app delivered or duplicate), `pending`, `failed` (attempts exhausted; kept, never deleted).

At-least-once + an idempotent consumer = exactly one notification. No delivery depends on a browser session or a
staff action. The dispatcher is a cross-shop job on the existing background credential (purpose `sweeper` →
`commerce_sweeper`), which gains exactly: read the outbox, read and append attempts; it records its purpose.

**Channels (OD-33 — open).** In force: **in-app always; FCM push, SMS and WhatsApp Business off**
(`RECEIPT_CHANNEL_*_ENABLED=false`). Behind one interface (`ChannelAdapter`), each external channel also needs the
customer's **recorded** consent — push reads `users.notify_push`; **no receipt consent is recorded for SMS or
WhatsApp**, so they answer `no_consent` for everybody — and a provider, of which **none is wired**. Precedence is
not invented: several enabled channels and no `RECEIPT_CHANNEL_MODE` → none is attempted; `first_success` (option
(a)) and `all` (option (b)) both exist and neither is in force. Retry bound and backoff (8 attempts; 30 s doubling
to 1 h) are engineering defaults for the in-app channel only.

**Previews.** Every template (`TEMPLATES`, four channels) interpolates the shop's name and nothing else; the
consumer refuses an event with any other field. No preview carries an amount, an item or a payment detail.

## 8. NOT A TAX INVOICE, and the eTIMS path (F-39, OD-34 — open)

Every receipt representation — `ShopReceiptOut`, `MyShopReceiptOut`, the legacy `ReceiptOut`, the rendered text
(first and last line) — carries `tax_notice: "NOT A TAX INVOICE"`, `tax_invoice: false`,
`document_type: "customer_receipt"` and `statutory_invoice` (null). `services/etims.py` is an **interface**
(`StatutoryInvoiceAdapter`, `on_receipt_issued`, a transport seam) with one implementation, `DisabledAdapter`.
`ETIMS_ENABLED=false` is the only configuration; `true` refuses the start. No legal or tax rule, no KRA field, no
URL, no credential exists. `receipt_statutory_references` is where a reference would be linked to a receipt; no
runtime role may write it. `weespas-frontend` renders no receipt today (no receipt view exists), so there was
nothing to label there.

## 9. The database (PostgreSQL; `commerce/core/rls_financial.py`)

- **Append-only, twice.** Grants: all seven tables are in `COMMERCE.append_only` — no runtime or purpose role
  (`commerce_app` included) holds UPDATE / DELETE / TRUNCATE. Triggers: `trg_<table>_append_only`
  (`commerce_append_only()`, BEFORE UPDATE OR DELETE OR TRUNCATE) refuses **every** role, the owner of the tables
  too. Changing history needs the migration credential *and* disabling a trigger that start-up checks for.
- **Row-level security**, ENABLED and FORCED, keyed by the database-verified principal: see the module's table.
  `commerce_weesstock` and every purpose role but the dispatcher reach no row.
- **Guards** (plain plpgsql, caller's rights — no SECURITY DEFINER function): `financial_records_guard` (the order
  is the shop's; the chain continues — `seq`, `prev_hash`, `state_before`; **`row_hash` is recomputed by the
  database**; one payment, equal to the order's total; a correction names a record of the same order; the net stays
  in `0 … payment`; the actor is the verified person; **never the Owner**; a Staff member's record names a delegation
  in force for that person, shop and action **at this statement**), `financial_delegations_guard`,
  `financial_delegation_revocations_guard`, `shop_receipts_guard`.
- **`commerce_financial_delegations_in_force`** — an owner-owned security-barrier view (the pattern of
  `commerce_manager_scopes`): the verified principal's delegations usable now, including that the **granting
  Manager's** membership is still in force, which the Staff member's own policies do not show it.
- All of it is registered (`COMMERCE.append_only`, `COMMERCE.guards`, `COMMERCE_ROW_SECURITY`), so the audit and the
  start-up readiness check cover it: a database without one of them is refused.

SQLite (development, first test pass) has no row-level security and no triggers for these tables: the services'
own predicates and checks are the only layer there, and SQLite results are never evidence for PostgreSQL.

## 10. Install / upgrade

M10 adds seven tables, one view, four functions, eleven triggers and their policies — **nothing existing is
altered** (no column, no index, no row). The path is the project's own, additive and idempotent:

```
# the migration credential, never the runtime one (ops/README.md)
export COMMERCE_MIGRATION_DATABASE_URL=postgresql+psycopg2://commerce_migrator:…@…/commerce
python -m PE.commerce.scripts.db_migrate apply     # create_tables + grants + audit; exit 0 = compliant
python -m PE.commerce.scripts.db_migrate status
```

No new database role and no superuser step (`provision`) is needed. **Until it is applied the service refuses to
start against that database** (`DATABASE_SCHEMA_STARTUP=verify`: "missing table financial_records …") — fail closed.
**The real `commerce` database was not touched**: applying the upgrade is the Owner's approval to give.

Weespas needs **no schema change** and no migration (the inbox table is used as it is). To deliver notifications
the Weespas service must run this release (the consumer route) and the dispatcher process must be started; neither
was started here.

## 11. Configuration added

Commerce (`core/config.py`): `COMMERCE_FINANCIAL_AUTHORITY_FILE` (empty: default deny),
`FINANCIAL_DELEGATION_LIMITS_ENABLED` (false), `RECEIPT_OUTBOX_ENABLED`, `RECEIPT_OUTBOX_INTERVAL_SECONDS`,
`RECEIPT_OUTBOX_BATCH`, `RECEIPT_OUTBOX_MAX_ATTEMPTS` (8), `RECEIPT_OUTBOX_BACKOFF_SECONDS` (30),
`RECEIPT_OUTBOX_BACKOFF_MAX_SECONDS` (3600), `RECEIPT_EVENTS_TIMEOUT_S`, `ETIMS_ENABLED` (false; true is refused).
Weespas (`services/receipt_channels.py`): `RECEIPT_CHANNEL_PUSH_ENABLED`, `_SMS_ENABLED`, `_WHATSAPP_ENABLED` (all
false), `RECEIPT_CHANNEL_MODE` (empty), `RECEIPT_CHANNEL_ORDER`. No secret was added: the service-to-service call
reuses Commerce's existing credential.
