# 07 — Milestone dependencies and risk register

> Status: **PROPOSED** roadmap for Milestones 2–16. This document does not commit to dates.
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
```

## 2. Milestone mapping

| M | Name | Prerequisites | Architectural dependencies | Key outputs | Verification requirements |
|---|---|---|---|---|---|
| 2 | County-Wide Geospatial Infrastructure | M1 package; licence verification of DS-ADM-001/002 (03 §4) | ADR-0001, 0002, 0005, 0006, 0009, 0010, 0012 | `twin` PostGIS DB (reviewed migration), object storage, STAC catalogue, boundary + hierarchy load for 3 counties, coverage registry, `twin-api` identify/features/coverage, MVT tiles, doc/link/Mermaid CI checks, ODPC registration decision | 05 P-01–P-05 measured on RD-1; boundary QC (05 §6.4); 100% boundary provenance; coverage state reported for 3/3 counties |
| 3 | Environmental and Geographic Base Layers | M2 | ADR-0002 (CRS/grid), 0005 (COG/STAC), 0009 | DEM (DSM labelled), hydrology over full upstream extent, land cover, soils, rainfall (TAMSAT 3.1 + NASA GPM IMERG V07B as separate layers, ADR-0013; CHIRPS kept as the M3 record); slope derivatives | 05 §6.5; processing extent ⊇ upstream catchments; nodata reported per county |
| 4 | County-Wide Building Inventory | M2; VHR reference imagery (R-03); ODbL strategy (ADR-0008) | ADR-0001 (DuckDB batch), 0004 | Multi-source candidate footprints for 3 counties; QC reference sample ≥ 300/county | 05 §6.1 precision/recall/duplicates/positional by stratum and county |
| 5 | Permanent Asset Identity and Property Hierarchy | M4 | ADR-0003, 0004 | Identity registry, xrefs (incl. InSAR `building_id`, Weespas listings, commerce shops), lineage, parts, dwellings (restricted), review queue; Weespas resolver re-pointed from DuckDB file to API | 05 §6.2; ID stability test across two source releases; DPIA for dwellings |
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
