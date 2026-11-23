# ADR-0003: Permanent Weespas asset identity with external cross-references

- **Decision ID:** ADR-0003
- **Status:** Recommended — awaiting validation (M5)
- **Date:** 2026-11-24 (Milestone 1)

## Problem
Today identifiers are per-system: the InSAR `building_id` is AOI- and generation-scoped; Weespas uses `BuildingLink` (`weespas/models/insar_link.py`); commerce has `shop.id`. External building sources each have their own IDs.

## Decision
Opaque IDs `wsp:<kind>:<ULID>` minted by an identity registry. External IDs stored only in `asset_xref`. Lineage events record split, merge, demolition and replacement. Match confidence goes into bands, with manual review. See [04 §3](../04-spatial-asset-data-model.md#3-permanent-identity).

## Alternatives considered
(a) Use the Overture GERS ID as the permanent ID. (b) Geographic or hierarchical codes (county/ward/sequence). (c) UUIDv4.

## Reasons for selection
(a) would tie identity to an external release process and licence. (b) breaks when boundaries change. (c) works but is not time-sortable. A ULID is sortable and opaque.

## Trade-offs
Needs a registry and a review queue to operate.

## Dependencies
M4 inventory; ADR-0004.

## Risks
Review-queue volume (target ≤ 10%, 05 §6.2).

## Evidence
01 §2.1 (Weespas InSAR bridge).
