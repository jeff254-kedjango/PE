# 07 — Milestone dependencies and risk register

> Status: **PROPOSED** roadmap for Milestones 2–16. This document does not commit to dates.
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
| 7 | InSAR Ground Movement and Deformation Intelligence | M3, M5; S1 frame planning for Nakuru (no AOI today) | ADR-0001, 0004, 0009 | County-wide frame stacks, real (not synthetic) generations, building summaries keyed by `wsp_id`; README/provenance corrections (01 §6 D1, D2, D4) | 05 §6.6; per-ward measured-pixel fraction; "not observed" never shown as stable |
| 8 | Flooding and Water-Related Hazard Intelligence | M3; Mombasa SFRA licence (DS-FLD-001); Nairobi/Nakuru data gap (R-02) | ADR-0009 | Hazard layers with scenario labels; coastal inundation Mombasa; event observations | 05 §6.7 CSI; coverage states where no model exists |
| 9 | Landslide and Slope Instability Intelligence | M3; inventory gap (DS-LS-004) | ADR-0009 | Susceptibility for 3 counties (Nakuru escarpments priority) | 05 §6.7 AUC; labelled regional where 30 m |
| 10 | Critical Infrastructure Intelligence | M5; partner agreements (R-01) | ADR-0003, 06 §2 C4 | Roads, bridges, dams, utilities, facilities with sensitivity classes | 05 §6.8; 100% sensitivity class |
| 11 | Urban Planning and Living-Conditions Intelligence | M5, M6 | 02 §7.4 | Sunlight/shadow/separation as geometric measures; ward indicators | Geometric-vs-legal labelling review; height σ gating |
| 12 | Building Condition and Property Intelligence | M5, M7 | ADR-0004, 06 | Condition attributes as assertions; BIM ingest (IFC) | Provenance 100%; DPIA |
| 13 | Field Intelligence and Professional Verification | M12; credential source (R-04) | 06 §6 | Credential records, assignments, evidence workflow, object-storage evidence, general audit log in use. **Proposed extension (ADR-0014, owner confirmation OD-21):** the adaptive data-contribution platform — purpose-declared uploads, automated validation, quarantine, registration with provenance, automatic downstream availability and refresh (ADC-01 … ADC-07, ADC-10) | 05 §6.9; access-control tests per category |
| 14 | Neighbourhood and Commerce Intelligence | M5 | ADR-0003 (xref commerce `shops`) | Business/service locations linked to buildings; licence-filtered places | Per-feature licence check 100% (DS-COM-001) |
| 15 | 4D Digital Twin and Integrated Risk Intelligence | M6, M7, M8, M9, M10, M13 | ADR-0004 bi-temporal | History APIs, temporal comparison, integrated risk with coverage-aware composition | Bi-temporal correctness tests; never "safe" from missing inputs |
| 16 | Complete UX, Production Hardening and County-Wide Release | All | All | Containerised deployment, gateway wiring (incl. commerce), HA, SLO monitoring, security review, removal of dev seed credentials | 05 P-01–P-13 all measured and passing; DR drill; pen test |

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
