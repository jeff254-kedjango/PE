# Weespas platform privacy and data-access policy (canonical reference)

> **Status.** Established as the **engineering direction** for every Weespas application, service, database and
> integration (owner directive of 2026-12-01). It is **not** a legally reviewed or formally approved legal or
> contractual policy: formal owner sign-off and legal review are owner decision **OD-22**
> ([register](../insar-city-digital-twin/m5-2/owner-decision-register.md)). Nothing here is legal advice.
>
> **This is the one canonical policy text.** Other documents point here and do not restate it:
> [06 — security, privacy and governance](../insar-city-digital-twin/06-security-privacy-governance.md) (the digital
> twin's data classes C0–C5, which implement this policy for twin data), `SECURITY.md` (the shipped controls) and the
> application READMEs.

| Document | Contents |
|---|---|
| this file | the policy, the role model, and how it is implemented |
| [privacy-traceability.md](privacy-traceability.md) | every requirement: where it is implemented, tested, deferred or awaiting approval |
| [access-matrix.md](access-matrix.md) | who may do what to which data category, with the authorisation rule and the test that proves it |
| [retention-schedule.md](retention-schedule.md) | recommended category-specific retention (awaiting owner and legal approval; nothing is deleted automatically, except under the one rule the owner established on 2026-12-02 — floor plans never made available, R-13) |

> **Impact assessments.** [M12 — building condition, BIM and the digital shop floor](dpia-m12-building-condition-and-shop-floor.md):
> **DRAFT — not approved** (2026-12-17); AC-C12-8 is not met until Owner and counsel review is recorded. Its data
> inventory is in the [traceability record](privacy-traceability.md) (section "M12") and the
> [retention schedule](retention-schedule.md) (§3.1, R-19 … R-27 — recommended, not approved).

## 1. How the policy is applied (read this first)

1. **It is a cross-cutting requirement, not a milestone.** There is no "privacy milestone". Each requirement is
   implemented in the existing milestone or workstream that owns the functionality, when that functionality is built
   or changed. The mapping is in the traceability record; no milestone number is invented for it.
2. **Before changing relevant functionality:** read this policy, find the requirements that apply
   (traceability record), inspect the existing roles, permissions, database privileges and tests, and preserve what
   works. Prefer an incremental change to a redesign.
3. **When changing relevant functionality:** implement the applicable requirements, add tests for **both** the
   permitted and the prohibited access, and update the traceability record and the access matrix. A relevant privacy
   defect in the code being changed is fixed, not left.
4. **What is not built now stays marked as future work** against its workstream. Planned functionality is never
   described as implemented.
5. **One immediate exception:** dwelling-level records (§5). Real dwelling records are not admitted until the
   database-level access policy is approved, implemented and independently tested.
6. **Decisions that are not engineering's** — legal bases, retention periods, exceptional-access approval, new role
   grants — are recorded as owner decisions with options and a recommendation, and are never assumed.

## 2. The policy

**Core principle.** Information stays private unless its owner has authorised the relevant disclosure or another
lawful basis permits the processing. Holding a platform role does not grant ownership of, or unrestricted access to,
another person's information.

Access to information is based on legitimate purpose, explicit permission where appropriate, assigned
responsibilities and the minimum access necessary.

### 2.1 Data ownership and user rights (PRIV-OWN)

Users must be able to: view the personal information held about them; correct it; decide whether optional personal
information is shared; withdraw a sharing permission; request a copy or export; request deletion where Weespas is no
longer authorised or required to retain it; and exercise applicable rights to object to or restrict processing.

User-submitted personal information is not freely available platform property. The platform processes it only for
disclosed, legitimate purposes on an appropriate legal basis.

*Precision required in every document and interface:* "ownership and control" is a **product principle**. It is not a
claim that a user has an unlimited property right over every record. Data-subject rights are the ones the applicable
law gives, and the platform keeps lawful processing responsibilities (for example financial and audit records, §2.9).

### 2.2 Privacy by default (PRIV-DEF)

Private personal information is private by default: phone numbers, personal email addresses, residential and street
addresses, personal contact details, private communications, financial and payment information, private property
documents, and other information capable of exposing a person's private affairs.

Registering, using a feature, uploading a property or contacting a realtor does not make private information public.
Sharing settings are independently configurable at field, document or resource level where relevant. A new sharing
setting defaults to private when it is not explicitly supplied.

### 2.3 Property information and ownership (PRIV-PROP)

Property owners control the visibility of property information they are authorised to contribute: private to the
owner, shared with selected people, shared with authorised professionals or groups, or public — at the level of the
individual document or dataset where appropriate.

Floor plans, interior photographs, ownership documents, security-sensitive layouts and similar material are private by
default. Publishing a listing does not publish confidential documents. Only verified owners or explicitly authorised
representatives manage access to a property.

**Owner clarification of 2026-12-02 — document sharing (established; applies to the paragraphs above).**

- *The owner decides, per uploaded document.* For the building plans and other building information an owner or
  landlord uploads, the owner selects who can access each item. Weespas does not make every uploaded document public
  and does not make every one private. The three choices are:
  **public** (platform users generally, under the platform's public-access rules);
  **private** (not available to ordinary platform users);
  **interested users only** (available only to users who meet the interest conditions for that building — for
  example people who have expressed interest in it). Interested-users-only is the concrete form of "shared with
  selected people or groups" above. It is not public to everyone, and it **counts as making the document available to
  users**.
- *"Private by default" means nothing is published without the owner's choice.* The choice is offered with private
  pre-selected (§2.2); it is never applied silently, and the system never replaces the owner's choice with another one.
- *The owner is told the consequences before confirming* — in plain language: who will be able to see the document,
  whether the choice counts as availability to users, and what it means for the document's retention (below).
  Reminders and warnings before the relevant dates use the existing notification mechanisms.
- *Building information is not personal information.* Layouts, floor plans, the arrangement of apartments and other
  dwellings and structural characteristics are not private merely because they describe an individual dwelling: the
  owner may share them. What this policy protects is personal information (for example the names of owners, tenants
  or occupants, phone numbers, email addresses, national identification numbers) and genuinely restricted records.
  Sharing a document with users is never access to database credentials, administrative records or unrelated private
  information.
- *Availability and retention of floor plans.* A floor plan should be available to users for at least **four months
  within the six months** that start at its upload; public and interested-users-only time both count, private time does
  not, and only time during which eligible users could really retrieve it counts. A floor plan that was **never** made
  available to eligible users in those six months is **deleted after six months**
  ([retention schedule R-13](retention-schedule.md)). That deletion rule covers that case only: a floor plan that was
  available for some time but less than four months is not deleted under it — the owner is warned and the condition is
  reported. No document is made public to satisfy the expectation, and none is deleted earlier than the rule allows.

Implementation, tests and the details this clarification leaves open: [traceability PRIV-PROP-02](privacy-traceability.md)
and [access matrix §1b](access-matrix.md).

### 2.4 Realtor and professional access (PRIV-RLT)

Realtors access what their authorised professional duties need. They do not automatically access all users' phone
numbers, email addresses, residential addresses, private property documents or confidential financial information.
Contact information is disclosed where the individual authorised it or another appropriate lawful basis applies.
Access is scoped to the client, property, assignment or transaction, and is revoked when the assignment or
authorisation ends.

### 2.5 Shop ownership and financial privacy (PRIV-SHOP)

Shop owners control the confidential business and financial information of their shops, subject to legal
obligations: sales revenue, transaction histories, balances, payouts and settlements, payment account details,
financial performance reports, costs and margins.

Financial information is not exposed publicly or to ordinary users, other shop owners, realtors or staff without
specific authorisation. Shop owners decide independently whether a shop is listed on WeStock; publishing a shop does
not publish its confidential financial information. Only the shop owner and explicitly authorised financial delegates
access its confidential financial records. A customer accesses their own transactions and receipts, not the shop's
wider records.

### 2.6 Staff and administrators (PRIV-STAFF)

Staff access only what their assigned responsibilities need. Administrators manage accounts, configuration, security,
roles and operations. Neither automatically receives unrestricted access to private user information, property
documents or shop financial records.

Exceptional access to confidential information must have a legitimate, recorded reason; be limited to the minimum
necessary; require appropriate approval; be time-limited where possible; and be auditable. **No unaudited
administrator bypass for confidential data is introduced.**

### 2.7 Data contribution and platform improvement (PRIV-CONTRIB)

Authorised professionals may contribute datasets for approved geospatial, engineering, property and analytical
purposes. Every contribution has an identified contributor, an ownership or lawful-authority record, a declared
purpose, source and provenance, validation and quality checks, and access and permitted-use classifications.

Public publication, and permission to use a contribution for model training, calibration or other platform
improvement, are **separate** permissions or lawful purposes. Uploading does not authorise unrestricted public
distribution or unrelated secondary use. Accepted information reaches authorised downstream services only for
approved purposes and within its restrictions. (Architecture: ADR-0014, requirements ADC-01 … ADC-12.)

### 2.8 Data security and access enforcement (PRIV-ENF)

Access restrictions are enforced at **both** the application and the database level; hiding information in the
interface is not sufficient. Sensitive records stay protected against direct database queries, API access, exports
and downloads, background jobs, service-to-service access and unauthorised administrative operations.

Each service receives only the privileges its responsibilities need. Human application roles stay distinct from
technical database and service identities: an application `admin` is never a PostgreSQL superuser, database owner or
unrestricted service identity. Sensitive access, denials, privilege changes, role grants, consent changes and
exceptional-access operations are auditable. Audit records do not hold secrets, credentials or unnecessary personal
information.

### 2.9 Retention, deletion and inactivity (PRIV-RET)

A documented retention schedule covers the major categories of personal and business information
([retention-schedule.md](retention-schedule.md)). The proposed default is an **inactivity review after 24 months**.
That is a review, **not a universal deletion deadline**. Financial records, tax information, active transactions,
investigations, disputes, legal proceedings and other legally required records follow their own retention
requirements.

Information with no continuing legitimate retention purpose is securely deleted, erased or anonymised. Where
retention remains necessary despite a deletion request, its use is restricted to the purpose that justifies it.
Deletion addresses search indexes, caches, downstream copies and backup-expiry schedules. **No automatic 24-month
deletion is implemented across tables** without a data inventory, a category-specific schedule and approval.

One category-specific rule is established by the owner (2026-12-02) and implemented: a floor plan that was never made
available to users is deleted six months after its upload (§2.3; R-13). It is a per-category job, not a table-wide
sweep, and it deletes nothing else.

### 2.10 Third-party sharing (PRIV-3P)

Personal information is not sold or disclosed for unrelated commercial purposes. It is shared with authorised service
providers and professional partners only for disclosed, legitimate purposes with appropriate safeguards. Publishing a
property or shop is not permission to disclose its owner's personal contact information. Third-party access is
scoped, documented and revocable where appropriate.

### 2.11 Accountability (PRIV-ACC)

Each role and permission has an accountable owner. Reviewed periodically: assigned roles and permissions; staff and
administrator privileges; property and shop ownership grants; consent and sharing preferences; database access
controls; retention and deletion schedules; audit records and exceptional access.

## 3. Role and user model

Built on the existing RBAC foundation — **not** a new set of global roles. Today (verified in code, 2026-12-01):
core account roles `user`, `agent`, `staff`, `admin` (`weespas/models/user.py`), several roles per account through
`user_roles` (which also carries `professional`, `property_owner`, `tenant`, `authority`), role dependencies
`require_agent` / `require_staff` / `require_admin` / `require_certifier` and the property-ownership check
`verify_property_ownership` (`weespas/services/auth_service.py`).

| Actor | Kind | Purpose | May | May not (by role alone) |
|---|---|---|---|---|
| Ordinary user / member | global role `user` | use public information; manage their own account and contributions | view published information; manage own profile, activity and transactions; control optional sharing; control access to what they own or manage | read another person's private information |
| Realtor / agent | global role `agent` | authorised property-market and client duties | manage assigned listings and client relationships; access what an assignment needs; see contact details only when disclosure is authorised | reach unrelated private user information or shop finances |
| Property owner | **ownership of a property resource**, not a new global role | manage their verified property | manage its information; upload eligible building data, floor plans, documents; choose public / private / shared; grant and withdraw property-specific permissions | reach another owner's property |
| Shop owner | **ownership of a shop resource** (Commerce: shop → seller → account) | manage their shop | manage the shop, products and stock; read its confidential finances; decide WeStock listing; authorise managers or financial delegates | reach another shop's finances |
| Staff | global role `staff`, to gain **job-specific scopes** (customer support, property verification, content moderation, commerce support, privacy administration) | assigned operational duties | what the assigned scope needs | read all information because they are staff |
| Administrator | global role `admin` | platform management and security | manage accounts, configuration, security, roles, operations | read private property documents, personal communications or shop finances without the controlled, approved, audited exceptional-access process |
| Professional contributor (future) | to be defined with the contribution workstream (ADR-0014, OD-21) | contribute datasets | scoped contribution capabilities | — not introduced prematurely |
| Delegate | **resource-level grant**: shop manager, inventory manager, sales operator, financial delegate, property manager, document viewer, listing manager | act for an owner within one resource | exactly what the grant names, until it is withdrawn | anything on another resource |
| Service identity | technical credential (PostgreSQL role, service secret, signed token) | run one service | the privileges that service needs | another service's database; unrestricted access; acting as a human role |

One account may hold several legitimate roles. A role or an ownership relation never grants access across unrelated
properties, shops, users or services.

## 4. Where it lands in the existing roadmap

| Existing work area | Privacy requirements carried | Existing milestone / workstream |
|---|---|---|
| User accounts, profiles, contact management | data-subject rights, private-by-default settings, consent, controlled contact disclosure | Weespas application (no numbered milestone; its scheduling is part of OD-22) |
| Property listings and building inventory | property ownership, listing visibility, document-level privacy | Weespas listings; twin M5 (property hierarchy, M5.2 Workstream 2), M12 |
| Twin and dwelling identity | dwelling-level access restriction, database enforcement | twin **M5.2 Workstream 1 (current)** — OD-12, D-6 |
| Commerce and WeStock | shop ownership, financial confidentiality, publication preference | trading layer: Commerce — scheduled across M7 – M13 (owner directive 2026-12-04): isolation M8, financial records and delegates M10, discovery's public fields M11, shop floor M12 ([15](../insar-city-digital-twin/15-commerce-development-plan-m7-m13.md) §14) |
| Realtor functionality | client- and property-scoped access | Weespas agents / listings |
| Staff and administration | least privilege, scoped responsibilities, audited exceptional access | Weespas staff / admin; twin M13 ("general audit log in use") |
| Professional data contribution | contributor ownership, provenance, permitted use, downstream access | M13 extended, evaluation phase, M16 (ADR-0014; OD-21) |
| Account lifecycle and operations | export, retention, deletion, backup and audit handling | Weespas application; M16 (production hardening) |

## 5. The immediate exception: dwelling-level records (OD-12)

Dwelling-level privacy is a prerequisite, not a later improvement.

- **Rule in force.** No real dwelling-level record is admitted into operational use until the database-level access
  policy is **approved by the owner**, **implemented**, and **independently tested**; and until the DPIA is complete
  (D-6).
- **Recommended policy (a recommendation, not an approval):** public — no access to individual dwelling records;
  ordinary application users — none unless explicitly authorised; authorised professionals — least privilege for
  approved purposes; service accounts — no unrestricted dwelling access; administrators — explicitly authorised and
  audited privileged operations only.
- **State on 2026-12-01.** The application hides dwellings and audits every reviewer read. The **database does not
  yet restrict reads**: `twin_api`, `twin_reviewer` and `twin_worker` hold table-level `SELECT` on the eleven relations
  that hold or expose a dwelling (pinned by `test_KNOWN_GAP_…`). **OD-12 is open: not approved, not implemented.**
- **State on 2026-12-02** (after the clarification in §2.3; owner register, reconciliation of that date). Settled and
  in force: the rule above, the API restriction with its audit, and "a dwelling record carries nothing about a
  person". The rows that exist are synthetic and structural. What remains open under OD-12 is only *which* dwelling
  rows — if any — the twin's service credentials are barred from reading in the database; it falls due when real
  dwelling records are to be admitted (with D-5 and D-6), not before. No restriction was added or removed.
- **State on 2026-12-05** (the Project Owner's assignment of that day directs database enforcement: interface hiding
  is not sufficient). Twin migration `0018` implements option (b) of the 2026-12-01 packet: row-level security with
  `FORCE` on the eight dwelling-bearing tables — `twin_api`, `twin_reviewer` and `twin_contributor` read 0 dwelling
  rows on every path, building rows as before — and a reviewer reads a dwelling only through the audited
  `SECURITY DEFINER` function `twin_restricted_read()` (reason required; the audit row and the record in one
  transaction). Real dwelling records stay refused (`0012`; D-6). The sub-decisions of (b) are listed as open in the
  owner register (update of 2026-12-05); traceability PRIV-DWL-03.
- **What engineering resolved without the decision (migration `0012`).** The prohibition on real dwelling records is
  now enforced **by the database** for every caller, not only by the application; a twin database without that gate
  is reported as not ready. Details, options and the approval needed:
  [traceability PRIV-DWL-01 … 04](privacy-traceability.md#dwelling-level-records-od-12) and the register entry.

## 6. Acceptance criteria for privacy work inside a milestone

For privacy work that is in the current milestone, tests cover permitted **and** prohibited access, against an access
matrix that names: unauthenticated users, ordinary users, realtors, property owners, shop owners, staff,
administrators, service identities and explicitly delegated users; and, per data category, read, create, update,
delete, publish, share, reveal, export and administrative access.

Measurable outcomes: every in-scope sensitive operation is mapped to an accountable authorisation rule (100 %); zero
unauthorised reads or writes succeed in the negative-access tests; every in-scope matrix cell has an explicit allow or
deny with repeatable evidence; new sharing settings default to private; ownership checks stop cross-owner access;
shop financial tests show isolation between owners; a revoked permission is denied afterwards; sensitive successful
access and denied privileged operations leave audit evidence; audit records hold no secret, credential or unnecessary
personal information; existing valid permissions and normal workflows keep working; the latency the checks add is
measured against a baseline before any limit is proposed. No existing test is weakened and no existing restriction is
removed to make a new test pass.
