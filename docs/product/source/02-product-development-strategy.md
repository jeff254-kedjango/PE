# Weespas Product Development Strategy — connecting the PE M1–M17 foundations to the commercial platform vision

> **Owner reference document** (consolidated discussion reference, 16 December 2026), supplied by the Project Owner
> on 2026-12-17. The document's own status: discussion material recording product reasoning and proposed workstreams;
> it does not by itself approve scope, alter M1–M17 or replace Owner decisions and acceptance. Where it is planned:
> [`../roadmap-m13-m23.md`](../roadmap-m13-m23.md).

## Executive summary
Build Weespas into a connected business operating, discovery and commercial-network platform: a business establishes
its identity, manages shops and stock, sources inventory, reaches customers, builds a trustworthy trading history,
understands its performance and pursues growth opportunities. Design for African scale from the beginning, but
**earn expansion through evidence**. Proving ground: **Nairobi, Mombasa and Nakuru**, with commercial activation
phased by neighbourhood and category while the county-wide geographic foundations mature. The digital twin may be a
meaningful local-discovery differentiator, **but ordinary shop discovery must remain usable where a verified
building identity is not yet available**. Commercial network, supplier network, WeesStock intelligence and funding
are connected but distinct products with explicit dependencies, controls and acceptance criteria.

## 1. Product opportunity
- **1.1 Local discovery connected to real businesses and places:**
  `Person → Business → Branch → Product → Location → Customer`. A customer finds a nearby shop, sees what it sells and
  current availability, orders and communicates. The twin adds a spatial layer (businesses inside identifiable
  buildings, including multi-shop buildings). **Essential product rule:** ordinary Commerce discovery does not
  depend on a verified building identity; a shop with an acceptable location participates in ordinary discovery; a
  precise building marker / building-linked experience requires the appropriate verified building relationship; an
  unresolved building identity must not block usable shop functionality.
- **1.2 A practical operating system for small and growing businesses:** establish the business (identity, Owner,
  branches, permissions) → manage the shop (products, catalogue, prices, hours, stock, employees) → source inventory
  (supplier records, product-specific supply, receipts, supplier discovery) → reach customers (neighbourhood
  discovery, social commerce, communication, baskets, orders) → build trading history (receipts, financial records,
  verified transactions, fulfilment, reviews) → understand performance (WeesStock intelligence, branch comparison,
  categories, growth) → access growth opportunities (funding applications, expansion projects, approved
  opportunities). Retention logic: businesses keep using Weespas for daily operations, not only customer
  acquisition.
- **1.3 Connect the commercial network:** `Businesses ↔ Suppliers ↔ Customers ↔ Funders`. Trader-led invitations
  support supplier acquisition. A network-growth opportunity, not a registration strategy. An association with many
  shops is never presented as proof that a supplier is reliable.

## 2. Geographic expansion — keep coverage, activation and adoption separate
Three distinct measures: (1) geographic coverage of PE data and technology; (2) availability of Weespas services in
a place; (3) actual commercial adoption and sustainable activity. County-wide building data does not establish a
functioning marketplace (which needs active businesses, accurate current products, customers, suppliers, completed
transactions, reliable fulfilment, support and trust).

| Stage | Strategic approach | Readiness focus |
|---|---|---|
| 1. Nairobi, Mombasa, Nakuru | Keep the three-county geographic foundation; phase commercial activation by neighbourhood and category | Active businesses; useful catalogues; demand; suppliers; reliable transactions; trust; support |
| 2. Nationwide Kenya | Expand after repeatable results; more counties = configuration, data readiness, operations | County/locality configuration; verification; suppliers; location handling; payments; tax/invoicing; delivery/collection; support; privacy; data quality |
| 3. East Africa, Central Africa, the Horn | Reusable country operating model; each country a separately configured environment on the common platform | Country identity/business verification; currencies and payment rails; language; law/privacy; geography; logistics; supplier/customer operations |
| 4. Africa-wide | One connected ecosystem with country-local capabilities; legal, financial and privacy obligations never merged across jurisdictions | Multi-currency/language; country payment and tax workflows; compliant cross-border discovery; controlled cross-border funding where permitted |

County focus hypotheses (to test, not findings): Nairobi — dense neighbourhood commerce, diverse categories, branch
management, high-volume discovery; Mombasa — local retail, distribution and supplier networks, coastal conditions;
Nakuru — retail, services, urban ↔ surrounding markets.

### 2.1 Location launch-readiness gate
| Area | Evidence required |
|---|---|
| Business supply | Sufficient active, properly onboarded businesses for the launch scope |
| Product availability | Useful, accurate, maintained catalogues with meaningful availability |
| Customer demand | Customers discovering, enquiring and buying |
| Supplier network | Relevant suppliers and usable business-to-supplier relationships |
| Transaction reliability | Orders, fulfilment, receipts and financial records operate correctly |
| Trust | Identity verification, permissions and genuine reviews |
| Support | A functioning response and resolution process |

**Numerical thresholds are not invented in advance:** establish baselines, then the Owner approves measurable
readiness criteria per launch scope.

## 3. Architecture for regional and continental operation
Kenya is not hard-coded into major workflows; reusable **country configuration**: identity and verification; money
and currency (rails, settlement, refunds, reporting); language and locale; law and privacy; geography (boundaries,
administrative areas, place references, location sources); commerce operations (delivery, logistics, collection,
supplier onboarding, support). One connected platform, not one universal operating configuration.

## 4. M17 and the regional ambition
M17's initial locales (en-KE, sw-TZ, fr-CD, so-SO, am-ET) align directionally with the regional ambition; they are
an accessibility foundation, not regional language coverage or proof of country readiness. **Core security, privacy,
financial controls and platform hardening are established throughout earlier milestones, not deferred to M17.**

## 5. Product workstreams to specify alongside M1–M17 (recommendations, not approved allocations)
| Workstream | Scope | Foundation / dependency |
|---|---|---|
| A. Supplier and Inventory Management extension | Structured stock receiving; supplier-product relationships; predictive supplier selection; inline registration; accurate procurement history | WP-C9 ledger, supplier entities, permissions |
| B. Supplier Network and Acquisition | External invitations; identity claiming; verification; public profiles; product discovery; permission-controlled supplier intelligence | WP-C9 model; identity/onboarding; notifications; WP-C11 discovery |
| C. WeesStock Intelligence Expansion | Business and branch profiles; authoritative financial integration; explainable categories; evidence, confidence, freshness | WP-C10 financial source; WP-C11; WP-C13 reputation |
| D. WeesStock Funding Infrastructure | Applications; analysis; platform review/approval; products and campaigns; participants; simulation; settlement interfaces; post-funding obligations | WP-C10 integrity; WeesStock analysis; approval governance; security and operations |
| E. Cross-platform Security and Activation Control | Data classification; encryption and key management; reauthentication; controlled feature activation; independent audit; isolation; monitoring and recovery | Existing privacy, isolation, financial integrity, production hardening, M17 |

Specify early enough to expose incompatible assumptions in the current architecture; that does not require starting
every workstream immediately.

## 6. What must be proven before expansion
- **Engineering maturity:** identity, inventory reliability, financial integrity, permissions, transaction
  completeness, service integration, recovery, realistic-load performance, security/privacy acceptance.
- **Product-market maturity** (passing tests does not show market value): business adoption (genuinely active;
  30/90-day retention); marketplace liquidity (relevant available nearby products; searches → orders; discovery
  time); transaction quality (fulfilment, disputes, reconciliation); supplier network (finding suppliers; invited
  suppliers joining and active); WeesStock quality (accurate, explainable, complete, fresh, useful); platform trust;
  funding operations (fair review; reconciled campaigns/refunds/settlements; informed participants).
  Registrations, page views and shops displayed are not sufficient evidence — repeated real economic activity is.

## 7. Principal risks and safeguards
| Risk | Safeguard |
|---|---|
| Launching too many capabilities at once | Coordinate shared foundations; keep distinct journeys, responsibilities and acceptance criteria per product |
| Confusing geographic coverage with commercial coverage | Report geospatial coverage, service availability and adoption separately |
| Treating analytical scores as guarantees | Explain evidence, confidence, freshness, limitations (a Hot business is not a guaranteed investment; supplier association is not reliability; an InSAR indicator is not a safety certificate) |
| Designing financial operations too late | Architect records, authorisation, custody, settlement, refunds, reconciliation and obligations before live funding; simulate early |
| Over-reliance on one administrator | Strong authentication, scoped permissions, independent approvals, tamper-evident audit; no single configuration change bypasses funding/financial/security controls |

## 8. Strategic direction
**Build a platform capable of serving Africa, but earn the right to expand by proving real business and customer
value in Kenya first.** A business infrastructure layer for local commerce: daily operating tools, discovery,
supplier relationships, trading history, performance intelligence and, when properly governed, access to funding.
Geospatial intelligence and the twin enrich the network but essential Commerce functions do not depend on unresolved
spatial identity.

## 9. Decision and status boundaries (as stated in the document)
Proposed workstreams are recommendations for Owner consideration; no launch geography, commercial target, funding
model, regulatory interpretation, numerical readiness threshold or product activation is approved by it; M1–M17
remains the governing roadmap until the Owner decides otherwise; engineering completion, test results, real-world
validation and Owner acceptance stay separate states.
*(2026-12-17: the Owner instructed that this vision be integrated into the planning documents as M13–M23 — see the
roadmap file.)*
