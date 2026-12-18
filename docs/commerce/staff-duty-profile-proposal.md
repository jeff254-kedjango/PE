# PROPOSAL — least-privilege contents of the six Staff duty profiles (OD-29) — NOT APPROVED, NOT ACTIVATED

> **This is an engineering proposal for the Project Owner. It is not approved, it is not in force, and nothing in the
> service reads it.** Production runs the WP-C8 safe minimum: six duty profiles with **six EMPTY bundles**
> (`commerce/core/permissions.py` `PROFILE_BUNDLES`), so a Staff member of any profile is refused every operation
> (proven for the 39 M9 operations × 7 Staff scenarios by `commerce/tests/test_operation_permissions.py`). Nothing
> below may be read as policy until the Owner approves it and an approved grid file is configured
> (`COMMERCE_PERMISSION_GRID_FILE`; a proposal, an unapproved or a TEST-ONLY document is refused at start-up).
>
> Companion documents: [permission-catalogue.md](permission-catalogue.md) (all keys, the safe minimum),
> [permission-grid-proposal.md](permission-grid-proposal.md) (the earlier generated WP-C8 grid proposal). Where the two
> proposals differ, this one withholds customer personal data and adds only read-only look-ups; the differences are
> listed in §5 for the Owner.

## 1. What the Owner has decided, and what is asked here

Decided (OD-29 / OD-30, 2026-12-08): Staff authority is a **predefined, Owner-approved duty profile and nothing
else**; default deny; Staff grant nothing, to themselves or to anybody; managing Staff is the Owner's and, within the
scope of its own membership, a Manager's. **Asked here:** which operation keys each of the six profiles holds.

The six identifiers are fixed (`DUTY_PROFILES`) and are not renamed by this proposal. Each is proposed for one of the
six duty areas of the brief:

| Identifier (exact) | Label | Proposed duty area |
|---|---|---|
| `sales_assistant` | Sales assistant | branch (counter / floor) operations: assist baskets, answer orders |
| `catalogue_assistant` | Catalogue assistant | catalogue maintenance |
| `stock_assistant` | Stock assistant | inventory |
| `fulfilment_assistant` | Fulfilment assistant | order fulfilment |
| `customer_assistant` | Customer assistant | customer / order assistance |
| `cashier` | Cashier | read-only reporting (order / stock look-up at the till) — **no financial authority** (see §4) |

## 2. Rules that hold for EVERY profile (not adjustable by any grid)

1. **Only `operation` keys can be in a profile.** `validate_grid` refuses a grid that names any other kind, and the
   start-up refuses such a file. The following keys are therefore **prohibited for every profile** and are listed
   once here (machine-readable list `never_in_any_profile`, §6):
   - **governance** (the Owner's): `shop_profile.business.register`, `shop_profile.business.read`,
     `shop_profile.shop.create`, `shop_profile.weesstock_consent.read`, `shop_profile.weesstock_consent.manage`,
     `staff.manager.appoint`, `staff.manager.remove`, `staff.audit.read`, `staff.permission.change`,
     `staff.delegation.revoke`;
   - **Staff administration** (the Owner's; a Manager's within its scope — OD-30; never Staff): `staff.member.read`,
     `staff.invitation.read`, `staff.invitation.create`, `staff.invitation.revoke`, `staff.member.remove`,
     `staff.member.deactivate`, `staff.staff.assign`, `staff.staff.remove`, `staff.staff.deactivate`,
     `staff.staff.reactivate`;
   - **approvals** (a Manager's / the Owner's): `staff.approval.read`, `staff.approval.decide`;
   - **financial write** (WP-C10; decided by the financial engine, never by a duty profile): `payments.payment.take`,
     `payments.cash.record`, `payments.refund.issue`, `payments.reversal.issue`, `payments.correction.record`,
     `payments.adjustment.record`, `payments.chargeback.record`, `payments.settlement.manage`,
     `records.invoice.issue`, `staff.delegation.grant`;
   - **financial read** (the Owner, read-only): `records.receipt.read`, `records.credit_profile.read`,
     `records.ranking.read`, `records.report.read`, `records.statement.read`, `staff.delegation.read`.
2. **No onward delegation.** No profile key lets a Staff member grant, lend or change any authority.
3. **Scope: the membership's shop only.** Every proposed key is a SHOP-scoped operation. No profile holds a
   business-scoped operation (the only business-scoped M9 key is `inventory.supplier.manage`, which stays
   Manager / Owner). Proposed for Owner confirmation: a Staff member holding a duty profile should be invited
   **shop-scoped**; a business-wide Staff membership (allowed by the schema today) would then reach every branch of
   the business for the keys of its profile — see question Q3.
4. **`approval_required`** means the operation is refused (403 `approval-required`) unless the request names a valid
   approval given by a Manager (or the Owner) of that shop (`services/authorisation.py`). It is the "Manager / Owner
   intervention" column below.
5. **Member basics** (`staff.membership.read_own`, `staff.approval.request`) are every member's already; they are not
   part of a profile.

## 3. Proposed matrix

Legend: **allowed** = in the profile's bundle; **approval** = `approval_required` (Manager / Owner approves each
use); everything not listed under "allowed" or "approval" is **prohibited** (the full prohibited list of each profile
is in §6). "Manager / Owner only" lists the related operations the profile must hand to a Manager.

### 3.1 `sales_assistant` — branch operations

| Key | Proposed | Justification |
|---|---|---|
| `shop_profile.storefront.read` | allowed | sees what the branch sells and the stock shown to customers; read-only |
| `inventory.stock.read` | allowed | tells a customer whether an item is available; read-only |
| `sales.order.read` | allowed | answers a customer about their order at the counter; read-only |
| `sales.basket.manage` | allowed | the core counter task: assisting a customer's basket |
| `sales.order.negotiate` | allowed | accepting / countering an incoming order is routine counter work |
| `shop_profile.hours.manage` | approval | an on-the-day closure / exception is operational, but published hours bind the shop — a Manager confirms |
| `sales.order.cancel` | approval | a cancellation releases stock and affects a customer; a Manager confirms each one |

Manager / Owner only: `shop_profile.settings.manage`, `shop_profile.location.update`, `shop_profile.profile.update`,
`shop_profile.handle.claim`, every pricing / promotion key (`catalogue.discount.manage`,
`catalogue.promotion.manage`, `catalogue.boost.*`, `catalogue.sponsored_cap.*`).
Prohibited (beyond §2): every catalogue write, every inventory write, fulfilment, customer conversations / presence.

### 3.2 `catalogue_assistant` — catalogue maintenance

| Key | Proposed | Justification |
|---|---|---|
| `shop_profile.storefront.read` | allowed | needs to see the listings it maintains; read-only |
| `catalogue.listing.create` | allowed | creates DRAFTS; a draft is invisible to customers until published (approval) |
| `catalogue.listing.update` | allowed | edits titles, descriptions, media. **Includes price** — see Q4 |
| `catalogue.variant.manage` | allowed | variants of the items it maintains (including variant price — Q4) |
| `catalogue.publish` | approval | publishing / withdrawing changes what customers see; a Manager confirms |
| `catalogue.listing.delete` | approval | removal is not reversible by the assistant; a Manager confirms |
| `shop_profile.profile.update` | approval | the published shop profile speaks for the business; a Manager confirms |

Manager / Owner only: `catalogue.discount.manage`, `catalogue.promotion.manage`, `catalogue.boost.read`,
`catalogue.boost.manage`, `catalogue.sponsored_cap.read`, `catalogue.sponsored_cap.manage` (commercial decisions and
paid placements), `shop_profile.settings.manage`, `shop_profile.hours.manage`.
Prohibited (beyond §2): inventory reads / writes (stock is the Stock assistant's), orders, baskets, customers.

### 3.3 `stock_assistant` — inventory

| Key | Proposed | Justification |
|---|---|---|
| `shop_profile.storefront.read` | allowed | identifies the listings whose stock it counts; read-only |
| `inventory.stock.read` | allowed | stock levels, ledger, low-stock list, transfers; read-only |
| `inventory.stock.adjust` | allowed | the core task: recording counted stock (every adjustment is a ledger entry, attributed) |
| `inventory.transfer.manage` | approval | moves stock out of the branch into another; a Manager confirms each transfer |

Manager / Owner only: `inventory.supplier.manage` (business-scoped; supplier contracts and cost prices — commercial
and business-wide, which no profile may hold), every catalogue write.
Prohibited (beyond §2): orders, baskets, catalogue writes, customers, shop profile writes.

### 3.4 `fulfilment_assistant` — order fulfilment

| Key | Proposed | Justification |
|---|---|---|
| `sales.order.read` | allowed | sees the orders it fulfils; read-only |
| `inventory.stock.read` | allowed | checks availability when preparing an order; read-only |
| `sales.fulfilment.update` | allowed | the core task: moves an order through its fulfilment states and adds notes |
| `sales.order.cancel` | approval | a cancellation during fulfilment (out of stock, customer unreachable) — a Manager confirms |

Manager / Owner only: `sales.order.negotiate` (commercial terms), `shop_profile.settings.manage` (preparation
time etc.), `inventory.stock.adjust`.
Prohibited (beyond §2): catalogue, inventory writes, baskets, customers, storefront read (not needed: orders carry
their lines).

### 3.5 `customer_assistant` — customer / order assistance

| Key | Proposed | Justification |
|---|---|---|
| `shop_profile.storefront.read` | allowed | answers product questions; read-only |
| `sales.order.read` | allowed | answers "where is my order"; read-only |
| `customers.inquiry.read` | allowed | the core task: reads the shop's customer inquiries |
| `customers.inquiry.mark_read` | allowed | marks the inquiries it handled |
| `customers.conversation.read` | allowed | **added by WP-C12 (2026-12-17)** — reads the shop's customer conversations on the digital shop floor: without it a reply is impossible |
| `customers.conversation.reply` | allowed | in use since WP-C12 (2026-12-17) — replies in customer conversations (each reply is attributed) |
| `reputation.comment.moderate` | approval | hiding a customer's comment affects reputation and fairness; a Manager confirms |
| `reputation.review.reply` | approval | **planned (WP-C13)** — a public reply speaks for the business; a Manager confirms |

Manager / Owner only: `customers.presence.read` (who is viewing the shop, view history — personal data, not needed
to answer inquiries), `customers.profile.read` (in use since WP-C12; held back until the Owner decides OD-36: Q5),
`customers.prompt.send` and `customers.call.answer` (**added by WP-C12, 2026-12-17** — initiating contact with a
browsing customer and taking voice calls; held back from every profile until the Owner decides OD-36 / OD-37),
`sales.order.cancel`, `sales.order.negotiate`.
Prohibited (beyond §2): catalogue, inventory, baskets, fulfilment, shop profile writes.

### 3.6 `cashier` — read-only reporting

| Key | Proposed | Justification |
|---|---|---|
| `shop_profile.storefront.read` | allowed | price / item look-up at the till; read-only |
| `inventory.stock.read` | allowed | availability look-up; read-only |
| `sales.order.read` | allowed | order look-up when a customer comes to pay or collect; read-only |

Manager / Owner only: every write of the shop. **Taking a payment, recording cash, refunds, reversals and every other
financial record are NOT a duty-profile matter**: they are financial writes decided by the financial engine
(WP-C10: a Manager under the Owner-approved financial authority; a Staff member only under a time-limited delegation
in force for exactly that action). No grid can put them in this profile (§2.1). Financial reports
(`records.report.read`, `records.statement.read`) are the Owner's read-only.
Prohibited (beyond §2): every operation write.

## 4. What no profile gets — checked

| Forbidden | How it is excluded |
|---|---|
| financial authority (read or write, delegation) | §2.1 — kinds `financial_read` / `financial_write`; refused by `validate_grid` |
| Manager appointment / removal | `staff.manager.appoint`, `staff.manager.remove` — governance, refused by `validate_grid` |
| unrestricted (or any) Staff administration | `staff.*` staff-management keys — fixed kind, refused by `validate_grid` |
| onward delegation | `staff.delegation.grant` (financial write), `staff.permission.change` (governance) — refused |
| unbounded business-wide privileges | no business-scoped key in any profile; shop-scoped Staff memberships proposed (Q3) |

## 5. Open questions for the Owner

- **Q1 — `staff.permission.change` (unused, planned "OD-29", governance).** "Change a member's individual
  permissions." OD-29 decided that Staff authority is a predefined profile *and nothing else*, which makes per-member
  overrides contrary to the decision. Engineering recommends: **no route, keep the key governance (Owner-only) and
  unused, or retire it**. It stays visible here and in the catalogue until the Owner says which.
- **Q2 — `cashier`.** The name suggests taking payments, which is not a duty-profile permission (WP-C10 financial
  authority / delegation). Keep the profile as read-only look-up (as proposed), or rename it in a later release?
- **Q3 — business-wide Staff.** Should a Staff member with a duty profile ever be business-wide (all branches)? This
  proposal assumes shop-scoped only; no profile holds a business-scoped operation either way.
- **Q4 — prices.** `catalogue.listing.update` and `catalogue.variant.manage` include price edits. Accept them as
  catalogue maintenance (as proposed), or move them to `approval_required` for the Catalogue assistant?
- **Q5 — customer data (WP-C12).** `customers.profile.read` is held back from every profile until WP-C12 defines
  which fields it exposes.
- **Differences from [permission-grid-proposal.md](permission-grid-proposal.md).** Narrower on personal data:
  `customers.inquiry.read` / `customers.inquiry.mark_read` removed from `sales_assistant`; `customers.presence.read`
  and `customers.profile.read` removed from `customer_assistant`. Wider only by read-only look-ups:
  `shop_profile.storefront.read` for `cashier` and `customer_assistant`, `inventory.stock.read` for `cashier`,
  `sales.order.read` for `customer_assistant`. Every write cell is identical.

## 6. Machine-readable form (checked by `commerce/tests/test_operation_permissions.py`)

The block below is the same proposal. A test checks that every key exists in the catalogue, that every proposed key
is an `operation` key (never governance, Staff administration, approval or financial), that the six identifiers are
exactly `DUTY_PROFILES`, that each profile's allowed / approval / prohibited lists partition the operation keys, and
that production keeps six empty bundles. It is **not** a grid file: it has no `grid` object and is never loaded.

<!-- staff-duty-profile-proposal:begin -->
```json
{
  "status": "PROPOSAL - NOT APPROVED by the Project Owner (OD-29), NOT ACTIVATED; production keeps six EMPTY bundles",
  "approval_reference": "",
  "never_in_any_profile": [
    "shop_profile.business.register",
    "shop_profile.business.read",
    "shop_profile.shop.create",
    "shop_profile.weesstock_consent.read",
    "shop_profile.weesstock_consent.manage",
    "payments.payment.take",
    "payments.cash.record",
    "payments.refund.issue",
    "payments.reversal.issue",
    "payments.correction.record",
    "payments.adjustment.record",
    "payments.chargeback.record",
    "payments.settlement.manage",
    "records.receipt.read",
    "records.credit_profile.read",
    "records.ranking.read",
    "records.invoice.issue",
    "records.report.read",
    "records.statement.read",
    "staff.member.read",
    "staff.invitation.read",
    "staff.invitation.create",
    "staff.invitation.revoke",
    "staff.member.remove",
    "staff.member.deactivate",
    "staff.manager.appoint",
    "staff.manager.remove",
    "staff.staff.assign",
    "staff.staff.remove",
    "staff.staff.deactivate",
    "staff.staff.reactivate",
    "staff.audit.read",
    "staff.approval.read",
    "staff.approval.decide",
    "staff.permission.change",
    "staff.delegation.grant",
    "staff.delegation.revoke",
    "staff.delegation.read"
  ],
  "profiles": {
    "sales_assistant": {
      "allowed": [
        "shop_profile.storefront.read",
        "inventory.stock.read",
        "sales.order.read",
        "sales.basket.manage",
        "sales.order.negotiate"
      ],
      "approval_required": [
        "shop_profile.hours.manage",
        "sales.order.cancel"
      ],
      "prohibited": [
        "shop_profile.location.update",
        "shop_profile.handle.claim",
        "shop_profile.profile.update",
        "shop_profile.settings.manage",
        "catalogue.listing.create",
        "catalogue.listing.update",
        "catalogue.listing.delete",
        "catalogue.promotion.manage",
        "catalogue.boost.read",
        "catalogue.boost.manage",
        "catalogue.sponsored_cap.read",
        "catalogue.sponsored_cap.manage",
        "catalogue.variant.manage",
        "catalogue.discount.manage",
        "catalogue.publish",
        "inventory.stock.adjust",
        "inventory.transfer.manage",
        "inventory.supplier.manage",
        "sales.fulfilment.update",
        "customers.inquiry.read",
        "customers.inquiry.mark_read",
        "customers.presence.read",
        "customers.profile.read",
        "customers.conversation.reply",
        "customers.conversation.read",
        "customers.prompt.send",
        "customers.call.answer",
        "reputation.comment.moderate",
        "reputation.review.reply"
      ]
    },
    "cashier": {
      "allowed": [
        "shop_profile.storefront.read",
        "inventory.stock.read",
        "sales.order.read"
      ],
      "approval_required": [],
      "prohibited": [
        "shop_profile.location.update",
        "shop_profile.handle.claim",
        "shop_profile.profile.update",
        "shop_profile.hours.manage",
        "shop_profile.settings.manage",
        "catalogue.listing.create",
        "catalogue.listing.update",
        "catalogue.listing.delete",
        "catalogue.promotion.manage",
        "catalogue.boost.read",
        "catalogue.boost.manage",
        "catalogue.sponsored_cap.read",
        "catalogue.sponsored_cap.manage",
        "catalogue.variant.manage",
        "catalogue.discount.manage",
        "catalogue.publish",
        "inventory.stock.adjust",
        "inventory.transfer.manage",
        "inventory.supplier.manage",
        "sales.order.negotiate",
        "sales.order.cancel",
        "sales.basket.manage",
        "sales.fulfilment.update",
        "customers.inquiry.read",
        "customers.inquiry.mark_read",
        "customers.presence.read",
        "customers.profile.read",
        "customers.conversation.reply",
        "customers.conversation.read",
        "customers.prompt.send",
        "customers.call.answer",
        "reputation.comment.moderate",
        "reputation.review.reply"
      ]
    },
    "stock_assistant": {
      "allowed": [
        "shop_profile.storefront.read",
        "inventory.stock.read",
        "inventory.stock.adjust"
      ],
      "approval_required": [
        "inventory.transfer.manage"
      ],
      "prohibited": [
        "shop_profile.location.update",
        "shop_profile.handle.claim",
        "shop_profile.profile.update",
        "shop_profile.hours.manage",
        "shop_profile.settings.manage",
        "catalogue.listing.create",
        "catalogue.listing.update",
        "catalogue.listing.delete",
        "catalogue.promotion.manage",
        "catalogue.boost.read",
        "catalogue.boost.manage",
        "catalogue.sponsored_cap.read",
        "catalogue.sponsored_cap.manage",
        "catalogue.variant.manage",
        "catalogue.discount.manage",
        "catalogue.publish",
        "inventory.supplier.manage",
        "sales.order.read",
        "sales.order.negotiate",
        "sales.order.cancel",
        "sales.basket.manage",
        "sales.fulfilment.update",
        "customers.inquiry.read",
        "customers.inquiry.mark_read",
        "customers.presence.read",
        "customers.profile.read",
        "customers.conversation.reply",
        "customers.conversation.read",
        "customers.prompt.send",
        "customers.call.answer",
        "reputation.comment.moderate",
        "reputation.review.reply"
      ]
    },
    "catalogue_assistant": {
      "allowed": [
        "shop_profile.storefront.read",
        "catalogue.listing.create",
        "catalogue.listing.update",
        "catalogue.variant.manage"
      ],
      "approval_required": [
        "catalogue.publish",
        "catalogue.listing.delete",
        "shop_profile.profile.update"
      ],
      "prohibited": [
        "shop_profile.location.update",
        "shop_profile.handle.claim",
        "shop_profile.hours.manage",
        "shop_profile.settings.manage",
        "catalogue.promotion.manage",
        "catalogue.boost.read",
        "catalogue.boost.manage",
        "catalogue.sponsored_cap.read",
        "catalogue.sponsored_cap.manage",
        "catalogue.discount.manage",
        "inventory.stock.read",
        "inventory.stock.adjust",
        "inventory.transfer.manage",
        "inventory.supplier.manage",
        "sales.order.read",
        "sales.order.negotiate",
        "sales.order.cancel",
        "sales.basket.manage",
        "sales.fulfilment.update",
        "customers.inquiry.read",
        "customers.inquiry.mark_read",
        "customers.presence.read",
        "customers.profile.read",
        "customers.conversation.reply",
        "customers.conversation.read",
        "customers.prompt.send",
        "customers.call.answer",
        "reputation.comment.moderate",
        "reputation.review.reply"
      ]
    },
    "customer_assistant": {
      "allowed": [
        "shop_profile.storefront.read",
        "sales.order.read",
        "customers.inquiry.read",
        "customers.inquiry.mark_read",
        "customers.conversation.read",
        "customers.conversation.reply"
      ],
      "approval_required": [
        "reputation.comment.moderate",
        "reputation.review.reply"
      ],
      "prohibited": [
        "shop_profile.location.update",
        "shop_profile.handle.claim",
        "shop_profile.profile.update",
        "shop_profile.hours.manage",
        "shop_profile.settings.manage",
        "catalogue.listing.create",
        "catalogue.listing.update",
        "catalogue.listing.delete",
        "catalogue.promotion.manage",
        "catalogue.boost.read",
        "catalogue.boost.manage",
        "catalogue.sponsored_cap.read",
        "catalogue.sponsored_cap.manage",
        "catalogue.variant.manage",
        "catalogue.discount.manage",
        "catalogue.publish",
        "inventory.stock.read",
        "inventory.stock.adjust",
        "inventory.transfer.manage",
        "inventory.supplier.manage",
        "sales.order.negotiate",
        "sales.order.cancel",
        "sales.basket.manage",
        "sales.fulfilment.update",
        "customers.presence.read",
        "customers.profile.read",
        "customers.prompt.send",
        "customers.call.answer"
      ]
    },
    "fulfilment_assistant": {
      "allowed": [
        "sales.order.read",
        "inventory.stock.read",
        "sales.fulfilment.update"
      ],
      "approval_required": [
        "sales.order.cancel"
      ],
      "prohibited": [
        "shop_profile.location.update",
        "shop_profile.handle.claim",
        "shop_profile.storefront.read",
        "shop_profile.profile.update",
        "shop_profile.hours.manage",
        "shop_profile.settings.manage",
        "catalogue.listing.create",
        "catalogue.listing.update",
        "catalogue.listing.delete",
        "catalogue.promotion.manage",
        "catalogue.boost.read",
        "catalogue.boost.manage",
        "catalogue.sponsored_cap.read",
        "catalogue.sponsored_cap.manage",
        "catalogue.variant.manage",
        "catalogue.discount.manage",
        "catalogue.publish",
        "inventory.stock.adjust",
        "inventory.transfer.manage",
        "inventory.supplier.manage",
        "sales.order.negotiate",
        "sales.basket.manage",
        "customers.inquiry.read",
        "customers.inquiry.mark_read",
        "customers.presence.read",
        "customers.profile.read",
        "customers.conversation.reply",
        "customers.conversation.read",
        "customers.prompt.send",
        "customers.call.answer",
        "reputation.comment.moderate",
        "reputation.review.reply"
      ]
    }
  }
}
```
<!-- staff-duty-profile-proposal:end -->
