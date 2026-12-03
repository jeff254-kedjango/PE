# ADR-0011: OGC 3D Tiles 1.1 for delivery; CityJSON for exchange

- **Decision ID:** ADR-0011
- **Status:** Recommended — awaiting validation (M6)
- **Date:** 2026-11-24 (Milestone 1)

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

## Validation record (M6)

The status above is unchanged: **Recommended — awaiting validation (M6)**. This section records what M6 has
established so far; acceptance is the Project Owner's, after Stage 2 (14 §8).

**2026-12-03 — implementation candidate (builder 2.0.0, `twin/tiles3d`; record: [14](../14-m6-3d-twin-baseline.md)).**

| Aspect of the decision | What was built | Evidence so far | Open |
|---|---|---|---|
| 3D Tiles 1.1 with glTF content | Root tileset → one external tileset per county → quadtree of GLB tiles (≤ 5,000 buildings), `refine: ADD`, region bounding volumes, per-tile transforms | Bounded pilot on the real inventory (292,276 buildings, 3 counties): project validator 0 findings; CesiumGS `3d-tiles-validator` 0.6.1: 0 errors, 0 warnings; the same tiles load in the deck.gl client and in CesiumJS 1.148.1 | Full three-county build and its validation (Stage 2) |
| `wsp_id` feature metadata | `EXT_mesh_features` + `EXT_structural_metadata`: `building_ref`, `identity_kind`, `wsp_id`, `candidate_id`, … per building | Selection → lookup by `wsp_id` proven end to end with identities of a disposable test registry (API test and browser test) | No building of the real inventory has a `wsp_id`: admission awaits owner decisions D-1 / D-2. Until then every real building is a candidate and is shown as one |
| County-wide streaming to browsers | Authenticated delivery by the twin API (`/v1/3d`), streamed by the existing MapLibre + deck.gl client | Browser suite on synthetic tiles; browser check on the real pilot tiles over the real terrain | P-07–P-10 on the LC and SC reference profiles: NOT RUN (no reference hardware in this phase) |
| LoD2 where data exists | Not built: no measured or authoritative detailed geometry exists in the inventory | — | Unchanged |
| CityJSON for exchange, IFC conversion | Not built (not part of M6) | — | Unchanged |

Corrections to the original text, from what M6 found:
- The metadata mechanism is the glTF pair `EXT_mesh_features` / `EXT_structural_metadata` (3D Tiles 1.1's own
  mechanism for glTF content); the ADR did not name one.
- The renderer question (ADR-0007: deck.gl vs CesiumJS) is **not decided here**; its evidence and status are in 14 §6.
- Risk "tileset size and build time", measured on the pilot: about 1.0 kB of GLB and 0.13 ms of build time per
  building (2 workers) — of the order of 4.7 GB and 10 minutes for the 4,563,860 candidates of the three counties.
