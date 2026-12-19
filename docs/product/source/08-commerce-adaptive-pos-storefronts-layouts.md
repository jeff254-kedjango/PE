# PE Commerce — Adaptive POS, Storefronts, Spatial Layouts and Agent-Ready Business Operations

> **Owner reference document** — product and architecture white paper, version 0.1, "discussion-derived proposal",
> dated 17 December 2026, supplied by the Project Owner on 2026-12-19 with the instruction to include what is not yet
> implemented in the implementation from M13 onwards, spread across the milestones. Recorded faithfully and
> condensed; section numbers are the paper's own. Planned at:
> [`../implementation-plan-m13-m23.md`](../implementation-plan-m13-m23.md) (M18 – M21, M23).
>
> **Status as the paper states it:** *"For product and architecture review; not an implementation authorization."*
> Its §17 says it does not by itself change the roadmap; the **Owner's instruction of 2026-12-19** is what places it
> in M18 – M23. The acceptance criteria derived from it are therefore **PROPOSED** like every M18 – M23 criterion
> (OD-46) and the first supported set is an open decision (OD-62). Examples are illustrative.

**Core architecture position.** Build **one shared Commerce platform** that composes different customer storefronts,
staff POS designs, operational workspaces and authorised agent interfaces from the same business capabilities and
records.

## 1. Executive summary

One configurable business-commerce platform, not unrelated POS applications and storefronts, serving businesses that
sell goods, provide services, take reservations, allocate seats, manage accommodation, rent assets, fulfil wholesale
orders or coordinate production. Four connected experiences (customer storefront, staff POS, business operations
workspace, authorised agent interfaces) over the same authoritative records, resources, permissions and domain rules.
Eight reusable operating designs, combinable (a hotel = accommodation + table service + retail). A shared **POS
Layout Designer** (blank canvas or template; typed objects; stable identities; transaction history preserved; layout
saved as structured data, usable by authorised agents; possibly later by robotics, but a floor plan is not a
safety-certified navigation system). Storefronts adapt to enabled capabilities; a shared promotion engine evaluates
common rules while domain modules present offers. *"Reuse shared foundations and authoritative Commerce services;
compose business-specific experiences from capabilities; do not duplicate entire applications, nor force genuinely
different business rules into one generic workflow."*

## 2. Problem and vision

A generic catalogue and checkout cannot represent a pharmacy, restaurant, hotel, bus operator and factory. A separate
application per category duplicates catalogue, identity, permissions, checkout, orders, inventory, reporting and
integration; one universal workflow becomes a confusing configuration system. Share common foundations; implement
different behaviour in focused, reusable domain modules. The owner configures within supported capabilities, subject
to permissions, validation and safeguards. A room is one room, a seat one seat, a table one table, in every
experience. Outcomes: multiple designs per business; storefronts fitted to capabilities; owner-configurable layouts;
role-appropriate workspaces on the same records; governed agent access; new categories by composition; extension of
existing Commerce foundations instead of parallel implementations.

## 3. Scope, terminology, principles

Scope: operating profiles and capability composition; eight designs and their combination; storefront composition;
reusable discovery, filters, booking and availability; shared promotion evaluation; reusable spatial layout editor
with versioning and stable resource identity; operational workspaces; authorised agent access; reuse constraints,
security, sequencing, acceptance.

Terms: **business category** (descriptive classification; does not determine workflows) · **operating model** (how
a business delivers value) · **capability** (a usable business ability) · **POS design** (staff-facing workflow
pattern; production is operational, not a till) · **storefront composition** · **business resource** (table, seat,
room, vehicle, workstation, asset, stock item) · **layout element** (the representation of a resource in a layout
version — not the authoritative resource) · **layout version** · **availability** (time-, event-, journey-, date- or
transaction-specific).

Principles: one platform, composable experiences · reuse before replacement · configuration is not a code fork ·
share only what is genuinely common · one authoritative resource identity · **state is separate from structure** ·
server-authoritative price, availability, permissions, stock, holds and outcomes · complete user capability ·
agent access is governed access.

## 4. One platform, four experiences

| Experience | Users | Responsibilities |
|---|---|---|
| Customer storefront | customers | discover, compare, availability, select rooms / seats / appointments, book and order, redeem eligible offers, follow status |
| POS / staff transaction workspace | cashiers, waiters, receptionists, ticket agents, staff | sales, table orders, check-ins, bookings, tickets, returns, customer charges — role-permitted |
| Business operations workspace | owners, managers, operational staff | branches, catalogues, resources, layouts, schedules, inventory, production, housekeeping, dispatch, rules |
| Agent interface | authorised AI agents, automation, later connected machines | structured context and permitted actions through scoped APIs / tools with policy, audit, approval |

The same resource and transaction are referenced in every experience (4.1). A business may combine designs; the
storefront, POS and operations workspace are composed from the selected set; a branch inherits business defaults and
overrides permitted settings (4.2).

## 5. Eight operating designs (workflow archetypes, combinable)

1. **Counter and retail** — fast lookup, barcode, variants, quantities, pricing, stock checks, discounts, receipts,
   returns, checkout; extensions (pharmacy batch / expiry / prescription; serial numbers and warranties; units of
   measure and quotations; weight).
2. **Table service** — floor plan, tables, sections, capacity, open / occupied, orders linked to tables, waiter
   assignment, course / kitchen state, split / combined bills, turnover. A table is a persistent resource; the layout
   is not the order.
3. **Accommodation** — room types and rooms, date availability, reservations, guests, rates, check-in / out, room
   charges, housekeeping, maintenance, occupancy. A room booking is a date-range reservation, not a product sale.
4. **Seat and ticketing** — journey / event selection, seat maps, classes, availability, temporary holds, sales,
   changes, manifests, accessible / reserved spaces, boarding / entry. Availability is per journey / event; a physical
   seat is reused across many.
5. **Appointment and queue** — services, duration, staff schedules, capacity, slots, booking, queue, rescheduling,
   cancellation, service payment. Clinical / regulated records are separate capabilities.
6. **Production and work order** — work orders, stages, workstations, material allocation, assignment, quality
   checks, rework, finished goods, progress.
7. **Rental and asset** — asset catalogue, period availability, eligibility, collection, return, inspection,
   deposits / charges, maintenance blocks, damage; turnaround time.
8. **Wholesale and project trade** — bulk quantities, customer-specific pricing, quotations, project orders, account
   terms where enabled, picking, packing, dispatch; coexists with counter retail on shared catalogue and stock.

Combinations: hotel (accommodation + table service + retail + events); bus operator (seat ticketing + separate fleet
/ dispatch — never confuse passenger seat sales with vehicle dispatch); hardware (counter + wholesale); factory with
outlet (production + retail or wholesale).

## 6. Adaptive customer storefronts

Composed from enabled capabilities, not a category label or a single template; one business may expose several
sections. Category (what kind of business) ≠ operating capability (what it can do) ≠ storefront configuration (how
customers discover and use it); category supplies defaults only and never substitutes for an operating-model
registry. Patterns: goods catalogue; accommodation booking; journey and seat booking; restaurant ordering and
reservation; appointment booking; rental booking; wholesale / project ordering. Modules (catalogue / search, service
discovery, availability search, date / time, seat, room, booking details, offers, account, cart / checkout, tracking)
are reusable and arranged by capability and configuration; the customer never needs to understand module boundaries.
**Filters are data-driven**: a shared facet mechanism over declared attributes, operators, value counts and display
configuration; no empty or irrelevant filters; no per-category hard-coded filter pages; domain validation decides
what may be searched or exposed.

## 7. Offers, pricing, availability

One promotion engine (eligibility, value, conditions, limits, stacking, server-side qualification, price
calculation, conflict resolution, redemption record) with domain offer types and presentations (hotel packages,
pharmacy multi-item, retail clearance / BOGO, restaurant combos). The storefront never invents or applies an
unvalidated discount. Availability is domain-aware over a common foundation of search inputs, holds, expiry,
confirmation and conflict protection; concurrent reservation of one resource is prevented; holds expire by policy;
checkout revalidates before confirmation.

## 8. Reusable POS Layout Designer

Blank canvas plus optional templates. Add, select, move, resize, rotate, rename, duplicate, remove; shape,
dimensions, label, identifier, capacity, domain properties; sections, rows, zones, groups; doors, entrances, aisles,
counters, walls, access points; zoom, pan, align, snap, keyboard and touch; undo / redo; preview; drafts; publish /
activate; reopen and revise; validation (identifiers, incompatible overlaps); history of published versions and the
version in active use. Typed palettes (restaurant, transport / venue, accommodation, factory) on one shared editor;
object types extensible through typed schemas and domain modules — no copied canvas per domain, no undifferentiated
object either. **Layout elements are not operational resources**: stable resource ids independent of coordinates;
orders, bookings, tickets, jobs and audit reference resource ids and, where relevant, the layout version; removing
from a draft ≠ deactivating a resource; resources with active obligations are blocked from deletion, retired or
archived. Draft / published versions; publishing never rewrites history; static layout separated from live state.
Suggested direction: React + SVG for 2D, checked against PE's conventions, accessibility and performance; no 3D
engine needed for 2D.

## 9. Agent-ready operations and robotics

Layouts as machine-readable structure: stable id, type, business / branch scope; position, dimensions, orientation,
scale, coordinate-system metadata; groupings; connectivity (entrances, doors, corridors, aisles, routes, access
restrictions); domain properties; references to live state (not duplicated status); version, effective time,
provenance. Example agent queries (tables for four; seats left on a departure; rooms needing housekeeping; where is
workstation 4; may a staff member move a booking). Agents use the same authority: explicit typed business actions,
structured results, failure states; human approval for sensitive, irreversible, financial or out-of-autonomy actions;
scope by business, branch, resource and action; reading a layout ≠ changing it; attribution to agent and authorising
person / policy. **Robotics:** structured spatial data helps future integration, but a POS floor plan is not
sufficient for navigation (calibrated frames, maps, localisation, sensor fusion, obstacle detection, route planning,
hardware constraints, emergency behaviour, human safety); no autonomous navigation or safety certification claimed
without a separate robotics project.

## 10. Logical architecture and conceptual model

Layers: experience; composition and profile; domain capability; shared foundation (catalogue / search, identity,
pricing / promotions, availability / holds, orders, inventory, resource registry, notifications where permitted);
Commerce authority and persistence; integration and agent boundary. No deployment topology prescribed. Concepts:
business; branch / shop; business operating profile; capability configuration; storefront configuration; POS
configuration; layout definition / template; layout version; layout element; operational resource; resource state /
availability (domain-scoped states and transitions — seat available / held / sold / blocked per journey; room
vacant / occupied / due for cleaning / maintenance / unavailable over dates; table free / seated / serving / awaiting
payment / clearing); transaction / workflow record; agent action / audit record. Existing foundations (catalogue,
variants, inventory ledger, suppliers, baskets, multi-line shop orders, fulfilment) are reused; shop category is a
classification field, not an operating model. No adaptive POS screen or layout designer was found at the originating
review; revalidate against the target branch before planning.

## 11. Reuse strategy and anti-duplication

*"Reuse common infrastructure; isolate genuinely different behaviour."* Reuse map: catalogue / variants / search;
facets; promotion evaluation; availability and holds; customer, cart, checkout; layout editor and spatial
persistence; resource identity and state history; permissions, audit, agent gateway. Mandatory checks: search for
existing capability before adding a service, table, API or module; extend authoritative services; never fork
checkout, catalogue, search, layout interactions, permission checks or availability per category; never overload an
unrelated field (e.g. shop category); no universal workflow where state transitions differ; configuration data
separate from code; shared components only with a clear common contract and more than one real use; record what is
reused, extended and why anything is new. **11.4** Capability completeness end to end.

## 12. Security, authority, integrity

Ownership and role-based permissions enforced server-side, branch boundaries included. Server authority over prices,
discounts, taxes, stock, availability, holds and totals; a frontend or agent never declares completion; transaction
records keep actor, time, business / branch, resource references and layout / configuration version; double
allocation prevented by authoritative holds and confirmation; payment state and receipts stay under the Commerce
financial authority (fulfilment ≠ payment); external side effects follow their separately approved controls. Agent
governance: scoped action classes (read, draft, publish layout, change price, cancel booking, move money, change
permissions), policy, approval, audit, rate / usage limits, idempotency, clear errors. Data protection: guest,
passenger, patient and staff data sensitivities differ; modules declare data requirements and access policies.

## 13. Journeys

Onboarding: owner declares category and context → PE recommends designs (defaults, not forced) → owner accepts /
removes / adds what it is authorised and able to operate → configures storefront, POS, operations → layouts from a
blank canvas or template → validation of configuration, permissions, data and prerequisites before activation →
staff access by permission → copy configuration to another branch and customise. Hotel, bus operator (vehicle
layouts for minibus / bus / coach; stable seat ids; per-departure inventory; hold; confirmed ticket records journey
and seat) and factory (workstations, zones, stage workflow, material consumption, quality records) examples.

## 14. Requirements (proposed — "must" = proposed direction, not proof of existence)

| ID | Requirement | Acceptance evidence |
|---|---|---|
| PLAT-001 | Multiple operating designs per business; independent permitted branch configuration | A hotel enables accommodation, table service and retail without separate businesses or copied systems |
| PLAT-002 | Category, operating model, enabled capability and storefront presentation are distinct | Changing storefront layout does not change the operating model; category alone cannot activate a workflow |
| PLAT-003 | Storefront, POS, operations and agents reference the same resources and transactions | A confirmed booking or sale appears consistently in all authorised views, never duplicated |
| POS-001 | Eight designs as composable patterns, not isolated applications | A business combines patterns on common identity / catalogue / transaction foundations |
| STO-001 | Storefront modules selected by enabled capabilities | Room booking, seat selection, filters, appointment slots appear only where applicable |
| STO-002 | Data-driven, relevant product filters | Colour / brand / size / specification filters when valid data exists; no empty filters |
| PROMO-001 | Shared promotion evaluation; domain offer types and presentation | Server-validated promotion shown in a business-appropriate form |
| LAY-001 | Blank canvas and optional templates | Layout without a preset; a template customised without constraint |
| LAY-002 | Common manipulation and management | Add, move, resize, rotate, label, number, duplicate, group, zoom, undo / redo, preview, save, publish testable |
| LAY-003 | Elements reference stable resources | Moving a table or seat keeps its identity and historical transactions |
| LAY-004 | Versioned published layouts; history preserved | Existing booking / order keeps the correct resource and layout context after a new publish |
| AVAIL-001 | Domain-scoped availability; conflicting reservations prevented | A seat sold on one departure stays available on another using the same physical seat |
| AGENT-001 | Scoped, authorised, auditable agent actions | An agent cannot act beyond permission by bypassing the service boundary |
| AGENT-002 | Structured layouts expose typed resources, geometry, relationships, version | An authorised agent resolves a resource by stable id with spatial context |
| REUSE-001 | Existing Commerce capabilities assessed and reused first | Review documents reuse or justifies new capability |
| CAP-001 | Delivered capability includes workflow, interface, permissions, backend / API, evidence | The target user completes the task, demonstrated by test evidence |

## 15. Delivery (proposed sequencing; the paper itself assigns no milestone)

Phase 0 baseline and capability discovery → 1 operating profile and composition → 2 resource identity and
availability → 3 Layout Designer (table and seat use cases prove reuse) → 4 storefront composition and discovery →
5 promotions and offers → 6 shared staff workspace and initial designs (counter retail, then table service and
seat / ticketing) → 7 additional designs (accommodation, appointment / queue, production, rental, wholesale) → 8 agent
interfaces and robotics preparation. First proving set: counter retail, table service, seat / ticketing; accommodation
next.

## 16. Risks and decisions

Over-generalisation; duplication; identity drift; availability races; category confusion; offer complexity; agent
overreach; robotics overclaim; premature milestone coupling. Decisions for architecture discovery (§16.1): existing
models and needed extensions; business / branch hierarchy for configuration; cross-domain services vs domain modules;
identity of reused physical resources over time; locking guarantees for holds and inventories; layout coordinate
system, units, accessibility, version compatibility; geometry vs explicit connectivity; agent autonomy levels,
approvals, tool contracts, audit fields; first supported storefront modules and offer types; which milestones receive
the work.

## 17. Non-goals

No roadmap change or delivery date by the paper itself (superseded for placement only by the Owner's instruction of
2026-12-19); no eight codebases or per-category storefronts; no mandatory layout editor (counter retail and many
appointment flows need none); no microservices or database-per-domain mandate; no complete hotel management,
airline reservation, clinical record, ERP / MES or fleet suite; no claim that 2D layouts enable safe robot autonomy;
no payment, tax, statutory or notification integration beyond its separate approvals; no claim that anything
described is already implemented.

*Proposed product principle: build complete, usable business capabilities — not disconnected backend features.*
