# ADR-0010: MVT from PostGIS plus PMTiles for static layers

- **Decision ID:** ADR-0010
- **Status:** Recommended — server implementation open (Q-03)
- **Date:** 2026-11-24 (Milestone 1)

## Problem
Today the client loads whole-AOI bundles (`main.py:78`), which cannot scale to a county.

## Decision
Serve dynamic layers as MVT generated with PostGIS `ST_AsMVT`. Publish slow-changing layers as PMTiles; `pmtiles` is already a client dependency. Raster tiles come from COG. The specific tile server is open.

## Alternatives considered
(a) GeoJSON over the API. (b) Pre-rendered raster only.

## Reasons for selection
(a) breaks the response-size bounds. (b) loses interactivity.

## Trade-offs
Cache invalidation on updates.

## Dependencies
ADR-0001, ADR-0005.

## Risks
Cold-tile latency (P-05).

## Evidence
01 §3.
