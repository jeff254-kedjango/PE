# Weespas — Mobile, Desktop, Agentic Services, Integrations and Country-Aware Business Operations

> **Owner reference document** (product-development discussion, 16 December 2026), supplied by the Project Owner on
> 2026-12-17. The document's own status: strategic recommendations for later specification; the
> **product-completeness principles and model responsibilities recorded here apply to every development
> assignment**. Where it is planned: [`../roadmap-m13-m23.md`](../roadmap-m13-m23.md).

## 1. Direction
Weespas becomes a business platform through which Owners manage operations, reach customers, procure inventory,
coordinate suppliers, understand performance and eventually delegate suitable activities to supervised digital
assistants. Four complementary capabilities on **one platform** (same identities, records, permissions, workflows):
**Weespas Mobile** (business companion), **Weespas Desktop** (business workstation), **Weespas Agentic Services**
(digital assistants executing approved activities), **Weespas Integrations** (secure connections to external
platforms, channels, government systems).

## 2. Mobile and Desktop
- **Mobile:** orders and stock; notifications; responding to customers; approving proposed actions; routine
  activities; branch activity; location-aware services; supervising agents.
- **Desktop:** business and branch administration; catalogue and bulk product management; inventory and
  procurement; supplier relationships; financial review and reconciliation; performance analysis; customer and
  order administration; employees and permissions; marketing and campaigns; agent configuration, monitoring and
  supervision.
- **Recommended initial implementation:** a desktop-optimised web experience installable as a **PWA**, sharing the
  existing platform and backend. Native Windows/macOS/Linux only when demonstrated requirements justify it.
- Mobile and Desktop never hold separate versions of business information; an activity started on one device
  continues on another under the same permissions and workflow rules.

## 3. Agentic Services
Candidate categories (proposed, not approved features): customer communication; sales and follow-up; marketing;
supplier and procurement; business intelligence; administration; branch management.
- **Sell business outcomes, not AI complexity:** "help me respond to enquiries / follow up / promote products /
  identify suppliers / monitor stock / understand performance". Pricing (subscription, usage, mix) undecided.
- **Agents work with actual business workflows** — e.g. a procurement assistant: detect a coming stock shortage →
  consult authorised supplier records → identify suppliers → compare → prepare a recommended purchase → request
  approval → submit the authorised order → update records when stock is received. It uses real Weespas data and
  controlled operations, never invents information or treats unverified information as fact.

## 4. Agent architecture and provider independence
```
Weespas Mobile / Desktop / Web
   ↓
Weespas platform and business services (identity, business, branches, users, permissions, products, stock,
suppliers, orders, customers, financial records)
   ↓
Weespas Agent Control Layer: orchestration · business-scoped access · approved tools and operations · permission
and consent checks · human approval workflows · autonomy settings · usage and cost limits · activity records and
audit · provider selection and routing
   ↓
External model providers and service connectors (OpenRouter — one possible option —, direct model APIs, other
compatible providers, communication channels, approved external services)
```
**Principle:** Weespas owns business identity, authority, permissions, records and execution controls; external AI
providers supply interchangeable intelligence. The model never receives unrestricted database access, credentials or
general authority; it requests specific operations through controlled interfaces. Provider selection considers
privacy, retention, security, cost and suitability; sensitive business/customer/financial data is not automatically
sent to an external provider.

## 5. Autonomy and supervision
| Level | Autonomy | Behaviour |
|---|---|---|
| 1 | Observe and advise | Read permitted information; recommend |
| 2 | Prepare and draft | Prepare replies, posts, reports, recommendations for human review |
| 3 | Execute with approval | Perform approved actions after an authorised person confirms |
| 4 | Bounded autonomy | Execute predefined routine activities within explicit limits and permissions |

The Owner configures boundaries, pauses agents, revokes access and inspects activity. Approval-controlled always:
financial commitments, payments, refunds, supplier purchases, significant price changes, employee permission
changes, other sensitive operations. Automated customer acquisition, cold outreach and calling need particular care:
initially research, prepared introductions and authorised follow-ups, not unrestricted unsolicited communication;
any automated messaging/voice respects consent, privacy, disclosure and opt-out per country.
**AI never independently approves permissions or financial actions** (consistent with M17 workstream C).

## 6. Integrations: connectors, plugins, extensions
*Connector* — controlled connection to an external service; *plugin* — an additional capability integrated into
Weespas; *browser extension* — adds functionality to a browser; *agent service* — a digital assistant using approved
capabilities. Foundation: a secure **integration and connector framework**; prefer official APIs and
permission-based integrations over browser automation impersonating a user. Browser extensions and a wider vetted
plugin/agent ecosystem only later; **an unrestricted plugin or agent marketplace is not the starting point**.

## 7. Government tax invoicing and country-specific systems
Every relevant shop eventually has a **country-aware Tax and Invoicing capability**; never assume every country has
the same e-invoicing platform. Kenya: **eTIMS** (KRA; system-to-system OSCU/VSCU integration, testing and
certification). References: <https://www.kra.go.ke/online-services/etims> ·
<https://www.kra.go.ke/business/etims-electronic-tax-invoice-management-system/learn-about-etims/etims-system-to-system-integration>
· <https://www.kra.go.ke/business/etims-electronic-tax-invoice-management-system/learn-about-etims/types-of-etims-solutions>.

```
Weespas business transaction and invoicing capability
   ↓ common invoice, credit note and financial records
   ↓ country-specific tax and invoicing configuration
   ↓ applicable government platform / authorised service provider / recognised reporting arrangement
```
Country adapter concerns: taxpayer and business identification; invoice formats and mandatory fields; tax
categories and calculations; numbering; credit notes and corrections; digital signatures/authentication; government
API integration; reporting and transmission; certification/accreditation; offline, retry and reconciliation;
country audit and retention. **Kenyan eTIMS is one country implementation, not the generic architecture.**
Where a country has no government e-invoicing system, Weespas may offer its own invoicing capability (commercial
invoices, records, receipts, configured taxes, accounting workflows) — but **a Weespas invoicing product is not an
officially recognised government tax-invoicing/fiscalisation system**; never claim official status or statutory
compliance without legal basis, technical validation and recognition. A government partnership or authorised
service-provider arrangement can be explored separately.

## 8. The most important principle — NO ORPHANED BACKEND CAPABILITIES
A capability that exists only in the backend and cannot be reached by the people it was designed for is incomplete.
Inventory → shop-management interfaces; suppliers → procurement users; financial records → financial interfaces;
discovery → customer/business discovery experiences; Digital Twin → viewer and professional tools; agents →
activation, configuration, supervision, approval, audit controls; tax invoicing → country-specific business
workflows. **The frontend is how the product delivers its value, not a layer added afterwards.**

**Capability completeness rule — every capability has a traceable path:**
`User need → Product capability → Backend/domain service → API or controlled operation → Permissions → Frontend
experience → User action → Observable result → Acceptance evidence` (Mobile, Desktop and any other surface). Not
every operation is exposed to every user or device, but every capability has an identified intended user, purpose
and access surface. An endpoint or a passing backend test is not delivery.

**Explicit responsibility of development models — investigate AND implement:**
Models must investigate the actual implementation (backend, APIs, permissions, frontend, end-to-end workflows),
then implement the missing parts that make the capability usable, within the approved assignment and Owner
decisions. They must not stop after: a database model; a backend service or endpoint; isolated backend tests; a
technical contract without the required UI; a frontend screen not connected to working operations; an internal tool
the intended user cannot reach. Missing user-facing experience within scope is implemented (navigation, screens,
forms, actions, permissions, validation, feedback, error handling, connection to real workflows) and the journey is
tested from the user's perspective. Existing capability is reused and connected, not rebuilt. A gap that needs work
outside the assignment, a change to an accepted milestone, a new product decision or an Owner-authorised
architectural choice is identified with the decision required — never silently expanded, never an invented Owner
decision. **A report of what is missing is evidence of investigation, not a substitute for implementing what the
assignment authorises.**

**Product Capability Register** (central traceability matrix) — per capability: name; intended user; user problem;
business outcome; backend foundation; permissions; frontend surface; workflow; integrations; dependencies;
acceptance criteria; status (implemented, backend-only, frontend-only, integrated, verified, blocked, not started).
It prevents redundant engineering and missing functionality and lets models find frontend gaps systematically.
*(Maintained at [`../capability-register.md`](../capability-register.md).)*

## 9. Avoiding redundant work and missing capabilities
Before implementing: does it exist? is it planned in an existing milestone/work package? what can be reused? is it
complete, partial or internal-only? who needs it? which surfaces expose it? what end-to-end workflow is missing?
what evidence shows users can use it? Complete the missing parts; do not rebuild what works.
**Evaluate completion end to end:** the right user can find it, access it, perform the action; permissions hold;
correct records result; the result is visible to the relevant users; errors/unavailable services/pending operations
are handled; it works on the relevant frontend; audit and evidence exist where required.

## 10. Relation to existing Commerce work
WP-C7 business identity (which business/branch an agent represents); WP-C8 permissions and isolation (agent scope);
WP-C9 inventory, suppliers, orders; WP-C10 financial records; WP-C11 discovery; WP-C12 shop floor and
communication; WP-C13 reviews, moderation, disputes. Agents operate only on capabilities that are sufficiently
implemented, verified and authorised; they never turn incomplete or unverified data into apparently reliable
decisions. These are dependencies, not allocations.

## 11. Proposed staged introduction of agents
1. **Agent foundations:** Agent Control Layer; business-scoped identity and permissions; approved tools; provider
   abstraction; audit; usage and cost limits; consent and approval workflows; data protection controls; activation,
   suspension, revocation.
2. **Supervised assistants:** customer-enquiry assistance; marketing content preparation; business reporting;
   follow-up organisation; supplier/procurement recommendations — drafts, recommendations, human approval.
3. **Controlled execution:** customer messaging; social publishing; permitted follow-ups; supplier workflow
   execution; routine stock/administrative tasks — each with defined authority, channel permissions, autonomy
   boundaries and evidence.
4. **Agent services ecosystem:** additional Weespas services and, eventually, vetted external agent providers and
   integrations; commercial packages.

## 12. Cross-country readiness
Country configuration covers: business/user verification; tax identification; invoicing and fiscalisation; tax
calculation and reporting; currency and payments; language and locale; privacy; geography and administrative areas;
external integrations; communication channels; logistics; settlement and reporting; security and regulatory
requirements.

## 13. Principles to preserve
1. One platform, multiple experiences. 2. Backend and frontend progress together. 3. Models investigate and
implement product completeness. 4. No unnecessary rebuilding. 5. Every capability has an intended user. 6. Agents
operate under Weespas authority. 7. Provider independence. 8. Human authority remains clear. 9. External
integrations are governed. 10. Country-specific tax systems are never hard-coded into the global platform. 11.
Engineering verification is not product acceptance. 12. Build for the intended scale; introduce capabilities
progressively.

## 14. Open matters
Scope and implementation of Desktop; whether native desktop apps are ever needed; the Agentic Services catalogue;
the orchestration framework; model providers and routing; permitted communication and social channels; cold
outreach and voice-agent policies; pricing and usage model; structure and ownership of the Product Capability
Register; scope of country invoicing adapters; certification/accreditation/government partnership; a standalone
Weespas invoicing product where no government platform exists; formal placement in the roadmap.

## 15. Central vision
Weespas provides the infrastructure through which a business operates, communicates, procures, sells, manages
employees, meets invoicing requirements, understands its performance and accesses supervised digital assistance —
through Mobile and Desktop. **Progress is measured by whether intended users can access a capability, complete the
workflow and obtain the outcome — not by how much backend exists.**
*Build the capability, expose it to the right user, connect it to the right workflow, implement the missing parts,
and verify that it works end to end.*
