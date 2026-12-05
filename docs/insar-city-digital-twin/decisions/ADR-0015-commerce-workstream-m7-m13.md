# ADR-0015: Commerce as a first-class workstream distributed across Milestones 7 – 13

- **Decision ID:** ADR-0015
- **Status:** **Agreed — milestone allocation** (Project Owner directive of 2026-12-04: Commerce is developed across
  M7 – M13 alongside each milestone's existing work). **Not implemented.** The technical designs it names are
  *recommended* and are settled in the work packages and decisions listed below; the detailed product rules that the
  Commerce agreement leaves open are OD-27 … OD-39.
- **Date:** 2026-12-04
- **Requirement IDs:** F-01 … F-55 and AC-C7-… … AC-C13-… in
  [15 — Commerce development plan](../15-commerce-development-plan-m7-m13.md); planned acceptance rows in
  [`../engineering-acceptance-register.md`](../engineering-acceptance-register.md) §11.

## Problem
The roadmap ([07 §2](../07-milestone-dependencies-and-risk-register.md#2-milestone-mapping)) numbered milestones for the
digital twin only; Commerce had a work area but no scheduled slot (OD-22), apart from M14's "business/service
locations linked to buildings". The owner-agreed Commerce product direction (the *Commerce Product & Architecture
Agreement*) covers far more: business / shop identity, governance and tenant isolation, shop operations, financial
integrity and delegation, receipts and notifications, a digital shop floor, Social Commerce and Twin City Commerce.
Left unscheduled it would arrive as incidental features or as one late project built on an unverified foundation.

## Decision
1. Commerce is a **work package in every milestone M7 … M13** (WP-C7 … WP-C13), developed and accepted with the
   milestone. The milestones' objectives, numbering and acceptance criteria are **unchanged**.
2. The order follows the agreement's dependencies: identity (M7) → governance and isolation (M8) → shop operations
   (M9) → money: records, delegation, receipts, notifications, WeeStock, eTIMS path (M10) → Social and Twin City
   discovery (M11) → digital shop floor and communication (M12) → reputation, verification, cross-platform
   integration and Commerce acceptance (M13).
3. Platform responsibilities are kept: Weespas (identity / session, account, notifications), Commerce (businesses,
   shops, memberships, operations, financial records), twin (`wsp_id`), WeeStock (consumption through a versioned
   contract), notification and media / communication services behind adapters — no second authority of any kind.
4. Database-level tenant isolation and financial integrity are built **early** (M8, M10), not deferred to M13.

## Alternatives considered
- **A Commerce milestone of its own** (e.g. M14 widened) — clearer ownership, but a roadmap change and a long gap
  before any shop feature; contradicts the owner's directive.
- **Opportunistic delivery** ("when the area is next changed", OD-22 option a) — no sequence; foundations late.
- **Everything in one late milestone (M13)** — the security and financial foundations would arrive after the features
  that need them.

## Reasons for selection
The owner's directive; the dependency order of the agreement; each package lands where the roadmap gives it a real
prerequisite or link (M6 3D city and M11 ward areas for discovery; M12's DPIA for the shop floor; M13's verification
and dispute workflow for reviews; M10's sensitivity classes for financial records).

## Trade-offs
M8, M9 and M10 have no functional link to Commerce; their Commerce packages run in parallel and share only the
acceptance gate. Each milestone grows; the milestone's own objective keeps priority in scheduling, not in acceptance.
The planning hypothesis placed the shop floor in M11 and discovery in M12; the plan swaps them, with reasons
(15 §4.2).

## Dependencies
M5 (`wsp_id`), M6 (3D twin), the WS2 reference flow, the Weespas session authority (all existing); OD-27 … OD-39;
the agreement document (not yet in the repository — 15 §0.2).

## Risks
See 15 §17 (isolation retrofit, new real-time infrastructure, provider costs, eTIMS obligations, capacity).

## Evidence
Inventory of the current implementation at `4a6a926`: 15 §3. Nothing is implemented by this record.

## Status
Agreed as an allocation (owner, 2026-12-04). Implementation: none. Each work package is accepted with its milestone.

*Update 2026-12-04 (later).* "Implementation: none" and "Not implemented" above were true when this record was written.
Since then **WP-C7 (M7 — Commerce identity foundation) has been implemented and tested**
([15 §5.1](../15-commerce-development-plan-m7-m13.md#51-wp-c7--implementation-record-2026-12-04),
[`docs/commerce/wp-c7-acceptance-record.md`](../../commerce/wp-c7-acceptance-record.md)); WP-C8 … WP-C13 are not
implemented. The decision — the allocation and the order M7 … M13 — is unchanged. OD-27 and OD-28 remain open owner
decisions; the M7 spike's evidence for them is [`docs/commerce/isolation-options.md`](../../commerce/isolation-options.md).
