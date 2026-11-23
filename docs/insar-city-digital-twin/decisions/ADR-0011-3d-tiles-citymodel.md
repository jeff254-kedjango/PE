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
