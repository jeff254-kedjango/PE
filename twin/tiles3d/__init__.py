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
# /4 (builder 4.0.0): vertical datum corrected (owner approval 2026-12-04; 14 §13). Every scene position — vertex,
# tile origin, bounding region — is a WGS 84 ellipsoidal height h = H + N, with H the EGM2008 orthometric surface value
# and N the EGM2008 geoid undulation AT THE BUILDING (geoid.py). The source values stay as they are: `base_elevation_m`
# and `drawn_base_m` are orthometric, and `geoid_undulation_m` says what was added. /1 – /3 outputs (orthometric used
# as ellipsoidal) are not read as /4.
# builder 4.1.0 (14 §16; the format stays /4 — tiles and tilesets are unchanged, the manifest gains keys): a candidate
# whose identity has ENDED in the registry (identity.py; a withdrawn incorrect footprint, Owner decision D-1) is not
# drawn; the manifest names what was left out (`identity.ended`, `counties.<c>.ended_not_drawn`) and the registry
# state the identity map was read at (`identity.registry_state`). A 4.0.0 manifest has none of these keys and reads
# as "nothing was left out".
FORMAT = "pe-m6-lod1-tileset/4"          # the on-disk format of the tiles, tilesets and manifest
BUILDER_VERSION = "4.1.0"                # 1.0.0 was the M6 builder whose source was lost on 2026-12-03 (README "History")
SCHEMA_ID = "pe_m6_lod1_building_4"      # EXT_structural_metadata schema id of the per-building property table
NO_ELEVATION = -9999.0                   # noData of `base_elevation_m`: no surface value exists for the building
ORTHOMETRIC_DATUM = "EGM2008 orthometric height, metres (as delivered)"     # what the elevation grids must say
VERTICAL_REFERENCE = ("Scene heights (vertices, tile origins, bounding regions, terrain tiles) are WGS 84 ellipsoidal "
                      "heights (EPSG:4979), h = H + N: H is the Copernicus GLO-30 DSM elevation, EGM2008 orthometric "
                      "(EPSG:3855), and N the EGM2008 geoid undulation at the building (2.5' grid, bilinear). The "
                      "source elevation H is kept unchanged in `base_elevation_m` / `drawn_base_m`; "
                      "`geoid_undulation_m` is the N that was added.")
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
