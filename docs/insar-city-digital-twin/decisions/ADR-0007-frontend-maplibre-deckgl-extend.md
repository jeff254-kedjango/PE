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

## M6 evaluation record

The status above is unchanged: **Recommended — awaiting validation (M6 benchmark)**. The owner's approval of
2026-12-03 covers the 3D data-delivery standard (ADR-0011), not the renderer; the renderer stays a technical
evaluation, and a permanent choice between engines remains an owner-level decision when the evidence calls for one.

**2026-12-03 — state of the evaluation (record: [14 §11.7](../14-m6-3d-twin-baseline.md)).**

- **What was built.** The InSAR client was extended (`?view=3d`), as this ADR recommends. It does **not** use
  deck.gl's `Tile3DLayer`: that layer returns the tile, not the building, on a pick and needs three more packages;
  the view streams the 3D Tiles tileset itself and draws each tile with the deck.gl layers the client already has.
  This departs from the letter of the decision text ("Use deck.gl `Tile3DLayer`") and is recorded here for review.
- **What was compared.** deck.gl (the client) and CesiumJS 1.148.1 on the same tiles, terrain, session, viewport,
  network profile and scripted camera path (`dev/bench/twin/m6`), on the machine's integrated GPU.
- **Result so far.** Neither renderer meets the approved LC targets on the tiles as built, on the one LC-like
  machine available; the figures and their limits are in 14 §11.6–§11.7. The dominant costs are in the data (how
  many buildings a view pulls in and how many bytes each costs), which both renderers share.
- **Decision rule (unchanged).** Keep deck.gl if it meets the LC budgets; add CesiumJS as a separate 3D view only if
  deck.gl fails them and CesiumJS measurably does better. The evidence does not yet support either branch: the
  rule cannot be applied until the tiles themselves fit the budgets.

