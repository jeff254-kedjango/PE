# Integrated product roadmap — Milestones M13 to M23

> **Status: INTEGRATED PLAN recorded at the Project Owner's instruction of 2026-12-17** — *"the integration should be
> from M13 to M23; make sure you capture the scope, design decisions and the relevant decisions we made."*
>
> - **M13 – M17** keep their existing scope, order and acceptance criteria **unchanged**. This document only links to
>   them and says how the product vision uses them.
> - **M18 – M23** are the **extension** of the programme. Their scope, design decisions and dependencies are recorded
>   here from the Owner's source documents. Their acceptance criteria are **PROPOSED — they require Owner approval**
>   before they govern, and the extension as governing scope is itself an open Owner decision
>   ([OD-46](../insar-city-digital-twin/m5-2/owner-decision-register.md#od-46--approval-of-m18m23-as-governing-scope-and-of-their-acceptance-criteria)).
> - Nothing in M18 – M23 is implemented by the assignment that wrote this document. "Existing foundations" paragraphs
>   state what the repository contains at `f224fb2` (2026-12-17), verified by reading the code.
> - **Addendum of 2026-12-19 (Owner instruction).** Three further Owner documents were checked against this plan and
>   the code — the [hardening assignment](source/07-hardening-gap-closure-assignment.md), the
>   [adaptive POS / storefronts / layouts white paper](source/08-commerce-adaptive-pos-storefronts-layouts.md) and
>   [Relay](source/05-weespas-relay.md) (re-supplied). What was not planned or not implemented is added as dated
>   work packages and criteria, step by step, in the [implementation plan M13 – M23](implementation-plan-m13-m23.md):
>   hardening in M13 – M17, adaptive Commerce in M18 – M21 and M23, Relay's step sequence and AC-22-12 … 16 in M22.
>   No earlier criterion is reworded; M13 – M17 keep their existing scope and acceptance and gain hardening work
>   packages; the new M18 – M23 criteria are PROPOSED like the rest.
> - **Live status of every milestone is in
>   [`milestones/STATUS.md`](../insar-city-digital-twin/milestones/STATUS.md)** (generated). It is never restated here.
>
> Sources (the Owner's documents, recorded faithfully): [01 product and architecture vision](source/01-product-architecture-vision.md)
> (decisions WD-01 … WD-27) · [02 development strategy](source/02-product-development-strategy.md) ·
> [03 mobile, desktop, agentic, integrations](source/03-mobile-desktop-agentic-integrations.md) ·
> [04 Mobility](source/04-mobility-vision.md) · [05 Relay](source/05-weespas-relay.md) ·
> [06 the M13 – M22 programme proposal](source/06-m13-m22-programme-proposal.md) ·
> [07 hardening assignment](source/07-hardening-gap-closure-assignment.md) (2026-12-19) ·
> [08 adaptive POS, storefronts, layouts](source/08-commerce-adaptive-pos-storefronts-layouts.md) (2026-12-19).
> Companion documents: [two data pathways](two-tap-data-pathways.md) · [capability register](capability-register.md) ·
> [index](README.md). Engineering roadmap: [07](../insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md).

Contents: [0 how to read](#0-how-to-read-this-document) · [1 the mapping](#1-the-integration-m13--m23) ·
[2 rules of every milestone](#2-rules-that-apply-to-every-milestone) · [M13](#m13) · [M14](#m14) · [M15](#m15) ·
[M16](#m16) · [M17](#m17) · [M18](#m18) · [M19](#m19) · [M20](#m20) · [M21](#m21) · [M22](#m22) · [M23](#m23) ·
[3 dependencies](#3-dependency-progression) · [4 beyond the programme](#4-deliberately-beyond-the-programme) ·
[5 open decisions](#5-open-decisions-raised-by-the-extension) · [6 what this document does not change](#6-what-this-document-does-not-change)

## 0. How to read this document

Four kinds of statement are kept apart in every milestone section:

| Mark | Meaning |
|---|---|
| **AGREED** | A decision the Owner recorded as agreed in a source document. Cited by its id (WD-xx) or by document and section (e.g. *Mobility §8*). Statuses are quoted exactly as the Owner wrote them ("AGREED", "AGREED AS PRODUCT DIRECTION", "AGREED DESIGN PRINCIPLE" …). Not re-decided here. |
| **PROPOSED** | A technical choice the source documents recommend, or that engineering proposes to meet an agreed requirement. Open to review; not an Owner-approved specification. |
| **OPEN** | A specification, parameter or decision that does not exist yet. Listed with what it gates. Never filled with an invented value. |
| **Existing foundations** | What the repository contains today, with paths, and what is missing. |

Acceptance for M18 – M23 uses only tests and measures that the source documents themselves name. **No numeric
threshold is invented.** Where the source says a value is set from evidence, the criterion reads *"threshold to be
set from baseline / pilot evidence and approved by the Owner"*. Where the source gives an explicitly provisional
target, it is kept and labelled **provisional**.

Statuses, when work is later reported: PASS / FAIL / NOT RUN / BLOCKED / NOT VERIFIED / PASS WITH LIMITATIONS /
NEEDS OWNER DECISION. Engineering verification, real-world validation, regulatory clearance and Owner acceptance are
four separate states (programme proposal §6.5).

## 1. The integration: M13 – M23

**Recorded as the integration made by the lead engineer at the Owner's instruction of 2026-12-17.**

| M | Name | Origin | Definition |
|---|---|---|---|
| [M13](#m13) | Field Intelligence and Professional Verification + WP-C13 | existing | [07 §2](../insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md#2-milestone-mapping), [15 §11](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md#11-wp-c13--m13-reputation-verification-cross-platform-integration-and-commerce-acceptance) |
| [M14](#m14) | Neighbourhood and Commerce Intelligence | existing | 07 §2 |
| [M15](#m15) | 4D Digital Twin and Integrated Risk Intelligence | existing | 07 §2 |
| [M16](#m16) | Complete UX, Production Hardening and County-Wide Release | existing | 07 §2 |
| [M17](#m17) | Regional Language Accessibility, Adaptive AI-Era Cybersecurity and Post-Quantum Cryptographic Agility — *the final milestone of the original M1 – M17 programme* | existing | [24](../insar-city-digital-twin/24-m17-regional-accessibility-adaptive-security-pq-agility.md) |
| [M18](#m18) | Weespas Mobile, Desktop, Product Experience and Platform Control Plane | extension | this document |
| [M19](#m19) | Supplier Network, Procurement and WeesStock Intelligence | extension | this document |
| [M20](#m20) | Country-Aware Finance, Tax, Invoicing and WeesStock Funding | extension | this document |
| [M21](#m21) | Weespas Mobility: Fleet, Intelligent Dispatch, Multi-Stop Delivery, Dynamic Delivery Admission, Blocked Deliveries, Delivery Assurance and Owl View (Twin City Mobility view as its last stage) | extension | this document |
| [M22](#m22) | Weespas Relay — the multi-carrier delivery type **within** Mobility | extension | this document |
| [M23](#m23) | Controlled Agentic Services and Integrations | extension | this document |

**Why the ten-milestone proposal became eleven.** The proposal the Owner supplied ran M13 – M22 and first tabled
"M22 — Weespas Relay and Agentic Services" as one milestone. The same discussion refined it: Relay belongs inside
Mobility as a later Mobility work package **with its own acceptance gate**, and the agentic milestone should
concentrate on a controlled first release and not be shared with Relay
([proposal §2, M22](source/06-m13-m22-programme-proposal.md)). The Owner then asked for the integration to run
M13 – M23. Relay therefore takes M22 — next to Mobility, depending on M21, with its own gate — and the agentic
milestone is M23. No other milestone moved.

**One addition to M18, and why.** The proposal's M18 is "Mobile, Desktop and Product Experience". The integration
adds to it the cross-platform foundations that workstream E of the
[strategy](source/02-product-development-strategy.md) describes — the Platform Administration control plane and
feature states, the data and action classification matrix, sensitive-action reauthentication, the encryption and
key-management architecture decision, independent audit checkpoints, export controls and backup / restore proof.
They are sequenced early because M19 – M23 all depend on them: supplier data needs classification and export
control, funding needs activation states and operation-bound reauthentication, Mobility needs purpose-separated
location permissions, agents need a control plane to be activated and suspended in. Building them after the products
that need them would mean retrofitting security, which the vision rules out ("security requirements are product
acceptance requirements, not optional hardening" — vision Part K).

**Addendum of 2026-12-19 — work added to M13 – M23 at the Owner's instruction** (detail, steps and criteria:
[implementation plan](implementation-plan-m13-m23.md); the dependency graph is unchanged):

| M | Added | From |
|---|---|---|
| M13 | H13-GAP gap register · **H13-SF Shop Floor authority and database security (critical)** · H13-SEED sales network guard, exact-point rerun protection, seeding least privilege, read-only reconciliation of run `75ba61c48a00fe88` · H13-REF reference workflow and identity review cases · H13-FIN financial capability hardening · H13-ORIG data origin — AC-13H-1 … 17, OD-59, OD-60 | 07 |
| M14 | H14 discovery and urban-analysis integrity — AC-14H-1 … 3 | 07 §4, §8 |
| M15 | H15-BIM modular, defensible BIM pipeline — AC-15H-1 … 4, OD-61 | 07 §7 |
| M16 | H16 cross-service reliability, complete journeys, capability review, production refusal of synthetic data — AC-16H-1 … 4 | 07 §4, §9, §10 |
| M17 | H17 continuous database-boundary drift detection — AC-17H-1 | 07 §3 |
| M18 | M18-L operating profiles and reuse map · M18-M storefront composition and facets · M18-N staff workspace and Counter & Retail POS — AC-18C-1 … 6, OD-62 | 08 Phases 0, 1, 4, 6 |
| M19 | M19-D resources and availability · M19-E POS Layout Designer · M19-F table service · M19-G production and work orders — AC-19C-1 … 7 | 08 Phases 2, 3, 6, 7 |
| M20 | M20-G promotion engine · M20-H wholesale and project trade · M20-I accommodation · M20-J appointment and queue — AC-20C-1 … 5 | 08 Phases 5, 7 |
| M21 | M21-D seat and ticketing · M21-E rental and asset — AC-21C-1 … 3 | 08 Phases 6, 7 |
| M22 | Relay step sequence R1 – R8; AC-22-12 … 16 (matching rule, coordination and waiting limits, operator integration, recipient verification, success measures) | 05 |
| M23 | M23-H agent access to resources and layouts · M23-I robotics-readiness assessment — AC-23C-1 … 3 | 08 Phase 8, §9 |

## 2. Rules that apply to every milestone

These are the Owner's rules. They are stated once here and referenced by each section.

1. **No orphaned backend capability** (integrations §8; proposal §4). Every capability has a traceable path:
   user need → product capability → backend / domain service → API or controlled operation → permissions → frontend
   experience → user action → observable result → acceptance evidence. An endpoint or a passing backend test is not
   delivery. Each section names the intended users and the required frontend surfaces. The
   [capability register](capability-register.md) records the state of each capability.
2. **Investigate, then implement; do not rebuild** (integrations §8 – §9). Inspect the existing implementation, reuse
   it, implement the missing parts within scope. Never build a parallel identity, permission, media, document or
   financial authority.
3. **Two data pathways** ([two-tap rule](two-tap-data-pathways.md)). Every capability is built and exercised on the
   development tap with synthetic data and simulation. The production tap is gated separately by real data,
   regulatory clearance and Owner activation. Missing real data never stops development work.
4. **Regulatory and operational approval govern live operation; they do not postpone engineering** (WD-11).
5. **Security is designed into the foundation** (WD-24 … WD-27; vision Part F, Part K). Core security, privacy and
   financial controls are established throughout the milestones and are **not deferred to M17** (strategy §4).
6. **Kenya is one country configuration**, never the hard-coded platform model (strategy §3; integrations §7, §12;
   Mobility §22).
7. **Analytical outputs are evidence, not guarantees** (strategy §7). A Hot business is not a guaranteed investment;
   a supplier association is not reliability; an InSAR indicator is not a safety certificate.
8. **Agents never repair incomplete earlier functionality** (proposal §3) and **AI never independently approves
   permissions or financial actions** (integrations §5; M17 workstream C).
9. **Complex products have internal release gates** (proposal §6.4): Mobility and Relay in stages, funding simulated
   before live, agents supervised first.
10. **No false completion** (proposal §6.5). Engineering verification, real-world validation, regulatory clearance
    and Owner acceptance stay separate.

---

<a id="m13"></a>

## M13 — Field Intelligence and Professional Verification + WP-C13

*Existing milestone. Scope and acceptance criteria unchanged; this section links and explains its role.*

- **Objective.** As [07 §2](../insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md#2-milestone-mapping)
  row 13: credential records, assignments, the evidence workflow, object-storage evidence and the general audit log
  in use; the proposed adaptive data-contribution platform (ADR-0014, OD-21).
  **WP-C13** ([15 §11](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md#11-wp-c13--m13-reputation-verification-cross-platform-integration-and-commerce-acceptance)):
  reviews verified / unverified, replies, moderation, disputes; attachment quarantine unified with the evidence
  workflow; Commerce end-to-end suites in CI; Commerce acceptance.
- **Scope (work packages).** As defined in 07 and 15 §11 — not restated.
- **Design decisions.** AGREED / OPEN items are those of 15 §11 and the register: OD-38 (reviews — M11 scope decided
  2026-12-16; unverified content, moderation, ranking and disputes open for M13), Q-06 (dispute SLA and
  adjudicator), R-04 (credential verification), OD-21 (data-contribution platform).
- **Intended users and surfaces.** Professionals (credential, assignment, evidence — Web); property owners (grant
  and review — Web); customers and shops (reviews, replies, disputes — Web, later Mobile / Desktop from M18);
  moderators and platform staff (moderation and dispute queues — admin).
- **Existing foundations.** Verified reviews (one per settled order) in `commerce/routers/reviews.py`; the M12
  building-condition evidence lifecycle stops at an integration boundary for professional verification
  (assignment M12-COND-6) — M13 supplies the verified credential and the asset assignment it waits for. The shop-floor
  attachment quarantine of WP-C12 is the one M13 unifies with the evidence quarantine.
- **Why it matters later.** Verification, evidence, moderation and dispute foundations are reused by supplier
  verification and identity claiming (M19), funding review and complaints (M20), driver / carrier verification and
  delivery disputes (M21, M22) — proposal §1.
- **Dependencies.** M12; credential source (R-04); OD-38, Q-06, OD-21.
- **Development tap / production tap.** Development: synthetic credentials, assignments and reviews, labelled;
  synthetic reviews never count in genuine ratings. Production: real credential verification (R-04), real
  professionals, the dispute SLA decision.
- **Acceptance.** Existing approved criteria: 05 §6.9 and access-control tests per category (07 §2);
  **AC-C13-1 … 5** (15 §11) — every agreed feature F-01 … F-55 PASS or waived. Not rewritten here.
- **Out of scope.** Anything of M18 – M23.
- **Added 2026-12-19 (Owner instruction).** Hardening work packages H13-GAP, H13-SF, H13-SEED, H13-REF, H13-FIN,
  H13-ORIG with criteria AC-13H-1 … 17 and decisions OD-59, OD-60 — [implementation plan](implementation-plan-m13-m23.md#m13-h). They are inputs to
  AC-C13-5 (Commerce security review closed); the existing scope and criteria above are unchanged.

<a id="m14"></a>

## M14 — Neighbourhood and Commerce Intelligence

*Existing milestone. Unchanged.*

- **Objective and scope.** 07 §2 row 14: business / service locations linked to buildings; licence-filtered
  third-party places. Per OD-39 (decided, option A, 2026-12-16) M14 owns **third-party** place and service discovery
  under its own source licensing and may consume WP-C11's public discovery contract `pe-commerce-discovery/1`;
  Commerce's own shops stay with WP-C7 / WP-C11.
- **Intended users and surfaces.** Customers and residents (neighbourhood context on the map and in discovery —
  Web); businesses (context of their area).
- **Existing foundations.** The discovery contract and its frontends (see the
  [capability register](capability-register.md), discovery rows). No third-party place data is acquired.
- **Why it matters later.** Geographic context for location launch-readiness (strategy §2.1), supplier discovery by
  area (M19) and operating-area intelligence (M21). **Essential product rule (strategy §1.1): ordinary Commerce
  discovery does not depend on a verified building identity**; M14 does not change that.
- **Dependencies.** M5; DS-COM-001 licence verification.
- **Development tap / production tap.** Development: synthetic or fixture places, labelled. Production: per-feature
  licence check at 100 % (07 §2).
- **Acceptance.** Existing: per-feature licence check 100 % (DS-COM-001). Not rewritten.
- **Added 2026-12-19 (Owner instruction).** H14 discovery and urban-analysis integrity, AC-14H-1 … 3 — [implementation plan](implementation-plan-m13-m23.md#m14-h).

<a id="m15"></a>

## M15 — 4D Digital Twin and Integrated Risk Intelligence

*Existing milestone. Unchanged.*

- **Objective and scope.** 07 §2 row 15: history APIs, temporal comparison, integrated risk with coverage-aware
  composition.
- **Intended users and surfaces.** Residents, owners, professionals and institutions through the Twin viewer (Web);
  later consumed read-only by Mobile / Desktop (M18).
- **Why it matters later.** Temporal history and integrated spatial intelligence (proposal §1). It is **not** a
  prerequisite of M19 – M23: the Twin enriches Commerce and Mobility and never gates them (strategy §8; Mobility §11,
  §15).
- **Dependencies.** M6, M7, M8, M9, M10, M13.
- **Development tap / production tap.** Development: synthetic and development-identity data, labelled. Production:
  real hazard, InSAR and infrastructure inputs; "never 'safe' from missing inputs".
- **Acceptance.** Existing: bi-temporal correctness tests; never "safe" from missing inputs (07 §2). Not rewritten.
- **Added 2026-12-19 (Owner instruction).** H15-BIM, a modular, defensible BIM pipeline extending M12-BIM-1 … 7,
  AC-15H-1 … 4 and OD-61 — [implementation plan](implementation-plan-m13-m23.md#m15-h).

<a id="m16"></a>

## M16 — Complete UX, Production Hardening and County-Wide Release

*Existing milestone. Unchanged.*

- **Objective and scope.** 07 §2 row 16: containerised deployment, gateway wiring (including Commerce), HA, SLO
  monitoring, security review, removal of development seed credentials.
- **Relation to M18.** M16 completes the **existing** user experience and the production release. M18 adds the
  separately planned Mobile and Desktop experiences. They are related and not duplicates (proposal §2). M16's
  disaster-recovery drill and penetration test are inputs to M18's backup / restore proof and security acceptance,
  not substitutes for them.
- **Intended users and surfaces.** Every existing user group on the released Web product; operators (deployment,
  monitoring).
- **Dependencies.** All earlier milestones.
- **Development tap / production tap.** M16 is where the production tap is first operated as a release. The two-tap
  rule's production refusals (server-side exclusion of anything synthetic) are part of what it hardens.
- **Acceptance.** Existing: 05 P-01 – P-13 measured and passing; DR drill; penetration test (07 §2). Not rewritten.
- **Added 2026-12-19 (Owner instruction).** H16 cross-service reliability, complete commercial journeys in the
  browser, the capability review and production refusal of synthetic data, AC-16H-1 … 4 — [implementation plan](implementation-plan-m13-m23.md#m16-h).

<a id="m17"></a>

## M17 — Regional Language Accessibility, Adaptive AI-Era Cybersecurity and Post-Quantum Cryptographic Agility

*Existing milestone. Unchanged in scope and acceptance. Its position wording is clarified: M17 is the **final
milestone of the original M1 – M17 programme**; the programme now continues with M18 – M23.*

- **Objective and scope.** [24](../insar-city-digital-twin/24-m17-regional-accessibility-adaptive-security-pq-agility.md):
  workstreams A (five initial locales), B (informed location consent), C (adaptive security and
  compartmentalisation), D (post-quantum agility).
- **Relation to the vision.** The initial locales (en-KE, sw-TZ, fr-CD, so-SO, am-ET) align directionally with the
  regional ambition; they are an accessibility foundation, not regional language coverage or proof of country
  readiness (strategy §4).
- **Relation to M18 — core security is not deferred to M17.** M17-C *adapts and compartmentalises* a platform whose
  core controls already exist. The core controls the product vision requires — classification of data and actions,
  sensitive-action reauthentication, the encryption and key-management architecture, independent audit checkpoints,
  export controls, backup / restore proof, the platform control plane — are **M18** work packages
  ([M18-D … M18-J](#m18)). Where M18 is built before M17 is finished, M17-C and M17-D build on M18's key-management
  architecture and audit checkpoints and do not redefine them; where M17 work exists first, M18 reuses it. Neither
  milestone's acceptance criteria are changed by this note. M17-C's rule that **AI never independently approves
  permissions or financial actions** is the same rule M23 applies.
- **Dependencies.** As 24 §6. M17 does not depend on M18 – M23, and no M18 – M23 work package is moved into M17.
- **Acceptance.** Existing: AC-17A-1 … 8, AC-17B-1 … 7, AC-17C-1 … 8, AC-17D-1 … 7 (24). Not rewritten.
- **Added 2026-12-19 (Owner instruction).** H17 continuous database-boundary drift detection, AC-17H-1 —
  [implementation plan](implementation-plan-m13-m23.md#m17-h).

---

<a id="m18"></a>

## M18 — Weespas Mobile, Desktop, Product Experience and Platform Control Plane

*Extension. Acceptance criteria below are proposed — they require Owner approval.*

> **Added 2026-12-19 (Owner instruction).** Adaptive Commerce foundations (white paper Phases 0, 1, 4 and the Counter & Retail design): M18-L, M18-M, M18-N, AC-18C-1 … 6, OD-62 — [implementation plan](implementation-plan-m13-m23.md#m18-c).
> PROPOSED, requires Owner approval.

### Objective

Give people the experiences through which they use Weespas — **Mobile** as the business companion and **Desktop** as
the business workstation, on one platform with the same identities, records, permissions and workflows — and
establish the cross-platform control and security foundations that M19 – M23 depend on.

### Scope — work packages

| ID | Work package | Content |
|---|---|---|
| M18-A | Weespas Mobile | Orders and stock; notifications; responding to customers; approving proposed actions; routine activities; branch activity; location-aware services; (later) supervising agents (integrations §2). Retrieve and preserve the earlier settled Mobile requirements rather than redesign (proposal §2) — see *missing* below |
| M18-B | Weespas Desktop | A desktop-optimised web experience installable as a **PWA**, sharing the existing platform and backend: business and branch administration; catalogue and bulk product management; inventory and procurement; supplier relationships; financial review and reconciliation; performance analysis; customer and order administration; employees and permissions; marketing; (later) agent configuration and supervision |
| M18-C | Product Capability Register — operational | The register ([capability-register.md](capability-register.md)) maintained as the central traceability matrix and used as a gate: every capability has an intended user, a frontend surface and acceptance evidence; orphaned capabilities found are closed or scheduled |
| M18-D | Platform Administration control plane and feature states | Per-service feature state OFF / SIMULATION / PILOT / LIVE / SUSPENDED, **refused by the backend** when disabled; activation and suspension recorded with actor, scope, date, conditions and evidence; separation of duties; the control plane itself under strong access protection, reauthentication and audit (vision §6, §28 – §29) |
| M18-E | Data and action classification matrix | Classification catalogue (Public · Business-private · Sensitive / confidential · Restricted / critical) and the access matrix role × business scope × classification × operation, covering data **and actions** — view, edit, export, delete, assign permissions, authorise transactions (vision §26) |
| M18-F | Sensitive-action reauthentication | Backend-verified fresh authentication; short-lived grant scoped to the protected action; server re-checks current authority and permission; operation binding for critical actions; inactivity lock for sensitive screens; revocation on password change, recovery or session revocation; failed attempts recorded and rate-limited (vision §24 – §27) |
| M18-G | Encryption and key-management architecture decision | The architecture for encryption in transit, at rest, in backups and at field level for particularly sensitive data; authenticated and envelope encryption with independently managed keys; key generation, storage, rotation, revocation, recovery, compromise response, destruction (vision §18). Deliverable is the **decided architecture and its first implementation scope**; the KMS provider is an Owner decision (OD-48) |
| M18-H | Independent audit checkpoints | Audit evidence protected independently of the database it describes — a hash chain held only in the same database is insufficient against a full rewrite (vision §19) |
| M18-I | Export controls and extraction monitoring | Restricted bulk exports; narrow API responses; export permission checks; rate limits; additional authentication for sensitive exports; audit of exports and downloads; unusual-access detection; limits on enumeration and harvesting (vision §21) |
| M18-J | Backup and restore proof | Encrypted backups, separate credentials, immutable or offline copies, independent recovery access, regular restoration tests, integrity checks after restore (vision §22). "A backup is reliable only once restoration is demonstrated" |
| M18-K | Monitoring and incident response records | Structured records of authentication, sensitive access, authorisation decisions, permission changes, administrative actions, feature activation / suspension, exports and key operations; defined processes for account, service and key compromise, data exposure, ransomware, suspicious exports (vision §23) |

### Design decisions

**AGREED**

- One platform, multiple experiences; Mobile and Desktop never hold separate versions of business information; an
  activity started on one device continues on another under the same permissions (integrations §2, §13.1).
- Platform administration can enable and disable individual features and services (**WD-09**, AGREED); a disabled
  service is refused by the backend — a capability is never a frontend button mistaken for control (vision §6).
- Suspension preserves obligations (vision §6).
- Strong encryption, data integrity, restricted access, monitoring and recovery (**WD-24**, AGREED SECURITY
  DIRECTION). Assume breach (vision §17, AGREED).
- Reauthentication before protected information and sensitive operations, across **every** user level — Owners,
  Managers, Staff, Customers, Suppliers, platform administrators (**WD-25**, AGREED SECURITY DIRECTION; vision §24).
- Sensitive data and actions classified by role, business scope and operation (**WD-26**, AGREED DESIGN
  REQUIREMENT).
- **Reauthentication never grants new permissions** (**WD-27**, AGREED DESIGN PRINCIPLE). Existing permissions still
  apply after a successful reauthentication.
- Platform administration has no automatic access to private business information; exceptional access needs a
  legitimate purpose, controlled authorisation and an audit record (vision §20). An administrator has no automatic
  authority to release money (vision §29).
- The Product Capability Register is a deliverable of this milestone and is used throughout the later ones
  (proposal §2; integrations §8).

**PROPOSED** (vision §39; integrations §2 — recommendations, not Owner-approved specification)

- The five feature states OFF / SIMULATION / PILOT / LIVE / SUSPENDED (the direction is agreed; "exact model to be
  specified" — vision §6).
- Desktop as an installable PWA first; native Windows / macOS / Linux only when demonstrated requirements justify it.
- Short-lived, operation-scoped reauthentication grants; passkeys / MFA for high-risk actions; independent approval
  for the most consequential operations; transaction authorisation that shows amount, destination and purpose.
- Envelope encryption with independently managed keys; append-only records + guards + cryptographic integrity +
  independently protected audit; restricted exports, anomaly detection, scoped service identities, independent
  backups.
- External security verification standards as the acceptance basis (NIST SP 800-63B-4, NIST SP 800-207, OWASP ASVS
  5.0 — design references, not claimed compliance; vision Part L).
- Engineering proposal: feature state is enforced at the same layer as permissions (a service that is not LIVE or
  PILOT for the caller's environment refuses before any domain operation runs), and a state change is an
  append-only, attributable record — reusing the Owner-decision verification mechanism where the change is an Owner
  decision ([financial-authority](../commerce/financial-authority.md)) rather than building a second authority.

**OPEN** (vision §40 "Security"; integrations §14)

- The classification catalogue and the access matrix themselves; which views need reauthentication; validity
  periods and inactivity locks; the password / passkey / MFA policy.
- The encryption architecture and **KMS provider** (OD-48); key recovery, rotation and compromise procedures.
- The audit checkpoint architecture; export thresholds; backup and recovery targets.
- Security test thresholds and the penetration-testing scope; performance budgets.
- Scope and implementation of Desktop; whether native desktop applications are ever needed.
- The **earlier settled Mobile requirements** — referred to by the proposal but not recorded anywhere in the
  repository (searched 2026-12-17). The Owner is asked to supply them (OD-53); until then M18-A's detailed scope is
  open and nothing is redesigned in their place.
- Structure and ownership of the Product Capability Register beyond this first version.

### Intended users and required frontend surfaces

| User | Mobile | Desktop | Web | Admin |
|---|---|---|---|---|
| Business Owner | approvals, orders, stock, notifications, branch activity | full administration, finance review, permissions | existing | — |
| Manager / Staff (within duty profile) | orders, stock, customer replies | catalogue, inventory, procurement | existing | — |
| Customer | discovery, orders, receipts, chat | — | existing | — |
| Platform administrator | — | — | — | feature states, activation records, audit, incident and export review (**new surface**) |
| Every user category | reauthentication prompt, inactivity lock | same | same | same, with stronger verification |

No-orphaned-capability rule: a feature state that exists only as a database row, or a reauthentication grant that no
screen can request, is not delivered.

### Existing foundations (verified at `f224fb2`) and what is missing

- **Web frontend.** `weespas-frontend/` is a responsive React web application (mobile navigation in
  `weespas-frontend/src/components/layout/MobileBottomNav.tsx`). **No PWA exists**: no web manifest, no service worker, no
  `vite-plugin-pwa`. **No native or hybrid mobile application exists** anywhere in the repository (no React Native,
  Expo, Capacitor, Flutter, Android or iOS project).
- **Permissions and isolation.** Owner / Manager / Staff with default deny (`commerce/core/permissions.py`,
  [permission catalogue](../commerce/permission-catalogue.md)); row-level security forced on every Commerce table
  (`commerce/core/rls_operations.py`, `rls_governance.py`, `rls_financial.py`;
  [tenant isolation](../commerce/tenant-isolation.md)). These are extended, not replaced.
- **Owner-decision verification.** A Project-Owner-signed decision verified by PostgreSQL gates financial authority
  ([financial-authority](../commerce/financial-authority.md)); no key is registered, default deny is in force.
- **Reauthentication.** Only one narrow case exists: a contact (phone) change requires the password again
  (`ERR_REAUTH_REQUIRED` in `weespas/routers/me.py`). There is **no** general sensitive-action reauthentication
  framework, no operation-bound grant, no inactivity lock.
- **Feature control.** **None.** No feature-state or feature-flag mechanism exists in `commerce/`, `weespas/`,
  `twin/` or `mobility/`. Environment settings (the two taps) are the only switch.
- **Encryption.** TLS settings and gpg-encrypted database backups (`ops/backup/pg_backup.py`); a Fernet seal for
  queued one-time codes derived from the application secret (`weespas/services/otp_service.py`). There is **no**
  shared field-level encryption or key-management architecture.
- **Audit.** Hash-chained, append-only records exist per domain (Commerce financial records and receipts; Weespas
  notification audit; Twin restricted-access audit). They live in the databases they describe: there is **no**
  independently protected audit checkpoint.
- **Backups.** `ops/backup/pg_backup.py`, `pg_restore_drill.py`, `media_archive.py` and [`ops/README.md`](../../ops/README.md)
  exist; the restore drill is the foundation of M18-J.
- **Platform administration.** Weespas has staff / admin routes and pages (`weespas/routers/admin.py`, `staff.py`;
  `weespas-frontend/src/pages/AdminPage.tsx`, `StaffPage.tsx`). They are not a control plane for services.
- **Capability register.** First version written with this roadmap.

### Dependencies

- **Milestones.** M16 (the released interface and deployment; its DR drill and penetration test). M17 where it
  exists first (compartment map, key lifecycle). M7 – M13 Commerce capabilities are what Mobile and Desktop expose.
- **Owner decisions.** OD-46 (extension as governing scope), OD-48 (KMS provider), OD-53 (Mobile requirements),
  OD-23 (exceptional access and its audit record), OD-25 (contact disclosure, staff scopes), OD-24 (retention).
- **External.** An independent penetration tester; a KMS / HSM service if one is chosen; app-store accounts only if
  a store-distributed mobile application is decided.

### Development tap and production tap

- **Development tap.** The control plane, feature states, classification matrix, reauthentication and export
  controls are built and tested on disposable databases with synthetic accounts and businesses. SIMULATION is the
  state in which later milestones run their simulated workflows. Key management is exercised with development keys
  that are never production keys. Restore proof is run on disposable clusters.
- **Production tap gated by.** The KMS provider decision and provisioning; the Owner's approval of the
  classification matrix and reauthentication policy; an independent penetration test; a demonstrated restore of a
  production-class backup; the Owner's activation of each feature state. PILOT and LIVE exist only on the production
  tap.

### Acceptance approach — PROPOSED, requires Owner approval

Taken from the vision's own security acceptance table (Part K) and the completeness rule (integrations §8 – §9).

| Proposed id | Test (source) | Expected outcome (source) |
|---|---|---|
| AC-18-1 | Database backup stolen | Sensitive fields unreadable without separately protected keys |
| AC-18-2 | Staff acts outside its duty profile | Denied regardless of successful reauthentication |
| AC-18-3 | Attacker holds an ordinary session | Cannot perform sensitive operations without fresh verification |
| AC-18-4 | Administrator leaves a signed-in computer | Sensitive areas lock and require fresh authentication |
| AC-18-5 | Attacker alters a financial or stock event | Refused, or tampering independently detectable |
| AC-18-6 | Attacker inserts an unauthorised event | Backend, permission and database guards refuse it |
| AC-18-7 | Attacker deletes audit history | Independent audit evidence remains |
| AC-18-8 | Reauthentication succeeds, permission missing | Still denied |
| AC-18-9 | Reauthentication evidence reused for another transaction | Refused where operation-specific |
| AC-18-10 | One application service compromised | Access limited to its authorised resources |
| AC-18-11 | Primary database destroyed | Independent backup supports verified recovery |
| AC-18-12 | A disabled (OFF) or SUSPENDED service is called directly | Backend refuses; under SUSPENDED existing obligations remain manageable |
| AC-18-13 | Feature activation or suspension | Recorded with actor, scope, date, conditions and evidence; not alterable by a single low-authority administrator or by unrestricted database access |
| AC-18-14 | Mobile and Desktop | The intended user can find, reach and complete each in-scope capability on the relevant surface; the same records and permissions apply on both; an activity started on one continues on the other |
| AC-18-15 | Capability register | Every existing capability has an intended user, a frontend surface (or a recorded reason and schedule) and acceptance evidence; no unrecorded orphan |

Measured values — reauthentication validity, inactivity lock time, export thresholds, recovery time and point
objectives, performance budgets — are **OPEN: threshold to be set from baseline evidence and approved by the
Owner**. Acceptance methods (vision Part K): automated security tests; database permission tests; authentication
and session tests; reauthentication and transaction-authorisation tests; threat modelling; independent penetration
testing; recovery / restoration tests; performance under realistic concurrency.

### Risks and safeguards

| Risk | Safeguard |
|---|---|
| Over-reliance on one administrator (strategy §7) | Strong authentication, scoped permissions, independent approvals, tamper-evident audit; no single configuration change bypasses funding, financial or security controls |
| Feature state implemented only in the interface | AC-18-12: refusal tested by calling the backend directly |
| Reauthentication mistaken for authorisation | WD-27; AC-18-2, AC-18-8 |
| Encryption treated as the whole of security | Vision §17 – §18: encryption protects confidentiality only; integrity, authorisation, monitoring and recovery are separate mechanisms; an application authorised to decrypt can be abused, so independent access controls remain |
| Mobile and Desktop diverge into separate data | One backend and one set of records (AGREED) |
| Mobile scope redesigned from memory | OD-53: the settled requirements are supplied by the Owner |
| Launching too many capabilities at once (strategy §7) | Shared foundations here; distinct journeys and acceptance criteria per product in M19 – M23 |

### Out of scope

Native Windows / macOS / Linux desktop applications (only after the Desktop PWA demonstrates a need); agent
configuration screens beyond the placeholders M23 fills; any change to M16 or M17 acceptance.

---

<a id="m19"></a>

## M19 — Supplier Network, Procurement and WeesStock Intelligence

*Extension. Acceptance criteria below are proposed — they require Owner approval.*

> **Added 2026-12-19 (Owner instruction).** Resources and availability, the POS Layout Designer, table service and production: M19-D … G, AC-19C-1 … 7 — [implementation plan](implementation-plan-m13-m23.md#m19-c).
> PROPOSED, requires Owner approval.

### Objective

Help businesses receive stock properly, structure and grow supplier relationships, discover suppliers and invite
those not yet on Weespas; and help businesses understand and demonstrate their performance at business and branch
level, with explainable evidence.

### Scope — work packages

| ID | Work package | Content |
|---|---|---|
| M19-A | Structured stock receiving | The plus (+) **Add Stock** action opens a stock-receiving form: quantity received; supplier name; supplier phone and / or email; optional notes. Product / variant-specific supplier selection in a searchable dropdown; inline **Add Supplier**; predictive matching with a plus (+) **Add Existing** action; a separate **supplier-product association** that carries no price; an idempotent stock-receipt event on the existing append-only inventory ledger; operations kept distinguishable — receipt, stock count, correction, damaged / lost, customer return, return to supplier, branch transfer, other authorised adjustments (vision §8 – §11) |
| M19-B | Supplier Network and invitations | Trader-initiated invitation link and Weespas-assisted invitation (kept distinguishable); invitation security; supplier onboarding and business verification; safe claiming or creation of the supplier's own Weespas identity; supplier business profile with supplier-controlled publication; supplier discovery; product supply intelligence; evidence-based supplier performance (vision §12 – §14) |
| M19-C | WeesStock Intelligence | Business-level and shop / branch-level performance profiles; an authoritative, versioned financial source contract; the Hot / Potential / Quick-growth categories with explanation — supporting evidence, time period, confidence, known limitations; Owner-controlled participation and publication (vision §2 – §3) |

### Design decisions

**AGREED**

- Add Stock presents a structured stock-receiving form (**WD-12**) recording quantity, supplier and supplier contact,
  with an optional note (**WD-13**).
- Supplier suggestions are filtered by the selected product / variant (**WD-14**). Receiving Reebok shoes shows
  Reebok suppliers, not every Nike or Adidas supplier.
- A supplier may be associated with multiple products without duplicate supplier records (**WD-15**); registered
  once per business.
- The trader can add a supplier inline during stock receipt (**WD-16**); existing matches appear as predictive
  suggestions with an Add Existing action (**WD-17**).
- **Supplier-product association is separate from supplier pricing** (**WD-18**). A supplier may supply a product
  with no purchase price recorded; no invented price is required.
- A receipt is never disguised as an unrestricted manual adjustment; the existing append-only ledger is extended,
  not bypassed; a repeated request never increases stock twice (vision §11).
- Supplier intelligence — which suppliers supply which products (**WD-19**, AGREED AS PRODUCT DIRECTION).
- Traders can invite suppliers who are not yet Weespas members (**WD-20**), through a shareable invitation
  comparable to WhatsApp's invitation link (**WD-21**).
- Supplier records and procurement information stay private to the recording business (**WD-22**, AGREED DESIGN
  PRINCIPLE). One business never sees another's supplier contacts, quantities, prices or procurement history.
- **Supplier record ≠ Weespas supplier identity ≠ public supplier profile** (**WD-23**, AGREED DESIGN DIRECTION). A
  private record never automatically becomes a public profile.
- One trader's private record is never automatically a public supplier rating (vision §12). An association with
  many shops is never presented as proof that a supplier is reliable (strategy §1.3).
- Automated promotional outreach is not authorised merely because a supplier's phone or email was entered for
  procurement; the lawful basis of each invitation method is established before live outreach (vision §13).
- The existing Manager / Staff invitation, which names an already registered Weespas identity, is **not sufficient**
  for supplier invitations; this is a separate capability (vision §13).
- WeesStock combines business intelligence and discovery with a separate funding capability (**WD-01**); supports
  business-level and shop / branch-level performance (**WD-02**); initial categories Hot, Potential, Quick Growth
  (**WD-03**, AGREED AS PRODUCT DIRECTION).
- **Listing is a deliberate act of consent by the Business Owner**; participation in discovery is separate from
  applying to raise funds (**WD-08**). A category label never by itself qualifies a business to raise funds
  (vision §4).
- **Insufficient evidence is never treated as poor performance** (vision §2). A projected branch is a projection,
  never existing trading history (vision §3).
- The public profile exposes only information approved for publication; private customer identities, private
  supplier information, purchase prices, detailed stock quantities and confidential financial records never become
  public because a business listed itself (vision §2).
- Supplier information is evidence supporting analysis; it never automatically determines a funding outcome
  (vision Part E).

**PROPOSED** (vision §39)

- Secure invitation tokens: unpredictable, with expiry, revocation, duplicate protection, attribution, abuse
  prevention and rate limits, protection against account enumeration and contact disclosure.
- A separate supplier-product relationship table beside the existing priced `SupplierPrice`.
- Engineering proposal: the stock-receipt event reuses the existing idempotency mechanism (`pe-fin-idem/1`-style
  request fingerprints) so that a replay with a different payload is rejected rather than treated as safe.

**OPEN** (vision §40; WD-04)

- **WD-04 — exact category definitions, calculations and thresholds (OPEN).** Confidence rules; public versus
  private fields; business and branch listing scopes.
- The **authoritative financial source contract** — the present contract `pe-commerce-financial-record/1` consumes
  legacy receipts only (see foundations); OD-32 stays an Owner matter.
- Final receipt-form fields and validation; product-level versus variant-level relationships; duplicate-matching
  rules.
- Supplier verification and identity claiming; public profile fields; invitation expiry, status and attribution;
  **whether Weespas-assisted SMS / email is in the first release**; performance evidence and publication rules.

### Intended users and required frontend surfaces

| User | Surface |
|---|---|
| Trader — Owner, Manager, Staff within duty profile | Add Stock receiving form with supplier selection, inline registration and Add Existing (Mobile and Desktop / Web); procurement history; Invite Supplier with link sharing and invitation status |
| Supplier (invited, not yet a member) | Invitation landing, registration, business verification, claim or create the supplier identity (Web / Mobile) |
| Supplier (member) | Own profile and publication choices; what is visible to whom (Desktop / Web) |
| Business Owner | WeesStock participation and publication consent; business and branch profiles; the explanation of each category (Desktop / Web; summary on Mobile) |
| Signed-in discoverer | Supplier discovery; WeesStock business discovery with evidence, period, confidence and limitations (Web / Mobile) |
| Platform administrator | Supplier verification queue; invitation abuse monitoring; feature state of supplier discovery, invitation dispatch and WeesStock Intelligence (admin, M18-D) |

### Existing foundations (verified at `f224fb2`) and what is missing

- **Inventory.** `commerce/models/operations.py` — `InventoryLedger` (append-only, guarded), `Supplier`,
  `SupplierPrice`, `StockTransfer`; `commerce/services/inventory.py`; `commerce/routers/inventory.py`;
  `commerce/core/rls_operations.py`. Frontend: `weespas-frontend/src/components/trade/seller/ops/InventoryPanel.tsx`
  and `weespas-frontend/src/pages/SuppliersPage.tsx`. Detail per endpoint: [capability register](capability-register.md).
- **Missing for M19-A.** A supplier-product association without a price (`SupplierPrice` carries pricing and is not
  a substitute — vision Part I); product-filtered, searchable supplier selection in the receiving action; inline
  supplier creation inside it; predictive matching; a distinct, idempotent receipt event.
- **Invitations.** Manager / Staff invitations name an existing Weespas identity
  (`commerce/services/memberships.py`, `commerce/routers/governance.py`, `commerce/models/governance.py`).
  **Missing for M19-B:** any external invitation link, supplier onboarding, supplier identity, supplier profile,
  supplier discovery or supplier performance.
- **WeesStock.** `commerce/services/credit_score.py`, `commerce/services/weesstock_market.py`,
  `commerce/routers/weesstock.py`; frontend `weespas-frontend/src/components/trade/seller/WeesStockCard.tsx`,
  `weespas-frontend/src/pages/MarketsPage.tsx`, `weespas-frontend/src/pages/MarketDetailPage.tsx`. It is consent-gated and seller-oriented.
  **Missing for M19-C:** the business-and-branch model; Hot / Potential / Quick-growth; explanation with confidence
  and freshness; an authoritative financial source — the contract
  [`pe-commerce-financial-record/1`](../commerce/weestock-financial-record-contract.md) consumes legacy receipts
  only, so shop-order sales (M10 `financial_records`, `shop_receipts`, `order_events`) are not in WeesStock's
  figures.
- **Privacy rule already in force.** Public discovery never exposes WeesStock credit profiles or private financial
  figures (OD-25 / PRIV-SHOP-04, M11 scope, decided 2026-12-16). M19-C's publication rules build on it.

### Dependencies

- **Milestones.** WP-C9 (ledger, suppliers); WP-C10 (financial source); WP-C11 (discovery); M13 / WP-C13
  (verification, reputation, disputes); **M18** (classification of supplier data, export control, reauthentication
  for sensitive exports, feature states, Mobile and Desktop surfaces).
- **Owner decisions.** WD-04 definitions; OD-32 (WeesStock protected records and fields); OD-29 duty-profile
  contents for receiving stock; whether Weespas-assisted outreach is in the first release (OD-54); OD-25.
- **Regulatory / external.** Kenya Data Protection (General) Regulations 2021, regs 14 – 15 (commercial use, direct
  marketing, consent, opt-out) for Weespas-assisted invitations — to be confirmed by counsel; an SMS / email
  provider only for assisted dispatch.

### Development tap and production tap

- **Development tap.** Synthetic businesses, suppliers, products and receipts from the seeder; invitations issued
  and redeemed between synthetic accounts with a fake delivery adapter (no real SMS, WhatsApp or email); WeesStock
  categories computed over synthetic trading and labelled development data, never shown as genuine performance.
- **Production tap gated by.** The lawful basis of each invitation method established; Owner-approved category
  definitions (WD-04); the authoritative financial contract approved (OD-32); real trading history (a category is
  never claimed on synthetic evidence); feature states activated in the control plane.

### Acceptance approach — PROPOSED, requires Owner approval

| Proposed id | Test / measure (source) | Expected outcome |
|---|---|---|
| AC-19-1 | Stock receipt (vision §11) | Increases the correct product / variant quantity; records supplier, receiving person, date / time and note; writes a positive ledger movement; creates the supplier-product relationship if missing |
| AC-19-2 | Repeated receipt request (vision §11) | No duplicate increase |
| AC-19-3 | Supplier selection (WD-14, WD-15, WD-17) | Suggestions are those associated with the selected product / variant; an existing supplier is associated with a new product without a second supplier record |
| AC-19-4 | Supplier with no price (WD-18) | Association recorded with no price and no invented price |
| AC-19-5 | A business reads another's supplier records (Part K) | Denied at application and database layers |
| AC-19-6 | Bulk supplier-data extraction (Part K) | Restricted, rate-limited and detected |
| AC-19-7 | Supplier invitation expired or revoked (Part K) | Registration through it refused |
| AC-19-8 | Invitation abuse (vision §13) | Token unpredictable; duplicate and enumeration attempts refused; no contact disclosure; rate limits hold |
| AC-19-9 | Private record versus public profile (WD-22, WD-23) | No private record, contact, price or procurement history appears in any public or cross-business response |
| AC-19-10 | WeesStock explanation (vision §2) | Every category shown carries evidence, period, confidence and limitations; insufficient evidence is shown as insufficient evidence, never as poor performance |
| AC-19-11 | Consent (WD-08) | An unlisted business appears in no WeesStock surface; listing never implies a funding application |
| AC-19-12 | Journeys (integrations §9) | Receiving stock, inviting a supplier, a supplier joining, and viewing a business / branch profile each complete from the intended user's surface |

Product-market measures (strategy §6) — invited suppliers joining and active, WeesStock accuracy, completeness,
freshness and usefulness — are reported, with **thresholds to be set from baseline / pilot evidence and approved by
the Owner**.

### Risks and safeguards

| Risk | Safeguard |
|---|---|
| Treating analytical scores as guarantees | Explain evidence, confidence, freshness and limitations |
| A private supplier record leaking into a public rating | WD-22, WD-23; AC-19-9 |
| Invitation channel used as unsolicited marketing | Lawful basis per method before live outreach; trader-initiated and Weespas-assisted kept distinguishable; opt-out |
| WeesStock built on an incomplete financial source | The authoritative contract is a prerequisite of M19-C, not an afterthought |
| "M19 is complete because supplier records exist" (proposal §4) | AC-19-12; the capability register |

### Out of scope

Funding of any kind (M20); purchase orders executed by agents (M23); public supplier ratings derived from one
trader's record.

---

<a id="m20"></a>

## M20 — Country-Aware Finance, Tax, Invoicing and WeesStock Funding

*Extension. Acceptance criteria below are proposed — they require Owner approval.*

> **Added 2026-12-19 (Owner instruction).** The shared promotion engine, wholesale and project trade, accommodation, appointment and queue: M20-G … J, AC-20C-1 … 5 — [implementation plan](implementation-plan-m13-m23.md#m20-c).
> PROPOSED, requires Owner approval.

### Objective

Provide a common invoicing and financial-record model with country adapters — Kenya first, through the eTIMS
integration path — and build the complete WeesStock Funding infrastructure, **simulation-first**, with live
activation conditional on legal, regulatory, financial, custody, security and operational requirements.

### Scope — work packages

| ID | Work package | Content |
|---|---|---|
| M20-A | Country configuration and the common invoicing model | Reusable country configuration (identity and verification, tax identification, currency and payment rails, language, law and privacy, geography, operations); common invoice, credit-note and financial records; the country adapter boundary (strategy §3; integrations §7, §12) |
| M20-B | Kenya adapter — the eTIMS path | Investigate and build towards KRA eTIMS system-to-system integration (OSCU / VSCU), testing and certification, as **Kenya's** adapter. Adapter concerns: taxpayer identification, invoice formats and mandatory fields, tax categories, numbering, credit notes and corrections, signatures, API integration, transmission, certification, offline / retry / reconciliation, audit and retention (integrations §7) |
| M20-C | Funding applications, analysis and platform review | Owner-initiated funding request (purpose, requested amount, intended use, supporting information; whole business or a specific branch / project); WeesStock analysis producing performance evidence, missing information, risks and limitations; platform administration verification, review, approval or rejection with separation of duties (vision §3 – §4, §29) |
| M20-D | Funding products, campaigns and obligations | Funding products as separately assessed families, each with its own state machine; campaign lifecycle; participant accounts and verification; targets and commitments; refund / cancellation; settlement and custody **integration interfaces**; repayment and return workflows; reporting, statements, complaints and audit (vision §5, §7) |
| M20-E | Complete simulation | Synthetic businesses, participants and simulated money through the actual application and backend workflows — not demonstration screens (vision §7 stage 2) |
| M20-F | Activation, suspension and obligations | Per-product feature state through the M18 control plane; suspension that preserves obligations (vision §6) |

### Design decisions

**AGREED**

- The funding starting model (vision §4): **the business Owner initiates** a funding request (**WD-05**) →
  **WeesStock analyses** the business and the proposed project (**WD-06**) → the Owner provides purpose, amount,
  intended use and supporting information → WeesStock produces the evidence and identifies missing information,
  risks and limitations → **platform administration verifies and approves** or rejects (**WD-07**) → **only an
  approved opportunity becomes visible to potential funders, subject to the activation state of the relevant funding
  service** → funding, reporting and other obligations run through the appropriate workflow.
- Listing performance information ≠ submitting a funding application ≠ platform approval of that application
  (**WD-08**; vision §4).
- **The complete funding infrastructure is built and tested through simulations before production activation**
  (**WD-10**). Legal and operational approvals govern live activation; they do not postpone engineering (**WD-11**).
- Platform administration can enable and disable individual features (**WD-09**). One funding product can be live
  while another is off.
- **Suspension preserves obligations**: participants keep access to history, refunds / cancellations, repayments /
  distributions, complaints / disputes, statements / reports, required communications and outstanding obligations.
  Stopping new activity ≠ abandoning existing obligations (vision §6).
- Business-level and branch-level funding (**WD-02**); a projected branch is a projection, never trading history.
- Separation of duties (vision §29): a score never approves a campaign; an Owner cannot publish an unapproved
  opportunity by changing a setting; an administrator has no automatic authority to release money.
- Synthetic accounts and simulated money are durably identifiable and separated from genuine activity and financial
  records (vision §7). **Simulated custody is never authority to hold real investor money.**
- **Each funding product is classified separately** for regulation (vision Part B). The candidate families —
  community support; rewards and pre-orders; business lending; revenue-sharing; equity / ownership investment — are
  **candidates, not finalised products**; the platform must not force every funding model into identical rules.
- **Kenyan eTIMS is one country implementation, not the generic architecture** (integrations §7). Kenya's
  implementation is never copied to another country.
- A Weespas invoicing product is not an officially recognised government tax-invoicing system; official status or
  statutory compliance is never claimed without legal basis, technical validation and recognition
  (integrations §7).
- Reauthentication for a sensitive funding instruction; stronger verification for authorising financial
  transactions; strong verification and additional controls for changing a funding destination account (vision §25).

**PROPOSED** (vision §39; proposal §2)

- Separate funding products with individual state machines and activation controls; the five states of M18-D.
- The four development stages (vision §7): complete infrastructure → complete simulation → controlled real-world
  product testing → production activation.
- Third-party custody and payment arrangements through integration interfaces.
- Engineering proposal: funding commitments, disbursements, repayments and corrections are append-only records with
  compensating events, built on the WP-C10 mechanisms (database guards, linked corrections, idempotency
  fingerprints, Owner-decision verification) rather than a new financial authority.

**OPEN** (vision §40 "WeesStock", "Funding operations"; integrations §14)

- **The first funding products** (OD-47) and the meaning of "levels" (amount, maturity, project size, duration,
  product type); eligibility tiers.
- Application forms and analysis requirements; review roles, approval rules; campaign lifecycles and participant
  obligations.
- Settlement / custody per product; payment providers; financial record models for contributions, commitments,
  refunds, repayments, returns; dispute, fraud and complaints handling.
- **Regulatory classification and activation evidence per product.**
- eTIMS applicability and integration (OD-34, open); the scope of country invoicing adapters; certification,
  accreditation or government partnership; a standalone Weespas invoicing product where no government platform
  exists.
- OD-31 (delegation limits), OD-32 (WeesStock protected records), OD-33 (receipt channels) — open, on their safe
  defaults; the Project-Owner signing key (none registered).

### Intended users and required frontend surfaces

| User | Surface |
|---|---|
| Business Owner | Funding request (business or branch / project), supporting information, status, obligations and reporting (Desktop; status on Mobile); tax and invoicing configuration for the shop's country |
| Shop staff within duty profile | Issuing invoices and credit notes through the country workflow (Desktop / Mobile) |
| Potential funder / participant | Approved opportunities (only when the service is activated), commitment, statements, refunds, complaints (Web / Mobile) |
| Platform reviewer and approver (separate duties) | Verification and review queue; approval or rejection record (admin) |
| Platform administrator | Product feature states, activation / suspension record, simulation controls (admin, M18-D) |
| Customer | Receipt or tax invoice as the country adapter defines it (existing receipt surfaces) |

### Existing foundations (verified at `f224fb2`) and what is missing

- **Financial integrity.** Append-only financial records with database guards, linked corrections, time-bounded
  delegation and idempotency: `commerce/services/financial_records.py`, `commerce/core/rls_financial.py`,
  `commerce/routers/finance.py`, `commerce/models/finance.py`
  ([financial records](../commerce/financial-records.md), [WP-C10 record](../commerce/wp-c10-acceptance-record.md)).
  Financial authority is an Owner decision verified by PostgreSQL; **default deny is in force and no financial write
  is possible in production**.
- **Receipts.** Shop receipts with a transactional notification outbox (`commerce/services/shop_receipts.py`;
  [receipts and notifications](../commerce/receipts-and-notifications.md)); every receipt carries "NOT A TAX
  INVOICE".
- **eTIMS.** `commerce/services/etims.py` is a **disabled adapter** — a foundation and the receipt-versus-tax-invoice
  distinction, **not a working integration** (OD-34 open).
- **WeesStock.** As M19. There are **no** funding applications, campaigns, commitments, agreements, settlement,
  repayments or returns anywhere in the repository.
- **Country configuration.** **None.** Currency, tax and locale assumptions are Kenyan throughout Commerce.
- **Simulated sales.** The development seeder's `dev_simulated_sales` store is separate from financial records
  (assignment H-SEED-5) — the precedent for "simulated money durably identifiable and separated".

### Dependencies

- **Milestones.** WP-C10 (financial integrity); **M19-C** (WeesStock analysis and the authoritative financial
  contract); **M18** (feature states, reauthentication with operation binding, classification, audit checkpoints,
  control plane); M13 (verification, disputes).
- **Owner decisions.** OD-47 (first funding products); OD-34 (eTIMS); OD-31, OD-32, OD-33; the Project-Owner signing
  key; the reviewer / approver roles.
- **Regulatory / external.** Capital Markets (Investment-Based Crowdfunding) Regulations, 2022 (Legal Notice 175 of
  2022; regulation 4 — an investment-based crowdfunding platform operator must be licensed by the CMA) for
  investment-based products; that does not give every WeesStock product the same treatment. Custody and payment
  providers. KRA eTIMS testing and certification. Tax and legal advice. These are engineering's reading of the
  source documents, **not legal advice**.

### Development tap and production tap

- **Development tap — SIMULATION.** The whole funding lifecycle runs on synthetic businesses, synthetic
  participants and simulated funds through the real workflows: successful and unsuccessful campaigns, expiry,
  cancellations, refunds, repayment schedules, returns / distributions, fraud attempts, duplicate submissions,
  stolen or compromised accounts, unauthorised approval attempts, interrupted transactions, service failures,
  suspensions and recovery of existing obligations (vision §7 stage 2). The eTIMS adapter is exercised against a
  fake endpoint only; no real KRA request is made.
- **Production tap gated by.** Per product: regulatory classification and, where required, licensing; custody and
  payment arrangements; contractual terms and disclosures; security acceptance (M18); operational readiness; and the
  Owner's activation of that product's state. **Controlled real-world testing (PILOT)** is permitted for activities
  that are not regulated fundraising; where the test itself is regulated activity the regulatory conditions are met
  first (vision §7 stage 3). eTIMS: KRA certification and OD-34.

### Acceptance approach — PROPOSED, requires Owner approval

| Proposed id | Test / measure (source) | Expected outcome |
|---|---|---|
| AC-20-1 | Unauthorised funding activation (Part K) | Backend refuses |
| AC-20-2 | Funding feature suspended (Part K) | New activity stops; existing obligations still manageable — history, refunds, repayments, complaints, statements reachable |
| AC-20-3 | Order of the funding model (WD-05 – WD-07) | No opportunity is visible to funders unless Owner-initiated, analysed, platform-approved **and** the service is activated; a category label or a setting change never publishes one |
| AC-20-4 | Separation of duties (vision §29) | A score cannot approve; the applicant cannot approve; an administrator cannot release money |
| AC-20-5 | Simulation coverage (vision §7 stage 2) | Each listed scenario runs through the actual workflows and reconciles |
| AC-20-6 | Simulated versus genuine (vision §7) | Simulated accounts and money are identifiable in storage and never appear in genuine financial records, statements or WeesStock revenue |
| AC-20-7 | Reauthentication reuse (Part K) | Verification of one financial instruction never authorises another |
| AC-20-8 | Alteration or insertion of a funding event (Part K) | Refused, or independently detectable |
| AC-20-9 | Country adapter boundary (integrations §7) | The common model carries no Kenya-specific field or rule; the Kenya adapter is replaceable; a country with no adapter issues no document claiming official status |
| AC-20-10 | eTIMS path | Exercised against a fake endpoint with offline, retry and reconciliation cases; receipts remain "NOT A TAX INVOICE" until the adapter is certified and activated |
| AC-20-11 | Journeys (integrations §9) | Application → analysis → review → approval → (simulated) campaign → obligations completes from each intended user's surface |

Funding-operations measures (strategy §6) — fair review; reconciled campaigns, refunds and settlements; informed
participants — are reported with **thresholds to be set from baseline / pilot evidence and approved by the Owner**.

### Risks and safeguards

| Risk | Safeguard |
|---|---|
| Designing financial operations too late (strategy §7) | Records, authorisation, custody, settlement, refunds, reconciliation and obligations architected here, simulated early |
| Simulation mistaken for permission to operate | SIMULATION state on the development tap only; simulated custody is never authority to hold real money |
| One regulatory treatment assumed for all products | Each product classified separately |
| Kenya hard-coded into the platform | AC-20-9 |
| A tax-compliance claim made without recognition | "NOT A TAX INVOICE" until certification; no official-status claim |
| Treating a Hot label as a funding qualification | WD-08; AC-20-3 |

### Out of scope

Live fundraising of any product (a production-tap decision, not an M20 deliverable); **advanced cross-border funding
operations**; tax adapters for countries other than Kenya (the boundary is built; other adapters follow country
readiness).

---

<a id="m21"></a>

## M21 — Weespas Mobility: Fleet, Intelligent Dispatch, Multi-Stop Delivery, Dynamic Delivery Admission, Blocked Deliveries, Delivery Assurance and Owl View

*Extension. Acceptance criteria below are proposed — they require Owner approval. The Twin City Mobility view is the
milestone's last stage.*

> **Added 2026-12-19 (Owner instruction).** Seat and ticketing and rental and asset: M21-D, M21-E, AC-21C-1 … 3 — [implementation plan](implementation-plan-m13-m23.md#m21-c).
> PROPOSED, requires Owner approval.

### Objective

Make Mobility a complete fleet and delivery coordination service: connect fleets, drivers, vehicles, journeys,
shops, delivery opportunities and buyers in one controlled operating network; support multiple deliveries per
journey; preserve delivery commitments; give useful delivery visibility without turning location tracking into
unrestricted surveillance.

### Scope — work packages (the proposal's M21-A and M21-B, staged as Mobility §21)

| ID | Stage | Content |
|---|---|---|
| M21-A1 | Foundations | Audit of the existing Mobility service; identity map; location sources; access and privacy boundaries; session and package state models; the regulatory investigation; the Mobility rows of the capability register (Mobility §21.1) |
| M21-A2 | Fleet Connect and Fleet Dashboard | Fleet business registration; vehicles; driver invitations and verification; explicit driver ↔ fleet / vehicle / independent relationships; tracker / telematics integration and the Weespas driver-app location source, each update carrying source and quality; desktop-oriented Fleet Dashboard; the free-basic-tracking direction with its cost and licensing investigation (Mobility §3) |
| M21-A3 | Intelligent Dispatch and pricing | Eligibility before ranking; route-compatible matching; declared routes and operating areas; vehicle and package suitability; availability and capacity; opportunity broadcast; Fixed and Negotiated pricing; buyer selection; concurrency-safe assignment reservation and fallback; checkout and final-fee integrity (Mobility §4 – §6) |
| M21-B1 | Multi-stop delivery sessions | Session start and end; multiple deliveries per session; **Proximity** and **Listing / Order** sequencing; method commitment; exception process; penalty **evidence** (Mobility §7 – §8) |
| M21-B2 | Dynamic Delivery Admission and Blocked Deliveries | Admission against the entire outstanding workload; outcomes; the five-second non-blocking notification and the persistent Blocked Deliveries list; dynamic reassessment (Mobility §9 – §10) |
| M21-B3 | Delivery Assurance | Pickup confirmation; proof of delivery; exceptions, returns, reassignment, disputes; per-package state in a multi-stop session (Mobility §12) |
| M21-B4 | Owl View (2D) | The buyer's temporary, order-specific rider-location view with server-side enforcement and audit (Mobility §11) |
| M21-B5 | Mobility finance | Fee at checkout, accepted fee, adjustments, earnings, platform charges, settlement and reconciliation connected to the Commerce financial foundations (Mobility §14) |
| M21-C | Twin City Mobility view and advanced optimisation — **last stage** | Optional 3D view of vehicles, routes, multi-stop sequence and the buyer's own stop; Owl View in 3D where coverage and performance allow; route optimisation and analytics (Mobility §15, §21.6) |

### Design decisions

**AGREED** (Mobility §23 "established requirements"; §8, §10 marked AGREED)

- One Mobility service, shared records; fleet tracking and dispatch are connected but distinct.
- **Basic fleet tracking is intended to be free** (subject to a sustainable operating model); both tracker /
  telematics sources and the driver-app source; stale data is never labelled live.
- Dispatch selects the **most suitable eligible** driver, not the closest. **Eligibility precedes ranking**: a high
  score never overrides a failed mandatory condition. No suitable driver → never manufacture a match.
- Fixed and Negotiated pricing (existing types preserved); the buyer chooses among eligible offers; **no unexpected
  extra charge after payment**; a higher negotiated offer needs explicit buyer approval before commitment.
- Candidate drivers see general areas only; exact buyer contact, precise address and sensitive order information
  only on the confirmed assignment.
- A rider may accept and carry multiple deliveries at once and may accept another suitable delivery while carrying
  packages. Mobility never requires finishing one delivery before accepting another.
- **Session definition (AGREED): a session begins when the driver successfully collects the first package and ends
  when the driver successfully delivers the last package.** A session with an unresolved failed delivery, return,
  dispute or exception is never silently completed. Session status is separate from accepting-new-work.
- **Proximity**: flexible sequencing by current position, destinations and practical route; never an order that
  foreseeably breaches a promise when a feasible alternative exists.
- **Listing / Order**: the rider follows the recorded order in which assignments were added; **additional accepted
  deliveries are appended**; the order is preserved; silent or unauthorised reordering is prevented; the
  authoritative sequence position and its establishing event are recorded.
- The sequencing method is declared when setting availability and **locked once the first package is collected**.
- **No arbitrary universal package cap.** Physical and regulatory limits apply; capacity is assessed dynamically.
- **Dynamic Delivery Admission**: a new delivery is admitted only when Weespas reasonably predicts the rider can
  complete it **and every existing commitment**, assessed against the entire outstanding workload; honest estimates
  with an uncertainty buffer.
- **Blocked Deliveries (AGREED behaviour)**: a withheld opportunity is communicated by a **non-blocking
  notification visible for five seconds** (never distracting an actively riding driver) and a persistent,
  inspectable Blocked Deliveries list; explanatory, not punitive; reassessment when conditions change, the original
  block event kept and linked.
- **Owl View**: temporary, **order-specific**, **five seconds per authorised request**, enforced **server-side**,
  with a maximum number of views per order, a cooldown, server-side authorisation on every request, no persistent
  or shareable live link, and a **complete access-event record** — buyer, order, rider, timestamp, allow / deny,
  policy outcome, duration — without retaining the exact location shown in every view. It never shows other
  customers' identity, address, contact or order contents.
- **GPS arrival alone never completes a delivery.** Tracking is not proof of handover.
- Distinct purposes, distinct permissions: fleet operational tracking · delivery tracking · Owl View. Driver
  transparency and an off-duty / private-use state.
- **Mobility never depends on Twin coverage**; 2D fallback everywhere.
- Delivery completion alone never silently finalises financial obligations.

**PROPOSED** (stated by the source as proposed or to be formalised)

- **The 20 % penalty.** An unauthorised mid-session method change or deliberate breach of the sequencing commitment
  carries a **proposed** penalty of 20 % of the rider's delivery earnings for that session. **It must be formalised
  in clear contractual terms and reviewed for legal enforceability, fairness, notification and appeal before any
  financial deduction is activated** (Mobility §7). It needs precise calculation, evidence, notification, exception
  and dispute rules before automatic application; safety exceptions must be possible (proposal §2). M21 builds the
  **evidence** and the exception process; **no deduction is activated** without OD-50.
- Pickup confirmation by order-specific PIN, QR or authorised shop confirmation; proof of delivery by PIN, QR or
  authorised recipient, with photo / signature for selected types.
- Location quality states Live · Last known · Estimated · Unavailable.
- Engineering proposal: Mobility gains a durable store of its own for fleets, vehicles, sessions, assignments and
  custody events (it has none today), while identity stays with Weespas and fees and earnings are recorded through
  the Commerce financial foundations.

**OPEN** (Mobility §23 "to be calibrated by evidence, not guessed"; "release conditions")

- Ranking weights; offer timeouts; admission buffers.
- **Owl View cooldown and per-order limit** (OD-49) — set by pilot evidence and privacy assessment; the discussed
  5-, 7- and 10-minute intervals are candidates, not decisions.
- **Enforceability of the 20 % penalty** (OD-50).
- The sustainable free tier of basic tracking; advanced analytics pricing.
- The regulatory interpretation: whether Weespas needs its own authorisation for vehicle tracking (Communications
  Authority market structure, Applications Service Provider scope) or operates through licensed partners; ODPC
  transport-sector guidance; the status of the NTSA commercial-vehicle regulations. Starting points, not legal
  advice; never claim government approval without basis.
- Retention of raw location, delivery records and access logs (with OD-24); a Mobility DPIA.
- OD-15 (revocation for Mobility tokens) — open since 2026-11-30 and a prerequisite of buyer- and driver-facing use.

### Intended users and required frontend surfaces

| User | Surface (Mobility §16) |
|---|---|
| Fleet Owner | Register / connect fleet, ownership and roles, status, reports, access — **Desktop** |
| Fleet Manager | Vehicles, driver invitations, assignments, journeys, exceptions — **Desktop** Fleet Dashboard |
| Driver / Rider | Availability, vehicle, routes / areas, Fixed or Negotiated, Proximity or Listing / Order, accept opportunities, stops, Blocked Deliveries, confirm pickup / delivery, exceptions — **Mobile** |
| Shop / Business staff | Request delivery, package details, dispatch status, pickup, exceptions — Commerce order management (Desktop / Mobile / Web) |
| Buyer | Price and offers, select rider, ETA / status, Owl View ("View delivery location"), confirm receipt — Commerce purchasing (Mobile / Web) |
| Operations / Administrator | Configuration, interventions, regulatory controls, audit, incidents, service health — admin |

One set of records. "M21 is not complete because the dispatch engine can select a rider" (proposal §4).

### Existing foundations (verified at `f224fb2`) and what is missing

The existing `mobility/` service was inspected first, as Mobility §19 – §20 require.

- **What exists.** A small FastAPI service (`mobility/main.py`, port 8004) with three endpoints —
  `POST /api/v1/dispatch/ping` (`mobility/routers/ping.py`), `POST /api/v1/dispatch/rides`
  (`mobility/routers/rides.py`), `GET /api/v1/dispatch/events` (SSE, `mobility/routers/events.py`) — and the services
  `mobility/services/geo.py` (latest driver position, server-stamped), `matcher.py` (nearest-first radius match with
  a 30-second freshness filter), `denylist.py`, `event_bus.py`. It is **ride-hailing shaped**: it broadcasts a ride
  request to nearby drivers.
- **Identity.** Shared Weespas identity (RS256 public-key verification, scope `mobility_dispatch`; driver
  eligibility as the scope `dispatch:eligible`; `mobility/core/auth.py`). No own users. No revocation check (OD-15).
  **No non-test code in Weespas mints a token with those scopes** — there is no production token issuer.
- **State.** **Redis only.** No database, no models, no migrations; nothing survives a Redis restart
  ([`mobility/README.md`](../../mobility/README.md) says so).
- **Wiring.** In CI and the development scripts (`dev/mobility-backend.sh`); **not** in `deploy/`.
- **Frontend.** **None.** No page in `weespas-frontend/` or the Twin frontend calls any Mobility endpoint — all
  three endpoint groups are orphaned backend capability today.
- **Commerce.** No code link. Commerce has its own seller-driven `delivery` fulfilment method and order states
  (`commerce/models/operations.py`, `commerce/services/shop_orders.py`); **no delivery fee exists**
  (`commerce/services/pricing.py`: no delivery charge).
- **Twin.** No vehicle, route or mobility code.
- **Missing — everything else in scope:** fleet, vehicle, driver profile, assignments, invitations, telematics
  integration, location source / quality / history, explicit availability, declared routes and areas,
  delivery-opportunity matching with destinations and parcels, pricing types, offers and buyer selection, any
  accept endpoint, delivery and session state, sequencing, admission, Blocked Deliveries, pickup and delivery
  confirmation, exceptions, buyer tracking, Owl View, earnings and settlement, rate limiting, audit. Earlier design
  intent (bargain state machine, settlement) is in [`weespas_trade_architecture.md`](../../weespas_trade_architecture.md)
  §6 – §7 and is design only.

### Dependencies

- **Milestones.** WP-C7 (identity), WP-C8 (permissions, isolation), WP-C9 (orders, packages), WP-C10 (fees,
  earnings, adjustments, penalties, settlement), WP-C11 (discovery), WP-C12 (fulfilment communication), WP-C13
  (reputation, disputes); **M18** (Mobile for drivers and buyers, Desktop for fleets, classification and
  purpose-separated permissions, feature states, audit checkpoints); **M20** (financial operations, country
  configuration). The Twin (M6, M15) only for M21-C.
- **Owner decisions.** OD-49 (Owl View limits), OD-50 (20 % penalty), OD-15 (Mobility token revocation), OD-24
  (location retention), the free-tier definition.
- **Regulatory / external.** Communications Authority licensing position; ODPC transport-sector guidance; NTSA
  regulations status; telematics providers' documented APIs; insurance. To be investigated in M21-A1.

### Development tap and production tap

- **Development tap.** Synthetic fleets, vehicles, drivers and buyers; **simulated location feeds** labelled by
  source and never labelled live when stale; synthetic delivery orders from the seeder's shop orders; dispatch,
  sessions, admission, blocked notifications and Owl View exercised end to end on disposable stores; a fake
  telematics adapter; penalty **evidence** computed and displayed with no deduction.
- **Production tap gated by.** The regulatory position on vehicle tracking; a Mobility DPIA; real drivers and
  vehicles verified; contractual terms; the legal review of the penalty before any deduction (OD-50); Owl View
  limits approved from pilot evidence (OD-49); Mobility deployed (it is not in `deploy/` today); the Owner's
  activation of each Mobility service state.

### Acceptance approach — PROPOSED, requires Owner approval

| Proposed id | Test / measure (source) | Expected outcome |
|---|---|---|
| AC-21-1 | Session start (Mobility §8) | A session starts at the first **successful collection** — not at acceptance |
| AC-21-2 | Session end (Mobility §8) | A session ends at the last **successful delivery**; one with an unresolved failed delivery, return, dispute or exception closes only through the authorised exception workflow |
| AC-21-3 | Listing / Order sequencing (Mobility §7) | New deliveries are appended; the recorded order is preserved; an unauthorised reorder is prevented and recorded |
| AC-21-4 | Proximity sequencing (Mobility §7) | Reordering allowed; every delivery window preserved; no recommended order foreseeably breaches a promise when a feasible alternative exists |
| AC-21-5 | Method lock (Mobility §7) | The method cannot be changed unilaterally after the first collection; an attempt is recorded with the evidence set of §7; **no financial deduction occurs** until OD-50 |
| AC-21-6 | Admission (Mobility §9) | No opportunity is presented when a mandatory capacity, verification, permission or safety condition fails; admission evaluates all outstanding commitments; there is no fixed package-count cap |
| AC-21-7 | Blocked notification (Mobility §10) | Non-blocking, visible for **five seconds**, deferred or minimal for an actively riding driver; carries a reason; exposes no other customer's data |
| AC-21-8 | Blocked Deliveries list and reassessment (Mobility §10) | Each entry inspectable with its reason; reassessment passes the full admission rules again and is linked to the original block event |
| AC-21-9 | Owl View window (Mobility §11, §18) | The **five-second** window is enforced **server-side**; authorisation is checked on every request; order-specific; ends on completion, cancellation or reassignment |
| AC-21-10 | Owl View audit (Mobility §11) | Every request has an access-event record — buyer, order, rider, timestamp, allow / deny, policy outcome, duration — and the exact location shown is not retained per view |
| AC-21-11 | Owl View limits | Per-order limit and cooldown hold — **values to be set from pilot evidence and privacy assessment and approved by the Owner** (OD-49) |
| AC-21-12 | Reservation concurrency (Mobility §5) | Two buyers can never confirm incompatible work against the same rider / vehicle |
| AC-21-13 | Eligibility before ranking (Mobility §4) | A failed mandatory condition is never overridden by score; ranking is explainable |
| AC-21-14 | Fee integrity (Mobility §6) | No additional charge after payment without explicit buyer approval; checkout amount, accepted fee, adjustment, earnings, platform charge and settlement reconcile |
| AC-21-15 | Handover (Mobility §12) | GPS arrival alone never completes a delivery; pickup and delivery each need their confirmation; every package keeps its own state |
| AC-21-16 | Location quality (Mobility §13) | Stale data is never labelled live; every update keeps timestamp, source and quality |
| AC-21-17 | Purpose separation (Mobility §13) | A fleet permission never grants a driver's whole movement history; a buyer's order permission never grants other journeys; candidate drivers never receive exact buyer details |
| AC-21-18 | Twin independence (Mobility §11, §15) | Every journey completes in 2D with the Twin unavailable |
| AC-21-19 | Journeys (Mobility §16) | Each role completes its journey on its surface |

**Provisional pilot targets — the source's own, labelled provisional, to be benchmarked and adjusted (Mobility §18;
never label stale or estimated data live to meet a target):** dispatch candidate generation p95 ≤ 5 s; opportunity
notification p95 ≤ 10 s; driver-app location freshness p95 ≤ 15 s (not imposed on slower trackers); buyer
delivery-map initial render p95 ≤ 3 s; Owl View five-second window enforced server-side; dispatch, tracking and
delivery APIs measured at p50 / p95 / p99 under realistic load. They are **initial engineering objectives for
validation, not approved SLAs**. All other measures of Mobility §18 (false-block rate, overcommitment rate,
sequence compliance, proof-of-delivery completeness …) are reported, with **thresholds to be set from baseline /
pilot evidence and approved by the Owner**.

### Risks and safeguards

| Risk | Safeguard |
|---|---|
| Location tracking becoming surveillance | Purpose-separated permissions; Owl View limits and audit; minimisation; no indefinite movement histories; aggregate analytics; off-duty state |
| Overloading riders | Dynamic admission with buffers; delivery promises and rider safety outrank optimisation |
| A penalty applied without legal basis | Proposed only; evidence first; OD-50 before any deduction; exception process for emergencies, closures, safety incidents, breakdowns |
| Assumed regulatory position | M21-A1 investigation; a Weespas fleet dashboard is never a replacement for an approved customs e-seal; no claim of approval |
| Stale location shown as live | Quality states; AC-21-16 |
| Rebuilding instead of reusing | M21-A1 audit of `mobility/`; identity, orders and finance reused |
| Mobility gated on the Twin | AC-21-18 |

### Out of scope

Relay (M22); a general-purpose transport marketplace outside Mobility; customs cargo tracking / e-seal replacement;
activation of the 20 % deduction.

---

<a id="m22"></a>

## M22 — Weespas Relay: the multi-carrier delivery type within Mobility

*Extension, with its own acceptance gate. Depends on M21. Acceptance criteria below are proposed — they require
Owner approval.*

> **Added 2026-12-19 (Owner instruction).** The step sequence R1 – R8 and AC-22-12 … 16 (in the acceptance table below) — [implementation plan](implementation-plan-m13-m23.md#m22-r).
> PROPOSED, requires Owner approval.

### Objective

Add Relay as a **delivery type inside the existing Mobility service**: one parcel, one delivery order, one
continuous journey — potentially multiple authorised carriers and delivery legs, with coordinated exchange points,
verified handovers, continuous visibility and clear responsibility.

### Scope — work packages

| ID | Work package | Content |
|---|---|---|
| M22-A | Carrier participation and onboarding | Independent riders, Mobility drivers, courier businesses, fleet businesses, suitable bus and transport operators, other authorised partners; carrier-to-carrier invitation that never authorises carrying parcels; onboarding, identity, business, vehicle and regulatory checks (Relay §5) |
| M22-B | Journey and leg model; per-leg matching | Parcel, delivery order, journey, journey leg, carrier, exchange point, handover; each leg matched independently while the whole journey is evaluated for feasible connections (Relay §4, §6) |
| M22-C | Exchange points and chain of custody | Authorised exchange locations; scheduled handover windows; arrival coordination; parcel QR identification; one-time handover code; two-party confirmation; condition and seal verification; the custody record (Relay §7 – §8) |
| M22-D | Missed connections and exceptions | Waiting limits; delay detection; authorised holding; reassignment of the next leg; rescheduling; return or alternative delivery (Relay §9) |
| M22-E | Continuous tracking and final delivery | One journey view for the buyer; final-carrier delivery with proof and closure (Relay §10, §12) |
| M22-F | Relay pricing and finance | One transparent price for the whole journey; per-leg and per-carrier reconciliation; handling charges; adjustments; failed-connection, return and reassignment costs; settlement status per carrier (Relay §11) |

### Design decisions

**AGREED** (Relay §2 "architectural decision (AGREED)"; the document's status: agreed product direction and
architectural decision)

- **Relay is a delivery type alongside the existing delivery options — not a separate marketplace, application or
  platform.** It reuses identity, driver and carrier records, permissions and verification, vehicle and location
  information, delivery orders, dispatch and delivery workflows, notifications, financial records and settlement,
  tracking and audit, and the Mobile, Desktop and Web interfaces.
- **One parcel, one delivery order** throughout; the buyer sees one order and one journey.
- **The outgoing carrier remains responsible until the receiving carrier's confirmation is recorded.** A holding
  facility's operator has a defined custody responsibility.
- **Geographic proximity alone is never a handover.** Parcels are never left unattended at roadsides, bus stops or
  unauthorised places.
- **A parcel never becomes unaccounted for because one connection failed.**
- An invitation never authorises carrying parcels. **Registration with Weespas ≠ legal authorisation to provide a
  transport or courier service.**
- The buyer never negotiates with or pays each carrier separately. No carrier needs to exchange personal telephone
  numbers to establish custody or find the next step.
- Only authorised carriers see their assigned legs; the buyer sees parcel progress, not carriers' unrelated
  movements or other customers' details.
- The order closes only on confirmed final delivery or a recorded authorised exception.

**PROPOSED**

- The custody mechanism: a unique parcel QR code + a one-time handover code + confirmation by both carriers
  (Relay §8).
- Engineering proposal: handover records are append-only custody events in the Mobility store with the same
  guard-and-checkpoint pattern as financial records (M18-H), so that a custody record cannot be rewritten.

**OPEN**

- **The operating and licensing model** (OD-51): whether Relay operates through licensed courier partners, a
  courier-hailing arrangement or another authorised model; bus and other operators are not assumed authorised for
  every commercial parcel (Relay §13).
- Carrier compensation, contractual liability, insurance and dispute arrangements — formally defined before live
  operation (Relay §11).
- Waiting limits; exchange-point authorisation criteria; holding-facility custody process.
- Every success-measure target (Relay §16).

### Intended users and required frontend surfaces (Relay §14 — never backend-only)

| User | Experience | Surface |
|---|---|---|
| Buyer | Select Relay; see progress, exchange points, updates | Mobile / Web |
| Shop / Seller | Create a Relay delivery request; monitor the journey | Desktop / Mobile / Web |
| Carrier | See eligible legs; accept; navigate to exchange points; confirm custody transfers | Mobile |
| Fleet Manager | Manage vehicles and drivers participating in Relay | Desktop |
| Exchange-point operator | Receive, hold, identify and release parcels through controlled handover workflows | Mobile / Desktop |
| Weespas Administrator | Monitor operations; investigate exceptions; audit custody; manage controls | admin |

### Existing foundations (verified at `f224fb2`) and what is missing

**Nothing of Relay exists in code**: no leg, handover, exchange point or custody concept anywhere in the
repository. Its foundations are entirely those M21 builds (carriers, vehicles, location, delivery orders, dispatch,
assurance, finance). That is why M22 depends on M21 and has its own gate.

### Dependencies

- **Milestones.** **M21** complete to its Delivery Assurance and finance stages (M21-B3, M21-B5); M18; M20; M13
  (verification, disputes).
- **Owner decisions.** OD-51 (operating / licensing model); liability and insurance terms.
- **Regulatory / external.** Communications Authority courier licensing; insurance; safety and data-protection
  requirements — established before commercial launch (Relay §13); licensed partners.

### Development tap and production tap

- **Development tap.** Synthetic carriers, exchange points and parcels; multi-leg journeys simulated end to end —
  creation → matching → pickup → each handover → final delivery → reconciliation — including missed connections,
  holding, reassignment and return; fake notification adapters.
- **Production tap gated by.** The licensing / operating model decided and in place (OD-51); contractual liability,
  insurance and dispute arrangements; verified carriers and authorised exchange points; the Owner's activation of
  the Relay delivery type.

### Acceptance approach — PROPOSED, requires Owner approval

| Proposed id | Test / measure (source) | Expected outcome |
|---|---|---|
| AC-22-1 | Chain-of-custody completeness (Relay §8, §16) | Every handover has the full record — order and parcel reference, outgoing and incoming carrier, exchange point, timestamp, location, condition, seal verification, both confirmations, any exception; no leg transition without one |
| AC-22-2 | Responsibility (Relay §8) | Custody stays with the outgoing carrier until the receiving carrier's confirmation is recorded; proximity alone transfers nothing |
| AC-22-3 | Handover code (Relay §8) | A one-time handover code cannot be reused or used for another parcel |
| AC-22-4 | Missed connection (Relay §9) | Detected; the parcel stays accounted for through holding, reassignment, rescheduling or return; buyer and carriers see an understandable status |
| AC-22-5 | One order (Relay §4) | The buyer sees one order and one journey across all legs; completing a leg advances the same order |
| AC-22-6 | Visibility (Relay §13) | A carrier sees only its assigned legs; exact customer information only when necessary; the buyer sees only their own journey |
| AC-22-7 | Onboarding (Relay §5) | An invited carrier cannot be assigned a leg before onboarding and verification |
| AC-22-8 | Reconciliation (Relay §11) | Total to the buyer = legs + handling + approved platform charge ± approved adjustments; settlement status per carrier; the buyer pays once |
| AC-22-9 | Closure (Relay §12) | The order closes only on confirmed final delivery or a recorded authorised exception |
| AC-22-10 | Custody record integrity (Relay §13) | Handover records are protected from unauthorised modification |
| AC-22-11 | Journeys (Relay §14) | Each of the six users completes their journey on their surface |
| AC-22-12 | Matching (Relay §6) — *added 2026-12-19* | Each leg is matched on eligibility before ranking — route, destination compatibility, capacity, vehicle suitability, availability, existing assignments and required authorisations — then on reliability, expected arrival and price; never merely the closest carrier; the whole journey's connections are checked for feasibility before commitment |
| AC-22-13 | Coordination (Relay §7, §9) — *added 2026-12-19* | Both carriers receive arrival and delay notifications (fake adapters on the development tap); handover windows and waiting limits are enforced; a late or missed connection enters the exception workflow |
| AC-22-14 | Operator integration (Relay §5, §15) — *added 2026-12-19* | Licensed operators and fleets connect through a controlled integration interface; registration or integration never substitutes for the verified authorisation a leg type requires |
| AC-22-15 | Final delivery (Relay §12) — *added 2026-12-19* | Recipient or authorised-receiver verification and proof of delivery (one-time code, QR or other authorised evidence), with time and condition, are recorded before the order can close |
| AC-22-16 | Success measures (Relay §16) — *added 2026-12-19* | Every measure of Relay §16 is computed from recorded events and reported; targets are set from pilots and approved by the Owner, never invented |

Success measures of Relay §16 — end-to-end completion, handover success, missed-connection rate, transfer waiting
time, on-time delivery, matching time, loss and damage rate, reassignment rate, cost per parcel, buyer
satisfaction, dispute resolution time, reconciliation rate — are reported. **Targets are set from pilots and real
operating data and approved by the Owner — not invented in advance** (Relay §16).

### Risks and safeguards

| Risk | Safeguard |
|---|---|
| Unclear responsibility for loss or damage | Two-party confirmation; the outgoing-carrier rule; custody record |
| Operating without courier authorisation | OD-51 before commercial launch; registration is not authorisation |
| Parcels stranded by a failed connection | M22-D; AC-22-4 |
| Relay growing into a separate marketplace | AGREED architectural decision; reuse of Mobility |
| Starting before Mobility is dependable | Own gate; depends on M21 |

### Out of scope (Relay §17)

A separate Relay marketplace or application; a general-purpose transport marketplace outside Mobility; pastoralist
and rangeland intelligence; wider industry and livelihood capability packages; other unrelated verticals.

---

<a id="m23"></a>

## M23 — Controlled Agentic Services and Integrations

*Extension. Depends on the capabilities of M18 – M22 being verified. Acceptance criteria below are proposed — they
require Owner approval.*

> **Added 2026-12-19 (Owner instruction).** Agent access to resources and layouts and a robotics-readiness assessment: M23-H, M23-I, AC-23C-1 … 3 — [implementation plan](implementation-plan-m13-m23.md#m23-c).
> PROPOSED, requires Owner approval.

### Objective

Add supervised digital assistants that use the actual, verified capabilities built before them, under Weespas
authority, through a provider-independent Agent Control Layer and a governed connector framework — a **controlled
first release**.

### Scope — work packages

| ID | Work package | Content |
|---|---|---|
| M23-A | Agent Control Layer | Orchestration; business-scoped access; approved tools and operations; permission and consent checks; human approval workflows; autonomy settings; usage and cost limits; activity records and audit; provider selection and routing (integrations §4) |
| M23-B | Provider-independent model interface | External model providers are interchangeable; selection considers privacy, retention, security, cost and suitability; sensitive data is not automatically sent to an external provider |
| M23-C | Business-scoped agent identity and approved tools | An agent acts for a named business / branch within WP-C7 / WP-C8 identity and permissions; it requests specific operations through controlled interfaces |
| M23-D | Autonomy levels and human approval | Levels 1 – 4 (below); Owner configuration, pause, revocation, inspection |
| M23-E | Activation, suspension, revocation, limits and audit | Through the M18 control plane; usage and cost limits; complete activity records |
| M23-F | First supervised assistants | Customer-enquiry preparation; marketing content preparation; business reporting; follow-up organisation (proposal §2) |
| M23-G | Integration and connector framework | Controlled connections to external services, preferring official APIs and permission-based integrations over browser automation impersonating a user (integrations §6) |

### Design decisions

**AGREED / stated as principle by the Owner's documents**

- **Weespas owns business identity, authority, permissions, records and execution controls; external AI providers
  supply interchangeable intelligence** (integrations §4). The model never receives unrestricted database access,
  credentials or general authority.
- **Provider independence.** OpenRouter is one possible option, not a settled dependency.
- **Autonomy levels** (integrations §5):

  | Level | Autonomy | Behaviour |
  |---|---|---|
  | 1 | Observe and advise | Read permitted information; recommend |
  | 2 | Prepare and draft | Prepare replies, posts, reports, recommendations for human review |
  | 3 | Execute with approval | Perform approved actions after an authorised person confirms |
  | 4 | Bounded autonomy | Execute predefined routine activities within explicit limits and permissions |

- **Always approval-controlled:** financial commitments, payments, refunds, supplier purchases, significant price
  changes, employee permission changes, other sensitive operations.
- **AI never independently approves permissions or financial actions** (integrations §5; consistent with M17
  workstream C).
- Agents work with actual business workflows and real Weespas data through controlled operations; they never invent
  information or treat unverified information as fact; they operate only on capabilities that are sufficiently
  implemented, verified and authorised (integrations §3, §10). **Agents are never responsible for fixing incomplete
  earlier functionality** (proposal §3).
- **The first release is supervised**: drafts, recommendations, human approval (integrations §11 stage 2).
- Any automated messaging or voice respects consent, privacy, disclosure and opt-out per country.
- **Not in the first release:** an unrestricted plugin store, automated cold calling, broad voice-agent autonomy,
  unsupervised financial actions (proposal §2). An unrestricted plugin or agent marketplace is not the starting
  point (integrations §6).

**PROPOSED** (integrations §11 — staged introduction)

1. Agent foundations (M23-A … M23-E). 2. Supervised assistants (M23-F). 3. Controlled execution — customer
messaging, social publishing, permitted follow-ups, supplier workflow execution, routine stock / administrative
tasks, each with defined authority, channel permissions, autonomy boundaries and evidence. 4. An agent services
ecosystem. **M23 delivers stages 1 and 2**; stages 3 and 4 follow only after their evidence and the Owner's
decision.

Engineering proposal: an agent's operation request passes the same permission engine, feature-state check and — for
protected actions — the same human reauthentication grant as a person's request (M18-D, M18-F). An agent cannot
hold or satisfy a reauthentication grant.

**OPEN** (integrations §14)

- **Model providers and routing** (OD-52); the orchestration framework.
- The Agentic Services catalogue beyond the four first assistants.
- Permitted communication and social channels; cold-outreach and voice-agent policies.
- Pricing and usage model (subscription, usage or a mix).
- Which data classes may be sent to an external provider (depends on the M18-E classification).

### Intended users and required frontend surfaces

| User | Surface |
|---|---|
| Business Owner | Agent activation, configuration of boundaries and autonomy level, pause, revoke, activity inspection, cost and usage — **Desktop**; approvals and supervision — **Mobile** |
| Manager / Staff within permission | Review and approve drafts and proposed actions — Mobile / Desktop |
| Customer | Receives only human-approved communications in the first release, with required disclosure |
| Platform administrator | Agent service feature state, provider configuration, connector governance, audit — admin |

Agents without activation, configuration, supervision, approval and audit controls are an orphaned capability
(integrations §8).

### Existing foundations (verified at `f224fb2`) and what is missing

**No agent, model-provider or connector code exists** in the repository. (`weespas/routers/agents.py` and
`weespas-frontend/src/pages/AgentsPage.tsx` concern **estate agents**, not software agents.) The foundations are
the business capabilities themselves: WP-C7 identity, WP-C8 permissions and isolation, WP-C9 inventory / suppliers /
orders, WP-C10 financial records, WP-C11 discovery, WP-C12 shop floor and communication, WP-C13 reviews and
disputes — and M18 – M22.

### Dependencies

- **Milestones.** **M18** (control plane, classification, reauthentication, Mobile / Desktop supervision surfaces);
  **M19 – M22** capabilities verified for whatever an assistant touches; WP-C12 (communication) for the
  customer-enquiry assistant; M17-C (AI guardrails) where it exists.
- **Owner decisions.** OD-52 (providers); the catalogue; channel and outreach policies; pricing.
- **Regulatory / external.** Provider contracts and data-processing terms; consent and disclosure rules per country
  for automated communication.

### Development tap and production tap

- **Development tap.** A **fake model provider** adapter (no real external model call from tests); synthetic
  businesses and conversations; every autonomy level, approval path, limit, pause and revocation exercised;
  connectors against fake endpoints.
- **Production tap gated by.** Provider selection and contract (OD-52); the data-class rules for external
  processing; verified underlying capabilities; consent and disclosure wording; the Owner's activation of each
  assistant.

### Acceptance approach — PROPOSED, requires Owner approval

| Proposed id | Test / measure (source) | Expected outcome |
|---|---|---|
| AC-23-1 | Agent scope (integrations §4) | An agent reads and acts only within its business scope and granted permissions; cross-business access denied at application and database layers |
| AC-23-2 | No direct access (integrations §4) | The model holds no credential and no database access; every effect is a specific controlled operation |
| AC-23-3 | Approval-controlled operations (integrations §5) | Financial commitments, payments, refunds, supplier purchases, significant price changes and permission changes never execute without an authorised person's approval, at any autonomy level |
| AC-23-4 | AI and authority (integrations §5) | No agent path can approve a permission or a financial action |
| AC-23-5 | Autonomy levels | Each level permits exactly its behaviour; the first release ships levels 1 – 2 for the four assistants (level 3 – 4 behaviour is refused unless separately activated) |
| AC-23-6 | Owner control | Pause, revoke and boundary changes take effect immediately; activity is fully inspectable |
| AC-23-7 | Limits | Usage and cost limits hold |
| AC-23-8 | Provider independence | A provider can be replaced by configuration; an unavailable provider degrades without loss of records; data classes barred from external processing are not sent |
| AC-23-9 | Truthfulness to records (integrations §3) | An assistant's output cites the Weespas records it used; unverified information is not presented as fact |
| AC-23-10 | Suspension (M18-D) | A suspended agent service performs no new action |
| AC-23-11 | Journeys (integrations §9) | Activation → configuration → draft → human approval → result → audit completes on Desktop and Mobile |

Numeric limits and quality measures: **threshold to be set from baseline / pilot evidence and approved by the
Owner**.

### Risks and safeguards

| Risk | Safeguard |
|---|---|
| Agents introduced before the tools they need are dependable | Depends on verified M18 – M22; rule 8 of §2 |
| Agents turning unverified data into apparently reliable decisions | AC-23-9; operate only on verified capabilities |
| Dependence on one provider | M23-B; AC-23-8 |
| Unsolicited automated communication | First release: human-approved only; consent, disclosure, opt-out |
| Sensitive data leaving the platform | M18-E classification governs provider input |
| Authority drifting to the model | AC-23-3, AC-23-4 |

### Out of scope

An unrestricted third-party plugin or agent marketplace; automated cold calling; broad autonomous voice services;
unsupervised financial actions; browser extensions.

---

## 3. Dependency progression

```mermaid
flowchart LR
  M12[M12 Building condition + WP-C12] --> M13[M13 Field and professional verification + WP-C13]
  M13 --> M15[M15 4D and integrated risk]
  M14[M14 Neighbourhood and Commerce] --> M16[M16 UX, hardening, release]
  M15 --> M16
  M16 --> M17[M17 Language accessibility, adaptive security, PQ agility]
  M16 --> M18[M18 Mobile, Desktop, control plane]
  M13 --> M18
  M18 --> M19[M19 Supplier network, WeesStock Intelligence]
  M18 --> M20[M20 Country-aware finance, WeesStock Funding]
  M19 --> M20
  M18 --> M21[M21 Mobility]
  M20 --> M21
  M21 --> M22[M22 Relay]
  M18 --> M23[M23 Agentic services and integrations]
  M19 --> M23
  M20 --> M23
  M21 --> M23
  M22 --> M23
```

M13 – M17 (verification → geographic intelligence → 4D twin → production release → accessibility and security) →
M18 access experiences and control plane → M19 business supply and intelligence → M20 financial operations → M21
Mobility (Fleet → Dispatch → Multi-stop → assurance → Twin view) → M22 Relay → M23 agentic services operating
through already implemented and authorised workflows (proposal §3). M17 and M18 both follow M16 and neither blocks
the other. The edges are dependencies of **acceptance**; under the two-tap rule, development of a later milestone's
software on synthetic data is not forbidden by an earlier milestone's open real-data or Owner-decision criteria.

## 4. Deliberately beyond the programme

Preserved, not forced in (proposal §5; Relay §17):

| Opportunity | Treatment |
|---|---|
| Rangeland and Pasture Intelligence | Future product programme |
| Pastoralist and livestock-specific services | Future industry capability |
| Wider Industry and Livelihood Capability Packs | Future architecture and product expansion |
| Full third-party plugin marketplace | After controlled integrations mature |
| Native Windows / macOS / Linux desktop applications | Only after the Desktop PWA demonstrates a need |
| Broad autonomous voice and cold-calling services | Future; legal, consent and operational requirements |
| Full African country-by-country expansion | Progressive, after the country operating model is proven |
| Advanced cross-border funding operations | Future; jurisdiction-specific approval |

**Geographic expansion** (strategy §2) is likewise not a milestone: Nairobi, Mombasa and Nakuru are the proving
ground, with commercial activation phased by neighbourhood and category; coverage of PE data, availability of
services and actual adoption are three separate measures; the location launch-readiness gate (strategy §2.1) has no
numeric thresholds until baselines exist and the Owner approves them.

## 5. Open decisions raised by the extension

Full records — question, why it matters, options, recommendation, what is built safely meanwhile, what stays gated
— are in the owner-decision register,
[Update — 2026-12-17](../insar-city-digital-twin/m5-2/owner-decision-register.md#update--2026-12-17-two-data-pathways-m13m23-integration-open-decision-records).
None is decided.

| ID | Decision | Gates |
|---|---|---|
| OD-46 | Approval of M18 – M23 as governing scope, and of their acceptance criteria | every M18 – M23 acceptance |
| OD-47 | The first funding products and the meaning of "levels" | M20-D |
| OD-48 | Encryption / key-management architecture and KMS provider | M18-G; production tap of M19 – M23 |
| OD-49 | Owl View per-order limit and cooldown | M21-B4 production tap |
| OD-50 | The proposed 20 % sequencing penalty — contractual terms and legal review | any deduction (M21-B1) |
| OD-51 | Relay operating and licensing model | M22 production tap |
| OD-52 | Agent model providers and routing | M23-B production tap |
| OD-53 | The earlier settled Mobile requirements (not in the repository) | M18-A detailed scope |
| OD-54 | Whether Weespas-assisted supplier invitations (SMS / email) are in the first release, and their lawful basis | M19-B |
| OD-59 | A cross-service `PE_DATA_MODE` beside the existing tap settings (added 2026-12-19) | AC-13H-17 with a new variable |
| OD-60 | Authority and process for development-identity review cases (added 2026-12-19) | resolution of seed matters B, C, D |
| OD-61 | BIM georeferencing tolerance; formats beyond `pe-bim-ifc-profile/1` (added 2026-12-19) | H15-BIM accuracy claims |
| OD-62 | Placement and first supported set of the adaptive Commerce white paper (added 2026-12-19) | every AC-18C … AC-23C criterion |

Also open and carried into the extension: WD-04 (category definitions), OD-15, OD-23, OD-24, OD-25, OD-31 … OD-34,
the Project-Owner signing key.

## 6. What this document does not change

- M2 – M17: numbers, order, objectives and acceptance criteria are unchanged. No M18 – M23 work package is moved
  into an earlier milestone, and no earlier criterion is reworded.
- The Commerce workstream of M7 – M13 (ADR-0015, [15](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md))
  is unchanged; Commerce continues after WP-C13 inside M18 – M23.
- No Owner decision is created, approved or implied. Every WD status is quoted as the Owner wrote it; every OD
  keeps its status.
- No code, schema, configuration or credential was changed for M18 – M23.
- **2026-12-19:** the addendum adds work packages and criteria with new ids only; it rewords no criterion, moves no
  milestone and changes no dependency. M13 – M17's existing scope and acceptance criteria stay as they were.
- No launch geography, commercial target, funding model, regulatory interpretation, numerical readiness threshold
  or product activation is approved by this document (strategy §9).
