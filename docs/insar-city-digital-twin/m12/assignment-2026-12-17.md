# M12 implementation and prior-milestone hardening — Owner assignment of 2026-12-17 (acceptance requirements)

> Recorded from the Project Owner's assignment "PE / WEESPAS — M12 IMPLEMENTATION AND PRIOR MILESTONE HARDENING"
> (starting commit `f224fb2`). This file lists the **requirements and acceptance criteria** of that assignment so
> the milestone files (`../milestones/M10.toml`, `M11.toml`, `M12.toml`) can reference them by id. It is a
> requirements record, not a status record — status lives in `../milestones/`.
>
> **Owner direction of the same date (takes precedence for development environments):** the complete software side
> is built and exercised on **synthetic development data**; real data comes later from the ground. Two pathways —
> development and production — switched "like a tap". Building-linked features run in development on **development
> identities** issued for genuine M4 candidate footprints and are labelled *Development data*; production accepts
> only genuine admitted identities. See `../../product/two-tap-data-pathways.md`.

## Part A — hardening of existing implementations

### A3. WP-C11 identity verification and building discovery
| ID | Requirement |
|---|---|
| H-C11-1 | A shop is shown as belonging to a Twin building only when: canonical `wsp_id` from the authoritative registry; identity active and permanent; validity period not expired; exactly one unambiguous current identity; admission record exists; origin on the explicit origin allowlist (per tap); publication/eligibility conditions satisfied |
| H-C11-2 | Missing, provisional, retired, expired, ambiguous, synthetic-in-production or unverifiable identities are rejected/withheld; appearing in a current-identity response is not sufficient |
| H-C11-3 | Failures, timeouts, malformed responses, unavailable identity services fail closed; no generated association |
| H-C11-4 | Retained: Weespas-minted short-lived purpose-scoped Commerce tokens; device-session binding; bounded requests/timeouts; session-aware cache and revalidation; no stale result overwrites a newer one; markers only from eligible shops on visible Twin features; standalone shop points; marker collision spreading and usable pointer targets |
| H-C11-5 | Synthetic provenance survives Commerce response → Weespas allowlist → frontend client → every card; synthetic shops/products visibly development-generated; synthetic reviews/orders/accounts/sales never in genuine ratings; simulated placements development-only, labelled, unavailable in production regardless of flags |
| H-C11-6 | Discovery experience: map-based and everywhere discovery; search by shop, product, category, area, street; area and ward filtering where data exists; street-exploration entry and navigation; business/shop profiles; shop catalogues; product discovery; comparison of shops and products; pagination; synchronised map/list selection; building popups listing each eligible shop separately; loading/unavailable/withheld/empty/unverified states; responsive, accessible, keyboard and touch; journey connects to catalogue and existing shopping/order functionality |
| H-C11-7 | Tests: active/permanent/expired; zero/one/multiple current identities; missing/invalid admission; disallowed origins; candidate ids as permanent identities; Twin outage/malformed; cache expiry/revalidation/stale races; provenance across services; real markers vs development placements; multiple shops per building; street/area filters; discovery→profile→catalogue; comparison/pagination; marker visibility/collision; the multi-service browser journey on real services and disposable databases. Fixture positives are never genuine linked-shop evidence |

### A4. C10 financial integrity and receipts
| ID | Requirement |
|---|---|
| H-C10-1 | Identical replay with the same idempotency key → one operation and a safe replay |
| H-C10-2 | Key reuse with a different amount, order, currency, method or other material payload is rejected |
| H-C10-3 | The same key text under a different operation type is a separate scope |
| H-C10-4 | A legacy key without a verifiable request fingerprint cannot be replayed as safe |
| H-C10-5 | Concurrent identical and conflicting operations give the correct single write / rejection |
| H-C10-6 | Approval consumption and financial-record insertion are atomic under rollback and the documented retry conditions |
| H-C10-7 | Fingerprint checks and database triggers are enforced, including direct SQL |
| H-C10-8 | Financial records and hash-chain history cannot be rewritten or deleted by ordinary runtime roles |
| H-C10-9 | Settlement attribution matches the linked payment writer and authority |
| H-C10-10 | Dispatcher retries and restarts cannot produce duplicate receipts or notifications |
| H-C10-11 | A missing financial authority refuses the write |
| H-C10-12 | No runtime application path can create or manufacture an Owner decision |
| H-C10-13 | Receipt channels: used only with the required customer consent; denied/unavailable channel triggers no unauthorised fallback; fake external adapter verifies attempted delivery without a real message; consent withdrawal prevents later use; no real SMS/push/WhatsApp/payment-rail/eTIMS request |
| H-C10-14 | Full journey Commerce sale → financial record → receipt → outbox → dispatcher → Weespas notification/inbox with fault injection: one receipt per eligible sale, at most one notification per receipt |
| H-C10-15 | Policy preserved: default deny; no production payment authority; no external receipt channel; eTIMS off; no delegation ceilings; no Owner approvals manufactured; test/simulated sales never shown as genuine payments |

### A5. Development seeder (default profile)
| ID | Requirement |
|---|---|
| H-SEED-1 | Default profile completes: 1,000 owners; 5,000 managers; 10,000 staff; 20,000 customers (36,000 accounts); 1,000 businesses; 5,000 shop locations; 25,000 published listings; 40,000 checkout orders; 20,000 simulated sales |
| H-SEED-2 | Bounded batches; worker utilisation; efficient API/database access; progress and phase timing; bulk verification; recovery from interruption; deterministic resume without duplicating accounts, shops, listings, orders, fulfilment actions or simulated sales; planned/created/already-present/skipped/blocked reporting; measured (not invented) throughput |
| H-SEED-3 | Every mapped shop has a verified point inside its candidate footprint and correct county; the same verified interior point is used for the shop location and the development-placement record; shared footprints get independently verified points |
| H-SEED-4 | No genuine `wsp_id`, real-data admission or genuine financial record is created or modified by seeding; development identities and links exist only on the development pathway, labelled |
| H-SEED-5 | Simulated sales live only in the development-data store, linked to synthetic orders that reached `collected`; they create/modify no payments, financial records, receipts, settlements, commissions, eTIMS submissions, WeeStock revenue records or Owner decisions; terminology cannot be mistaken for real transactions |
| H-SEED-6 | The default profile runs against a disposable/development environment only |

## Part B — M12 Core: Building Condition and Property Intelligence
| ID | Requirement (assignment §6.6 and §6.1–6.5) |
|---|---|
| M12-COND-1 | Every accepted condition assertion has valid provenance — 100 % provenance coverage |
| M12-COND-2 | Historical and conflicting assertions remain available; conflicts are exposed explicitly |
| M12-COND-3 | Current-value precedence is deterministic and tested: professionally verified > surveyed/authoritative > measured remote sensing > ML-derived > imputed; documented recency rule within a tier |
| M12-COND-4 | Missing provenance (`PROVENANCE MISSING`) or unknown confidence never produces a verified result; unknown confidence is never 1.0 |
| M12-COND-5 | Assertion model carries wsp_id, attribute, value and unit, provenance reference, confidence, evidence state, valid_from/valid_to, recorded_at/superseded_at |
| M12-COND-6 | Evidence lifecycle distinguishes owner-submitted, professional observation/verification, authoritative institutional determination, remote-sensing measurement, model-derived/imputed; professional verification depends on an existing verified credential and asset assignment (M13) — otherwise the M12 integration boundary only, with no professional-verification claim |
| M12-COND-7 | Owner submission and review journeys work end to end (backend, API, database, frontend) with identity validation, attribute/unit validation, evidence preserved, earlier assertions preserved, conflicts identified, current value with source/quality state, access and change events recorded |
| M12-ACC-1 | Unauthorised users cannot read or modify private property evidence; public users receive no C2/C3 information; owner-controlled data only to the verified owner and authorised recipients; professional evidence only to credential-verified professionals with an active assignment; institutional determinations separate; sensitive access attributable and audited; database-level controls, fail closed; dwelling privacy and floor-plan restrictions not weakened |
| M12-BIM-1 | IFC files are validated (type, integrity, size, schema, supported structure, units, CRS/georeferencing, geometry, identity references) before processing |
| M12-BIM-2 | Invalid or unsupported files are rejected or quarantined with an actionable reason and never become published Twin products |
| M12-BIM-3 | Accepted BIM output is converted to the documented OGC 3D Tiles representation and associated with the correct permanent building identity |
| M12-BIM-4 | Every BIM product is traceable to its original file and processing provenance; the original is stored securely |
| M12-BIM-5 | Reprocessing is idempotent and keeps the previous accepted output until the new one validates |
| M12-BIM-6 | Raw owner BIM, internal layouts, floor plans and interior information are never exposed through public endpoints or public tiles; public endpoints never expose restricted property information |
| M12-BIM-7 | Supported IFC profile is evidence-based; real BIM verification is claimed only after a genuine owner file is processed (synthetic fixtures labelled) |
| M12-INSAR-1 | Only valid, identity-linked, provenance-carrying M7 outputs are integrated as remote-sensing evidence; synthetic/provisional InSAR is never genuine condition evidence |

## Part C — WP-C12: Digital Shop Floor and Communication
Criteria AC-C12-1 … AC-C12-8 are those of `../15-commerce-development-plan-m7-m13.md` §10, restated in the
assignment:

| ID | Requirement |
|---|---|
| AC-C12-1 | Unopened prompts disappear at 10 s ± 0.5 s and their bodies are no longer stored anywhere; opened prompts persist as conversations |
| AC-C12-2 | Cross-shop access to presence, customer details and conversations is refused; users without the relevant shop permission see nothing |
| AC-C12-3 | Block, mute, report and end take effect within one message; a blocked shop cannot send prompts |
| AC-C12-4 | Location and microphone use always require consent and show visible indicators |
| AC-C12-5 | All attachments are scanned before release; EICAR is quarantined and never delivered |
| AC-C12-6 | Voice notes are playable later by the authorised recipient; live calls connect the customer to an authorised member and terminate cleanly; no recording occurs |
| AC-C12-7 | Configured prompt and message limits hold under scripted flood tests, with zero deliveries above the enforced limit |
| AC-C12-8 | The M12 DPIA is completed and recorded before release to real users |

Supporting requirements (assignment §7): presence only in an active shop/browsing context and only for that shop's
authorised members; no phone/contact disclosure from browsing or following (enforced at Weespas); no offline prompt
queue (OD-35 interim); persistent chat with text, emoji, images, consent-controlled location, history, delivery
states, sender identity, block/mute/report/end; floating chat window (expand, minimise, reopen, usable while
browsing, attachments, consent indicators, voice notes, call controls, desktop and mobile, keyboard accessible) and
the shop-side interface; voice notes and live calls with WebRTC + configurable TURN boundary, **no call recording**,
customer-initiated / customer-accepted calls only until OD-37; attachments quarantined and scanned with no
production bypass; explicit, testable rate limits (engineering defaults, NEEDS OWNER DECISION); orders/receipts in
conversations by reference only (WP-C10 remains the financial source of truth); realtime/chat persistence separate
from Commerce financial persistence; no second identity, permission or financial authority.

## Part D — decisions and gates (never invented)
OD-35 (prompt expiry / offline handling / conversation retention), OD-36 (presence visibility and staff contact),
OD-37 (voice-call lifecycle and recording — no recording), OD-24 (retention — recommended, not approved; no new
automatic deletion except the mandatory unopened-prompt deletion), OD-25 / PRIV-SHOP-07 (following is not consent to
share a phone number), the M12 DPIA (drafted, then Owner and counsel review), realtime/TURN/scanner production
infrastructure, ADR-0004 validation, M5 real-identity registration (original M4 run), M7 real InSAR products.

## Part E — verification
Commerce SQLite + PostgreSQL; C10 regression; real-process receipt integration; WP-C11 Commerce/Weespas/Twin;
identity admission and lifecycle; M11 regression and source census; discovery frontend unit + browser + full-stack
journey; seeder unit/geographic/resumability/default-scale; M12 assertion/provenance; IFC validation and conversion;
M12 access and privacy; WP-C12 presence/prompt/chat/attachment/voice/call/abuse; row-security and direct-SQL
refusals; security scanning, dependency checks, static analysis, lint/build. P-07 / P-08 with markers only on the
reference environment (otherwise NOT VERIFIED). Statuses: PASS, FAIL, NOT RUN, BLOCKED, NOT VERIFIED, PASS WITH
LIMITATIONS, NEEDS OWNER DECISION. Scope boundary: no M13 reviews/moderation/disputes/ADC quarantine work.
