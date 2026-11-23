# ADR-0007: Extend the MapLibre GL + deck.gl client; defer CesiumJS to an M6 benchmark

- **Decision ID:** ADR-0007
- **Status:** Recommended — awaiting validation (M6 benchmark)
- **Date:** 2026-11-24 (Milestone 1)

## Problem
The twin needs 2D, 2.5D, county-wide LoD1 and selective LoD2 3D. The InSAR client already uses MapLibre ^4.5 + deck.gl ^9 with extrusions (`InSAR-Final-main/frontend/src/components/RiskMap.tsx`). The Weespas frontend uses Leaflet.

## Decision
Extend the InSAR client into the twin client. Use deck.gl `Tile3DLayer` for OGC 3D Tiles. Run a benchmark against CesiumJS in M6 on the representative workload (05 §4). Add CesiumJS only as a separate 3D view if deck.gl fails the LC budgets. The Weespas Leaflet UI is retained.

## Alternatives considered
(a) Rewrite in CesiumJS now. (b) Use the Leaflet stack. (c) A commercial SDK.

## Reasons for selection
There is no evidence that a rewrite is needed. Leaflet has no WebGL 3D. Commercial SDKs bring licence lock-in.

## Trade-offs
Possible dual-engine maintenance if CesiumJS is needed.

## Dependencies
ADR-0011.

## Risks
County-scale 3D on integrated GPUs (R-09).

## Evidence
02 §6.
