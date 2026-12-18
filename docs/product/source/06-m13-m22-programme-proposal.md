# Proposed product-development programme after M12 (the M13–M22 discussion proposal)

> **Owner reference document**, supplied by the Project Owner on 2026-12-17 together with the instruction:
> **"the integration should be from M13 to M23 — make sure you capture the scope, design decisions and the relevant
> decisions we made."** This file records the proposal as discussed (ten milestones, M13–M22). The integrated
> eleven-milestone roadmap is [`../roadmap-m13-m23.md`](../roadmap-m13-m23.md); how ten became eleven is explained
> there (the proposal itself noted that Relay belongs with Mobility and needs its own acceptance gate, and that the
> agentic milestone should not be shared with it).

## 1. What the repository gave (at the time of the proposal)
Commerce is a first-class workstream across M7–M13. Existing milestones to **preserve without renumbering or
absorbing new products**:

| M | Existing objective | Why it matters later |
|---|---|---|
| M13 | Field Intelligence and Professional Verification; WP-C13 reputation, verification, disputes, Commerce acceptance | Verification, evidence, moderation, dispute foundations |
| M14 | Neighbourhood and Commerce Intelligence | Geographic context, business/service locations, licence-filtered places |
| M15 | 4D Digital Twin and Integrated Risk Intelligence | Temporal history and integrated spatial intelligence |
| M16 | Complete UX, Production Hardening and County-Wide Release | Production-ready foundation |
| M17 | Regional Accessibility, Adaptive AI-Era Cybersecurity and Post-Quantum Cryptographic Agility | Language accessibility and security evolution |

M17 was described as the final milestone of the M1–M17 plan; extending the programme is a deliberate roadmap
decision.

## 2. Proposed structure (as discussed)
- **M13–M17:** existing scope, preserved.
- **M18 — Weespas Mobile, Desktop and Product Experience.** Mobile (retrieve and preserve the earlier settled
  Mobile requirements rather than redesign); Desktop as a desktop-optimised installable **PWA** (business
  administration, inventory, procurement, financial review, branch management, reporting, supervision); shared user
  and business identities, permissions, records, APIs, workflows, notifications, approvals, transaction and audit
  information. **Deliverable: the Product Capability Register** (intended user, backend, APIs, permissions,
  frontend, workflow, acceptance evidence) — used throughout the later milestones. M16 completes the existing UX and
  release; M18 adds the separately planned Mobile and Desktop experiences (related, not duplicate).
- **M19 — Supplier Network, Procurement and WeesStock Intelligence.** Structured stock receiving through Add
  Stock; product/variant-specific supplier selection; supplier identity separate from supplier-product association;
  predictive matching; inline registration; external supplier invitation links; onboarding and identity
  verification; supplier business profiles with controlled publication; supplier discovery; evidence-based supplier
  performance; confidentiality of private supplier contacts, prices and procurement history. WeesStock
  Intelligence: business- and branch-level profiles; authoritative financial data integration; Hot / Potential /
  Quick-Growth; explainable indicators; evidence, confidence, freshness; Owner-controlled participation and
  publication. Supplier relationships contribute to analysis but never automatically become public ratings or
  investment recommendations.
- **M20 — Country-Aware Finance, Tax, Invoicing and WeesStock Funding.** A common invoicing/financial-record model
  with country adapters; Kenya first via the **eTIMS** integration path (WP-C10's disabled adapter and the
  receipt-vs-tax-invoice distinction are a foundation, not a working integration; investigate integration and
  certification; never copy Kenya's implementation to Tanzania, Uganda, DRC or Ethiopia). WeesStock Funding: Owner
  initiates → WeesStock analyses → missing information, evidence, risks identified → platform administration
  verifies and reviews → authorised approval recorded → approved opportunities visible only when the service is
  activated → campaigns, participants, commitments, settlements, obligations. Candidate families (assessed
  separately): community support; rewards and pre-orders; business lending; revenue-sharing; equity/ownership.
  Complete **simulation** with synthetic businesses, participants and simulated funds before live fundraising;
  states OFF / SIMULATION / PILOT / LIVE / SUSPENDED; suspension keeps existing obligations accessible. M20 builds
  the infrastructure; live activation is conditional on legal, regulatory, financial, custody, security and
  operational requirements.
- **M21 — Weespas Mobility: Fleet, Dispatch and Delivery Intelligence.**
  *M21-A Fleet and Intelligent Dispatch:* fleet registration; vehicle and driver management; driver invitations and
  verification; tracker/telematics integration; driver-app location; Fleet Dashboard; authorised location access;
  free basic tracking direction (costs and licensing investigated); route-compatible driver discovery; proximity and
  operating-area matching; declared routes; vehicle and package suitability; availability and capacity; opportunity
  broadcasting; fixed and negotiated pricing; buyer selection; assignment reservation and fallback.
  *M21-B Multi-Stop Delivery and Delivery Assurance:*

  | Capability | Agreed direction |
  |---|---|
  | Session start | When the rider collects the first package |
  | Session end | When the rider successfully delivers the last package |
  | Multiple deliveries | Permitted during an active session, subject to dynamic feasibility |
  | Proximity | Flexible sequencing by practical route and destination proximity |
  | Listing / Order | Preserve the recorded order of accepted deliveries |
  | Method changes | Unauthorised mid-session change from Listing / Order: proposed 20 % penalty on that session's earnings |
  | Dynamic Delivery Admission | Reassess the rider's ability for every additional delivery |
  | Blocked Deliveries | Five-second non-blocking notification + inspectable history |
  | Reassessment | Reconsider blocked opportunities when conditions change |
  | Owl View | Five-second order-specific location view with frequency controls and audit |
  | Delivery Assurance | Pickup confirmation, proof of delivery, exceptions, disputes |

  Admission accounts for all outstanding windows, pickup detours, distance, travel and handling time, route
  compatibility, traffic when reliable, capacity, package requirements, location freshness and a safety buffer —
  never an arbitrary maximum package count alone. The 20 % penalty needs precise calculation, evidence,
  notification, exception and dispute rules before automatic application; safety exceptions must be possible.
- **M22 — Weespas Relay and Agentic Services (as first tabled).** Refinement recorded in the same discussion:
  **Relay belongs inside Mobility** (a later Mobility work package with its own acceptance gate — one parcel, one
  order, multiple legs and carriers, exchange points, scheduled handover windows, arrival coordination, QR
  identification, two-party custody confirmation, condition and seal verification, missed-connection procedures,
  authorised holding, reassignment and return, continuous buyer tracking, reconciliation between legs), and the
  agentic milestone should concentrate on a **controlled first release**: Agent Control Layer;
  provider-independent model interface; approved business tools and operations; business-scoped identity and
  permissions; human approval workflows; consent and autonomy controls; usage and cost limits; activity records and
  audit; external service connectors; activation, suspension, revocation. First assistants: customer-enquiry
  preparation, marketing content preparation, business reporting, follow-up organisation. OpenRouter is a possible
  provider, not a settled dependency. Not in the first release: unrestricted plugin store, automated cold calling,
  broad voice-agent autonomy, unsupervised financial actions.

## 3. Dependency progression
M13–M17 (verification → geographic intelligence → 4D twin → production release → accessibility and security) →
M18 access experiences → M19 business supply and intelligence → M20 financial operations → M21 Mobility (Fleet →
Dispatch → Multi-stop → Relay delivery type) → agentic services operating through already implemented and
authorised workflows. **Agents are never responsible for fixing incomplete earlier functionality.**

## 4. Product completeness is a gate in every milestone
*We must build complete, usable business capabilities — not simply accumulate backend functionality.* Every
milestone requires models to: inspect the existing implementation; identify what works; identify missing backend,
API, permission, integration and frontend components; reuse rather than duplicate; implement the missing parts
within scope; expose the capability to its intended users; verify the complete user journey; report limitations
honestly. (M21 is not complete because the dispatch engine can select a rider; M19 is not complete because supplier
records exist.) The Product Capability Register is maintained across the programme.

## 5. Deliberately left beyond the programme (preserved, not forced in)
| Opportunity | Treatment |
|---|---|
| Rangeland and Pasture Intelligence | Future product programme |
| Pastoralist and livestock-specific services | Future industry capability |
| Wider Industry and Livelihood Capability Packs | Future architecture and product expansion |
| Full third-party plugin marketplace | After controlled integrations mature |
| Native Windows/macOS/Linux desktop applications | Only after the Desktop PWA demonstrates a need |
| Broad autonomous voice and cold-calling services | Future; legal, consent and operational requirements |
| Full African country-by-country expansion | Progressive, after the country operating model is proven |
| Advanced cross-border funding operations | Future; jurisdiction-specific approval |

## 6. Roadmap safeguards
1. M13–M17 are preserved: objectives, dependencies and acceptance requirements are not silently rewritten.
2. The milestones after M17 are an extension that needs explicit Owner approval to govern.
3. Every milestone is a complete product increment: backend, frontend, permissions, data, integrations and
   verification move together.
4. Complex products have internal release gates (Mobility and Relay stages; funding simulated before live; agents
   start supervised).
5. No false completion: engineering verification, real-world validation, regulatory clearance and Owner acceptance
   stay separate.

M17's wording ("final milestone") must identify it as the final milestone of the original M1–M17 programme once the
extension is recorded.

## 7. Overall recommendation (as discussed)
M18 gives people the experiences through which they use Weespas; M19 helps businesses procure, manage suppliers and
understand performance; M20 provides financial, tax and funding infrastructure; M21 makes Mobility a complete fleet
and delivery coordination service including Relay; the agentic milestone adds supervised digital workers that use
the actual capabilities built before it. Intelligent agents are never introduced before the tools and workflows they
need are dependable.
