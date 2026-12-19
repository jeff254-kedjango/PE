# PE / Weespas — comprehensive hardening, gap closure and capability completion assignment

> **Owner reference document**, supplied by the Project Owner on 2026-12-19 with the instruction: *"check if the
> implementation of this has been incorporated in our plans from M13 to the last milestone … if it has not been
> included include its implementation as step by step implementation … What has not been implemented should be part
> of our implementation starting from M13 going onwards … spread the work out."*
> Recorded faithfully and condensed; section numbers are the assignment's own. Planned at:
> [`../implementation-plan-m13-m23.md`](../implementation-plan-m13-m23.md) (M13 – M17 hardening work packages).
> A source document does not by itself approve implementation or record an Owner decision.

Target repository `~/src/PE`, branch `main`; historical baseline named by an earlier assignment `24f9c33`; starting
point = the actual checkout and its recorded HEAD after inspection.

## 1. Mission

Harden and complete the existing implementation (Commerce, Weespas, Twin, InSAR, development seeding, financial
operations, discovery, Shop Floor, building-condition intelligence, BIM). **Not** a rebuild, not a reduction of
functionality, not an accumulation of backend features. Governing principle: **complete, usable business
capabilities** — `User need → Capability → Backend → API → Permissions → Frontend → User action → Observable result
→ Acceptance evidence`.

### 1.1 Verified development-seed baseline (standing reconciliation of 19 December 2026)

Run `75ba61c48a00fe88`, state directory `~/.local/share/pe-demo-seed/75ba61c48a00fe88`. Phases accounts, identities,
Commerce, links and sales `complete`; final reconciliation read-only, `writes: 0`.

| Area | Verified state |
|---|---:|
| Development accounts | 36,000 (1,000 Owners · 5,000 Managers · 10,000 Staff · 20,000 Customers) |
| Businesses · Shops · Listings · Offers | 1,000 · 5,000 · 25,000 · 5,000 |
| Orders · Fulfilment records | 40,000 · 40,000 |
| Simulated sales | 20,000 |
| Simulated shop placements | 5,000 |
| Shop-building development links | 4,998 |
| Twin development building identities | 4,499 |
| Genuinely admitted building identities | 0 |

**These records and phases are preserved.** Do not reacquire M3 boundaries, repeat M4 acquisition, regenerate the M6
tileset, recreate accounts, shops or orders to obtain fresh evidence. A focused idempotent correction or a disposable
test is preferred to repeating a completed operation.

### 1.2 Known outstanding matters (must appear in the gap register)

- **A. Sales network-guard gap.** The sales phase wrote 20,000 `dev_simulated_sales` rows and reported
  `network_guard: false` (0 refused connections, 0 refused provider calls). `commerce.py` and `links.py` install
  `safety.install_network_guard()`; `sales.py` does not and uses the direct development-data database pathway. Not
  evidence of an external call; absence of attempts was not independently demonstrated. Required: inspect the full
  sales path; install the shared guard before relevant network activity (import order, process boundaries,
  connection handling, child processes); keep database-target validation; a regression test proving the guard is
  installed and effective; provider functionality cannot be invoked; a fresh isolated run reports
  `network_guard: true`; do not rerun the 20,000 sales. State the scope accurately: Python socket auditing does not
  intercept libpq; database safety keeps relying on target validation and role controls.
- **B. One shop-to-building placement mismatch.** 4,998 linked; 4,997 linked to the identity of their own placement
  candidate; 1 linked to a different development identity whose geometry nevertheless contains the shop point.
  Identify shop, candidate, identity; trace provenance and reference-resolution evidence; establish the cause
  (overlap / shared geometry, candidate assignment, reference resolution, other); record it; correct only through the
  authorised identity / reference workflow. Never overwrite `shops.wsp_id`, fabricate an identity, move the point or
  bypass review; if the evidence does not establish the correct identity, keep the exception for review.
- **C. Two Twin identity candidates held** (`geometry_matches_an_existing_asset`). Inspect the conflicts and asset
  relationships; duplicate, overlap, already-established identity or a distinct building; preserve asset and
  identity history; resolve only through a supported process with authority; keep unresolved candidates held; never
  create duplicate identities or bypass admission safeguards.
- **D. One ambiguous and one unresolved shop reference** (5,000 references: 4,998 linked with `shop_building_link`
  development provenance, 1 ambiguous, 1 unresolved). Legitimate outcomes, not defects: keep them unlinked until
  supported evidence establishes a match; no nearest-building matching, invented `wsp_id` or forced assignment.
- **E. Financial activation remains blocked.** Simulated sales created no financial records, shop receipts, receipt
  outbox entries, financial delegations, payments or settlements; the 250 existing receipts are unchanged; no Owner
  approval was fabricated. Preserve default deny; harden and validate the financial capability without activating
  it.

Each matter is tracked with evidence, impact, owner / authority dependency, implementation status and acceptance
criteria.

## 2. Working rules

Confirm repository, branch and `git rev-parse HEAD`; check whether `24f9c33` is an ancestor (never reset to it);
record the tree state; inspect implementation and acceptance records, migrations, roles, test configurations and
contracts; produce a prioritised gap register from source inspection and reproducible tests; preserve what is
correct. Never force-push, reset, clean, discard; never import a competing implementation; never rewrite committed
migrations (forward migrations only); no new persistent database, ownership change or migration of a standing
database without authorisation; no real commercial data, payment, notification or tax provider; no scope expansion
or manufactured Owner decisions, approvals, identities or authority; no unrun test claimed; no repeated expensive
acquisition or completed seed operation without demonstrated necessity; do not kill shells or processes broadly.
Make decisions and implement — do not stop at recommendations.

## 3. Critical priority — Shop Floor authentication and database security

- **3.1** `sf_member_grants` lets a user insert, update and delete their own grant rows. A user must never manufacture
  or escalate their own database authority; only a trusted server process establishes authority after a Commerce
  decision. Correct the architecture, not the tests.
- **3.2** Cryptographically verified, transaction-bound authority, reusing the platform's database-assertion
  infrastructure: signed by a trusted Weespas server authority; user bound; issuer, audience, purpose, presenter and
  expiry validated; authorised shop(s) and **explicit per-shop capabilities** in the verified assertion; bound to the
  active transaction by a verified challenge or equivalent proof of possession; replay in another transaction grants
  nothing; user-editable settings never establish identity, membership or permission; missing, malformed, expired,
  revoked or wrongly presented assertions fail closed; session identity and account-epoch changes respected. Authority
  comes from Commerce; no independent membership truth in Weespas.
- **3.3** Fine-grained capabilities kept distinct: conversation reading; replying; customer prompting; customer
  profile access; call answering and management; presence access; attachment access and operations; customer
  controls, consent and blocking; platform moderation. Commerce decides, Weespas enforces, PostgreSQL independently
  enforces the boundary. Read-only never becomes write.
- **3.4** Review every Shop Floor table and operation: RLS rows ≠ column restriction. Combine operation-specific RLS,
  column privileges, narrow authorised functions where justified, immutable-field protections and constraints,
  restricted DELETE, separated application / worker / authority / migration roles. Avoid unnecessary SECURITY
  DEFINER (pinned `search_path`, restricted EXECUTE, justified boundary). No runtime account creates or modifies its
  own authority records.
- **3.5** Security acceptance on real disposable PostgreSQL with the actual separated credentials: forged identity
  and shop settings; forged, modified, expired, replayed assertions; another user's identity; another shop's
  identity and records; read-only attempting reply / prompt / call management; direct SQL INSERT / UPDATE / DELETE;
  changing protected ownership, sender, authority or conversation fields; revoked membership and session changes;
  cross-shop leakage through joins, attachments, messages, calls, prompts; disabled or weakened RLS, missing policies,
  unexpected permissive policies; role privilege escalation; account erasure, retention and privacy. A passing HTTP
  test is insufficient; demonstrate the database boundary independently.

## 4. Data provenance and real / synthetic separation

A clearly defined data mode such as `PE_DATA_MODE ∈ {real, synthetic}`: default real; unknown or malformed refused;
synthetic refused in production at startup and per operation; origin propagated through Commerce, Weespas, Twin,
API responses, eligibility and frontend; origin never silently changed or lost between services; mismatched origins
between shop, business and Twin identity refused when establishing references or eligibility; simulated records
identified to users and administrators; synthetic identities distinct from genuine building identities. A synthetic
shop may use a location in a genuine M4 footprint but never receives a fabricated real `wsp_id`. Building, business
and shop identity stay separate; many businesses and shops may share one genuine building. Test that synthetic
records cannot enter real-only discovery, eligibility or production workflows.

**4.1** Use the current run as the provenance test case: 4,998 links attributable to simulated identities with
retained provenance; ambiguous / unresolved not presented as matches; held candidates distinguishable from admitted
identities; the mismatch traceable; no synthetic reference becomes a genuine admission; no genuine identity
manufactured by the seed.

## 5. Development seeding and location integrity

Preserve the integrated seeder (accounts, identities, Commerce, linking, sales, financial records); a normal full run
never silently bypasses required identity creation or linking; keep a read-only status / verification mode.

- **5.1** Reuse Twin's authoritative M4 footprint interpretation (no second reader); keep county containment,
  minimum edge clearance, valid reproducible interior points, correct SRS, many shops per building, explicit
  synthetic-placement provenance.
- **5.2 Exact-point rerun protection.** Read the established placement; compare with the plan; **refuse to move an
  existing placement whose planned point differs** unless a separately authorised relocation process exists; record
  the coordinates returned / confirmed by the API; verify the database placement equals the point stored by the API;
  identical reruns are idempotent. Success means the shop location and the recorded placement agree, not that a
  valid point was generated.
- **5.3 Seeding safety.** Explicit targets, modes, permissions and write intentions; no superuser for ordinary
  seeding; production or unintended databases cannot be seeded; no real payments, notifications, messages or eTIMS.
  **Correct the missing network guard in `dev/seed/sales.py`** (requirements 1 – 10: inspect `sales.py`,
  `safety.py`, `devdata.py` and the invocation path; install the shared guard; no second implementation; keep
  loopback / target validation; verify in the actual sales execution context; non-loopback connect and resolve
  refused and counted; approved loopback database access still works; no payment, receipt, settlement,
  notification, messaging or tax provider called; provider functionality unavailable or refused; the tripwire
  reports the actual process state). Isolated test, subprocess test or disposable fixture; do not rerun the 20,000
  sales; preserve their provenance, the manifest and the financial-table state.
- **5.4** Verify the completed run against the database rather than repeating it; a manifest saying `complete` is not
  proof; leave correct data untouched.

## 6. Commerce M10 — financial capability hardening

Review Owner authority and approvals; default deny; Manager delegation boundaries; Staff permissions; tenant and shop
isolation; atomicity; concurrent approval and submission; duplicate protection; attributable audit; state
transitions; direct-SQL and application privilege boundaries; financial frontend workflows. Every financial
capability usable through its authorised interface. No live payment authority inferred; no real money movement,
provider, notification or tax submission; unapproved commissions stay `not_assessed`; unresolved Owner decisions
stay unresolved. **6.1** Preserve the boundary: `dev_simulated_sales` 20,000; `financial_records`, `shop_receipts`,
`receipt_outbox`, `financial_delegations` 0; existing receipts 250 unchanged. A simulated sale never marks an order
paid, creates a settlement, a financial record or a genuine receipt, triggers a provider, or manufactures an approval.

## 7. M12 building condition, property intelligence and BIM

Preserve existing condition and urban-analysis capabilities; move BIM towards a complete, secure, modular pipeline:
secure intake; profiling and classification; format detection; conversion and normalisation; geometry validation;
georeferencing and coordinate transformation; IFC and STEP where supported; product / model representation;
persistence, provenance and service access; user-facing visualisation and review. Validate size and resource limits;
parser safety and malformed-file rejection; archive paths and external references; units and CRS interpretation;
georeferencing accuracy and explicit failure for unresolved references; geometry validation; source hashes and
processing provenance; traceable outcomes; storage and retrieval; useful user views. Upload ≠ import; conversion ≠
correct georeferencing. Representative fixtures and negative cases. Never assert structural safety without evidence
and authority.

## 8. Discovery and urban analysis

Review Commerce discovery, Twin eligibility, the discovery journey, street exploration, building inspectors, shop
visibility and urban-analysis panels. Keep physical building, business, shop, synthetic placement and genuine
building information distinct; respect origin, permissions, tenant scope, identity eligibility and customer privacy;
explain available information and limitations; never present synthetic links as verified building links.

## 9. Cross-service reliability and integration

Review Commerce, Weespas, Twin, InSAR, both frontends and development tooling: contracts, authentication, database
authority, retries, failure handling, provenance, migrations, readiness. Failures never become misleading success;
availability ≠ a working multi-service workflow; actual service processes for HTTP and browser tests where possible.
**9.1** The Commerce export → Twin link-references → Commerce apply workflow uses the `commerce_references` purpose
credential (not `commerce_app`; the earlier runtime-role apply reported 5,000 unknown shops; the purpose role then
applied 5,000 entries: 4,998 linked, 1 ambiguous, 1 unresolved, 0 unknown, 0 stale, 4,998 provenance rows). Preserve
that evidence; reruns idempotent, no duplicate identities, no review bypass; configuration mistakes, missing purpose
credentials and visibility failures reported clearly, never as unqualified success.

## 10. Complete capability review

For every major capability: user need; business capability; backend; API contract; authorisation; frontend
workflow; user action; observable result; failure and recovery; acceptance evidence; outstanding decisions or
limitations. Find backend without interface, non-functional actions, workflows that stop midway, and claims beyond
what is delivered — close these before adding features. Cover the whole commercial journey: business setup, shop
management, inventory, listings, offers, orders, fulfilment, customer interactions, discovery, staff and manager
operations, financial records, administration.

## 11. Testing and acceptance

A prioritised plan across unit, API / contract, frontend component, PostgreSQL migrations, roles, RLS and direct SQL,
multi-tenant isolation, provenance, seed idempotency and location integrity, sales network guard, financial
authority, BIM, cross-service workflows and browser journeys. Disposable databases for destructive and security
tests; nothing written to standing databases for a green result. Every test reported with command, environment,
result, skips; passed / failed / not run / blocked / not verified kept apart; model-authored records are never new
evidence.

**11.1 Required regression evidence:**

| Gap | Required evidence |
|---|---|
| Sales network guard missing | Actual sales execution context reports `network_guard: true` |
| Non-loopback network access | Focused test proves refusal and tripwire recording |
| Loopback database access | Valid database access continues to work |
| Sales provider isolation | No payment, receipt, settlement, notification or tax provider execution |
| Existing simulated sales | 20,000 rows and their provenance remain unchanged |
| Placement mismatch | Exact shop, placement candidate and Twin identity traced |
| Held Twin candidates | Both geometry-conflict cases reviewed without forced registration |
| Ambiguous reference | The shop remains unlinked unless genuine evidence resolves it |
| Unresolved reference | The shop remains unlinked unless genuine evidence resolves it |
| Successful building links | 4,998 correct development links and provenance retained |
| Reference workflow | Purpose credential, exact shop lookup, idempotency and result integrity verified |
| Financial boundary | Simulated sales do not create or activate financial records |

Tests distinguish a valid unresolved business state from a defect and demonstrate behaviour, not a supplied summary.
**11.2** Before any change to seed data: inspect the manifest and rows, prefer disposable or read-only verification,
establish whether a write is necessary, preserve the original evidence; never delete, regenerate or reassign the
20,000 sales, 5,000 placements or 4,998 links to pass a test.

## 12. Deliverables

Inspection summary; starting commit, branch, tree; prioritised gap register (all known matters); defects corrected;
security and authority architecture after hardening; migrations and purpose; implementation summary by capability
and service; exact test commands and results; evidence of complete user-facing capabilities; pass / fail / blocked /
unverified kept apart; the sales network-guard correction and its evidence; the placement-mismatch investigation;
the held candidates and ambiguous / unresolved references; confirmation that seed data and financial boundaries were
preserved; outstanding defects, decisions and limitations; the recommended next priority.

## 13. Definition of success

The platform materially strengthened without losing delivered capability; security boundaries independently
demonstrated; synthetic and real data separated; seeding reliable and geographically correct; BIM defensible;
financial authority controlled; principal capabilities usable end to end. The seed gaps resolved or retained as
justified, documented exceptions: guard installed and tested without recreating sales; mismatch understood and
handled; held candidates protected; ambiguous / unresolved references unlinked until evidence exists; provenance and
placement integrity retained; financial activation blocked until legitimate authority exists. No acceptance claimed
from code existing or unit tests passing. No commit or push unless separately instructed.
