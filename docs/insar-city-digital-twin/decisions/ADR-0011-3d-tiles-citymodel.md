# ADR-0011: OGC 3D Tiles 1.1 for delivery; CityJSON for exchange

- **Decision ID:** ADR-0011
- **Status:** **Approved by the Project Owner (2026-12-03)** for its 3D data-delivery part: OGC 3D Tiles 1.1 with
  glTF / GLB building content is the Digital Twin's 3D data-delivery architecture. The other parts of the decision
  text (CityJSON for exchange, CityGML on partner demand, IFC conversion) are unchanged: recommended, not built, not
  part of that approval. The **frontend renderer is not decided by this ADR** — see ADR-0007 and "Scope of the
  approval" below.
- **Date:** 2026-11-24 (Milestone 1) — recommended; 2026-12-03 — data-delivery architecture approved by the owner
- **Status history:** 2026-11-24 "Recommended — awaiting validation (M6)" · 2026-12-03 approved as above (the
  owner's M6 continuation instruction), with conformance and integration demonstrated in M6 (validation record)

## Problem
County-wide LoD1 plus LoD2 where data exists must stream to browsers.

## Decision
Build 3D Tiles 1.1 (glTF) with `wsp_id` feature metadata. Archive and exchange models as CityJSON. Use CityGML only for partner demands. BIM arrives as IFC and is converted.

## Alternatives considered
(a) Client-side extrusion only (current approach). (b) I3S.

## Reasons for selection
(a) is fine for the 2.5D view but not for county-wide streaming or LoD2. I3S is less supported by MapLibre/deck.gl (NOT VERIFIED).

## Trade-offs
A build pipeline is required.

## Dependencies
ADR-0007.

## Risks
Tileset size and build time.

## Evidence
02 §5.

## Scope of the approval (2026-12-03)

| Part | Status |
|---|---|
| OGC 3D Tiles 1.1 as the standard for organising and streaming the twin's 3D building data | **Approved by the Project Owner** |
| glTF / GLB as the building geometry payload | **Approved by the Project Owner** |
| Terrain delivered into the same scene, keeping its source and vertical reference | required by the approval; implemented (14 §11.4); since 2026-12-04 in WGS 84 ellipsoidal heights with the EGM2008 orthometric source kept (owner approval; 14 §13) |
| Conformance and integration | to be demonstrated, not assumed: validation record below |
| Frontend renderer (MapLibre + deck.gl, or CesiumJS for the 3D view) | **not decided here**; under technical evaluation (ADR-0007; evidence in 14 §11.7) |
| CityJSON / CityGML / IFC | unchanged from the original text; not built in M6 |

## Validation record (M6)

The first entry below was written on 2026-12-03 **before** the owner's approval, when the status was still
"Recommended — awaiting validation (M6)"; it is kept as written. The second entry is the state after the approval.

**2026-12-04 (later) — vertical datum corrected (builder 4.0.0, format `pe-m6-lod1-tileset/4`, terrain `pe-m6-terrain/2`;
record: [14 §13](../14-m6-3d-twin-baseline.md)).** Owner approval of 2026-12-04: the scene uses WGS 84 ellipsoidal
heights, as 3D Tiles defines them — h = H + N, N the EGM2008 geoid undulation at each building and each terrain pixel;
the EGM2008 orthometric source values are kept beside them. This settles the "vertical reference" line of the
approval table above for buildings and terrain together.

| Aspect | Evidence |
|---|---|
| Conformance: OGC 3D Tiles 1.1 + glTF 2.0 | Full output — 4,563,860 buildings, 9,831 tiles: project validator (deep, reconciled with the M4 run, every building's N checked against the model) 0 findings; CesiumGS `3d-tiles-validator` 0.6.1 0 errors, 0 warnings |
| Heights | regions, tile transforms and vertices ellipsoidal; geoid service equal to PROJ's EGM2008 → WGS 84 operation to 5 × 10⁻⁷ m at 24 337 points |
| Integration | API serves only ellipsoidal terrain converted with the same model as the tiles; both renderer paths draw tiles and terrain in the one reference |

**2026-12-04 — hardening (builder 3.0.0, format `pe-m6-lod1-tileset/3`; record: [14 §12](../14-m6-3d-twin-baseline.md)).**
The decision is unchanged; this is what its implementation now is, and that it still conforms. The tiling uses more
of the standard, not less: refinement by replacement (`refine: REPLACE`), a geometric error that states what a tile
leaves out, external tilesets for the parts of a county's tree, and glTF primitives without `NORMAL` (flat faces,
lit from their winding as glTF 2.0 defines).

| Aspect | Evidence |
|---|---|
| Conformance: OGC 3D Tiles 1.1 + glTF 2.0 | Full output — 4,563,860 buildings in 7,326 leaf tiles (9,831 tiles, 166 tileset files, 2.78 GB): project validator (deep, reconciled with the M4 run) 0 findings; CesiumGS `3d-tiles-validator` 0.6.1 (with the Khronos glTF-Validator) 0 errors, 0 warnings |
| Integration | API: the subtree tilesets are served like every other manifest-listed file, to authenticated sessions only. Client (MapLibre + deck.gl) and CesiumJS both read the output unchanged in kind; browser suite and campaign in 14 §12.5, §12.7 |
| Vertical reference | measured (EGM2008 geoid height −12.3 … −30.4 m over the three counties) and **not converted**: owner decision M6-VD-1 (14 §12.2) |

**2026-12-03 (later) — after the approval, full three-county output (builder 2.1.0, format `pe-m6-lod1-tileset/2`;
record: [14 §11](../14-m6-3d-twin-baseline.md)).**

| Aspect | Evidence |
|---|---|
| Conformance: OGC 3D Tiles 1.1 + glTF 2.0 | Full output — 4,563,860 buildings, 2,712 tiles, three counties: project validator (deep, reconciled with the M4 run) 0 findings; CesiumGS `3d-tiles-validator` 0.6.1 (with the Khronos glTF-Validator) 0 errors, 0 warnings |
| Integration: API | Authenticated delivery of tilesets, tiles (gzip on the wire) and terrain by the twin API; only manifest-listed files |
| Integration: client | The MapLibre + deck.gl client streams, draws, picks and selects on the full output over the real terrain in a browser on a real GPU; CesiumJS reads the same tiles and metadata unchanged |
| `wsp_id` feature metadata | Proven with identities of a disposable test registry; no real building has a `wsp_id` (owner decisions D-1 / D-2) |
| Performance on the tiles as built | Measured, and short of the approved targets on the LC-like machine — a property of tile size and tiling granularity, not of the standard (14 §11.6) |

**2026-12-03 (earlier) — implementation candidate, bounded pilot.**

The status at the time was: **Recommended — awaiting validation (M6)**. This section records what M6 had
established then; acceptance is the Project Owner's.

(Builder 2.0.0, `twin/tiles3d`; record: [14 §1–§10](../14-m6-3d-twin-baseline.md).)

| Aspect of the decision | What was built | Evidence so far | Open |
|---|---|---|---|
| 3D Tiles 1.1 with glTF content | Root tileset → one external tileset per county → quadtree of GLB tiles (≤ 5,000 buildings), `refine: ADD`, region bounding volumes, per-tile transforms | Bounded pilot on the real inventory (292,276 buildings, 3 counties): project validator 0 findings; CesiumGS `3d-tiles-validator` 0.6.1: 0 errors, 0 warnings; the same tiles load in the deck.gl client and in CesiumJS 1.148.1 | Full three-county build and its validation (Stage 2) |
| `wsp_id` feature metadata | `EXT_mesh_features` + `EXT_structural_metadata`: `building_ref`, `identity_kind`, `wsp_id`, `candidate_id`, … per building | Selection → lookup by `wsp_id` proven end to end with identities of a disposable test registry (API test and browser test) | No building of the real inventory has a `wsp_id`: admission awaits owner decisions D-1 / D-2. Until then every real building is a candidate and is shown as one |
*(Correction, 2026-12-04: **D-1 — APPROVED, 4 December 2026**; **D-2 — APPROVED, 4 December 2026**. Admission no longer awaits a decision — migration `0015` installs the policies; it awaits the post-engineering full-scale registration. Until that has run, every real building is still a candidate and is shown as one.)*
| County-wide streaming to browsers | Authenticated delivery by the twin API (`/v1/3d`), streamed by the existing MapLibre + deck.gl client | Browser suite on synthetic tiles; browser check on the real pilot tiles over the real terrain | P-07–P-10 on the LC and SC reference profiles: NOT RUN (no reference hardware in this phase) |
| LoD2 where data exists | Not built: no measured or authoritative detailed geometry exists in the inventory | — | Unchanged |
| CityJSON for exchange, IFC conversion | Not built (not part of M6) | — | Unchanged |

Corrections to the original text, from what M6 found:
- The metadata mechanism is the glTF pair `EXT_mesh_features` / `EXT_structural_metadata` (3D Tiles 1.1's own
  mechanism for glTF content); the ADR did not name one.
- The renderer question (ADR-0007: deck.gl vs CesiumJS) is **not decided here**; its evidence and status are in 14 §6.
- Risk "tileset size and build time", measured on the pilot: about 1.0 kB of GLB and 0.13 ms of build time per
  building (2 workers) — of the order of 4.7 GB and 10 minutes for the 4,563,860 candidates of the three counties.
