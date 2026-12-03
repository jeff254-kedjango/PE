"""M6 — LoD1 building tiles (OGC 3D Tiles 1.1, glTF 2.0 content) from the M4 building inventory.

An offline batch job (02 §5, ADR-0011): it reads one accepted M4 run and writes, per county, a quadtree of GLB tiles
with per-building feature metadata, a county ``tileset.json``, a root ``tileset.json`` and a manifest. It never talks
to the database and never issues an identifier. See README.md in this directory.
"""
from __future__ import annotations

FORMAT = "pe-m6-lod1-tileset/1"          # the on-disk format of the tiles, tilesets and manifest
BUILDER_VERSION = "2.0.0"                # 1.0.0 was the M6 builder whose source was lost on 2026-12-03 (README "History")
SCHEMA_ID = "pe_m6_lod1_building_1"      # EXT_structural_metadata schema id of the per-building property table
GENERATOR = "PE twin/tiles3d"
STANDARD = "OGC 3D Tiles 1.1; glTF 2.0 with EXT_mesh_features and EXT_structural_metadata"
LOD = "LoD1 (flat-roof prism over the footprint)"
COUNTIES = ("mombasa", "nairobi", "nakuru")
DISTRIBUTION = ("internal_engineering_only: built from Google Open Buildings, Microsoft Global ML Building Footprints "
                "and OpenStreetMap footprints whose distribution is not cleared (owner decision D-4). Not for public "
                "display, public API, bulk export or redistribution.")

HEIGHT_SOURCE_REPORTED = "source_reported"
HEIGHT_NOMINAL = "nominal_height_unknown"
IDENTITY_WSP = "wsp_id"
IDENTITY_CANDIDATE = "candidate"
EVIDENCE_STATUSES = ("matched_across_sources", "single_source_record", "ambiguous_location_awaiting_verification",
                     "under_review")
IDENTITY_SCOPES = ("none", "test", "registry")


class Tiles3DError(RuntimeError):
    """A condition the builder or the validator refuses to continue past (never a silent skip)."""
