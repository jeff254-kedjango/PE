# Step-by-step implementation plan M13 – M23 — hardening, adaptive Commerce and Relay (addendum of 2026-12-19)

> **Status: PLAN recorded at the Project Owner's instruction of 2026-12-19** — *"check if the implementation of this
> has been incorporated in our plans from M13 to the last milestone … if it has not been included include its
> implementation as step by step implementation … What has not been implemented should be part of our implementation
> starting from M13 going onwards … spread the work out."*
>
> - Three Owner documents were checked against the plans ([roadmap M13 – M23](roadmap-m13-m23.md), `milestones/M13.toml`
>   … `M23.toml`) and against the code at `24f9c33` (2026-12-19, clean tree):
>   [07 hardening assignment](source/07-hardening-gap-closure-assignment.md) ·
>   [08 adaptive POS / storefronts / layouts white paper](source/08-commerce-adaptive-pos-storefronts-layouts.md) ·
>   [05 Weespas Relay](source/05-weespas-relay.md) (re-supplied unchanged).
> - **This document adds work; it rewords no earlier criterion.** New criteria carry new ids (`AC-13H-n` … `AC-17H-n`
>   for hardening; `AC-18C-n` … `AC-23C-n` for adaptive Commerce; `AC-22-12` … `AC-22-16` for Relay, which live in
>   the roadmap's M22 table) and `added = "2026-12-19"` in the milestone files.
> - **M13 – M17 hardening criteria** come from an Owner assignment and govern as hardening criteria of their milestone.
>   **M18 – M23 criteria stay PROPOSED** — they require Owner approval (OD-46) — and the white paper's first supported
>   set is open (OD-62). Nothing here records an Owner decision, approval, key or acceptance.
> - Live status is only in [`milestones/STATUS.md`](../insar-city-digital-twin/milestones/STATUS.md). Engineering
>   threshold ≠ Owner acceptance ≠ real-world validation.

Contents: [1 findings](#1-findings-what-was-already-planned-and-what-was-not) · [2 allocation](#2-allocation-across-the-milestones) ·
[3 rules](#3-rules-for-every-step) · [M13](#m13-h) · [M14](#m14-h) · [M15](#m15-h) · [M16](#m16-h) · [M17](#m17-h) ·
[M18](#m18-c) · [M19](#m19-c) · [M20](#m20-c) · [M21](#m21-c) · [M22](#m22-r) · [M23](#m23-c) ·
[4 decisions opened](#4-open-decisions-opened-by-this-plan)

## 1. Findings: what was already planned and what was not

| Document | In the plans before 2026-12-19? | Implemented in code at `24f9c33`? |
|---|---|---|
| **05 Relay** | **Yes** — M22 with work packages M22-A … F and AC-22-1 … 11 ([roadmap M22](roadmap-m13-m23.md#m22)); source 05 records every section of the re-supplied text | **No** — no leg, handover, exchange point or custody concept exists; depends on M21, which is not started. Missing from the plan: a step-by-step sequence and five criteria (matching rule of Relay §6, notifications and waiting limits §7 / §9, licensed-operator integration §5, recipient verification §12, success-measure instrumentation §16) — added in [M22](#m22-r) |
| **07 Hardening assignment** | **No** — none of its matters is a criterion of M13 – M23 (searched: `sf_member_grants`, network guard, `PE_DATA_MODE`, placement mismatch, held candidates) | **Mostly not.** Verified by reading the code: `dev/seed/sales.py` installs no network guard (accounts, identities, locations, commerce, links do); the Shop Floor migration `weespas/migrations/versions/e3f4a5b6c7d8_shop_floor.py` gives `sf_member_grants` policies `sfg_create` / `sfg_change` / `sfg_remove` that let a user write their **own** grant rows, and `sf_member()` trusts that table; no data-mode setting or per-record origin exists in Commerce; `dev/seed/commerce.py` sends `PATCH /shops/{id}/location` to the planned point **before** it compares the recorded placement, so a rerun with a different plan moves the shop and only then reports the placement collision; the BIM pipeline (`twin/bim/`: `georef.py`, `ifc.py`, `step.py`, `product.py`) has no separate intake / profiling / format-detection stages. Already in place and reused: the database-assertion mechanism (`ops/db/assertions.py`, `weespas/core/db_assertions.py`), the network guard (`dev/seed/safety.py`), the purpose credential `commerce_references`, the M12 BIM criteria M12-BIM-1 … 7 and profile `pe-bim-ifc-profile/1` (OD-56), the WP-C10 financial guards with default deny |
| **08 Adaptive POS white paper** | **No** — no operating model, storefront composition, POS, layout designer, resource or availability concept in any milestone | **No.** Present and reused: catalogue and variants (`listings`, `listing_variants`), single-reduction offers (`commerce/services/pricing.py`), baskets, shop orders and fulfilment (`commerce/services/shop_orders.py`), append-only inventory ledger, suppliers, financial records and receipts, branch settings and hours. Absent: operating profile / capability registry (shop `category` is a fixed slug list in `commerce/core/categories.py`), storefront composition (`Storefront.tsx` is a fixed catalogue), counter POS, facets, holds / bookings, resources with stable identity, layout editor, every vertical workflow, agent interface |

## 2. Allocation across the milestones

The order follows dependency and risk: **correct what exists before building on it** (M13 – M17), then build the
white paper in its own phase order on the M18 foundations, then Relay on M21, then agents last.

| M | Added work packages | From | Why here |
|---|---|---|---|
| M13 | H13-GAP, **H13-SF** (critical), H13-SEED, H13-REF, H13-FIN, H13-ORIG | 07 §1.2, §2 – §6, §9.1, §11 | M13 already closes the Commerce security review (AC-C13-5) and Commerce acceptance; Shop Floor authority is a live security defect; seed and financial corrections protect every later milestone |
| M14 | H14 — discovery and urban-analysis integrity | 07 §4, §8 | M14 is Neighbourhood and Commerce Intelligence; it consumes the discovery contract |
| M15 | H15-BIM — modular, defensible BIM pipeline | 07 §7 | M15 is the Twin (4D) milestone; BIM products are Twin products; M12-BIM-1 … 7 are preserved and extended |
| M16 | H16 — cross-service reliability, complete journeys, capability review, production refusal of synthetic data | 07 §4, §9, §10 | M16 is production hardening and release |
| M17 | H17 — continuous database-boundary drift detection | 07 §3.4 – §3.5 | M17-C adaptive security and compartmentalisation |
| M18 | M18-L baseline and operating profiles · M18-M storefront composition and facets · M18-N shared staff workspace and Counter & Retail POS | 08 Phases 0, 1, 4, 6 (first design) | Product experience; Desktop / Mobile surfaces; capability activation through the M18-D control plane |
| M19 | M19-D resources and availability · M19-E POS Layout Designer · M19-F Table-service POS · M19-G Production & work orders | 08 Phases 2, 3, 6 (second design), 7 | Stock, supplier and ledger foundations of M19; the editor proven on restaurant and vehicle layouts |
| M20 | M20-G shared promotion engine · M20-H Wholesale & project trade · M20-I Accommodation · M20-J Appointment & queue | 08 Phases 5, 7 | Pricing, invoicing, charges, deposits and account terms sit with the financial authority |
| M21 | M21-D Seat & ticketing · M21-E Rental & asset | 08 Phase 6 (third design), 7 | Vehicles and fleets of M21; passenger seats ≠ vehicle dispatch |
| M22 | Relay step sequence R1 – R8 and AC-22-12 … 16 | 05 | Completes the existing M22 plan |
| M23 | M23-H agent access to resources and layouts · M23-I robotics-readiness assessment | 08 Phase 8, §9 | Agents last, over verified capabilities (roadmap rule 8) |

The dependency graph of [07 §1](../insar-city-digital-twin/07-milestone-dependencies-and-risk-register.md) is **not
changed**: every new work package fits an existing edge (M13 → M18 carries the hardened security into adaptive
Commerce; M19 → M20 → M21 carry resources, availability and finance).

## 3. Rules for every step

1. **Inspect, reuse, then build** (roadmap §2 rule 2; white paper §11.3). Each step starts by recording what existing
   code it reuses and why anything new is needed; no parallel identity, permission, media, document, financial or
   availability authority.
2. **Two taps.** Built and exercised on synthetic development data on disposable databases; production refuses
   synthetic records server-side; development evidence satisfies engineering criteria only.
3. **Standing databases are read-only** for a session (CLAUDE.md §3). The seed run `75ba61c48a00fe88` is **verified, never
   regenerated**: no rerun of accounts, shops, orders, the 20,000 simulated sales, the 5,000 placements or the 4,998
   links to obtain evidence.
4. **Forward migrations only**; never weaken a guard, policy, validation or test to pass.
5. **No orphaned capability**: every step ends at a user surface and a journey test, or records why not.
6. **Evidence** under `~/.local/share/pe-evidence/<date>-<topic>/`; tests under the shared lock; skips are not passes.

---

<a id="m13-h"></a>

## M13 — hardening and gap closure (from the 2026-12-19 assignment)

Work packages: **H13-GAP** baseline and gap register · **H13-SF** Shop Floor authority and database security ·
**H13-SEED** seeding safety and location integrity · **H13-REF** reference workflow and identity review cases ·
**H13-FIN** financial capability hardening · **H13-ORIG** data origin. M13's existing scope (05 §6.9, AC-C13-1 … 5,
OD-21) is unchanged; AC-C13-5 (Commerce security review closed) now has H13-SF and H13-FIN as inputs.

### Steps

| Step | Work | Reuses | Exit evidence |
|---|---|---|---|
| H13.0 | Record HEAD, branch, ancestry of `24f9c33`, tree state; write the **gap register** (`docs/insar-city-digital-twin/m13/gap-register.md`): matters A – E of the assignment plus every finding of this plan's §1, each with evidence, impact, authority dependency, status and acceptance criterion | this plan's §1 | AC-13H-1 |
| H13.1 | **Shop Floor inventory.** Every `sf_*` table, operation, policy, function, trigger, grant and role (application, worker, authority, migration); map each operation to the nine capabilities (conversation read · reply · customer prompt · customer profile · call answer / manage · presence · attachments · customer controls, consent and blocking · platform moderation) and their Commerce permission keys | `weespas/shopfloor/`, migration `e3f4a5b6c7d8`, `commerce/core/permissions.py` | inventory table in the gap register |
| H13.2 | **Assertion profile.** Extend the existing database-assertion mechanism with a Shop Floor purpose: issuer = the Weespas authority key, audience = the Weespas database, presenter = the runtime role, subject = user, account epoch / session, expiry, and `shops → capabilities`; bound to the transaction by the mechanism's challenge (or an equivalent proof of possession added to it, not a second mechanism). Weespas signs only after a **Commerce decision** obtained through the existing internal door | `ops/db/assertions.py`, `weespas/core/db_assertions.py`, `weespas/shopfloor/authority.py`, `weespas/routers/internal_commerce.py` | design note + unit tests of claims |
| H13.3 | **Forward Alembic migration.** Remove the runtime role's ability to insert, update or delete authority (drop `sfg_create` / `sfg_change` / `sfg_remove` for it; retire `sf_member_grants` as a trust source or make it writable only by the authority role); rewrite `sf_member()` to evaluate the verified assertion; operation-specific RLS per table; column privileges and immutable-field triggers for sender, shop, conversation, author, authority and ownership columns; DELETE restricted; every SECURITY DEFINER function justified with pinned `search_path` and restricted EXECUTE | Alembic chain, `ops/db/privileges.py` | AC-13H-2, AC-13H-5 |
| H13.4 | **Enforcement in three layers.** Commerce decides the capability; Weespas routes require it; PostgreSQL enforces it independently. Read-only never writes. Which duty profiles hold which capability stays OD-29 (default deny) | Commerce permission engine | AC-13H-4 |
| H13.5 | **Security suite on disposable PostgreSQL with the actual separated credentials**: forged GUCs; forged, modified, expired, replayed and other-transaction assertions; other user; other shop; read-only attempting reply / prompt / call management; direct SQL INSERT / UPDATE / DELETE; protected-column changes; revoked membership and epoch change; cross-shop leakage through joins, attachments, messages, calls, prompts; catalogue checks for disabled RLS, missing or unexpected permissive policies, role escalation; erasure and retention (with the OD-58 limit stated) | `weespas/tests/postgres/`, `ci/lib.sh` | AC-13H-3, AC-13H-5, AC-13H-6 |
| H13.6 | **Sales network guard.** Install the shared `safety.install_network_guard()` in the sales phase before any network activity (check import order, process and child-process boundaries, connection handling); keep target validation; report the tripwire of the executing process; document that libpq is not intercepted. Subprocess test on a disposable database: `network_guard: true`, non-loopback connect and resolve refused and counted, loopback database access works | `dev/seed/safety.py`, `sales.py`, `devdata.py` | AC-13H-7 |
| H13.7 | **Sales provider isolation and financial boundary.** Prove the simulated-sales path imports and calls no payment, receipt, settlement, notification, messaging or tax adapter and writes no `financial_records`, `shop_receipts`, `receipt_outbox`, `financial_delegations`; orders are never marked paid | `dev/seed/sales.py`, Commerce fake adapters | AC-13H-8 |
| H13.8 | **Exact-point rerun protection.** Read the recorded placement **before** any location change; refuse (blocked, no PATCH) when the planned point differs; record the coordinates the API returns; verify the database placement equals the stored shop point; identical reruns idempotent; relocation only through a separately authorised process (none exists — so refused) | `dev/seed/commerce.py`, `locations.py` | AC-13H-9 |
| H13.9 | **Seeding least privilege.** Ordinary seeding with no superuser; explicit target, mode, permission and write intention; production and unintended targets refused (extend the M11 seed tests, never weaken them) | `dev/seed/safety.py`, `dev/seed/tests/` | AC-13H-11 |
| H13.10 | **Reference workflow.** Export and apply through `commerce_references`; the runtime role refused with a clear configuration error (never "5,000 unknown shops" as a result); missing credential and visibility failures are failures; result arithmetic processed = linked + ambiguous + unresolved + unknown + stale; reruns create no duplicate provenance or identity | Commerce reference export / apply, Twin link-references | AC-13H-12 |
| H13.11 | **Read-only reconciliation of run `75ba61c48a00fe88`** (prepared command, read-only transaction): manifest vs rows for every phase and the counts of source 07 §1.1; 4,998 links attributable to development identities with provenance; 0 genuine admissions; financial tables at 0 and 250 receipts unchanged; `writes: 0` | `dev/seed/verify.py`, standing status | AC-13H-10 |
| H13.12 | **Review cases** (matters B, C, D): trace the mismatched shop (shop, placement candidate, linked identity, provenance, cause); review both held candidates (duplicate / overlap / established identity / distinct building); confirm the ambiguous and unresolved shops stay unlinked; record everything in the gap register; resolve only through the authorised review workflow — authority is OD-60 | Twin identity review queue, reference results | AC-13H-13; OD-60 |
| H13.13 | **Financial capability hardening** (M10 / WP-C10): default deny; Owner / Manager / Staff and delegation boundaries; tenant and shop isolation; atomicity; concurrent approval and submission; duplicate protection; attributable audit; state transitions; direct-SQL boundary — on disposable PostgreSQL | `commerce/services/financial_records.py`, `commerce/core/rls_financial.py` | AC-13H-15 |
| H13.14 | **Financial usability**: every financial capability reachable and usable through its authorised screen (Money tab, delegations, statements) in a browser journey on the development tap; no activation, no fabricated approval, commissions `not_assessed` | `weespas-frontend/src/components/trade/seller/finance/` | AC-13H-16 |
| H13.15 | **Data origin.** Per-record origin (`real` / `synthetic`) on Commerce businesses and shops and their references, carried in Weespas and Twin responses, eligibility decisions and frontend labels; never lost or changed between services; mismatched shop / business / identity origins refused when linking or deciding eligibility; process mode derived from the existing tap settings — default real, unknown or malformed refused, synthetic refused in production at startup and per operation. Whether a separate `PE_DATA_MODE` variable is added is OD-59 (safe default: no new mode — CLAUDE.md §2) | two-tap rule, Twin `data_origin`, Commerce development tables | AC-13H-17; OD-59 |
| H13.16 | Update the gap register, the capability register and the engineering acceptance register with the results | — | `pe-audit gate M13` |

### Criteria (added 2026-12-19)

| Id | Work package | Criterion |
|---|---|---|
| AC-13H-1 | H13-GAP | Baseline recorded (HEAD, branch, ancestry of `24f9c33`, tree) and a gap register lists matters A – E and every finding of §1, each with evidence, impact, authority dependency, status and acceptance criterion |
| AC-13H-2 | H13-SF | No runtime or worker role can insert, update or delete Shop Floor authority; the self-maintained grant policies are removed by a forward migration; direct SQL attempts with the runtime credential are refused |
| AC-13H-3 | H13-SF | Shop Floor database authority exists only through a Weespas-signed assertion issued after a Commerce decision, validated for issuer, audience, purpose, presenter, subject, epoch and expiry, carrying shops and per-shop capabilities, bound to the current transaction; forged, modified, expired, revoked, replayed, other-transaction and other-user assertions and user-editable settings grant nothing (fail closed) |
| AC-13H-4 | H13-SF | The nine Shop Floor capabilities are distinct and each is decided by Commerce, enforced by Weespas and enforced independently by PostgreSQL; read-only authority never performs a reply, prompt, call management, attachment write or customer control |
| AC-13H-5 | H13-SF | Per table and operation: RLS, column privileges and immutable-field protections prevent changing sender, shop, conversation, author, authority or ownership columns through a permitted UPDATE; DELETE restricted; SECURITY DEFINER functions minimal with pinned `search_path` and restricted EXECUTE; a catalogue test fails on disabled RLS, a missing policy or an unexpected permissive policy |
| AC-13H-6 | H13-SF | Revoked membership and account-epoch or session changes stop access at the next transaction; no cross-shop leakage through joins, attachments, messages, calls or prompts; erasure and retention protections hold — all on disposable PostgreSQL with the actual separated credentials |
| AC-13H-7 | H13-SEED | The sales phase installs the shared network guard before network activity; a fresh isolated execution reports `network_guard: true`; non-loopback connections and hostname resolution are refused and counted; approved loopback database access works; database-target validation preserved; the libpq limitation documented |
| AC-13H-8 | H13-SEED | The simulated-sales path cannot invoke payment, receipt, settlement, notification, messaging or tax functionality and writes no financial record, shop receipt, receipt outbox entry or financial delegation; no order is marked paid |
| AC-13H-9 | H13-SEED | A rerun never moves an established shop placement: the recorded placement is read first, a differing planned point is refused before any location change, the API-confirmed point is recorded, database placement equals the stored shop point, identical reruns are idempotent |
| AC-13H-10 | H13-SEED | Run `75ba61c48a00fe88` reconciled read-only against the database (not the manifest): counts of source 07 §1.1, link provenance, 0 genuine admissions, financial tables at 0, 250 receipts unchanged, `writes: 0` |
| AC-13H-11 | H13-SEED | Ordinary seeding uses no superuser credential; target, mode, permission and write intention are explicit; production and unintended databases are refused |
| AC-13H-12 | H13-REF | Reference export and apply use the `commerce_references` purpose credential; the runtime role, a missing credential or a visibility failure produce a clear failure, never a success result; result arithmetic holds; reruns are idempotent (no duplicate provenance rows or identities) |
| AC-13H-13 | H13-REF | Matters B, C and D investigated and recorded with evidence: the mismatched shop, its candidate and linked identity traced with the cause; both held candidates reviewed without forced registration; the ambiguous and unresolved shops remain unlinked; no direct `shops.wsp_id` write, nearest-building match or fabricated identity |
| AC-13H-15 | H13-FIN | Financial authority holds on disposable PostgreSQL: default deny, role and delegation boundaries, tenant and shop isolation, atomicity, concurrent approval and submission, duplicate protection, attributable audit, valid state transitions, direct-SQL boundary |
| AC-13H-16 | H13-FIN | Every financial capability is usable through its authorised screen in a browser journey on the development tap, with no activation, no fabricated Owner approval and unapproved commissions `not_assessed` |
| AC-13H-17 | H13-ORIG | Record origin is carried through Commerce, Weespas, Twin, API responses, eligibility and frontend labels without loss; mismatched origins are refused when linking or deciding eligibility; the process mode defaults to real, refuses unknown values and refuses synthetic data in production at startup and per operation |
| OD-59 | H13-ORIG | Owner decision: whether a cross-service `PE_DATA_MODE` setting is introduced in addition to the existing tap settings |
| OD-60 | H13-REF | Owner decision: who may resolve development-identity review cases (held candidates, placement mismatch, ambiguous / unresolved references) and through which process |

(Number 14 of the AC-13H series is intentionally unused: the resolution of review cases is the decision OD-60, not
an engineering criterion.)

---

<a id="m14-h"></a>

## M14 — discovery and urban-analysis integrity

| Step | Work | Exit evidence |
|---|---|---|
| H14.1 | Inventory every discovery, eligibility, street-exploration, building-inspector, shop-visibility and urban-analysis surface and the fields it returns; mark each with origin and identity kind | inventory in the M14 record |
| H14.2 | Origin rules in discovery: synthetic-origin shops and links excluded from real-only discovery and eligibility; on the development tap labelled "Development data"; development links never shown as verified building links (builds on AC-13H-17) | AC-14H-1 |
| H14.3 | Identity separation in responses and screens: building identity, business, shop, synthetic placement and genuine building information distinct; many businesses and shops per building | AC-14H-2 |
| H14.4 | Privacy and scope: no private customer or shop information exposed because a building or business is discoverable; tenant scope and eligibility respected; screens explain what is known and its limits — browser journey | AC-14H-3 |

| Id | Work package | Criterion |
|---|---|---|
| AC-14H-1 | H14 | Synthetic-origin shops and development links never appear in real-only discovery or eligibility; on the development tap every such item is labelled "Development data" and never presented as a verified building link |
| AC-14H-2 | H14 | Discovery responses and screens keep physical building identity, business, shop, synthetic placement and genuine building information distinct, and support several businesses and shops in one building |
| AC-14H-3 | H14 | Discovery exposes no private customer or shop information, respects tenant scope and identity eligibility, and explains available information and limitations (browser journey) |

---

<a id="m15-h"></a>

## M15 — a modular, defensible BIM pipeline

M12-BIM-1 … 7 and the profile `pe-bim-ifc-profile/1` (OD-56) are preserved; M15 restructures and extends.

| Step | Work | Exit evidence |
|---|---|---|
| H15.1 | Split the pipeline into stages with a recorded outcome each: intake → profiling / classification → format detection → conversion / normalisation → geometry validation → georeferencing / transformation → IFC / STEP processing → product model → persistence / provenance / service access → review view | AC-15H-1 |
| H15.2 | Limits and parser safety: size, time and memory limits per stage; malformed files rejected; archive path traversal, links and external references refused | AC-15H-2 |
| H15.3 | Units and CRS: explicit interpretation; unresolved spatial reference fails explicitly; georeferencing residuals measured on fixtures with known control and reported (tolerance: OD-61) | AC-15H-3; OD-61 |
| H15.4 | Provenance, storage and review: source hash, per-stage provenance, retrieval; owner-facing BIM and building-condition review screens (browser); never an assertion of structural safety | AC-15H-4 |
| H15.5 | Representative fixtures and negative cases, all synthetic and labelled; real BIM verification still only after a genuine owner file (M12-BIM-7) | fixtures catalogue |

| Id | Work package | Criterion |
|---|---|---|
| AC-15H-1 | H15-BIM | The BIM pipeline runs as separate stages with a recorded, traceable outcome per stage; an upload is never reported as an import, nor a conversion as a correct georeference |
| AC-15H-2 | H15-BIM | Size, time and memory limits hold per stage; malformed files are rejected; archive path traversal, links and external references are refused |
| AC-15H-3 | H15-BIM | Units and CRS are interpreted explicitly; an unresolved spatial reference fails explicitly; georeferencing residuals are measured on fixtures and reported |
| AC-15H-4 | H15-BIM | Every product carries its source hash and per-stage provenance, is reliably stored and retrieved, and is reviewable by its owner in a browser journey; no screen asserts structural safety |
| OD-61 | H15-BIM | Owner decision: the georeferencing accuracy tolerance and the formats beyond `pe-bim-ifc-profile/1` admitted for the first release |

---

<a id="m16-h"></a>

## M16 — cross-service reliability, complete journeys, capability review

| Step | Work | Exit evidence |
|---|---|---|
| H16.1 | Contract tests at every service boundary (Commerce, Weespas, Twin, InSAR, both frontends, development tooling): authentication, database authority, retries, failure handling, provenance, readiness; no failure converted into success | AC-16H-1 |
| H16.2 | Multi-service browser journeys on real service processes for the complete commercial journey: business setup → shop → inventory → listings → offers → orders → fulfilment → customer interaction → discovery → staff and manager operations → financial records → administration | AC-16H-2 |
| H16.3 | Capability register completed with the eleven fields of source 07 §10 for every major capability; orphaned backends, non-functional actions and workflows that stop midway closed or scheduled | AC-16H-3 |
| H16.4 | Production configuration of every service refuses synthetic data at startup and per operation (complement of AC-13H-17) | AC-16H-4 |

| Id | Work package | Criterion |
|---|---|---|
| AC-16H-1 | H16 | Contract tests at every service boundary pass; failures, retries and readiness are handled explicitly and no failure is reported as success |
| AC-16H-2 | H16 | The complete commercial journey passes as multi-service browser journeys on real service processes (0 skipped) |
| AC-16H-3 | H16 | The capability register records, for every major capability, the eleven fields of source 07 §10; no orphan, non-functional action or midway-stopping workflow is unrecorded |
| AC-16H-4 | H16 | Every service in production configuration refuses synthetic data at startup and per operation |

---

<a id="m17-h"></a>

## M17 — continuous database-boundary drift detection

| Step | Work | Exit evidence |
|---|---|---|
| H17.1 | Turn the catalogue checks of AC-13H-5 into a scheduled control across every database (RLS disabled, missing or unexpected permissive policy, new SECURITY DEFINER, runtime-role privilege growth) that records an alert — reusing the M18-K incident records where
they already exist, never waiting for them (M17 does not depend on M18) | AC-17H-1 |

| Id | Work package | Criterion |
|---|---|---|
| AC-17H-1 | H17 | A scheduled control detects disabled RLS, missing or unexpected permissive policies, unjustified SECURITY DEFINER functions and runtime-role privilege growth in every database and records an alert |

---

<a id="m18-c"></a>

## M18 — adaptive Commerce foundations and the first operating design (PROPOSED)

Work packages: **M18-L** baseline, reuse map and business operating profiles (white paper Phases 0 – 1) · **M18-M**
storefront composition and data-driven facets (Phase 4) · **M18-N** shared staff workspace and Counter & Retail POS
(Phase 6, first design).

| Step | Work | Reuses | Exit evidence |
|---|---|---|---|
| C18.1 | Revalidate the baseline of §1 on the then-current tree; **reuse map** for every white-paper capability (exists / extend / new + justification) | capability register | AC-18C-1 |
| C18.2 | Business operating profile: category (unchanged slug) ≠ operating models ≠ enabled capabilities ≠ storefront / POS configuration; several designs per business; branch inherits and overrides permitted settings; validation before activation | `businesses`, `shops`, `shop_settings` | AC-18C-2 |
| C18.3 | Capability activation through the M18-D feature states and the permission engine — refused server-side when not enabled | M18-D, `commerce/core/permissions.py` | AC-18C-6 |
| C18.4 | Storefront composition: one shell, modules selected by enabled capabilities and configuration; the customer never sees module boundaries | `Storefront.tsx`, `ShopPage.tsx`, storefront endpoints | AC-18C-3 |
| C18.5 | Data-driven facets over declared variant attributes with value counts; no empty or irrelevant filter; domain validation of searchable attributes | `listing_variants.attributes`, discovery | AC-18C-4 |
| C18.6 | Shared staff workspace shell (session, navigation, role views) on Desktop and Mobile | M18-A / B, `ShopOperationsPage` | part of AC-18C-5 |
| C18.7 | Counter & Retail POS: lookup and scan, variants, stock check, server-validated price and offer, staff-created walk-in sale on the same order records, returns through the existing refund and ledger paths, receipt "NOT A TAX INVOICE" under the financial authority | baskets, shop orders, inventory ledger, financial records, receipts | AC-18C-5 |

| Id | Work package | Criterion (PROPOSED — requires Owner approval) |
|---|---|---|
| AC-18C-1 | M18-L | A reuse map records, for every white-paper capability, the existing service reused or extended and the justification for anything new (REUSE-001) |
| AC-18C-2 | M18-L | Category, operating model, enabled capability and storefront presentation are distinct; a business enables several operating designs and a branch inherits and overrides permitted settings; category alone activates nothing (PLAT-001, PLAT-002) |
| AC-18C-3 | M18-M | Storefront modules appear only where the enabled capabilities make them applicable, inside one storefront shell (STO-001) |
| AC-18C-4 | M18-M | Product filters are data-driven from declared attributes with value counts; no empty or irrelevant filter is shown (STO-002) |
| AC-18C-5 | M18-N | A staff member completes a counter sale, a return and a receipt from the staff workspace on Desktop and Mobile; the sale is the same record the storefront and operations views show (PLAT-003, CAP-001) |
| AC-18C-6 | M18-L | A capability that is not enabled for a business or branch is refused by the backend, whatever the interface shows |
| OD-62 | M18-L | Owner decision: approval of the white paper's placement and the first supported set of operating designs, storefront modules and offer types |

---

<a id="m19-c"></a>

## M19 — resources, availability, the Layout Designer, table service and production (PROPOSED)

Work packages: **M19-D** operational resources and availability (Phase 2) · **M19-E** POS Layout Designer (Phase 3) ·
**M19-F** Table-service POS (second design) · **M19-G** Production & work orders (Phase 7).

| Step | Work | Exit evidence |
|---|---|---|
| C19.1 | Resource registry: stable ids independent of any layout; types with typed schemas; retire / archive vs delete; resources with active obligations cannot be deleted | AC-19C-1 |
| C19.2 | Availability foundation: domain-scoped states, holds with policy expiry, authoritative confirmation, revalidation at checkout, concurrency protection (database constraint, not application timing) | AC-19C-2 |
| C19.3 | Layout Designer (React + SVG, checked against frontend conventions and accessibility): blank canvas, templates, the editing tools of white paper §8.2, keyboard and touch | AC-19C-3 |
| C19.4 | Layout versions: draft / publish, validation, history, version in active use; transactions keep resource id and layout version; live state separate from structure | AC-19C-4 |
| C19.5 | Reuse proof: restaurant table layout and vehicle seat layout in the same editor with different typed schemas | AC-19C-5 |
| C19.6 | Table service: seat guests, orders linked to tables on the shop-order records, kitchen / course state, waiter assignment, split and combined bills through the financial records, clearing; table states domain-specific | AC-19C-6 |
| C19.7 | Production & work orders: stage workflow, workstations, assignment, material allocation and consumption as ledger movements, quality checks and rework, finished goods into inventory | AC-19C-7 |

**Design direction for the floor view (Owner reference, 2026-12-19).** The Owner supplied the reference for
how hotels and restaurants manage their floors on Weespas (a "Manage Tables" screen). C19.3 – C19.6 follow it:

- **Zones as segmented tabs** across the top (e.g. *Main dining · Terrace · Outdoor*) — each a layout zone of the
  published layout version.
- **Live status legend** — *Available · Reserved · Seated (on dine)* — colours are role tokens, never hard-coded,
  and every status is also written in text (colour is never the only signal).
- **Tables drawn with their chairs**: rectangular / square tables sized by capacity, each chair a separate mark
  coloured by occupancy, the table label and party size in the middle; the drawing is the M19-E layout (structure),
  the colours are table-service state (M19-F) — state is never stored in the layout.
- **Left column: today's bookings and seated parties** — time chip (or *On dine* / *Free*), guest name, table and
  party size, phone only where OD-25 allows it, payment state only as the financial authority records it; a date
  stepper and customer search above; a primary *Add new reservation* action at the bottom.
- **Same workspace shell** as every other section (rail + Weespas memos), so the floor is one section of the POS,
  not a separate application.

Until M19-D / E / F exist there is **no** floor screen: a drawing with no resources or table state behind it would
be a frontend-only capability (roadmap §2 rule 1).

| Id | Work package | Criterion (PROPOSED — requires Owner approval) |
|---|---|---|
| AC-19C-1 | M19-D | Operational resources have stable ids independent of layout geometry; moving an element never changes identity; a resource with active obligations cannot be deleted, only retired (LAY-003) |
| AC-19C-2 | M19-D | Holds expire by policy, confirmation is authoritative and revalidated at checkout, and two concurrent customers can never confirm the same resource for the same scope (AVAIL-001) |
| AC-19C-3 | M19-E | An owner creates a layout from a blank canvas or customises a template, using add, move, resize, rotate, label, number, duplicate, group, zoom, undo / redo, preview, save and publish, by mouse, keyboard and touch (LAY-001, LAY-002) |
| AC-19C-4 | M19-E | Publishing a new layout version never rewrites history: existing orders and bookings keep their resource and layout context; live state is not stored in the layout (LAY-004) |
| AC-19C-5 | M19-E | Restaurant and vehicle-seat layouts are built with the same editor framework while keeping different typed schemas (white paper Phase 3 exit evidence) |
| AC-19C-6 | M19-F | Staff complete a table-service journey — seat, order, kitchen state, split or combined bill, clear — on the shared order and financial records |
| AC-19C-7 | M19-G | A work order moves through configured stages; material consumption and finished goods are append-only ledger movements; quality checks and rework are recorded |

---

<a id="m20-c"></a>

## M20 — promotions, wholesale, accommodation and appointments (PROPOSED)

Work packages: **M20-G** shared promotion engine (Phase 5) · **M20-H** Wholesale & project trade · **M20-I**
Accommodation · **M20-J** Appointment & queue (Phase 7).

| Step | Work | Exit evidence |
|---|---|---|
| C20.1 | Extend the existing offer model and `pricing.py` into a rule engine: eligibility, value types, conditions, limits, stacking, conflict resolution, redemption records; domain offer types and presentation modules | AC-20C-1 |
| C20.2 | Wholesale: bulk units, customer-specific price tiers, quotations becoming orders, picking / packing / dispatch on the fulfilment states; account terms only under the financial authority (default deny) | AC-20C-2 |
| C20.3 | Accommodation: room types and rooms as resources, date-range availability on the M19 foundation, check-in / out, housekeeping and maintenance state, room charges and deposits as financial records (simulated on the development tap) | AC-20C-3 |
| C20.4 | Appointment & queue: services and durations, staff schedules, slots, queue, rescheduling and cancellation; clinical records out of scope | AC-20C-4 |
| C20.5 | Combination proof: one hotel business with accommodation, table service and retail under one identity | AC-20C-5 |

| Id | Work package | Criterion (PROPOSED — requires Owner approval) |
|---|---|---|
| AC-20C-1 | M20-G | Promotions are qualified, priced, conflict-resolved and recorded server-side by one engine extended from the existing offers; domain offer types render appropriately; no interface applies an unvalidated discount (PROMO-001) |
| AC-20C-2 | M20-H | A trade customer receives customer-specific pricing and a quotation that becomes an order and is picked, packed and dispatched; account terms are refused without financial authority |
| AC-20C-3 | M20-I | Room bookings are date-range reservations with no double booking; check-in / out, housekeeping state and room charges work on the shared resource and financial records |
| AC-20C-4 | M20-J | A customer books, reschedules and cancels an appointment slot against staff schedules and capacity; queue state is visible to staff |
| AC-20C-5 | M20-I | One business combines accommodation, table service and retail without separate businesses or copied systems (PLAT-001, POS-001) |

---

<a id="m21-c"></a>

## M21 — seat & ticketing and rental & asset (PROPOSED)

Work packages: **M21-D** Seat & ticketing (third design of the proving set) · **M21-E** Rental & asset.

| Step | Work | Exit evidence |
|---|---|---|
| C21.1 | Journeys / events with per-journey seat inventory on M19 resources and availability; vehicle seat layouts from the M19 editor on M21 vehicles; classes, accessible and reserved seats, holds, tickets, changes, manifests, boarding | AC-21C-1 |
| C21.2 | Keep passenger ticketing separate from fleet dispatch while sharing vehicle identity | AC-21C-2 |
| C21.3 | Rental: asset catalogue, period availability with turnaround and maintenance blocks, eligibility, collection, return inspection, deposits and charges under the financial authority, damage records | AC-21C-3 |

| Id | Work package | Criterion (PROPOSED — requires Owner approval) |
|---|---|---|
| AC-21C-1 | M21-D | Seat availability is per journey: a seat sold on one departure stays available on another using the same physical seat; holds expire; manifests are correct (AVAIL-001) |
| AC-21C-2 | M21-D | Passenger seat sales and vehicle dispatch are separate workflows sharing one vehicle identity |
| AC-21C-3 | M21-E | A rental asset is booked for a period respecting turnaround and maintenance blocks, collected, returned and inspected, with deposits and damage recorded under the financial authority |

---

<a id="m22-r"></a>

## M22 — Relay: step sequence and completed criteria

Relay was already planned (roadmap M22). The steps below order its work packages; AC-22-12 … 16 are added to the
roadmap's M22 table.

| Step | Work | Work package | Exit evidence |
|---|---|---|---|
| R1 | Inspect the M21 Mobility store, carriers, vehicles, orders, assurance and finance; reuse map; the Relay rows of the capability register | — | reuse map |
| R2 | Carrier onboarding and carrier-to-carrier invitation (never authorisation); licensed-operator connection through a controlled integration interface | M22-A | AC-22-7, AC-22-14 |
| R3 | Delivery order → journey → legs; per-leg matching with eligibility before ranking (route, capacity, vehicle, authorisation, availability, reliability, price) and whole-journey feasibility | M22-B | AC-22-5, AC-22-12 |
| R4 | Exchange points, handover windows, arrival and delay notifications (fake adapters), waiting limits, QR + one-time code + two-party confirmation, append-only custody record | M22-C | AC-22-1 … 3, AC-22-10, AC-22-13 |
| R5 | Missed connections: detection, holding, reassignment, rescheduling, return | M22-D | AC-22-4 |
| R6 | Continuous journey view; final delivery with recipient verification and proof; closure rules | M22-E | AC-22-6, AC-22-9, AC-22-15 |
| R7 | One price; per-leg and per-carrier reconciliation; cancellation and refund rules; settlement status (simulated) | M22-F | AC-22-8 |
| R8 | Six user journeys on their surfaces; success-measure instrumentation (targets from pilots, OD-51 before production) | all | AC-22-11, AC-22-16 |

---

<a id="m23-c"></a>

## M23 — agent access to business resources and layouts (PROPOSED)

Work packages: **M23-H** agent access to structured resources and layouts (Phase 8) · **M23-I** robotics-readiness
assessment.

| Step | Work | Exit evidence |
|---|---|---|
| C23.1 | Typed agent tools over resources, availability and layouts through the M23 Agent Control Layer — same permission engine, feature states and approvals as people | AC-23C-1 |
| C23.2 | Structured layout read API: typed resources, geometry, scale and coordinate metadata, groupings, connectivity, version and references to live state | AC-23C-2 |
| C23.3 | Robotics-readiness note: what the layout data offers and what navigation would additionally require; no navigation or safety claim | AC-23C-3 |

| Id | Work package | Criterion (PROPOSED — requires Owner approval) |
|---|---|---|
| AC-23C-1 | M23-H | An agent reads or acts on resources, bookings and layouts only through scoped, audited business actions; reading a layout never grants changing it; sensitive actions need human approval (AGENT-001) |
| AC-23C-2 | M23-H | An authorised agent resolves a resource by stable id and receives typed geometry, coordinate metadata, relationships, version and live-state references (AGENT-002) |
| AC-23C-3 | M23-I | No surface, document or API claims autonomous robot navigation or safety certification from layout data |

## 4. Open decisions opened by this plan

Full records are in the [owner-decision register](../insar-city-digital-twin/m5-2/owner-decision-register.md)
(Update — 2026-12-19). None is decided.

| ID | Decision | Safe default in force | Gates |
|---|---|---|---|
| OD-59 | A cross-service `PE_DATA_MODE` beside the existing tap settings | no new mode; the mode is derived from `COMMERCE_ENV` / `TWIN_ENV` / `APP_ENV`; per-record origin carried | AC-13H-17 as specified with a new variable |
| OD-60 | Authority and process for development-identity review cases | cases stay held / unlinked; investigation recorded | any resolution of matters B, C, D |
| OD-61 | BIM georeferencing tolerance; formats beyond `pe-bim-ifc-profile/1` | residuals reported, no accuracy claim; narrow profile (OD-56) | a stated georeferencing accuracy; wider formats |
| OD-62 | The white paper's placement in M18 – M21 / M23 and its first supported set | criteria proposed; nothing built ahead of M18 | every AC-18C … AC-23C criterion |
