# M6 — LoD1 building tiles (`twin/tiles3d`)

An offline batch job that turns one accepted M4 inventory run into OGC 3D Tiles 1.1 (glTF 2.0 content) for
Nairobi, Mombasa and Nakuru, and a validator for what it wrote. It reads Parquet through DuckDB, writes files, and
never touches the database or issues an identifier.

> **Status (2026-12-04, builder 3.0.0, format `pe-m6-lod1-tileset/3`).** The full three-county output is built and
> validated in this format: 4,563,860 buildings in 7,326 leaf tiles (9,831 tiles with the 2,505 inner ones, 166 tileset
> files), 2.78 GB — 4.50 GB in format /2 — 0 findings (project validator, deep, reconciled with the M4 run)
> ([14 §12](../../docs/insar-city-digital-twin/14-m6-3d-twin-baseline.md)). The /2 output of 2026-12-03 is kept as
> history (`…-lod1-v2`); /1 and /2 outputs are not read as /3.
> OGC 3D Tiles 1.1 with glTF / GLB is the owner-approved 3D data-delivery architecture (ADR-0011). Not accepted as a
> milestone: the approved performance targets are not met (14 §12.5).

## Commands

```bash
# once: the EGM2008 window the build uses (from the verified PROJ-data grid; needs GDAL's gdal_translate)
$PY -m PE.twin.tiles3d geoid-prepare <us_nga_egm08_25.tif> --out <GEOID>
# once per terrain output: the orthometric terrain (pe-m6-terrain/1) converted per pixel to ellipsoidal (/2)
$PY -m PE.twin.tiles3d terrain-ellipsoidal <TERRAIN_V1> --out <NEW_TERRAIN> --geoid <GEOID> --inputs <GLO-30 DIR>
```

```bash
PY=.ci-work/venvs/twin/bin/python; export PYTHONPATH=..        # `PE` must be importable (the repo's parent)

# build (resumable; never overwrites an output it did not start)
$PY -m PE.twin.tiles3d build <M4_RUN> --out <OUTPUT> --elevation <TERRAIN>/elevation --geoid <GEOID> --workers 4 --resume \
    [--counties mombasa,nairobi,nakuru] [--bbox W,S,E,N ...] [--identity-map FILE] [--expect-manifest-sha256 SHA]

$PY -m PE.twin.tiles3d validate <OUTPUT> --deep --inventory <M4_RUN> --geoid <GEOID>   # exit 1 on any finding
$PY -m PE.twin.tiles3d inspect <DIRECTORY> --deep                          # tiles without a manifest; read-only
$PY -m PE.twin.tiles3d terrain-verify <TERRAIN> --inputs <GLO-30 DIR>      # the M6 terrain output; read-only
$PY -m PE.twin.tiles3d identity-map <PROCESSING_RUN_ID> --out FILE         # pairs the registry holds (a SELECT)
$PY -m PE.twin.tiles3d currency <OUTPUT>                                   # output vs registry now; exit 1 = stale
```

Exit status: 0 success / no findings, 1 findings or a failed build, 2 usage. `--bbox` (repeatable) limits a build to
candidates whose centroid is inside a box: that is how pilots are made. `--workers 1` runs in-process.

## Output (`pe-m6-lod1-tileset/4`)

```
<OUTPUT>/tileset.json                 root: one external tileset per county                     (3D Tiles 1.1)
<OUTPUT>/<county>/tileset.json        top of the county's quadtree, refine REPLACE, region bounding volumes
<OUTPUT>/<county>/subtree-r<path>.json  the rest of the tree, in external tilesets of <= 150 tiles each
<OUTPUT>/<county>/tiles/r<path>.glb   one GLB per tile: <= 1,500 buildings (02 §7.2 allows 5,000)
<OUTPUT>/tileset-manifest.json        written LAST: inputs, parameters, per-tile size + SHA-256, counts
<OUTPUT>/build-report.json            timings and memory of the run (not part of the deterministic output)
<OUTPUT>/_work/                       parameters.json, <county>.journal.jsonl (resume state)
```

- **Tiling** (`quadtree.py`, `tileset.py`): a node whose area holds ≤ `max_per_tile` (1,500) buildings is a **leaf**
  and its tile holds them all. Otherwise its tile holds the `parent_keep` (500) largest footprints of its area and
  its four quadrants partition all of the area's buildings again. Every building is in exactly one leaf; an inner
  tile is a thinned-out view of its subtree, and a renderer that refines it **replaces** it by its children
  (`refine: REPLACE`). A view therefore loads the tiles it shows and none of their ancestors.
- **Geometric error**: what is wrong when a tile is drawn instead of its children. An inner tile is exact for what it
  shows and leaves the rest out, so its error is the size of the largest building it leaves out — the side of a
  square of that footprint's area (× `error_scale`, default 1). A leaf: 0. It never grows from parent to child.
- **Subtree tilesets**: a subtree of ≤ `subtree_max_tiles` (150) tiles whose parent's subtree is larger is written
  as its own tileset beside the county's `tileset.json` and referenced as external content (3D Tiles 1.1). A client
  reads the top of a county and the one or two subtrees its view touches (≈ 10 – 25 kB each), not the description
  of the whole county. The manifest lists them (`counties.<c>.tilesets`: uri, size, SHA-256).
- **Frames**: tile content is in a local east-north-up frame at the tile origin, computed through ECEF (no map
  projection, so the UTM 36S/37S boundary through western Nakuru plays no part). The tileset stores each tile's
  transform relative to its parent, as 3D Tiles composes them.
- **Mesh** (`mesh.py`, `earcut.py`): roof + walls, no floor; every triangle counter-clockwise seen from outside;
  holes and multi-part footprints are drawn whole. Walls reach `skirt_m` (3 m) below the surface so a prism does not
  float on a slope. A footprint corner is stored twice — wall foot and roof — and those two vertices are shared by
  the roof and the walls that meet there; **no normals are stored** (every face is flat: a reader lights it from
  its winding; glTF 2.0 defines exactly that for a primitive without `NORMAL`). That is 2 vertices per corner where
  /1 and /2 stored 5 with a normal each.
- **Metadata**: `EXT_mesh_features` feature ids + one `EXT_structural_metadata` property table row per building:
  `building_ref` (only in a tile where some building has a `wsp_id`; elsewhere the reference a selection resolves
  IS the `candidate_id`), `identity_kind`, `wsp_id` (only where one exists), `candidate_id`, `evidence_status`, `canonical_source`,
  `canonical_footprint_id`, `n_sources`, `height_m`, `height_kind`, `levels`, `base_elevation_m` (noData −9999 =
  unknown), `drawn_base_m`.
- **Determinism**: the same inputs and parameters give byte-identical tiles, tilesets and manifest.

## What is drawn, and what is not decided here

| Topic | Rule |
|---|---|
| Geometry | The candidate's `geometry` = the unmodified working geometry of its representative source footprint (Google > Microsoft > OSM, M4). Original provider polygons stay in `source_footprints.geom_source_wkb`. Nothing is averaged, unioned or simplified in the inventory. For drawing only, vertices closer than a tolerance are merged and near-collinear ones dropped; the counts are in the manifest (`geometry_operations`). |
| Coverage (D-1) | Every candidate is drawn, single-source ones included. A footprint that cannot be meshed is listed in the manifest (`not_extruded`) with its reason — never silently dropped. `validate --inventory` reconciles every candidate of the run. |
| Identity | `building_ref` = the permanent `wsp_id` when an identity map supplies one, else the candidate reference. The builder never mints, derives or guesses an identifier. No map (`identity_scope: none`) is the state of the accepted inventory: 4,563,860 candidates, 0 `wsp_id`. |
| Identity map | `pe-m6-identity-map/1` JSON, scope `registry` (exported from a production registry after an owner-approved admission) or `test` (a disposable test registry). A `wsp_id` several candidates resolve to is not exported — which footprint is canonical is D-2 *(2026-12-04: D-2 was approved on 4 December 2026 and authorises matching; it does not choose a canonical footprint, so this rule is unchanged)*. |
| Ended identities (builder 4.1.0; 14 §16) | Only an **active** identity is exported as a pair. A candidate whose identity has ended in the registry — retired (an incorrect footprint withdrawn under Owner decision D-1, a corrected duplicate), demolished, merged, split — is listed in the map's `ended` and is **not drawn**, neither under its `wsp_id` nor as a candidate. The manifest names every candidate left out (`identity.ended`, `counties.<c>.ended_not_drawn`) and the registry state the map was read at (`identity.registry_state`); `validate` refuses an output that draws one, and `validate --inventory` accounts for each by name. Nothing is removed from the inventory or the registry. |
| Refresh after a withdrawal | The output is static: it is never edited. Export the map again (`identity-map`), build into a **new** directory (another map is another build; `--resume` into the old one is refused), validate, point `TWIN_TILES3D_ROOT` at it and restart the API. `currency <OUTPUT>` says whether an output still agrees with the registry; the API asks the same before every building response and does not serve an output that draws an ended identity's footprint (503 `content_stale`). |
| Height | A source's own statement (OSM `height` tag, Microsoft `height`) when the members state exactly one plain number in (0, 400 m] → `source_reported`, unverified. Otherwise a nominal 3 m prism, `nominal_height_unknown`: shown as "Height unknown". Nothing is estimated; the DSM is never used to derive a height. |
| Floors | OSM `building:levels` when exactly one non-negative integer is stated; never derived from a height. |
| Surface | `base_elevation_m` = Copernicus GLO-30 at the centroid — a digital **surface** model, not bare earth. See "Elevation" below for what happens where the grid has no value. |
| Vertical datum (format /4, owner approval 2026-12-04) | Every **scene** height — vertices, tile origins, bounding regions — is a WGS 84 ellipsoidal height (EPSG:4979): h = H + N, H the EGM2008 orthometric surface value of the elevation grid (EPSG:3855), N the EGM2008 geoid undulation **at the building** (one N per building, so the prism stays level and keeps its height; `geoid.py`, bilinear on the 2.5′ grid, equal to PROJ's `vgridshift` to < 1 µm). The **source** values stay orthometric and unchanged: `base_elevation_m`, `drawn_base_m`, the elevation grids; `geoid_undulation_m` is the N that was added. The terrain served with format /4 is converted the same way, per pixel (`terrain_datum.py`, `pe-m6-terrain/2`). Refused: grids that do not say they are orthometric (no double conversion), a build without a geoid model, a point outside the model's window (never N = 0). Formats /1 – /3 (orthometric used as ellipsoidal, 12 – 30 m too high) are not read as /4. |
| Distribution (D-4) | The manifest and every tileset say `internal_engineering_only`. A production twin API refuses to start with such an output ([twin/api/tiles3d.py](../api/tiles3d.py)). |

## Elevation: unknown is not zero (`elevation.py`, format /2)

| Situation | What the grid sampler returns | What the tile says | Where the prism is drawn |
|---|---|---|---|
| Every grid cell that contributes to the bilinear sample has a value (0 m included: Mombasa reaches sea level) | the value | `base_elevation_m` = the value; `drawn_base_m` = the same | from the value, once |
| A contributing cell is NoData, or the centroid is outside the grid's footprint | **no value (NaN)** — never 0, and nothing is filled in from the cells that do have one | `base_elevation_m` = **noData (−9999)**: unknown | `drawn_base_m` = the nearest surface value of the grid within 64 cells (≈ 2 km), else 0 — a **drawing fallback**, described as such in the schema, the manifest and the client; it is not an elevation |

- A cell with weight 0 does not contribute (a point exactly on a cell centre uses that cell alone); between the outer
  cell centres and the grid's edge the nearest centres are used (no extrapolation).
- The manifest counts the buildings without a surface elevation per county (`no_surface`) and in total
  (`elevation.buildings_without_surface_elevation`); the validator recounts them from the tiles. In the full output
  of 2026-12-03 the count is 0: the three county grids have no NoData cell and cover every candidate.
- The validator checks, per building, that the wall foot is `drawn_base_m − skirt` (the base is applied exactly
  once) and that a known `base_elevation_m` equals `drawn_base_m`.
- Format /1 wrote an unknown elevation as `0.0` in `base_elevation_m`, indistinguishable from a real 0 m
  (CONFIRMED DEFECT M6-E02 / E03, corrected in 2.1.0). /1 outputs are not read as /2: the validator, the API and
  the client each refuse the other version.

## Durable, resumable output (`durable.py`, `builder.py`)

Order of publication, each step durable before the next: tile file → journal line → county `tileset.json` → root
`tileset.json` → manifest. A file is written to a temporary name in its own directory, fsynced, read back and
compared by SHA-256, renamed over the final name, and the directory fsynced. A tile is validated in memory before it
is written: a tile the validator would refuse is never published.

`--resume` requires `_work/parameters.json` to equal the parameters of the invocation (run manifest hash, elevation
grid hashes, identity map hash, tiling and height parameters, builder version); otherwise it refuses and asks for a
new `--out`. A tile is kept only when its journal line names the same planned content **and** the file has the
recorded size and SHA-256. A missing, truncated, zero-filled or altered file is rebuilt; a journal line alone proves
nothing. A directory this builder did not start is left untouched.

## Validation (`validate.py`)

Always: manifest ↔ files (existence, size, SHA-256, nothing unlisted, no zero-byte tileset); tileset structure
(version 1.1, regions, parents enclose children, geometric error not increasing, relative URIs that resolve); every
tile a well-formed GLB whose counts match; the tiling the manifest states (REPLACE, leaf flags, the subtree files
and their hashes, nothing unlisted beside them). `--deep`: positions inside the bounding region, no degenerate
triangle, **no triangle winding against its face** — without stored normals that is read from the mesh itself: no
directed edge used by two triangles, every roof counter-clockwise seen from above, every wall vertical — each
building a closed outward-facing prism (divergence theorem) of the height its metadata states, identity / height /
evidence rules, every building in exactly one leaf, nothing in an inner tile that no leaf holds, no `wsp_id` twice.
`--inventory`: every candidate of the M4 run drawn once (in a leaf) or reported, from its representative footprint.

The independent standards check is the CesiumGS `3d-tiles-validator` (`dev/bench/twin/m6`).

## Wire form of a tile (`wire.py`, 2026-12-04) — delivery, not a format

`wire.encode(glb)` gives the SAME bytes with the three mesh arrays (positions, feature ids, indices) stored as
zig-zag coded differences between neighbouring values, byte plane by byte plane; every other byte is where it was
and the length is the same. `wire.decode` gives the GLB back, byte for byte (tested on every tile of the fixture
outputs, and round-tripped on the first-view tiles of the real output). gzip then finds what repeats: the 18 tiles of
the Nairobi core's first view are 2 822 kB with gzip alone and 1 634 kB in this form — 42 % less on the LC link
(05 P-07). Nothing is stored in this form: the output, its manifest, its hashes, the validator and
`3d-tiles-validator` keep describing the GLB. The twin API sends it only to a client that names
`model/vnd.pe-m6-glb-delta1` in `Accept` (the web client, which decodes it in `lib/twin3d/wire.ts`); CesiumJS and
any glTF reader get the GLB itself. See 14 §14.

## History

- **2026-12-03, builder 1.0.0 (lost).** The first M6 builder was never committed and its source could not be
  recovered. Its first full-scale validation reported 24 triangles winding against their normal in the three
  largest Nakuru tiles; its second attempt was interrupted and left 29 zero-filled / empty Nairobi tiles and a
  zero-byte `tileset.json` next to journal lines that called them complete. Those outputs are preserved as history
  and are **not** adopted: every one of their tiles carries a zero-length `bufferView` (invalid glTF 2.0; confirmed
  by the CesiumGS validator), and some contain degenerate triangles and open prisms.
- **Builder 2.0.0 (this package)** is a reimplementation that writes the same format. The winding findings cannot be
  reproduced on the lost files; their mechanism can: far from a tile origin float32 coordinates step by millimetres,
  and rounding turns a near-degenerate triangle over (`test_tiles3d.py`, "historical winding mechanism"). The mesh is
  therefore finished on the stored values. The interrupted-write pattern is closed by the publication order above.
- **Builder 2.1.0, format /2 (2026-12-03).** Unknown surface elevation is noData instead of 0, and the prism's
  drawing level is its own property ("Elevation" above). The full three-county output was built with it:
  `~/.local/share/pe-m6-tiles/m4run-315a9a014dfc261d-lod1-v2` — 0 triangles winding against their normal in any of
  the 2,712 tiles (Nakuru's `r`, `r2`, `r3` included), no zero-byte tileset, every candidate reconciled.
- **Builder 3.0.0, format /3 (2026-12-04).** Made for the approved performance targets (14 §12.4): on the LC link
  the first view of a dense core transferred 20.5 MB of building tiles in format /2, about half of it ancestor
  tiles whose buildings were mostly outside the view. /3 refines by replacement, has smaller leaves, a geometric
  error that says what a tile actually leaves out, shared vertices without normals, and the county tree in external
  subtree tilesets: the same view transfers 2.8 MB. Nothing about identity, heights, elevation semantics (noData
  −9999, `drawn_base_m`) or the frames changed. The validator's facing check ignores roof triangles thinner than a
  millimetre (ear clipping emits one where a bridge to a hole runs along collinear vertices; after float32 rounding
  its sign is noise) — the edge rule still covers them.
