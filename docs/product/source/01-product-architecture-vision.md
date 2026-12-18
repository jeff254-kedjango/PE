# Weespas Product and Architecture Vision — WeesStock, Crowdfunding, Supplier and Procurement Network, Platform Security

> **Owner reference document.** Supplied by the Project Owner on 2026-12-17 (document type: product vision and
> design-decision record; repository evidence baseline `8199009`). Recorded here so the roadmap (M13–M23) can be
> reconciled against it. Scope: WeesStock, funding infrastructure, supplier management, supplier acquisition, data
> protection, authentication, security and platform administration. Status words (AGREED / OPEN …) are the Owner's.
> This file records the vision; it does not by itself approve implementation — see
> [`../roadmap-m13-m23.md`](../roadmap-m13-m23.md) for where each item is planned.

## 1. Purpose and overall vision

Weespas should develop beyond a platform where businesses register, list products and receive orders, into an
interconnected business ecosystem connecting: Business Owners and their businesses; shops and branches; customers and
traders; suppliers and wholesalers; businesses seeking funding; individuals and organisations interested in funding
businesses; and Weespas platform administration, which governs availability, operation and security of services.

- **Vision A — WeesStock:** business intelligence, business discovery and a framework for different forms and levels
  of crowdfunding.
- **Vision B — Supplier and Procurement Network:** structured inventory receiving, supplier management, supplier
  intelligence, supplier discovery and supplier acquisition.
- **Vision C — Platform Security and Governance:** a common security architecture protecting users, businesses,
  suppliers, funders, financial operations and platform administration.

The objective is to build the complete product infrastructure, test it thoroughly through simulations, conduct
controlled real-world product testing and activate services through deliberate platform-level decisions.
**Regulatory and operational approval govern permitted LIVE operation; they do not prevent engineering the complete
product.**

## PART A — WeesStock: business intelligence and funding

### 2. WeesStock Intelligence
- Helps people discover businesses, understand performance and identify promising commercial opportunities.
- **Listing is a deliberate act of consent by the Business Owner.** A business that has not agreed is never visible
  merely because WeesStock can read some of its trading information.
- **Initial categories (product direction): Hot** (strong current trading, demand, operating indicators),
  **Potential** (promising indicators, including businesses whose history is not yet sufficient for a mature
  composite assessment), **Quick-growth** (meaningful acceleration against the business's own previous performance).
  Exact definitions, calculations, thresholds and qualification conditions are **to be designed**. Categories need
  not be mutually exclusive.
- WeesStock must **explain why** a business is in a category: supporting evidence, time period, confidence and known
  limitations — not just a label. **Insufficient evidence is never treated as poor performance.**
- Candidate indicators: verified revenue; order fulfilment; repeat customers; customer ratings; trading history;
  sales/revenue trends; branch-level performance; stock availability and inventory activity; supplier/procurement
  indicators; growth and expansion activity.
- The public profile exposes only information approved for publication. Private customer identities, private
  supplier information, purchase prices, detailed stock quantities and confidential financial records never become
  public because a business listed itself.

### 3. Business-level and shop/branch-level profiles (AGREED)
`Owner → Business → Shops/Branches → Performance → Funding Opportunities → Campaigns`
- A business has a consolidated performance profile without implying every branch performs identically.
- Each branch keeps its own performance history (strong branches, growth, needing improvement, expansion potential,
  location differences).
- Funding may be sought for the whole business or for a specific branch/project (e.g. a fifth branch: the four
  existing branches are historical evidence; the fifth is a **projection**, never existing trading history).
- A funding request states its own purpose, budget, targets, expected outcomes, implementation plan and reporting
  requirements. Business-level and branch-level financial information stay distinguishable.

### 4. WeesStock Funding — agreed starting model
1. The business Owner initiates a funding request.
2. WeesStock analyses the business and the proposed project.
3. The Owner provides purpose, requested amount, intended use of funds and supporting information.
4. WeesStock produces the performance evidence and identifies missing information, risks and limitations.
5. Weespas platform administration verifies and reviews the opportunity.
6. Platform administration approves or rejects it.
7. Only an approved opportunity becomes visible to potential funders, subject to the activation state of the
   relevant funding service.
8. Funding, reporting and other obligations run through the appropriate funding workflow.

A Hot / Potential / Quick-growth label never by itself qualifies a business to raise funds. Listing performance
information ≠ submitting a funding application ≠ platform approval of that application.

### 5. Funding forms and levels (candidate families — not finalised products)
| Candidate | Purpose |
|---|---|
| Community support | Contributions to support a business/project without expecting a financial return |
| Rewards and pre-orders | Contribution in exchange for an agreed product, service or reward |
| Business lending | Funding subject to defined repayment terms |
| Revenue-sharing | Returns linked to a defined business revenue arrangement |
| Equity / ownership investment | Participants acquire an ownership interest |

Each needs its own eligibility, application workflow, financial model, campaign lifecycle, terms/agreements,
disclosures, risk treatment, settlement/custody, refunds/repayments/returns, reporting/complaints and legal/regulatory
requirements. The meaning of "levels" (amount, maturity, project size, duration, product type) is open. The platform
must not force every funding model into identical rules.

### 6. Activation, suspension and existing obligations
Feature-level platform control (direction AGREED; exact model to be specified). Proposed states:

| State | Meaning |
|---|---|
| OFF | Capability unavailable |
| SIMULATION | Complete workflow with synthetic participants, synthetic businesses and simulated funds |
| PILOT | Restricted to an explicitly authorised testing environment and participants |
| LIVE | Enabled for approved production operation |
| SUSPENDED | New activity restricted while existing obligations remain manageable |

One funding product can be live while another is off (e.g. Intelligence live, investment crowdfunding unavailable).
A capability is never a frontend button mistaken for control: **a disabled service is refused by the backend**.
**Suspension preserves obligations:** participants keep access to history, refunds/cancellations,
repayments/distributions, complaints/disputes, statements/reports, required communications and outstanding
obligations. Stopping new activity ≠ abandoning existing obligations.

## PART B — Funding development and regulatory readiness

### 7. Build the complete infrastructure before live activation (AGREED)
- **Stage 1 — complete product infrastructure:** applications, project analysis, funding products, campaign lifecycle,
  participant accounts and verification, targets and commitments, refund/cancellation, settlement interfaces,
  custody integration interfaces, repayment/return workflows, reporting and audit, platform administration and
  feature controls.
- **Stage 2 — complete simulation** with synthetic businesses, participants and simulated money, through the actual
  application and backend workflows (not demonstration screens): successful and unsuccessful campaigns, expiry,
  cancellations, refunds, repayment schedules, returns/distributions, fraud attempts, duplicate submissions,
  stolen/compromised accounts, unauthorised approval attempts, interrupted transactions, service failures,
  suspensions, recovery of existing obligations. Synthetic accounts and simulated money are durably identifiable and
  separated from genuine activity and financial records.
- **Stage 3 — controlled real-world product testing** of usability, onboarding, data quality, analytical accuracy and
  operations with authorised participants; not delayed for activities that are not regulated fundraising; where the
  test itself is regulated activity the regulatory conditions must be met.
- **Stage 4 — production activation** only after the applicable legal, regulatory, custody, contractual, security,
  financial and operational requirements are satisfied.

**Regulatory distinction:** classify each funding product separately. The Capital Markets (Investment-Based
Crowdfunding) Regulations, 2022 (Legal Notice 175 of 2022; Regulation 4: an investment-based crowdfunding platform
operator must be licensed by the CMA) are particularly relevant to investment-based crowdfunding; that does not mean
every WeesStock product has the same treatment. Architecture supports third-party custody/payment arrangements;
simulated custody is never authority to hold real investor money.
References: CMA regulatory framework <https://www.cma.or.ke/tbuilder-layout-part/regulatory-framework-regulations/>;
Legal Notice 175 of 2022 <https://libraryir.parliament.go.ke/items/931a0a86-643c-46c3-a78e-97f97e66978a>.

## PART C — Supplier and procurement management

### 8–11. Structured stock receiving
- **Problem:** the shop backend lets a trader adjust stock through a general inventory operation. Receiving new stock
  should be a structured event with an accountable supplier.
- **The plus (+) Add Stock action opens a stock-receiving form:** quantity received; supplier name; supplier phone
  and/or email; optional notes. Receiving is distinct from other stock adjustments.
- **Product-specific supplier selection (AGREED):** select product/variant → retrieve suppliers associated with it →
  searchable dropdown → select. (Receiving Reebok shoes shows Reebok suppliers, not every Nike/Adidas supplier.)
  A supplier can supply many products; an existing Nike supplier can be associated with Reebok without being
  registered again.
- **Inline supplier registration:** an *Add Supplier* action inside the form (name; phone and/or email; optional
  contact person; optional notes) without leaving the receiving process.
- **Predictive matching:** as the name is typed, search the business's own supplier records; matches appear beneath
  the field with a plus (+) *Add Existing* action. No match → create and associate. A supplier is registered once per
  business and associated with as many products as needed.
- **Supplier identity ≠ supplier-product association ≠ supplier pricing.** A supplier may supply a product with no
  purchase price recorded; no invented price is required.
- **A proper stock-receipt event:** increases the correct product/variant quantity; records supplier, receiving
  person, date/time, optional note; writes a positive movement in the inventory ledger; creates the supplier-product
  relationship if missing; **prevents duplicate increases when a request is repeated** (idempotent). The existing
  append-only inventory ledger is extended, not bypassed. Operations stay distinguishable: receipt; stock count;
  correction; damaged/lost; customer return; return to supplier; branch transfer; other authorised adjustments. A
  receipt is never disguised as an unrestricted manual adjustment.

## PART D — The Weespas Supplier Network

### 12–14
- Use appropriate supplier-product relationships to understand which suppliers supply which products/categories:
  supplier discovery; product supply intelligence; supplier profiles (supplier-chosen publication); supplier
  performance (fulfilment, reliability, delivery, availability — evidence-based; **one trader's private record is
  never automatically a public supplier rating**); supplier onboarding by invitation.
- **Inviting suppliers who are not yet on Weespas (AGREED)** — comparable to WhatsApp's invitation link:
  - *Trader-initiated:* *Invite Supplier* generates a secure link the trader shares through WhatsApp, SMS, email or
    other apps; the supplier opens it and registers; the invitation is attributable to the inviting business/trader.
  - *Weespas-assisted:* the trader asks Weespas to send the invitation using the recorded contact details, with
    controlled delivery and status tracking. The two channels stay distinguishable. **Automated promotional outreach
    is not authorised merely because a supplier's phone/email was entered for procurement** (Data Protection
    (General) Regulations 2021, regs 14–15: commercial use, direct marketing, consent, opt-out —
    <https://www.odpc.go.ke/wp-content/uploads/2024/03/THE-DATA-PROTECTION-GENERAL-REGULATIONS-2021-1.pdf>); the
    lawful basis of each invitation method is established before live outreach.
  - *Invitation security:* unpredictable secure tokens; expiry; revocation; duplicate protection; attribution; abuse
    prevention and rate limits; registration and business verification; safe claiming/creation of a supplier
    business profile; protection against account enumeration and contact disclosure. The existing Manager/Staff
    invitation (which names an already registered Weespas identity) is **not sufficient**; this is a separate
    capability.
- **Three distinct concepts:** *supplier record* (private to the recording business) · *Weespas supplier identity*
  (the supplier's own verified business identity) · *public supplier profile* (what the supplier chooses and is
  authorised to publish). A private record never automatically becomes a public profile. One business never sees
  another's supplier contacts, quantities, prices or procurement history. A joining supplier can establish/claim its
  identity, verify information and decide what is published.

## PART E — How the two visions connect

- WeesStock analyses performance; the Supplier Network supplies supply-relationship and procurement information.
  Together: growing businesses with sourcing difficulty; categories with rising demand; suppliers tied to
  high-demand products; businesses whose expansion depends on inventory access; businesses whose supplier
  relationships support expansion proposals; suppliers who would benefit from joining. **Supplier information is
  evidence supporting analysis; it never automatically determines a funding outcome.**
- **Network effect:** Traders → Suppliers → More businesses → Better business information → WeesStock → Funding
  opportunities → Business growth.

## PART F — Security and data-protection architecture

- **17. Assume breach (AGREED):** no single compromised account, service or store grants unrestricted access.
  Make unauthorised access difficult; contain compromise; keep stolen private data unreadable without keys; prevent
  unauthorised change where possible; make tampering detectable; restrict and detect extraction; preserve reliable
  records and recovery. Encryption protects confidentiality only; integrity, authorisation, monitoring and recovery
  are separate mechanisms.
- **18. Encryption and key management:** in transit; at rest (databases, file storage); backups; field level for
  particularly sensitive data. Authenticated + envelope encryption with a dedicated KMS/HSM where appropriate; keys
  separated from the data; generation, storage/access control, rotation, revocation, recovery, compromise response,
  destruction; never hard-coded or stored beside the data. Limitation stated: an attacker controlling an application
  authorised to decrypt can use it — independent access controls remain.
  (OWASP Cryptographic Storage Cheat Sheet.)
- **19. Integrity:** critical records change through authorised, auditable domain operations; append-only where
  appropriate (inventory receipts and movements; funding applications and approvals; commitments; disbursements;
  repayments/distributions; financial corrections; activation decisions; permission assignments/revocations);
  mistakes corrected by compensating events. Combine database permissions, guards/triggers, append-only records,
  transaction constraints, idempotency, cryptographic hashes and **independently protected audit checkpoints** (a
  hash chain only in the same database is insufficient against a full rewrite). Append-only never means anyone may
  insert anything: every event is authenticated, authorised and validated.
- **20. Business isolation and least privilege:** extend the existing permission model and database tenant
  isolation. No cross-business access to supplier contacts/prices, procurement history, inventory, customers, staff,
  private finances, funding applications or confidential performance. Identities: Business Owner, Manager, Staff,
  Customer, Supplier, Weespas platform administrator, technical service identities — each least-privileged.
  **Platform administration has no automatic access to private business information**; exceptional access needs a
  legitimate purpose, controlled authorisation and an audit record. A compromised discovery service must not reach
  settlement or authentication databases. Enforced by backend and database, not hidden screens.
- **21. Extraction control:** restricted bulk exports; narrow API responses; export permission checks; rate limits;
  additional authentication for sensitive exports; audit of exports/downloads; unusual-access detection; limits on
  enumeration/harvesting; watermarking where useful. No promise that displayed information can never be copied.
- **22. Backups and recovery:** encrypted backups; separate credentials; restricted administration; immutable or
  offline copies; independent recovery access; regular restoration tests; integrity checks after restore. A backup
  is reliable only once restoration is demonstrated.
- **23. Monitoring and incident response:** structured records of authentication, sensitive access, authorisation
  decisions, permission changes, administrative actions, feature activation/suspension, exports, key operations,
  unusual financial activity, bypass attempts and control failures; logs must not leak sensitive data and are
  protected and independently retained. Defined processes: account, service and key compromise; data exposure;
  ransomware; suspicious exports; recovery and investigation.

## PART G — Reauthentication and sensitive-action protection

- **24. AGREED:** signing in once never grants unrestricted access to all sensitive information and operations for
  the whole session (e.g. an administrator's unattended signed-in computer). General information stays accessible;
  sensitive information and sensitive changes require **fresh authentication**; high-risk operations may need
  stronger verification; existing permissions still apply. Applies to **every** relevant user category: Owners,
  Managers, Staff, Customers, Suppliers, platform administrators.
- **25. Examples:** public business information — normally none; protected supplier contacts — per classification
  and context; confidential financial records — required; sensitive downloads — required + export permission;
  sensitive edits — required; assign/revoke permissions, transfer/grant authority — required; sensitive funding
  instruction — required; authorising financial transactions — required with stronger verification; changing a
  funding destination account — strong verification + additional controls; platform security settings — strong
  authentication + restricted authority. **Reauthentication never grants new permissions.**
- **26. Data classification (AGREED requirement):** Public · Business-private · Sensitive/confidential ·
  Restricted/critical — and finer than one global label: the same data can be private to a business, visible to its
  Owner, to a Manager within scope, to Staff only with the approved duty profile, invisible to other businesses and
  to administrators without specific authority and purpose. Classification covers data **and actions** (view, edit,
  export, delete, assign permissions, authorise transactions).
- **27. Implementation requirements:** backend verification (a frontend prompt is not enough); short-lived grant
  scoped to the protected action; server re-checks current authority and permission; **operation binding** for
  critical actions (verification of one transfer never authorises another); inactivity lock for sensitive screens;
  revocation on password change, recovery or session revocation; failed attempts recorded and rate-limited. The
  login password may be used for fresh verification but is not sufficient against every threat: passkeys / MFA for
  critical operations; independent approval for the most consequential; transaction authorisation shows amount,
  destination and purpose. (NIST SP 800-63B-4; OWASP Transaction Authorization Cheat Sheet.)

## PART H — Platform governance and feature controls

- **28. Platform Administration as the control centre** for WeesStock Intelligence, each funding product, funding
  applications, campaign publication, investor onboarding, commitments and settlement integrations, supplier
  discovery, supplier invitation dispatch and other services; separate controls for development, simulation, pilot
  and production. Disabled services are refused by the backend. Activation/suspension recorded with actor, scope,
  date, conditions and evidence. Critical controls are not alterable through unrestricted database access or by a
  single low-authority administrator; the control plane itself has strong access protection, reauthentication and
  audit.
- **29. Separation of duties:** Business Owner authority · WeesStock analytical output · opportunity verification ·
  platform approval · financial settlement · platform security administration stay distinct. A score never approves
  a campaign; an Owner cannot publish an unapproved opportunity by changing a setting; an administrator has no
  automatic authority to release money.

## PART I — Existing implementation evidence (as recorded by the Owner at `8199009`)

- **WeesStock foundation:** `commerce/services/credit_score.py`, `services/weesstock_market.py`,
  `routers/weesstock.py`, frontend `WeesStockCard.tsx`, `MarketsPage.tsx`, `MarketDetailPage.tsx`. Score weights:
  verified revenue 40 %, fulfilment 25 %, repeat buyers 15 %, ratings 12 %, trading history 8 %; composite needs
  ≥ 10 settled orders and 30 days (insufficient history = insufficient evidence). Consent-gated market; currently
  seller-oriented, not a business-and-branch model; no campaigns, commitments, agreements, settlement, repayments or
  returns; Hot/Potential/Quick-growth not implemented.
- **Financial-data limitation:** `docs/commerce/weestock-financial-record-contract.md` — contract
  `pe-commerce-financial-record/1` consumes legacy receipts only; M10 `financial_records`, `shop_receipts`,
  `order_events` are not consumed, so shop-order sales are not in v1 WeesStock figures. Needs an authoritative
  versioned contract before WeesStock underpins broader performance/funding analysis. OD-32 stays an Owner matter.
- **Supplier/inventory foundation:** `InventoryPanel.tsx`, `commerce/models/operations.py`,
  `services/inventory.py`, `routers/inventory.py`, `core/rls_operations.py`: stock adjustments with reasons/notes;
  optional supplier on some movement types (not product-filtered/searchable); business-level supplier registry with
  contacts, unique names per business; `SupplierPrice` (carries pricing — not a substitute for a price-less
  supplier-product relationship); append-only inventory ledger with guards.
- **Invitation foundation:** Manager/Staff invitations name an existing Weespas identity
  (`services/memberships.py`, `routers/governance.py`, `models/governance.py`) — no external supplier invitation
  link/onboarding.
- **Governance and financial protections:** Owner/Manager/Staff model, default deny, database isolation
  (`core/permissions.py`, `core/rls_operations.py`, `core/rls_governance.py`, permission catalogue); M10 append-only
  financial records, guards, linked corrections, delegation, idempotency (`core/rls_financial.py`,
  `services/financial_records.py`, WP-C10 record with its stated limitations).
- **Privacy/security foundation:** `SECURITY.md`, `docs/privacy/*`, row security, session authority and revocation,
  append-only guards. Not yet established: a shared encryption/key-management architecture, a central feature-control
  system, a universal sensitive-action reauthentication framework.
- **Roadmap implication:** M9/WP-C9 (inventory, suppliers, ledger), M10/WP-C10 (financial records, receipts,
  delegation, WeesStock contract), M11/WP-C11 (discovery), M13/WP-C13 (integration, verification, privacy/security
  acceptance). The complete crowdfunding mechanism and the external supplier acquisition network are **not
  allocated** in M1–M17; they need explicit work packages, architecture, dependencies and acceptance criteria.

## PART J — Decisions

### 38. Owner-agreed product decisions
| ID | Decision | Status |
|---|---|---|
| WD-01 | WeesStock combines business intelligence/discovery with a separate funding capability | AGREED |
| WD-02 | WeesStock supports business-level and shop/branch-level performance and funding opportunities | AGREED |
| WD-03 | Initial discovery categories: Hot, Potential, Quick Growth | AGREED AS PRODUCT DIRECTION |
| WD-04 | Exact category definitions, calculations and thresholds | OPEN |
| WD-05 | A business Owner initiates a funding request | AGREED |
| WD-06 | WeesStock analyses the business and proposed project | AGREED |
| WD-07 | Platform administration verifies and approves an opportunity before it is visible to funders | AGREED |
| WD-08 | Participation in WeesStock discovery is separate from applying to raise funds | AGREED |
| WD-09 | Platform administration can enable/disable individual features and services | AGREED |
| WD-10 | The complete funding infrastructure is built and tested through simulations before production activation | AGREED |
| WD-11 | Legal/operational approvals govern live activation; they do not postpone engineering the capability | AGREED |
| WD-12 | Add Stock presents a structured stock-receiving form | AGREED |
| WD-13 | The form records quantity, supplier and supplier contact, with an optional note | AGREED |
| WD-14 | Supplier suggestions are filtered by the selected product/variant | AGREED |
| WD-15 | A supplier may be associated with multiple products without duplicate supplier records | AGREED |
| WD-16 | The trader can add a supplier inline during stock receipt | AGREED |
| WD-17 | Existing supplier matches appear as predictive suggestions with an Add Existing action | AGREED |
| WD-18 | Supplier-product association is separate from supplier pricing | AGREED |
| WD-19 | Supplier intelligence: which suppliers supply which products | AGREED AS PRODUCT DIRECTION |
| WD-20 | Traders can invite suppliers who are not yet Weespas members | AGREED |
| WD-21 | A shareable supplier invitation comparable to WhatsApp's invitation link | AGREED |
| WD-22 | Supplier records and procurement information stay private to the recording business | AGREED DESIGN PRINCIPLE |
| WD-23 | The supplier's Weespas identity and public profile are distinct from another business's private record | AGREED DESIGN DIRECTION |
| WD-24 | Strong encryption, data integrity, restricted access, monitoring and recovery | AGREED SECURITY DIRECTION |
| WD-25 | Reauthentication before protected information / sensitive operations, across user levels | AGREED SECURITY DIRECTION |
| WD-26 | Sensitive data and actions classified by role, business scope and operation | AGREED DESIGN REQUIREMENT |
| WD-27 | Reauthentication never grants new permissions | AGREED DESIGN PRINCIPLE |

### 39. Proposed technical choices to refine (recommendations, not yet Owner-approved specification)
Separate funding products with individual state machines and activation controls; OFF/SIMULATION/PILOT/LIVE/SUSPENDED;
obligations preserved under suspension; secure invitation tokens (expiry, revocation, attribution, abuse
protection); a separate supplier-product relationship; envelope encryption with independently managed keys;
append-only + guards + cryptographic integrity + independently protected audit; restricted exports, anomaly
detection, scoped service identities, independent backups; short-lived operation-scoped reauthentication grants;
passkeys/MFA for high-risk actions; independent approval for the most consequential operations; an explicit data
classification and action matrix; external security verification standards as the acceptance basis.

### 40. Outstanding specifications
- **WeesStock:** category definitions, thresholds, confidence; public vs private fields; business/branch listing
  scopes; authoritative financial source contract; first funding products; levels/eligibility tiers; application
  forms and analysis requirements; review roles, approval rules, separation of duties; campaign lifecycles and
  participant obligations.
- **Funding operations:** settlement/custody per product; payment providers; financial record models (contributions,
  commitments, refunds, repayment, returns); dispute/fraud/complaints; regulatory classification and activation
  evidence per product.
- **Supplier network:** final receipt form fields/validation; product- vs variant-level relationships;
  duplicate-matching rules; verification and identity claiming; public profile fields; invitation
  expiry/status/attribution; whether Weespas-assisted SMS/email is in the first release; performance evidence and
  publication rules.
- **Security:** classification catalogue; access matrix (role × scope × classification × operation); which views
  need reauthentication; validity periods and inactivity locks; password/passkey/MFA policy; encryption architecture
  and KMS provider; key recovery/rotation/compromise; audit checkpoint architecture; export thresholds; backup and
  recovery targets; security test thresholds and penetration testing; performance budgets.

## PART K — Security acceptance expectations (security is proven by tests)
| Test | Expected outcome |
|---|---|
| Database backup stolen | Sensitive fields unreadable without separately protected keys |
| A business reads another's supplier records | Denied at application and database layers |
| Staff acts outside its duty profile | Denied regardless of successful reauthentication |
| Attacker holds an ordinary session | Cannot perform sensitive operations without fresh verification |
| Administrator leaves a signed-in computer | Sensitive areas lock and require fresh authentication |
| Attacker alters a financial or stock event | Refused, or tampering independently detectable |
| Attacker inserts an unauthorised event | Backend, permission and database guards refuse it |
| Attacker deletes audit history | Independent audit evidence remains |
| Bulk supplier-data extraction | Restricted, rate-limited and detected |
| Unauthorised funding activation | Backend refuses |
| Reauthentication succeeds, permission missing | Still denied |
| Reauthentication evidence reused for another transaction | Refused where operation-specific |
| Supplier invitation expired or revoked | Registration through it refused |
| One application service compromised | Access limited to its authorised resources |
| Primary database destroyed | Independent backup supports verified recovery |
| Funding feature suspended | New activity stops; existing obligations still manageable |

Acceptance approach: automated security tests; database permission tests; cross-business isolation; authentication
and session tests; reauthentication and transaction-authorisation tests; Weespas↔Commerce integration tests; threat
modelling; independent penetration testing; recovery/restoration tests; performance under realistic concurrency.
**Security requirements are product acceptance requirements, not optional hardening.**

## PART L — Reference framework (design references, not claimed compliance)
NIST SP 800-63B-4 <https://pages.nist.gov/800-63-4/sp800-63b.html> · NIST SP 800-207 Zero Trust
<https://csrc.nist.gov/pubs/sp/800/207/final> · OWASP ASVS 5.0 <https://asvs.owasp.org/> · OWASP Cryptographic
Storage <https://cheatsheetseries.owasp.org/cheatsheets/Cryptographic_Storage_Cheat_Sheet.html> · OWASP Transaction
Authorization <https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html> · Kenya
Data Protection (General) Regulations 2021 · CMA regulatory framework.

## Final product direction
WeesStock helps businesses understand and demonstrate performance, become discoverable and access different forms and
levels of funding through an Owner-initiated, platform-approved process. The Supplier and Procurement Network helps
traders receive stock properly, structure supplier relationships, discover suppliers and invite those not yet on
Weespas. Platform Administration and the Security Architecture govern which services are active and protect what
they process. Build for complete development and realistic simulation before live activation. **Security, integrity,
privacy, financial accountability, controlled access, recovery and performance are designed into the foundation.**
We are building a secure, extensible business network in which trading, procurement, intelligence, discovery and
funding reinforce one another — not another marketplace, a fundraising button or a supplier directory.
