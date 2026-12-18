# Retention schedule — recommendation awaiting approval

> **Status: RECOMMENDED, NOT APPROVED** — with ONE exception: the floor-plan rule of **R-13** was established by the
> owner on 2026-12-02 and is implemented (a per-category job with its tests, as rule 3 below requires). For everything
> else: owner decision **OD-24** (with counsel); nothing else in this document is
> implemented, and **no other data is deleted automatically** on the strength of it. The legal references are engineering's
> reading of Kenyan law as understood on 2026-12-01; they are **NOT VERIFIED by counsel** and must be confirmed before
> any period is adopted. This is not legal advice.
>
> **2026-12-17 — M12 rows added (§3.1, R-19 … R-27).** They are a data inventory with recommended periods, **not
> approved**. One M12 deletion is implemented because it is a mandatory product rule, not a retention decision: the
> body of an unopened shop-floor prompt is deleted 10 seconds after it was sent (R-19).

## 1. Rules that hold whatever periods are approved

1. **The 24-month figure is an inactivity *review*, not a deletion deadline.** After 24 months without account
   activity, the account enters a review: the holder is notified, a grace period runs, and then each data category is
   treated by **its own** rule below.
2. **Inactivity never removes** financial records, tax information, active transactions, records of an investigation,
   dispute or legal proceeding, audit records, or anything a law requires to be kept. Where such a record must be kept
   after a deletion request, its use is **restricted** to the purpose that justifies keeping it.
3. **No table-wide or database-wide sweep.** A retention job is written per category, after the data inventory for
   that category is confirmed, with a test that it removes only that category past its period.
4. **Deletion is complete only when** search indexes, caches, downstream copies in other services, analytical
   snapshots and the backup-expiry schedule are addressed. A backup is not edited; the record expires with the
   backup's own retention, and a restore re-applies pending deletions.
5. **Anonymise rather than delete** where the record has continuing statistical or integrity value without the
   person (aggregated analytics, an audit chain whose subject is pseudonymised).

## 2. Legal references to confirm (counsel)

| Reference | What engineering understands it to require | Bears on |
|---|---|---|
| Data Protection Act, 2019 (Kenya), s. 25, s. 39 | personal data kept no longer than necessary for its purpose, unless retention is required or authorised by law, reasonably necessary for a lawful purpose, authorised by the data subject, or for historical / statistical / research purposes | every personal category |
| Data Protection Act, 2019, s. 40; Data Protection (General) Regulations, 2021 | rights to rectification and erasure; a response to an erasure request within a short statutory period (understood as 14 days); a retention schedule and periodic review are expected of a controller | deletion workflow, this schedule |
| Tax Procedures Act, 2015, s. 23 | records needed to determine tax liability kept for 5 years from the end of the reporting period | receipts, commission, settlements |
| Companies Act, 2015 (accounting records) | accounting records kept for 7 years | ledger, settlements, payouts |
| Proceeds of Crime and Anti-Money Laundering Act, 2009 | transaction and identification records kept for at least 7 years **if** the platform is a reporting institution for the payment activity | payment rail, KYC-type records |
| Limitation of Actions Act (Cap. 22) | contract claims 6 years; most tort claims 3 years | dispute evidence, structural-flag records |
| Engineers Act, 2011 / professional-record norms | retention of professional inspection records (period not established here) | structural flags, inspection evidence |

The existing provisional table in [06 §5](../insar-city-digital-twin/06-security-privacy-governance.md#5-retention-and-deletion)
(twin-scoped; "account and contact: while active + 12 months"; "audit logs: 7 years") is **superseded as a
recommendation** by this schedule and stays as the historical record. The two differ on the account period (12 months
after activity there, a 24-month review here): that difference is part of OD-24.

## 3. Recommended schedule by category

"Store" names where the data lives today (verified in the code on 2026-12-01).

| # | Category | Store | Recommended retention | On inactivity review (24 months) | On a deletion request | Reasoning | Approval |
|---|---|---|---|---|---|---|---|
| R-01 | Account identity and contact (name, phone, email, avatar) | Weespas `users` | while the account is active | notify; after a 90-day grace period, delete — unless R-05 … R-09 need a pseudonymous key | delete; keep a pseudonymous subject key where R-05 … R-09 require linkage | minimum necessary for an account the holder no longer uses | owner + counsel |
| R-02 | Authentication and device sessions (IP address, user agent, session ids) | Weespas `auth_sessions`, revocation log | 90 days after the session ends; revocation log until the longest token lifetime has passed | covered by the period | deleted with the account | security investigation value falls quickly; IP addresses are personal data | owner |
| R-03 | Contact-form submissions (name, email, phone, message, IP) | Weespas `contact_submissions` | 12 months from submission | n/a (not tied to an account) | delete on request by the submitter | purpose is answering an enquiry; none is read after it is handled | owner |
| R-04 | Behavioural analytics (visitor sessions, searches, property views, GeoIP) | Weespas analytics tables | identifiable rows 13 months; then aggregated or anonymised | anonymise | anonymise | year-on-year comparison needs 13 months; aggregates carry no person | owner |
| R-05 | Billing, entitlements, payment ledger, metering | Weespas `payment_ledger` (append-only) and billing tables | **7 years** from the end of the financial year | **not affected by inactivity** | **retained**; use restricted to tax, accounting and dispute purposes; subject pseudonymised where the law allows | tax (5 years) and accounting (7 years) records; the longer period governs | counsel |
| R-06 | Commerce orders, order events, receipts, settlements, payouts | Commerce `orders`, `order_events`, `receipts` (append-only) | **7 years** from the end of the financial year | **not affected by inactivity** | **retained** and restricted, as R-05; the buyer's display name removed from shop-facing views | the shop owner's and the platform's accounting records; also the customer's own receipts | counsel |
| R-07 | Shop business data (catalogue, stock, shop profile) | Commerce | while the shop exists; 12 months after it is closed | review with the account | delete, except what R-06 retains | the owner's business data; no purpose after closure beyond a short recovery window | owner |
| R-08 | Shop viewer events (viewer id, last position) | Commerce `shop_view_events` | 90 days | covered by the period | delete | location-bearing behavioural data; the live-viewer feature needs only recent events | owner |
| R-09 | Audit records (restricted-access audit, notification audit chain, role and privilege changes when built) | twin `restricted_access_audit`; Weespas `notification_audit` | **7 years**; never editable | **not affected** | **retained**; the subject pseudonymised after account deletion | accountability for access to confidential data; limitation periods | counsel |
| R-10 | Disputes, investigations, legal holds | to be built | until the matter is closed + the applicable limitation period (6 years for contract) | **not affected** | **retained** under hold | evidence must outlast the claim period | counsel |
| R-11 | Structural flags and inspection evidence | Weespas flags; twin evidence (planned) | **7 years** after the inspection (provisional), then review | **not affected** | not deletable unilaterally where a professional or public-safety record duty applies; access restricted instead | building-safety record; the professional-record period is not established | counsel |
| R-12 | Listings and listing media | Weespas listings, uploads | while published; 12 months after withdrawal | review with the account | delete media and listing; aggregated statistics kept | no purpose once withdrawn, beyond dispute handling | owner |
| R-13 | Documents an owner uploads to a listing (floor plans, building plans, other documents) | Weespas `property_documents` + the private document directory | **Floor plans — ESTABLISHED by the owner (2026-12-02), implemented:** a floor plan that was never available to users (never public and never interested-users-only while users could retrieve it) in the six months after its upload is **deleted after six months**. A floor plan should be available for at least four months of those six; one that was available for less is **not** deleted under this rule — the owner is warned and the condition is reported. **Enforced by the database since `c1d2e3f4a5b6` (2026-12-05,
awaiting review):** the deletion is accepted only when the database's own clock says the six months have ended and the
stored history says the floor plan was never available (public or interested, listing active) in them; the job runs
under a worker-only `retention` principal that sees floor plans only and can change no sharing choice; each reminder
and deletion is recorded in `property_document_access_log`. **Other kinds, and a floor plan after its six months:** while the owner keeps them; deleted when the owner deletes them (recommendation, not approved) | not affected by inactivity until OD-24 | the owner deletes at once (file removed; the row and its history kept as the record — since 2026-12-02 the database refuses to update, delete or truncate that history, and to delete a document row that has one; an erased account's id is cleared from the rows it wrote) | the owner's documents; the six-month rule keeps unused floor plans from accumulating | owner (rule established); OD-24 and OD-26 for the rest |
| R-14 | Dwelling-level records | twin (synthetic only; real records refused) | not applicable until OD-12 and D-6 are decided | — | — | no real record exists | OD-12, D-6 |
| R-15 | Deletion-request records | Weespas `deletion_requests` (keeps a name snapshot and reason) | 12 months, then the name snapshot removed (the fact and date of deletion kept) | n/a | — | proof that a request was honoured, without keeping the identity | owner |
| R-16 | Contributed datasets (future) | contribution platform (ADR-0014) | per the contribution's declared purpose and permitted use | — | withdrawal handled per the permitted-use record; derived products versioned | separate permissions for publication and training use | OD-21, owner |
| R-17 | Backups | `ops/backup` (encrypted archives) | the disaster-recovery retention already documented (`ops/README.md`) | — | not edited; deletions re-applied on restore; the record expires with the backup | a backup is a point-in-time copy | owner |
| R-18 | Operational logs (application, gateway) | files / journald | 90 days; must not contain secrets or personal contact data | — | — | diagnosis value is short-lived | owner |

### 3.1 M12 categories — added 2026-12-17 (recommended, NOT approved; no job activated)

Data inventory of the M12 implementation (digital shop floor in Weespas; building condition and BIM in the twin),
verified in the code on 2026-12-17. The full inventory, flows and risks are in the
[M12 DPIA draft](dpia-m12-building-condition-and-shop-floor.md). **Every period below is a recommendation awaiting
OD-24.** The single automatic deletion M12 adds is the mandatory one of R-19; **no other M12 retention job is
written to run or activated**, and the jobs an approved schedule would need are listed in the DPIA §9.2.

| # | Category | Store | Recommended retention | On inactivity review (24 months) | On a deletion request | Reasoning | Approval |
|---|---|---|---|---|---|---|---|
| R-19 | Unopened shop-floor prompt — body | Weespas Redis `sf:prompt:{id}` only (never PostgreSQL) | **10 seconds, then deleted everywhere — MANDATORY and implemented** (plan AC-C12-1; fixed, not configurable; production refuses a Redis that persists to disk) | n/a | n/a (already gone) | the rule of the product: an ignored greeting leaves no content | **settled** (15 §10; assignment 2026-12-17) — not part of OD-24 |
| R-20 | Shop-floor prompt audit (no content), blocks | Weespas `sf_prompts`, `sf_blocks` | prompt audit: 12 months; a block: while in force, then 12 months | covered by the period | delete the person's rows unless an open report or dispute needs them (R-10) | abuse investigation needs who / when / outcome, not content; a block must outlive the conversation to work | owner (OD-24, OD-35) |
| R-21 | Shop-floor conversations and messages (text, shared location, order / receipt references) | Weespas `sf_conversations`, `sf_messages` | 12 months after the conversation's last message; a shared **location** value removed from the message after 30 days | review with the account | delete the requester's side; the other party's copy handled per counsel; references to orders stay with R-06 | a chat's purpose ends with the enquiry; a location has no purpose after the meeting it arranged; nothing financial lives here | owner + counsel (OD-24, OD-35) |
| R-22 | Chat images | Weespas `sf_attachments` + private directory `released/` | with the conversation (R-21) | review with the account | delete file and mark the row | same purpose as the message that carries it | owner (OD-24) |
| R-23 | Voice notes | Weespas `sf_attachments` + private directory `released/` | 90 days, or with the conversation if shorter | review with the account | delete file and mark the row | voice is more sensitive than text and is rarely re-played after the exchange | owner + counsel (OD-24, OD-37) |
| R-24 | Call metadata (no audio exists — calls are never recorded) | Weespas `sf_calls` | 90 days | covered by the period | delete | needed briefly for abuse handling and "missed call" display | owner (OD-24, OD-37) |
| R-25 | Quarantined (infected / unscannable) shop-floor uploads; quarantined IFC originals (isolated, never processed, no reviewer workflow); shop-floor reports | Weespas private directories `quarantine/`; `sf_reports` | quarantined files: 30 days, then removed (the row with its scan outcome kept 12 months); reports: until resolved + 12 months, or R-10 if a dispute | **not affected** while a matter is open | retained under R-10 while open | evidence of abuse; no purpose once the matter closes | owner + counsel (OD-24; M13 dispute rules) |
| R-26 | Building-condition submissions, assertions and ownership links | twin `condition_submission`, `attribute_assertion` (owner-class), `property_owner_link` (all append-only); evidence files in the Weespas private document store | while the owner keeps the property record; history is never overwritten; on withdrawal: superseded and access-restricted, the subject pseudonymised after 7 years (provisional, as R-11) | **not affected** until OD-24 | superseded and restricted rather than rewritten (append-only evidence record); evidence files deleted with the owner's documents (R-13) | an owner's own record, but also evidence whose integrity depends on not being rewritten; the professional-record period is not established | counsel (OD-24) |
| R-27 | Owner BIM / IFC originals, derived 3D products, and the BIM record; condition access audit | Weespas private store (original); twin product directory (`shell.glb`, `interior.glb`); twin `bim_product`; twin `restricted_access_audit` | original and products: while the owner keeps the model; after withdrawal, files removed after 90 days, the record row kept; **audit: 7 years, never editable** (as R-09) | **not affected** until OD-24 | the owner withdraws at once (recorded as a `withdrawn` row; files removed per the period); audit retained | interior layouts are sensitive and have no purpose once withdrawn; the record of what was processed is the provenance | owner + counsel (OD-24) |

The shop-floor inventory is also machine-readable (`python -m PE.weespas.shopfloor.retention`): its `plan()` can
be dry-run and its `run()` refuses until a period is approved and a reviewed release activates a job. Settings
(`users.shop_presence_visibility`, `users.share_phone_with_shops`) follow the account (R-01).

Volatile shop-floor data — presence entries, call signalling, rate-limit counters (Redis) and member access grants
(`sf_member_grants`, seconds) — expire by their nature and need no retention job. Presence has **no history** by
design.

## 4. What approval is needed, and what engineering does meanwhile

- **OD-24 (owner, with counsel):** confirm or change each period; confirm the legal references; decide the grace
  period of the inactivity review and its notification channel.
- **Proceeds independently:** the data inventory per category (this table is its first version), the audit-safe
  deletion design (R-05, R-06, R-09 are append-only tables with database guards — a retention job must never weaken
  those guards), and the tests each job will need.
- **Does not proceed:** any deletion or anonymisation job other than the floor-plan rule of R-13, any change to the
  append-only guards, any automatic account removal.
- **M12 (2026-12-17):** the mandatory 10-second deletion of an unopened prompt's body (R-19) is implemented because
  the product rule requires it; it is not an OD-24 retention job. R-20 … R-27 are inventory and recommendation only.
