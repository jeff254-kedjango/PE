# 07 — Milestone dependencies and risk register

> Status: **PROPOSED** roadmap for Milestones 2–16 (rows 17 and 18 – 23 added later, dated below). This document does not commit to dates.
> **M17 added 2026-12-15 (Owner-directed):** a final strategic milestone after M16 — regional language accessibility,
> adaptive AI-era cybersecurity and post-quantum cryptographic agility ([24](24-m17-regional-accessibility-adaptive-security-pq-agility.md)).
> M2 – M16 keep their numbers, order, objectives and acceptance criteria; M17 is defined, not started.
> **M18 – M23 added 2026-12-17 (Owner-instructed integration of the product vision):** the programme is extended by
> six milestones — Mobile / Desktop and the platform control plane, the supplier network and WeesStock Intelligence,
> country-aware finance and WeesStock Funding, Mobility, Relay, and controlled agentic services. Their definition is
> [`docs/product/roadmap-m13-m23.md`](../product/roadmap-m13-m23.md); rows 18 – 23 below summarise it. M2 – M17 keep
> their numbers, order, objectives and acceptance criteria. M17 is now the final milestone **of the original M1 – M17
> programme**. M18 – M23 are defined, not started; their acceptance criteria are **proposed** and the extension as
> governing scope awaits the Owner (OD-46).
> **Current development status (reconciled 2026-12-15):** [§2.1](#21-current-development-status-reconciled-2026-12-15).
> **Live status of every milestone is generated in [`milestones/STATUS.md`](milestones/STATUS.md)** (from 2026-12-17;
> [`milestones/README.md`](milestones/README.md)) — §2.1 and the dated notes are kept as history.
> Commerce: M7 – M13 each carry a Commerce work package (owner directive 2026-12-04, [ADR-0015](decisions/ADR-0015-commerce-workstream-m7-m13.md), [15](15-commerce-development-plan-m7-m13.md)); the milestones' objectives are unchanged.
> Milestone 2 progress and its verified scope: [08-m2-spatial-foundation.md](08-m2-spatial-foundation.md)
> (database, roles, migrations, provenance contract, publication boundary; boundaries, tiles and the
> twin API are not yet delivered — see its §1).
> Milestone 3 acceptance: [09-m3-environmental-acceptance.md](09-m3-environmental-acceptance.md) — **technical ACCEPTED WITH LIMITATIONS** (§F)
> (final remediation 2026-11-24; earlier assessments in §R and §1–§10). External distribution of M3 source data:
> **not cleared — legal review pending** (ADR-0008). Quality framework: [geospatial-data-quality-framework.md](geospatial-data-quality-framework.md).
> Decision IDs refer to [decisions/](decisions/README.md).

## 1. Dependency graph

```mermaid
flowchart LR
  M2[M2 Geospatial infrastructure] --> M3[M3 Environmental base layers]
  M2 --> M4[M4 Building inventory]
  M4 --> M5[M5 Asset identity and hierarchy]
  M3 --> M6[M6 3D baseline]
  M5 --> M6
  M5 --> M7[M7 InSAR intelligence]
  M3 --> M7
  M3 --> M8[M8 Flood and water]
  M3 --> M9[M9 Landslide and slope]
  M5 --> M10[M10 Critical infrastructure]
  M5 --> M11[M11 Urban planning and living conditions]
  M6 --> M11
  M5 --> M12[M12 Building condition]
  M7 --> M12
  M12 --> M13[M13 Field and professional verification]
  M5 --> M14[M14 Neighbourhood and Commerce]
  M7 --> M15[M15 4D and integrated risk]
  M8 --> M15
  M9 --> M15
  M10 --> M15
  M13 --> M15
  M6 --> M15
  M15 --> M16[M16 UX, hardening, release]
  M11 --> M16
  M14 --> M16
  M16 --> M17[M17 Language accessibility, adaptive security, PQ agility]
  M16 --> M18[M18 Mobile, Desktop, platform control plane]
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

*M18 – M23 added to the graph on 2026-12-17 ([product roadmap §3](../product/roadmap-m13-m23.md#3-dependency-progression)).
The edges M2 – M17 are unchanged. M17 and M18 both follow M16; neither blocks the other. The edges are dependencies
of acceptance: under the [two data pathways](../product/two-tap-data-pathways.md), building a later milestone's
software on synthetic development data is not forbidden by an earlier milestone's open real-data or Owner-decision
criteria.*

## 2. Milestone mapping

| M | Name | Prerequisites | Architectural dependencies | Key outputs | Verification requirements |
|---|---|---|---|---|---|
| 2 | County-Wide Geospatial Infrastructure | M1 package; licence verification of DS-ADM-001/002 (03 §4) | ADR-0001, 0002, 0005, 0006, 0009, 0010, 0012 | `twin` PostGIS DB (reviewed migration), object storage, STAC catalogue, boundary + hierarchy load for 3 counties, coverage registry, `twin-api` identify/features/coverage, MVT tiles, doc/link/Mermaid CI checks, ODPC registration decision | 05 P-01–P-05 measured on RD-1; boundary QC (05 §6.4); 100% boundary provenance; coverage state reported for 3/3 counties |
| 3 | Environmental and Geographic Base Layers | M2 | ADR-0002 (CRS/grid), 0005 (COG/STAC), 0009 | DEM (DSM labelled), hydrology over full upstream extent, land cover, soils, rainfall (TAMSAT 3.1 + NASA GPM IMERG V07B as separate layers, ADR-0013; CHIRPS kept as the M3 record); slope derivatives | 05 §6.5; processing extent ⊇ upstream catchments; nodata reported per county |
| 4 | County-Wide Building Inventory | M2; VHR reference imagery (R-03); ODbL strategy (ADR-0008) | ADR-0001 (DuckDB batch), 0004 | Multi-source candidate footprints for 3 counties; QC reference sample ≥ 300/county | 05 §6.1 precision/recall/duplicates/positional by stratum and county |
| 5 | Permanent Asset Identity and Property Hierarchy | M4 | ADR-0003, 0004 | Identity registry, xrefs (incl. InSAR `building_id`, Weespas listings, commerce shops), lineage, parts, dwellings (restricted), review queue; Weespas resolver re-pointed from DuckDB file to API *(correction 2026-12-17: **not done** — `weespas/services/insar_resolver.py` still opens the InSAR DuckDB file read-only (`settings.insar_duckdb_path`, one short-lived connection per resolve). The output is kept as planned; it is an **open hardening item of M5** and risk R-14 stands. No code was changed by this correction)* | 05 §6.2; ID stability test across two source releases; DPIA for dwellings |
| 6 | 3D Digital Twin Baseline | M3, M5 | ADR-0007, 0011 | LoD1 3D Tiles county-wide; terrain; selection by `wsp_id`; deck.gl vs CesiumJS benchmark | 05 P-07–P-10 on LC and SC; height labelling rules (02 §7.2) |
| 7 | InSAR Ground Movement and Deformation Intelligence | M3, M5; S1 frame planning for Nakuru (no AOI today) | ADR-0001, 0004, 0009 | County-wide frame stacks, real (not synthetic) generations, building summaries keyed by `wsp_id`; README/provenance corrections (01 §6 D1, D2, D4). **Commerce work package WP-C7 ([15 §5](15-commerce-development-plan-m7-m13.md#5-wp-c7--m7-commerce-identity-foundation), ADR-0015):** business (`business_id`) / shop location (`shop_id`) / building (`wsp_id`) as three identities; floor, unit, entrance; many shops per building, many branches per business; duplicate rules; building-identity changes never merge businesses; tenant-isolation mechanism decided (OD-27, OD-28) | 05 §6.6; per-ward measured-pixel fraction; "not observed" never shown as stable. Commerce: AC-C7-1 … 8 (15 §5) |
| 8 | Flooding and Water-Related Hazard Intelligence | M3; Mombasa SFRA licence (DS-FLD-001); Nairobi/Nakuru data gap (R-02) | ADR-0009 | Hazard layers with scenario labels; coastal inundation Mombasa; event observations. **Commerce work package WP-C8 ([15 §6](15-commerce-development-plan-m7-m13.md#6-wp-c8--m8-shop-governance-permissions-and-tenant-isolation)):** memberships Owner / Manager / Staff, duty profiles, allowed / denied / approval-required, permission catalogue, per-person attribution; database-level tenant isolation; service identities; revocation at server and database | 05 §6.7 CSI; coverage states where no model exists. Commerce: AC-C8-1 … 8 — cross-shop denial at API **and** runtime database role |
| 9 | Landslide and Slope Instability Intelligence | M3; inventory gap (DS-LS-004) | ADR-0009 | Susceptibility for 3 counties (Nakuru escarpments priority). **Commerce work package WP-C9 ([15 §7](15-commerce-development-plan-m7-m13.md#7-wp-c9--m9-core-shop-operations)):** shop profiles, branches, opening hours; catalogue (categories, variants, media, publishing); prices, promotions, offers; inventory ledger, transfers, suppliers; baskets, orders, fulfilment | 05 §6.7 AUC; labelled regional where 30 m. Commerce: AC-C9-1 … 6 |
| 10 | Critical Infrastructure Intelligence | M5; partner agreements (R-01) | ADR-0003, 06 §2 C4 | Roads, bridges, dams, utilities, facilities with sensitivity classes. **Commerce work package WP-C10 ([15 §8](15-commerce-development-plan-m7-m13.md#8-wp-c10--m10-orders-to-money--financial-integrity-delegation-receipts-notifications-weestock-etims-path)):** append-only financial records (database-enforced), refunds / reversals as linked records, temporary financial delegation, receipts in the Weespas account + notifications (in-app, FCM, SMS, WhatsApp opt-in) through an outbox, WeeStock versioned contract, eTIMS distinction and path | 05 §6.8; 100% sensitivity class. Commerce: AC-C10-1 … 7; financial records classed with the same sensitivity scheme |
| 11 | Urban Planning and Living-Conditions Intelligence | M5, M6 | 02 §7.4 | Sunlight/shadow/separation as geometric measures; ward indicators. **Commerce work package WP-C11 ([15 §9](15-commerce-development-plan-m7-m13.md#9-wp-c11--m11-social-commerce-and-twin-city-commerce-discovery)):** public discovery contract; Social Commerce (profile → shop → basket → order); Twin City Commerce — basket marker per building with discoverable shops, multi-shop popup cards, filters by shop / product category and area (ward indicators), street exploration, comparison; verified ratings | Geometric-vs-legal labelling review; height σ gating. Commerce: AC-C11-1 … 5; P-07 / P-08 repeated with markers, thresholds unchanged |
| 12 | Building Condition and Property Intelligence | M5, M7 | ADR-0004, 06 | Condition attributes as assertions; BIM ingest (IFC). **Commerce work package WP-C12 ([15 §10](15-commerce-development-plan-m7-m13.md#10-wp-c12--m12-digital-shop-floor-and-communication)):** digital shop floor — shop-scoped presence, 10-second prompts, chat (text, images, location), voice notes, live voice calls, floating chat window, customer controls, attachment scanning, retention, rate limits; shop-floor DPIA with this milestone's DPIA | Provenance 100%; DPIA. Commerce: AC-C12-1 … 8 |
| 13 | Field Intelligence and Professional Verification | M12; credential source (R-04) | 06 §6 | Credential records, assignments, evidence workflow, object-storage evidence, general audit log in use. **Proposed extension (ADR-0014, owner confirmation OD-21):** the adaptive data-contribution platform — purpose-declared uploads, automated validation, quarantine, registration with provenance, automatic downstream availability and refresh (ADC-01 … ADC-07, ADC-10). **Commerce work package WP-C13 ([15 §11](15-commerce-development-plan-m7-m13.md#11-wp-c13--m13-reputation-verification-cross-platform-integration-and-commerce-acceptance)):** reviews verified / unverified, replies, moderation, disputes; attachment quarantine unified with the evidence workflow; Commerce end-to-end suites in CI; Commerce acceptance | 05 §6.9; access-control tests per category. Commerce: AC-C13-1 … 5 — every agreed feature F-01 … F-55 PASS or waived |
| 14 | Neighbourhood and Commerce Intelligence | M5 | ADR-0003 (xref commerce `shops`) | Business/service locations linked to buildings; licence-filtered places. Scope unchanged; Commerce's own shops are WP-C7 (M7) and M14 consumes the Commerce public discovery contract of WP-C11 — relation to be confirmed (OD-39) | Per-feature licence check 100% (DS-COM-001) |
| 15 | 4D Digital Twin and Integrated Risk Intelligence | M6, M7, M8, M9, M10, M13 | ADR-0004 bi-temporal | History APIs, temporal comparison, integrated risk with coverage-aware composition | Bi-temporal correctness tests; never "safe" from missing inputs |
| 16 | Complete UX, Production Hardening and County-Wide Release | All | All | Containerised deployment, gateway wiring (incl. commerce), HA, SLO monitoring, security review, removal of dev seed credentials | 05 P-01–P-13 all measured and passing; DR drill; pen test |
| 17 | Regional Language Accessibility, Adaptive AI-Era Cybersecurity and Post-Quantum Cryptographic Agility *(added 2026-12-15, Owner-directed; final milestone — **since 2026-12-17: the final milestone of the original M1 – M17 programme**, the programme continues with M18 – M23; defined, not started)* | M16 (the released interface, deployment and security review); WP-C10 receipt / notification text (M10); the open decisions OD-40 … OD-45 | [24](24-m17-regional-accessibility-adaptive-security-pq-agility.md); 06 (classification, audit); `ops/db` role and assertion model; ADR-0003 (identities stay distinct) | **A** five initial locales (`en-KE`, `sw-TZ`, `fr-CD`, `so-SO`, `am-ET`) with the LAN selector beside the Weespas logo, the whole product translated, human-reviewed protected text; **B** informed, explicit, revocable location choice with a technically accurate VPN statement; **C** threat model, compartment map, adaptive responses, containment and recovery, AI guardrails; **D** cryptographic inventory, algorithm / key versioning, isolated ML-KEM hybrid and ML-DSA prototypes, controlled migration | 24 §2.4 AC-17A-1 … 8, §3.4 AC-17B-1 … 7, §4.4 AC-17C-1 … 8, §5.4 AC-17D-1 … 7; independent security and cryptographic review; no claim of immunity; no experimental cryptography in production |
| 18 | Weespas Mobile, Desktop, Product Experience and Platform Control Plane *(added 2026-12-17, Owner-instructed integration; extension; defined, not started)* | M16 (released interface and deployment, DR drill, penetration test); M13; OD-46, OD-48, OD-53 | [product roadmap M18](../product/roadmap-m13-m23.md#m18); 06 (classification, audit); `commerce/core/permissions.py`; the Owner-decision verification of [financial-authority](../commerce/financial-authority.md) | Mobile; Desktop as an installable PWA; the Product Capability Register operational; **and the cross-platform foundations M19 – M23 need first** — Platform Administration control plane with feature states OFF / SIMULATION / PILOT / LIVE / SUSPENDED refused by the backend, data and action classification matrix, sensitive-action reauthentication (short-lived, operation-bound grants; never grants permissions), encryption / key-management architecture decision, independent audit checkpoints, export controls, backup / restore proof | **Proposed** AC-18-1 … 15 (the vision's Part K security tests; Mobile / Desktop journeys; no unrecorded orphaned capability) — require Owner approval; independent penetration test |
| 19 | Supplier Network, Procurement and WeesStock Intelligence *(added 2026-12-17; extension; defined, not started)* | M18; WP-C9, WP-C10, WP-C11, WP-C13; WD-04, OD-32, OD-54 | [product roadmap M19](../product/roadmap-m13-m23.md#m19); the WP-C9 append-only inventory ledger; the WeesStock financial contract | Structured stock receiving with product-specific supplier selection; supplier-product association separate from pricing; external supplier invitation links, onboarding, identity claiming, profiles, discovery, evidence-based performance; WeesStock Intelligence at business and branch level with explained Hot / Potential / Quick-growth categories | **Proposed** AC-19-1 … 12 — require Owner approval; cross-business denial at application and database layers |
| 20 | Country-Aware Finance, Tax, Invoicing and WeesStock Funding *(added 2026-12-17; extension; defined, not started)* | M18, M19; WP-C10; OD-47, OD-34, OD-31 … OD-33; regulatory classification per funding product | [product roadmap M20](../product/roadmap-m13-m23.md#m20); WP-C10 financial integrity | Country configuration and a common invoicing model with country adapters (eTIMS as **Kenya's** adapter); WeesStock Funding infrastructure — Owner initiates → WeesStock analyses → platform verifies and approves → visible only when activated; candidate funding families assessed separately; **simulation first**; activation states; suspension preserves obligations | **Proposed** AC-20-1 … 11 — require Owner approval; live activation is a separate production-tap decision |
| 21 | Weespas Mobility: Fleet, Intelligent Dispatch, Multi-Stop Delivery, Dynamic Delivery Admission, Blocked Deliveries, Delivery Assurance and Owl View; Twin City Mobility view as its last stage *(added 2026-12-17; extension; defined, not started)* | M18, M20; WP-C7 … WP-C13; OD-15, OD-49, OD-50; regulatory investigation | [product roadmap M21](../product/roadmap-m13-m23.md#m21); the existing `mobility/` service (Redis-only dispatch spine, no frontend) | Fleet Connect and Dashboard; eligibility-before-ranking dispatch; Fixed and Negotiated pricing; sessions from first successful collection to last successful delivery; Proximity and Listing / Order sequencing; dynamic admission with no arbitrary package cap; five-second blocked notification and Blocked Deliveries list; pickup and delivery confirmation; five-second, order-specific, audited Owl View; 2D always, 3D where the Twin covers | **Proposed** AC-21-1 … 19 — require Owner approval; the source's provisional pilot targets kept provisional; the proposed 20 % penalty is not activated without legal review |
| 22 | Weespas Relay — multi-carrier delivery type **within** Mobility *(added 2026-12-17; extension, own acceptance gate; defined, not started)* | M21; M18, M20; OD-51; courier licensing, liability and insurance arrangements | [product roadmap M22](../product/roadmap-m13-m23.md#m22) | One parcel, one order, several legs and carriers; exchange points; scheduled handovers; two-party custody confirmation — the outgoing carrier is responsible until the receiving carrier confirms; missed-connection handling; one buyer-facing journey; reconciled leg finance | **Proposed** AC-22-1 … 11 — require Owner approval; chain-of-custody completeness; targets set from pilots |
| 23 | Controlled Agentic Services and Integrations *(added 2026-12-17; extension; defined, not started)* | M18 – M22 capabilities verified; OD-52 | [product roadmap M23](../product/roadmap-m13-m23.md#m23); M17-C AI guardrails where they exist | Agent Control Layer; provider-independent model interface; autonomy levels 1 – 4; supervised first assistants (customer-enquiry preparation, marketing content, business reporting, follow-up organisation); connector framework. AI never approves permissions or financial actions | **Proposed** AC-23-1 … 11 — require Owner approval |

**Commerce workstream (owner directive, 2026-12-04; [ADR-0015](decisions/ADR-0015-commerce-workstream-m7-m13.md)).**
Every milestone from M7 to M13 carries a Commerce work package (WP-C7 … WP-C13) beside its unchanged objective; the
plan, its feature traceability and the open decisions (OD-27 … OD-39) are in
[15 — Commerce development plan](15-commerce-development-plan-m7-m13.md). A milestone is accepted with its Commerce
work package; the Commerce sequence is WP-C7 → C8 → C9 → C10 → (C11, C12) → C13 (15 §4).

**M8 status note (2026-12-07; engineering record, not an Owner acceptance — the M8 row above is unchanged).**
*Flood:* a first regional screening capability exists (terrain indices at 30 m and one TAMSAT rainfall-input product
per county; [20](20-m8-flood-hazard-screening.md)). Against the row's verification requirement: processing / software
tests **PASS**; the CSI harness is exercised on synthetic fixtures only — software verification, not accuracy; the
flood-extent CSI of 05 §6.7 (≥ 0.5, provisional) against an independently mapped event extent is **NOT VERIFIED —
DATA-BLOCKED** (no such extent exists on disk; requirements: 20 §1.7.1; an Owner / external-data dependency).
"Coastal inundation Mombasa" and "event observations" are **not produced** (coverage states `not_acquired`); coverage
states are recorded for every layer without a model. *R-02* stays open as written: no county flood GIS for Nairobi or
Nakuru was found or acquired; the in-house mitigation delivered is the labelled regional screening, which is
unvalidated and is not a substitute for a scenario hazard map. *Commerce WP-C8:* implemented and tested by
engineering; per-criterion status, the proposed (not approved) permission grid and the open Owner decisions are in
[wp-c8-acceptance-record.md](../commerce/wp-c8-acceptance-record.md) — AC-C8-3 is NOT VERIFIED as written.

**M9 status note (2026-12-07; engineering record, not an Owner acceptance — the M9 row above is unchanged).**
*Landslide:* a first terrain screening capability exists for the three counties, Nakuru processed first (factor
layers — aspect, profile / plan curvature, local relief — and one unitless screening index from the M3 surface model
and its slope product, 30 m, labelled regional; [22](22-m9-landslide-susceptibility-screening.md)). It is
**PROVISIONAL and UNVALIDATED**: nothing is trained or calibrated, the index weights are engineering assumptions, and
no hazard classes or probabilities are produced. Against the row's verification requirement: processing / software
tests — see 22 §7; the AUC harness is exercised on synthetic fixtures only (software verification, not accuracy); the
ROC AUC of 05 §6.7 (≥ 0.75, **provisional** — not an Owner-approved acceptance threshold) against a held-out
inventory is **NOT VERIFIED — DATA-BLOCKED**: the inventory gap of the row (DS-LS-004) is unchanged, and NASA COOLR /
LHASA are not acquired (requirements and procedure: 22 §5). "Susceptibility for 3 counties" is therefore delivered
only as a terrain screening, not as a validated susceptibility model. The twin has no path that lets a landslide
layer be recorded as validated (migration 0025). *Commerce WP-C9:* recorded elsewhere.

**M9 reconciliation (2026-12-15; engineering record, not an Owner acceptance — supersedes, as current status, the
M9 status note of 2026-12-07 above, which is kept as written).** *Landslide (Core M9):* the record run
`m9l-411a46d3a3c5f7207fac` was re-verified against the files on disk without being re-run — integrity, inputs,
three-county coverage, CRS, resolution, NoData, three byte-identical stored reproductions and a bit-identical
partial recomputation ([22 §10](22-m9-landslide-susceptibility-screening.md)). **It is not registered in the standing
twin database:** that database is at schema version 25 with the landslide register and its guards installed, and
holds no landslide product, coverage record or generation and no county geography — its state is "no record", not
`processed_awaiting_qc`; registration (after the M3 geography) is the Owner's step. One defect was corrected
(ingestion dropped one hashed input from the recorded lineage). Statistical validation is unchanged: **NOT VERIFIED
— DATA-BLOCKED** (DS-LS-004 unavailable; DS-LS-001 / 002 not acquired, licences not verified; no Owner-approved
protocol). *Commerce WP-C9:* implemented and re-verified by engineering on SQLite and disposable PostgreSQL; OD-29
and OD-30 are decided by the Owner (8 December 2026) and built — a Manager manages the Staff of its own scope; the
per-operation content of each approved duty profile still awaits the Owner, so Staff hold no M9 operation in
production; not accepted by the Project Owner ([WP-C9 record §7](../commerce/wp-c9-acceptance-record.md)).

**M10 status note (2026-12-15; engineering record, not an Owner acceptance — the M10 row above is unchanged; M10 is
not complete).** *Critical infrastructure (Core M10):* engineering foundations exist — twin migration `0026`
(register of roads, bridges, dams / reservoirs, utilities and facilities on the existing asset identity; a mandatory
sensitivity class from the 06 §2 scheme, C0 or C4, never defaulted; forced row-level security; audited, Owner-granted
C4 reads; C4 public output withheld unless a recorded decision allows a generalised cell), a versioned data
contract, validated idempotent ingestion, a quality report and API routes
([23](23-m10-critical-infrastructure.md)). **No infrastructure dataset is acquired or ingested** (DS-INF-001 … 008
unchanged: not acquired, partner-dependent or unverified; R-01 open); every test used synthetic fixtures on
disposable PostgreSQL — software verification only. Against the row's verification requirement: sensitivity
assignment is enforced at 100 % by the database for any registered asset; positional accuracy (05 §6.8) is **NOT
VERIFIED** (no independent reference sample); attribute completeness on real data is **NOT RUN**; freshness has no
defined target. Migration `0026` is **prepared, not applied**: the standing twin database stays at version 25 until
the Owner approves, and the twin API of this code refuses a version-25 database (readiness is fail-closed).
*Commerce WP-C10:* engineering scope built — append-only financial records with database guards, corrections as
linked records, time-bounded financial delegation, shop receipts with a transactional notification outbox, the
WeeStock contract `pe-commerce-financial-record/1`, the "NOT A TAX INVOICE" label and a disabled eTIMS adapter;
AC-C10-1 … 7 statuses are in the [WP-C10 record](../commerce/wp-c10-acceptance-record.md). OD-31 … OD-34 remain
open on their safe defaults, and **no financial write is possible in production** until the Owner approves which
financial authority a Manager holds. Its schema is likewise prepared, not applied to the standing `commerce`
database.

### 2.1 Current development status (reconciled 2026-12-15)

Published baseline: `main` at `10b4fa9` ("Implement PE security and experience hardening"), equal to `origin/main`.
*Reconciliation (second pass, 2026-12-15): the M9 / M10 / WP-C9 / WP-C10 work described below as on top of `10b4fa9`
was published as `e2b7e038`, the current published baseline. A further engineering pass on `e2b7e038` is uncommitted
(acceptance register §14). The rows below are kept as written.*
This table is the current-status view of the roadmap; the milestone rows of §2 and the dated notes above are the
plan and its history and are not rewritten. "Engineering" statuses are not Owner acceptances. Test evidence for the
work of 2026-12-15: [acceptance register §11.2](engineering-acceptance-register.md#112-m9-completion-and-m10--rows-added-2026-12-15).

| M | State on 2026-12-15 | Record |
|---|---|---|
| 2 | implemented and verified *(correction 2026-12-17 — this cell overstated the milestone; it is kept as written and read as follows: what [08 §1](08-m2-spatial-foundation.md#1-what-m2-delivers) lists as delivered — the `twin` PostGIS database, roles, checksummed migrations, the provenance / observation contract, the InSAR publication boundary, CRS validation, backup support — was implemented and verified. The M2 row of §2 also requires object storage, a STAC catalogue, an authoritative boundary and hierarchy load, a coverage registry, `twin-api` identify / features / coverage, MVT tiles, P-01 – P-05 on RD-1 and an ODPC registration decision. 08 §1 lists the API, tiles, real county boundaries and object storage as **not delivered** by M2. Checked in the tree on 2026-12-17: no object-storage or STAC code and no vector-tile (MVT) delivery exist; a twin API exists but was built later (M5.2, hazards, M6 3D tiles) and has no identify / features route; the only boundaries loaded are the geoBoundaries ADM1 counties of M3, for internal use (ADR-0012 open); 08 §10 – §12 (benchmarks, validation, acceptance) were never recorded. **M2 is therefore partly delivered, not complete** — criterion by criterion in [milestones/STATUS.md#M2](milestones/STATUS.md#M2))* | [08](08-m2-spatial-foundation.md) |
| 3 | technical ACCEPTED WITH LIMITATIONS; external distribution not cleared (legal review) | [09](09-m3-environmental-acceptance.md) |
| 4 | implemented and executed on real data; not accepted (no independent reference sample) | `twin/inventory/README.md` |
| 5 | M5.1 implemented, full-scale population loaded and verified; M5.2 WS1 / WS2 implemented; D-1 and D-2 approved (2026-12-04); D-3 real-world evaluation deferred | [11](11-m5-1-identity-foundation.md), [12](12-m5-2-identity-operations.md), [13](13-m5-2-ws2-application-integration.md) |
| 6 | substantially complete, not accepted (P-07 / P-08 open) | [14](14-m6-3d-twin-baseline.md) |
| 7 | engineering hardening complete; real county-wide InSAR generations not produced (the active generation is synthetic); WP-C7 implemented; not accepted | [16](16-m7-csv-data-contribution.md), [17](17-m7-engineering-hardening-2026-12-05.md), [18](18-m7-security-hardening-2026-12-06.md) |
| 8 | regional flood screening implemented; event-based validation NOT VERIFIED — DATA-BLOCKED; coastal inundation and event observations not produced; R-02 open; WP-C8 implemented, OD-29 / OD-30 since decided (see M9); not accepted | [20](20-m8-flood-hazard-screening.md), [21](21-m8-hardening-completion-2026-12-07.md), [WP-C8 record](../commerce/wp-c8-acceptance-record.md) |
| 9 | Core: terrain screening re-verified, unvalidated, not registered in the standing database. WP-C9: implemented, re-verified, Manager governance built. Not accepted | note above; [22](22-m9-landslide-susceptibility-screening.md); [WP-C9 record](../commerce/wp-c9-acceptance-record.md) |
| 10 | **in progress.** *(2026-12-16: the three reproduced WP-C10 defects corrected — WP-C10 record §9.)* Core: foundations built, no data. WP-C10: engineering scope built, decisions open. Schemas prepared, not applied | note above; [23](23-m10-critical-infrastructure.md); [WP-C10 record](../commerce/wp-c10-acceptance-record.md) |
| 11 | **in progress.** *(Round 3, 2026-12-16 on `8199009`: M11 reads the complete M4 candidate geometry and the 1,018 source heights from the M6 tiles, per-product quality; WP-C11 Weespas-mediated scoped Commerce token, fail-closed twin identity check, live full-stack journey 12/12; genuine linked-shop markers DATA-BLOCKED — the M4 run needed for registration is gone. Register §15.)* **(2026-12-16, engineering on `00be017`, uncommitted).** Core: solar / shadow / sunlight / separation / setback / ward / privacy computations with geometric-not-legal labels and σ / RMSE / DTM / LoD gates — on real data every output is data_blocked / not_verified / unavailable (no admitted `wsp_id`, nominal heights, no DTM, no admitted wards). WP-C11: discovery contract `pe-commerce-discovery/1`, building markers in MapLibre + deck.gl (only for twin-confirmed admitted buildings — none exist today), filters, street, comparison. P-07 / P-08 with markers NOT RUN. Not accepted | [25](25-m11-urban-planning-and-commerce-discovery.md); [WP-C11 record](../commerce/wp-c11-acceptance-record.md) |
| 12 – 16 | not started; order and scope unchanged | §2 |
| 17 | defined 2026-12-15, not started | [24](24-m17-regional-accessibility-adaptive-security-pq-agility.md) |

**From 2026-12-17 this table is history, not the live view.** The table above is the reconciliation of 2026-12-15
(with its dated insertions) and is kept as written — where it says "12 – 16 not started" it is the record of that
date. The current state of every milestone, including M12 (begun 2026-12-17) and M18 – M23 (defined 2026-12-17, not
started), is generated in **[`milestones/STATUS.md`](milestones/STATUS.md)** from the machine-readable milestone
files; it is not restated by hand here. How a session evaluates a milestone against the development standard:
[`milestones/README.md`](milestones/README.md).

**Work published between the M9 engineering commit (`8dbe3a0`, 2026-12-08) and the baseline — recorded here because
no roadmap document carried it.** `a071ac7` (2026-12-11) and `749af00` (2026-12-12): the InSAR-led digital-city
frontend, media handling and visual identity. `75452dc` (2026-12-14): Weespas end-to-end and database-recovery test
coverage. `10b4fa9` (2026-12-15): Weespas security and API hardening (the session-authority introspection route
authenticates before it validates; test runs can no longer publish to a developer's live workers); Commerce
governance and isolation test reconciliation with M9; the InSAR control API authenticates before validation; the
Commerce trending feed no longer serves withdrawn listings from its cache; interactive API documentation and the
OpenAPI schema are not served by a production instance of Weespas, Commerce, Mobility or the two InSAR services;
bounded development worker pools, opt-in reload and a dedicated (prepared) Weespas worker database identity; the
mobile advert carousel and the scoped visual refinements; the InSAR analysis shown per Twin building and the shop
markers in the 3D city (verified on mocked data — the standing data links no shop or InSAR record to a Twin
building); test-harness corrections. Performance measurements of that work were taken on a shared development
machine and are comparisons, not acceptance against an approved target. These are completed, published engineering
work; none is an Owner acceptance of a milestone.

## 3. Decision register status summary

| Kind | Items |
|---|---|
| Agreed decisions | Retain existing services, InSAR pipeline and frontends; M1 is documentation-only (brief §15); ADR-0013 rainfall providers; ADR-0014 adaptive data contribution (principle); local-only development and verification (owner directive 2026-11-30) |
| Recommended, awaiting validation | ADR-0001 … ADR-0007, ADR-0009 … ADR-0011 |
| Open questions | Q-01 … Q-08 (below), ADR-0008 (licensing strategy), ADR-0012 (authoritative boundary source) |
| External dependencies | Survey of Kenya, county governments, KeNHA/KURA/KeRRA, NWHSA/WRA, KSA, water utilities, professional bodies, VHR imagery vendor, legal counsel |

### Open questions

| ID | Question | Owner | Needed by |
|---|---|---|---|
| Q-01 | Which county boundary is authoritative for reporting when sources disagree? | Product + partner | M2 |
| Q-02 | Object storage provider and region (data residency) | Engineering + counsel | M2 |
| Q-03 | Tile server implementation (ADR-0010) | Engineering | M2 |
| Q-04 | Are building-level screening indicators public, registered-only, or paid? | Product | M7 |
| Q-05 | How is ownership verified (Ardhisasa search, documents, agent attestation)? | Product + counsel | M5 |
| Q-06 | Dispute SLA and adjudicator | Product + counsel | M13 |
| Q-07 | GACOS commercial-use terms | Engineering | M7 |
| Q-08 | ODbL share-alike boundary for derived databases | Counsel | M4 |

## 4. Risk register

Likelihood and impact use H / M / L.

| ID | Risk | L | I | Blocks | Mitigation | Trigger / indicator |
|---|---|---|---|---|---|---|
| R-01 | Authoritative government datasets (boundaries, parcels, roads, utilities, dams, drainage) not obtainable | H | H | M2 (official boundary), M5 (parcels), M8, M10 | Start partnership outreach in M2; design with parcels optional; public interim sources with clear labelling | No signed agreement by M4 start |
| R-02 | No county-wide flood GIS for Nairobi and Nakuru | H | H | M8 | Model in-house from DEM + rainfall at labelled regional resolution; seek county GIS; Mombasa SFRA where licence allows | — |
| R-03 | No independent VHR imagery or survey reference for QC | H | H | M4, M6 quality acceptance | Budget imagery purchase or partner; field sampling as fallback | Reference sample not started by M4 mid-point |
| R-04 | Professional credential verification not automatable | M | H | M13 | Manual verification workflow with documented evidence; re-verification schedule | — |
| R-05 | Licence incompatibility (ODbL share-alike, non-commercial DEMs, GACOS terms) | M | H | M3, M4, M7, commercial release | ADR-0008; legal review; keep source layers segregated | Legal review outstanding at M4 |
| R-06 | Public footprints under-detect or merge dense informal structures | H | M | M4, M7 (score attaches to wrong structure) | Stratified QC; merge-error metric; label confidence | Merge error > 3% urban |
| R-07 | No measured building heights → LoD1 misleading | H | M | M6, M11 | "Height unknown" styling; σ; no inferred floors as fact | — |
| R-08 | InSAR decorrelation in vegetated rural Nakuru → sparse coverage | H | M | M7 | Report per-ward measured fraction; never imply stability | Measured fraction < 20% of buildings in a ward |
| R-09 | County-wide 3D exceeds LC budgets | M | M | M6 | Tile size budgets, LoD, benchmark both engines (ADR-0007) | P-08/P-09 fail on LC |
| R-10 | Single-machine deployment cannot meet 99.5% | H | M | M16 | Containerisation, restart, replicas, DR drills | — |
| R-11 | HyP3 14-day product expiry causes data loss | M | M | M7 | Archive to object storage on receipt | — |
| R-12 | Data protection non-compliance (registration, DPIA) | M | H | M5, M12, M13, any launch | Counsel engagement in M2; DPIA gates | — |
| R-13 | Synthetic data mistaken for real (existing doc contradictions D1/D2) | M | H | Credibility of M7 | Fix docs in M2/M7; `synthetic` label enforced in provenance and UI | — |
| R-14 | Cross-process DuckDB file coupling (Weespas resolver opens InSAR file) breaks with remote storage | M | M | M5 | Replace with API in M5 | — |
