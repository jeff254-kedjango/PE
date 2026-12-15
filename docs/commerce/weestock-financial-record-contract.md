# The WeeStock contract — `pe-commerce-financial-record/1`

> **2026-12-15. Engineering document (M10 / WP-C10, plan 15 §8 item 5, §13.2 IC-5, F-30, AC-C10-6) — not an
> acceptance by the Project Owner.** It defines what WeeStock may consume of Commerce's financial records. Its
> machine-readable form is `commerce/core/financial_contract.py`; `commerce/tests/test_weesstock_contract.py`
> holds both to each other and to WeeStock's readers.
>
> **One part of this contract is NOT decided: the "protected" set (§4) is an engineering proposal — option (b) of
> OD-32 — awaiting the Owner.** No separate WeeStock schema or document defines WeeStock's protected fields
> (owner-decision register, OD-32 item 2), and none is invented here.

Contract id: **`pe-commerce-financial-record/1`**
Fingerprint of version 1 (SHA-256 over the version and every field set of this document, as
`financial_contract.fingerprint()` computes it):
`5f01fa53298558f832a8e5fb52ac1c89c3fd024eb1ce6dd5f5de7bcc69b66235`

## 1. What "WeeStock" is in this repository

"WeeStock" ("WeesStock" in the code) is a Commerce **discovery / analytics surface** — `commerce/routers/weesstock.py`
("Nothing here transacts"), `commerce/services/credit_score.py`, `commerce/services/weesstock_market.py`. It shows a
seller its own credit profile and shows signed-in people the market entries of sellers who **consented**
(`sellers.weesstock_listed`, default off). It has no schema of its own and writes no financial record. Those three
modules are the contract's **consumers** (`financial_contract.READERS`).

## 2. Who produces, who consumes, and through which access

| | |
|---|---|
| Producer | Commerce — the financial source records stay authoritative (OD-32 item 1) |
| Consumer | WeeStock's readers (§1), and nothing else |
| Access | the existing purpose role **`commerce_weesstock`** (read-only; its own database credential, `COMMERCE_WEESSTOCK_DATABASE_URL`; never the runtime credential — `commerce/core/tenancy.py`). Its row policies open the `orders`, `receipts` and `listing_inquiries` rows of **consenting sellers only**; every cross-shop read records its purpose (`service_purpose_records`) |
| A seller's own profile | read on the request's own session, as the seller (`records.credit_profile.read`) — the same fields |

## 3. Source records and fields that MAY be consumed (version 1)

Exactly what the readers read today — the contract was written **from the readers**, and a test fails if a reader
touches another financial field, or if the contract lists a field no reader reads.

| Source record | Field | Used for |
|---|---|---|
| `receipts` (the receipt of a settled single-listing order) | `receipts.id` | counting settled sales |
| | `receipts.seller_id` | the seller whose profile it is |
| | `receipts.issued_at` | the 90-day window, the 30-day slice, the weekly series |
| | `receipts.net_to_seller_cents` | verified revenue (integer cents) |
| | `receipts.currency` | the profile's currency |
| `orders` (single-listing orders) | `orders.id` | counting |
| | `orders.seller_id` | the seller |
| | `orders.status` | settled vs failed (fulfilment rate) |
| | `orders.created_at` | the window |
| | `orders.buyer_uuid` | **aggregate only** — distinct and repeat buyers are *counted*; the value is never returned |

Outside this contract (not financial records), read by the same readers and unchanged: `reviews` (rating),
`listing_inquiries` (a count), `sellers`, `shops` (the published identity of a consenting seller).

**Not consumable in version 1:** the M10 records — `financial_records`, `shop_receipts` — and `order_events`. The
sales of **shop orders** (baskets, M9 / M10) therefore do **not** enter a credit profile or a market entry in version
1: adding them changes published figures of consenting sellers, which is a product decision and a new contract
version (§6), not a side effect of M10. `commerce_weesstock` has **no policy** on any M10 table — it reaches no row
of them (proven on PostgreSQL: `test_financial_records_append_only_postgres.py`).

## 4. Immutable / protected records — **engineering proposal, option (b) of OD-32, awaiting the Owner**

Proposed: WeeStock treats as protected, and Commerce guarantees immutable, **every field** of

| Record | What guarantees it today |
|---|---|
| `receipts` | append-only by grant since M7 (`ops/db/privileges.py` COMMERCE.append_only): no runtime or purpose role may UPDATE / DELETE / TRUNCATE; hashed (`receipt_hash`) and bound to the order's event chain |
| `order_events` | append-only by grant; hash-chained |
| `financial_records` | append-only by grant **and by trigger** (the owner of the tables is refused too); hash-chained, each row verified by the database when it is inserted |
| `shop_receipts` | append-only by grant and by trigger; hashed and bound to the financial chain |

This is the register's option (b) — "receipts, order events and every correction record, all fields". It is in the
contract so that the Owner can confirm or replace it; it is **not** a statement of what WeeStock requires. If the
Owner points to an authoritative WeeStock definition (option (a)), §4 is replaced by it and the version changes.
Not covered by the proposal, stated so that it is not assumed: `receipts` and `order_events` have **no** append-only
trigger (grants only — unchanged by M10, "receipts and order events stay append-only (as now)").

## 5. How refunds and corrections appear

Never as a change of a published record. A refund, reversal, correction, chargeback or adjustment is a **new**
`financial_records` row (`record_type` ∈ `refund`, `reversal`, `correction`, `chargeback`, `adjustment`) that names the
record it corrects (`original_record_id`) and the payment it belongs to (`payment_record_id`), with a signed
`effect_cents`; the order's net is the sum of the effects (original − refunds …). The receipt of the sale is not
rewritten.

Consequence for version 1, stated plainly: corrections exist for **shop orders** only, and version 1 consumes no
shop-order record — so no correction reaches a WeeStock figure today, and none needs to (a single-listing order has
no refund flow). A version that consumes shop-order sales **must** consume their corrections with them (net, not
gross); that rule is recorded here so that it is not rediscovered.

## 6. How versions evolve

- A version is a **frozen** set: the consumable fields, the aggregate-only fields, the protected set, the correction
  types, the never-exposed set and the access role. `financial_contract.fingerprint()` covers all of them.
- **Any** change of any of those sets is a **new version** (`pe-commerce-financial-record/2`, …): the module's
  `VERSION`, a new pin in the test (`PINS`), and this document. The pins of earlier versions are kept — they are the
  contract's history. A changed field set under an unchanged version fails
  `test_ac_c10_6_a_contract_change_without_a_version_change_fails`.
- A reader is changed **after** the contract, never before: `test_ac_c10_6_weestock_readers_consume_only_contract_listed_fields`
  fails for a reader that reads an unlisted financial field or imports an M10 model.
- Additive, non-financial reads (a published shop field) are outside the contract and do not version it.

## 7. What must never be exposed (any version)

| Record | Never exposed |
|---|---|
| `financial_records` | `actor_user_uuid`, `reason`, `delegation_id`, `permission`, `correlation_id` (who at the shop did what, why, and under whose authority) |
| `financial_delegations`, `financial_delegation_revocations` | everything |
| `receipt_outbox`, `receipt_delivery_attempts` | everything (who was notified, and how) |
| `shop_receipts` | `buyer_uuid`, `issued_by`, `lines` (what a customer bought) |
| `receipts` | `buyer_uuid` |

and, as today: nothing of a seller who has not consented (`weesstock_listed` false and unknown are both 404).
Whether the figures of a **listed** seller stay visible to every signed-in person is OD-25 / PRIV-SHOP-04 — open,
and not changed by this contract.

## 8. What this contract does not do

It adds no route, changes no WeeStock figure and grants no new access. It does not restrict the `commerce_weesstock`
role by **column** (PostgreSQL column grants are not part of the role model; the role reads whole rows of the three
tables its policies open) — the field restriction is enforced on the readers' code, by test. A database-level column
restriction is possible (a view per contract version) and is listed in the acceptance record as an option for the
Owner with OD-32.
