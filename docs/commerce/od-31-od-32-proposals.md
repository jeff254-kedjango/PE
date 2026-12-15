# OD-31 and OD-32 — engineering proposals for the Project Owner (2026-12-15)

> **PROPOSALS ONLY — NEEDS OWNER DECISION.** Nothing here is activated. OD-31 limits stay OFF
> (`FINANCIAL_DELEGATION_LIMITS_ENABLED=false`, a grant carrying a limit is refused); the WeeStock contract stays
> `pe-commerce-financial-record/1` exactly as published at `e2b7e038`. No KES value is proposed: amounts are the
> Owner's. Durations below are engineering recommendations, not policy.

## OD-31 — financial delegation limits

### What every delegation is already bound to (in force, both layers)

| Binding | Application | PostgreSQL |
| --- | --- | --- |
| One named Staff member (`staff_user_uuid` + `staff_membership_id`, membership in force) | `services/financial_delegation.py grant` | `financial_delegations_guard`, view `commerce_financial_delegations_in_force` |
| One shop of one business | idem | idem + policy `pe_manager_insert` |
| Exact actions, `payments.*` only, each held and lendable under the Owner decision in force | idem (`fa.delegable`) | guard + policy (`commerce_financial_authority_in_force`, 2026-12-15) |
| A window `starts_at`–`expires_at` that cannot outlast the Manager's own membership | idem | guard (`m.ends_at >= NEW.expires_at`) |
| Immediate revocation (Owner; a Manager who may grant) | `revoke` | `financial_delegation_revocations_guard`; the next statement is refused |
| Expiry | every request | every statement (`statement_timestamp()`) |
| Manager loses membership | `delegation-granter-ended` | view joins the granter membership |
| Manager loses authority (decision withdrawn / narrowed, Owner key revoked) | `delegation-wider-than-authority` | guard: action not lendable → refused (2026-12-15) |

### Recommendation (for the Owner to accept, amend or reject)

| Limit | Mechanism | Recommendation | Value owner |
| --- | --- | --- | --- |
| Maximum delegation duration | window (built) + a platform ceiling (**not built**) | Default one operating day (≤ 12 h); hard ceiling 7 days; never beyond the Manager's membership end | Owner confirms the durations |
| Maximum amount per transaction | `max_amount_cents_per_use` (built, off) | Mandatory for `payments.refund.issue`, `payments.reversal.issue`, `payments.adjustment.record`; optional for cash receipt (the amount is the order total) | **Owner: KES value** |
| Maximum cumulative amount | `max_total_cents` (built, off) | Mandatory for every refund-type action | **Owner: KES value** |
| Maximum number of uses | `max_uses` (built, off) | Optional; useful for one-off refund delegations (e.g. 1) | Owner |
| Shift / operating window | `shift` {weekdays, from, to} in the shop's timezone (built, off) | Recommended for cash receipt delegations | Owner / Manager within Owner rule |
| Additional approval above a threshold | `requires_approval` (whole grant, built, off); **per-amount threshold not built** | Build a threshold rule only once the Owner sets a KES threshold | **Owner: threshold** |
| Who sets caps | — | Manager MAY set caps below any Owner ceiling; Owner ceilings (if any) win; a platform-wide ceiling is not activated without Owner values | Owner |

Activating any of this requires: (1) the Owner's values, (2) `FINANCIAL_DELEGATION_LIMITS_ENABLED=true` per
environment, (3) for platform ceilings — a small table or setting and a database check (about one day of work).

## OD-32 — WeeStock protected fields

The versioned contract is `pe-commerce-financial-record/1` (`commerce/core/financial_contract.py`;
`docs/commerce/weestock-financial-record-contract.md`). A change of any list without a version change fails
`tests/test_weesstock_contract.py` (fingerprint pin).

| Category | Fields (exact) | Status |
| --- | --- | --- |
| **Consumable by WeeStock (/1)** | `receipts`: currency, id, issued_at, net_to_seller_cents, seller_id · `orders`: created_at, id, seller_id, status, buyer_uuid (aggregate-only: counted, never returned) | In force (unchanged) |
| **Protected immutable source of truth** (proposal: every field) | `financial_records.*`, `shop_receipts.*`, `receipts.*`, `order_events.*` | Proposal (option b); M10 tables append-only by grant **and** trigger; `receipts` / `order_events` by grant only — gap |
| Source attribution | `financial_records.actor_user_uuid`, `actor_role`, `permission`, `delegation_id`, `correlation_id`, `reason`; `shop_receipts.issued_by` | Never exposed to WeeStock |
| Sequence | `financial_records.seq`, `order_events` sequence | Protected; not consumable |
| Record links | `original_record_id`, `payment_record_id`; `shop_receipts.payment_record_id`, `settlement_record_id` | Protected; not consumable |
| Hashes | `prev_hash`, `row_hash`, `chain_tip_hash`, `receipt_hash` | Protected; not consumable |
| Correction history | new `financial_records` rows of type refund / reversal / correction / chargeback / adjustment, never edits | Protected; not consumable in /1 |
| Receipt relationships | `shop_receipts` ↔ settlement (`chain_tip_hash` = settlement `row_hash`) | Protected; not consumable in /1 |
| Commission status (new 2026-12-15) | `financial_records.commission_status`, `shop_receipts.commission_status` | Not consumable in /1 (M10 tables are unconsumed) |

Rules proposed: WeeStock never writes or edits a financial record and is never a financial-authority mechanism
(`commerce_weesstock` reaches no M10 row — tested); a consumable-field change requires `/2` and a new fingerprint.

**Open for the Owner:** (a) point to WeeStock's own authoritative protected-field definition, or (b) confirm this
proposal; whether shop-order sales enter WeeStock figures (not in /1); whether to add the append-only trigger to
`receipts` / `order_events`; whether to restrict `commerce_weesstock` by column at the database.
