"""M6 — LoD1 building tiles (OGC 3D Tiles 1.1, glTF 2.0 content) from the M4 building inventory.

An offline batch job (02 §5, ADR-0011): it reads one accepted M4 run and writes, per county, a quadtree of GLB tiles
with per-building feature metadata, a county ``tileset.json``, a root ``tileset.json`` and a manifest. It never talks
to the database and never issues an identifier. See README.md in this directory.
"""
from __future__ import annotations

# /2 (builder 2.1.0): an unknown surface elevation is no longer written as 0 — `base_elevation_m` carries a noData
# value and `drawn_base_m` says where the prism was drawn (README "Elevation"). /1 outputs are not read as /2.
# /3 (builder 3.0.0): tiles for a 10 Mbps link (05 P-07) — REPLACE refinement (a view loads the tiles it shows, not
# their ancestors), smaller leaf tiles, shared vertices without stored normals, the county tree cut into external
# subtree tilesets, `building_ref` stored only when it differs from the candidate reference (README "Format /3").
FORMAT = "pe-m6-lod1-tileset/3"          # the on-disk format of the tiles, tilesets and manifest
BUILDER_VERSION = "3.0.0"                # 1.0.0 was the M6 builder whose source was lost on 2026-12-03 (README "History")
SCHEMA_ID = "pe_m6_lod1_building_3"      # EXT_structural_metadata schema id of the per-building property table
NO_ELEVATION = -9999.0                   # noData of `base_elevation_m`: no surface value exists for the building
VERTICAL_REFERENCE = ("Heights are the elevations of the Copernicus GLO-30 DSM: EGM2008 orthometric metres. They are "
                      "written where 3D Tiles expects heights above the WGS 84 ellipsoid WITHOUT a geoid correction "
                      "(no EGM2008 geoid model is available to the build). Buildings and the terrain tiles share this "
                      "convention and agree with each other; an absolute ellipsoidal height differs by the local geoid "
                      "undulation, which is not applied and not stated here.")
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
