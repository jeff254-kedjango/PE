# Product documents — index

This directory holds the **product** side of the PE / Weespas programme: the Project Owner's vision documents, the
roadmap that integrates them into milestones M13 – M23, the rule for development and production data, and the
Product Capability Register.

It was created on 2026-12-17 at the Owner's instruction to integrate the product vision into the planning documents
("the integration should be from M13 to M23; make sure you capture the scope, design decisions and the relevant
decisions we made").

## What is here

| Document | What it is | Authority |
|---|---|---|
| [roadmap-m13-m23.md](roadmap-m13-m23.md) | **The integrated programme.** One section per milestone (`#m13` … `#m23`): objective, work packages, agreed / proposed / open design decisions, intended users and frontend surfaces, existing foundations, dependencies, development and production taps, acceptance approach, risks, out-of-scope | M13 – M17: existing scope, unchanged. M18 – M23: the extension; acceptance criteria **proposed — require Owner approval** (OD-46) |
| [implementation-plan-m13-m23.md](implementation-plan-m13-m23.md) | **The step-by-step implementation plan** (addendum of 2026-12-19): what of the hardening assignment, the adaptive Commerce white paper and Relay was planned or implemented, and the added work packages, steps and criteria per milestone M13 – M23 | Owner instruction of 2026-12-19; M13 – M17 hardening criteria govern as hardening criteria; M18 – M23 criteria **proposed** (OD-46, OD-62) |
| [two-tap-data-pathways.md](two-tap-data-pathways.md) | The development / production data-pathway rule | Owner direction of 2026-12-17; binding engineering design |
| [capability-register.md](capability-register.md) | The Product Capability Register: each capability with its intended user, backend, API, permissions, frontend surface, workflow, dependencies, acceptance ids and state — including backend capabilities that no user can reach | Engineering record, verified against the tree; maintained with every change |
| [source/](source/) | The Owner's documents, recorded faithfully. They are the source of every "AGREED" statement in the roadmap | The Owner's own words and statuses; a source document does not by itself approve implementation |

### Source documents

| # | Document | Subject | Used by |
|---|---|---|---|
| 01 | [Product and architecture vision](source/01-product-architecture-vision.md) | WeesStock, funding, supplier and procurement network, security and platform governance; decisions **WD-01 … WD-27**; the security acceptance table (Part K) | M18, M19, M20 |
| 02 | [Product development strategy](source/02-product-development-strategy.md) | Product opportunity, geographic expansion, country configuration, workstreams A – E, what must be proven, risks | every milestone; M18 (workstream E), M20 (country configuration) |
| 03 | [Mobile, Desktop, agentic services, integrations](source/03-mobile-desktop-agentic-integrations.md) | Mobile and Desktop, agent architecture and autonomy levels, connectors, country-aware tax and invoicing, **no orphaned backend capabilities**, the capability register | M18, M20, M23; the completeness rule of every milestone |
| 04 | [Mobility vision](source/04-mobility-vision.md) | Fleet, dispatch, pricing, multi-stop sessions, Dynamic Delivery Admission, Blocked Deliveries, Owl View, assurance, privacy, measures | M21 |
| 05 | [Weespas Relay](source/05-weespas-relay.md) | Multi-carrier parcel delivery as a delivery type within Mobility | M22 |
| 06 | [The M13 – M22 programme proposal](source/06-m13-m22-programme-proposal.md) | The ten-milestone proposal as discussed, its safeguards and the "beyond the programme" list | the mapping in [roadmap §1](roadmap-m13-m23.md#1-the-integration-m13--m23) |
| 07 | [Hardening, gap closure and capability completion assignment](source/07-hardening-gap-closure-assignment.md) | Shop Floor database authority, seed safety and location integrity, reference workflow, data origin, financial hardening, BIM, discovery, cross-service, capability review (2026-12-19) | M13 – M17 hardening work packages |
| 08 | [Adaptive POS, storefronts, spatial layouts, agent-ready operations](source/08-commerce-adaptive-pos-storefronts-layouts.md) | White paper v0.1: operating profiles, eight operating designs, storefront composition, promotions, Layout Designer, resources and availability, agent access (2026-12-19) | M18 – M21, M23 |

## How the product documents relate to the engineering roadmap

```
Owner's source documents (source/)            what the Owner said, with the Owner's statuses
        │
        ▼
roadmap-m13-m23.md                            how it is achieved: milestones, work packages, decisions, gates
        │                                     (M13–M17 by reference; M18–M23 defined here)
        ├──► 07 milestone dependencies        the engineering roadmap table and dependency graph (rows M2–M23)
        ├──► 15 Commerce plan (M7–M13)        Commerce work packages WP-C7 … WP-C13; continues in M18–M23
        ├──► 24 M17 definition                the final milestone of the original M1–M17 programme
        ├──► owner-decision register          every decision: WD-01 … WD-27 by reference, OD-46 … OD-54, statuses
        └──► milestones/M<NN>.toml + STATUS   machine-readable definitions and the generated live status
capability-register.md                        what exists and who can reach it — the gate against orphaned backend
two-tap-data-pathways.md                      which data each environment may hold
```

- **Engineering roadmap:** [07 — milestone dependencies and risk register](../insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md).
- **Commerce plan:** [15 — Commerce development plan M7 – M13](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md).
- **M17:** [24](../insar-city-digital-twin/24-m17-regional-accessibility-adaptive-security-pq-agility.md).
- **Decisions:** [owner-decision register](../insar-city-digital-twin/m5-2/owner-decision-register.md) —
  "Update — 2026-12-17".
- **Privacy:** [platform privacy policy](../privacy/README.md); the
  [M12 DPIA draft](../privacy/dpia-m12-building-condition-and-shop-floor.md).
- **Live status of every milestone:** [`milestones/STATUS.md`](../insar-city-digital-twin/milestones/STATUS.md)
  (generated by `dev/audit/pe-audit`; see [`milestones/README.md`](../insar-city-digital-twin/milestones/README.md)).
  **Status is never restated by hand in this directory.**

## Rules for editing these documents

1. **Source documents are records.** They are not edited to match the implementation. A later Owner statement is
   added as a new dated source or a dated note, never by rewriting.
2. **Statuses are the Owner's.** "AGREED", "AGREED AS PRODUCT DIRECTION", "OPEN" are quoted as written. Nothing is
   marked approved that the Owner did not decide.
3. **No invented numbers.** Thresholds come from the source documents (kept "provisional" where they say so) or
   read "to be set from baseline / pilot evidence and approved by the Owner".
4. **The register is verified, not remembered.** A row's paths must exist in the tree; a capability with no user
   surface is recorded as `NONE — orphaned`, not omitted.
5. **History is kept.** Earlier milestone scope and acceptance criteria are not reworded when a later milestone is
   added.
