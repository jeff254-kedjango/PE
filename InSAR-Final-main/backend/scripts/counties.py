"""County-scale stack configuration for the M7 expansion (Nairobi, Mombasa, Nakuru).

The five 2 km areas of interest of scripts/aois.py stay exactly what they are — the demonstrated MVP
— and keep their registry, tracks, anchors and partitions. A county is NOT one of them renamed: it is
planned from its real boundary (scripts/frame_plan.py) and processed as

    county  →  STACKS   one per (flight direction, relative orbit) the frame plan found eligible:
                         `<county>_<DIRECTION>_<path>` — the naming the MintPy run directories of an
                         AOI already use (`<aoi>_<DIRECTION>_<path>`)
            →  TILES    a fixed grid over the county's bounding box; each tile is an AOI-shaped unit
                         (`<county>_tRR_CC`) the EXISTING chain can clip, invert, join and serve.
                         A tile is one partition of the analytical store (`aoi=<tile code>`), one raster
                         work directory, one bundle — the store's partitioning is unchanged, a county
                         only adds partitions. Tiles outside the county outline are skipped by the
                         orchestrator (scripts/county_pipeline.py), which reads the real boundary.

What is configuration here and what is not
  * STACKS below were taken from frame plan `FRAME_PLAN_ID` (real ASF catalogue metadata, retrieved
    2026-12-04). They record what the catalogue offers; nothing was ordered, downloaded or processed.
    The orchestrator reads stacks and footprints from the PLAN it is given, not from this table;
    tests/test_frame_plan.py checks that the two agree on a recorded excerpt.
  * TILE_SIDE_M and the tile attributes (anchor, footprint source) are PROVISIONAL engineering
    defaults so that the chain can be driven and dry-run. They are to be tuned on real data
    (footprint counts per tile, GACOS grid extents, reference points) — NOT RUN — DEFERRED BY OWNER.
  * A tile is never part of `aois.REGISTRY`: the synthetic seeder, the beat schedule and the served
    AOI list are unchanged. `aois.by_code` resolves a tile code only for the pipeline scripts.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Optional

# The plan the stacks below were read from (InSAR-Final-main/docs/COUNTY_FRAME_PLAN.md).
FRAME_PLAN_ID = "frame-plan-20261204-a0c3353b056b"
# Provisional tile side (module docstring). 5 km keeps a tile inside one HyP3 clip and is 2.5× the
# demonstrated 2 km AOIs; the right size depends on real footprint counts per tile.
TILE_SIDE_M = 5000.0
_M_PER_DEG_LAT = 111_320.0
TILE_CODE = re.compile(r"([a-z]+)_t([0-9]{2})_([0-9]{2})")


@dataclass(frozen=True)
class County:
    code: str                    # lower-case key used in stack and tile codes
    name: str                    # as the catalogue snapshot and the reports name it
    boundary_name: str           # shapeName of the county in the geoBoundaries ADM1 file (ADR-0012)
    iso: str                     # shapeISO of that feature
    # Bounding box of that boundary feature (KEN-ADM1-32016919), rounded OUTWARD to 0.001°:
    # the frame of the tile grid. The outline itself is read from the boundary file, never from here.
    bbox: tuple[float, float, float, float]
    phenomenon: str              # the scoring context a tile inherits (scripts/aois.Phenomenon)


NAIROBI = County("nairobi", "Nairobi", "Nairobi", "KE-30", (36.659, -1.445, 37.105, -1.160),
                 "informal_settlement_subsidence")
MOMBASA = County("mombasa", "Mombasa", "Mombasa", "KE-28", (39.566, -4.156, 39.764, -3.918),
                 "coastal_subsidence")
NAKURU = County("nakuru", "Nakuru", "Nakuru", "KE-31", (35.412, -1.156, 36.596, 0.235),
                "informal_settlement_subsidence")
COUNTIES: tuple[County, ...] = (NAIROBI, MOMBASA, NAKURU)


def by_code(code: str) -> County:
    for c in COUNTIES:
        if c.code == code:
            return c
    raise KeyError(f"unknown county: {code}")


def by_name(name: str) -> County:
    for c in COUNTIES:
        if c.name == name or c.code == str(name).lower():
            return c
    raise KeyError(f"unknown county: {name}")


def stack_id(county: str, flight_direction: str, relative_orbit: int) -> str:
    return f"{county}_{flight_direction.upper()}_{int(relative_orbit)}"


@dataclass(frozen=True)
class CountyStack:
    county: str
    flight_direction: str        # "ASCENDING" | "DESCENDING"
    relative_orbit: int
    # Along-track scenes one epoch needs to cover the stack's footprint, per the frame plan. More than
    # one means one HyP3 job per slice and epoch pair, and a mosaic for the tiles on the slice seam
    # (scripts/hyp3_pipeline.plan_slice_pairs, scripts/mosaic_slices.py — synthetic-verified only).
    scenes_per_epoch: int
    # Share of the county inside the stack's footprint (frame plan, rounded): below 1.0 the county
    # needs a second stack of the same direction — Nairobi ascending is 57 AND 130.
    county_fraction: float

    @property
    def stack_id(self) -> str:
        return stack_id(self.county, self.flight_direction, self.relative_orbit)

    @property
    def track(self) -> str:
        return f"{self.flight_direction}/{self.relative_orbit}"


# The `required` stacks of FRAME_PLAN_ID: per direction, the tracks that together see every ward
# whole on ≥ 24 epochs. Eligible tracks that add no ward (Mombasa ascending 57, Nakuru descending 79)
# are in the plan as `optional` and are not configured. Descending records start in April 2025: the
# catalogue holds no earlier descending acquisition over these counties in the queried window.
STACKS: tuple[CountyStack, ...] = (
    CountyStack("nairobi", "ASCENDING", 57, 1, 0.914),     # the track of the five demonstrated AOIs
    CountyStack("nairobi", "ASCENDING", 130, 1, 0.873),
    CountyStack("nairobi", "DESCENDING", 79, 1, 1.0),
    CountyStack("mombasa", "ASCENDING", 159, 1, 1.0),
    CountyStack("mombasa", "DESCENDING", 6, 1, 1.0),
    CountyStack("nakuru", "ASCENDING", 130, 2, 1.0),       # two scenes per epoch: ordered per slice
    CountyStack("nakuru", "DESCENDING", 152, 1, 1.0),
)


def stacks_of(county: str) -> list[CountyStack]:
    by_code(county)
    return [s for s in STACKS if s.county == county]


def stack_by_id(sid: str) -> CountyStack:
    for s in STACKS:
        if s.stack_id == sid:
            return s
    raise KeyError(f"unknown county stack: {sid}")


# ---- tiles ----------------------------------------------------------------------------------------

def _dlat(side_m: float = TILE_SIDE_M) -> float:
    return side_m / _M_PER_DEG_LAT


def _row_dlon(county: County, row: int, side_m: float = TILE_SIDE_M) -> float:
    """Longitude step of the tiles of one row. Every row is tiled at ITS OWN centre latitude, with the
    equirectangular formula of scripts/aois._square_bbox — so a tile's grid cell is exactly the
    `aois.bbox` of its AOI (what clip, join and the registry use), and rows neither overlap nor gap."""
    lat_c = county.bbox[1] + (row + 0.5) * _dlat(side_m)
    return side_m / (_M_PER_DEG_LAT * math.cos(math.radians(lat_c)))


def tile_rows(county: County, side_m: float = TILE_SIDE_M) -> int:
    return max(1, math.ceil((county.bbox[3] - county.bbox[1]) / _dlat(side_m) - 1e-9))


def tile_cols(county: County, row: int, side_m: float = TILE_SIDE_M) -> int:
    return max(1, math.ceil((county.bbox[2] - county.bbox[0]) / _row_dlon(county, row, side_m) - 1e-9))


def tile_code(county: str, row: int, col: int) -> str:
    return f"{county}_t{row:02d}_{col:02d}"


def tile_bbox(county: County, row: int, col: int, side_m: float = TILE_SIDE_M) -> tuple[float, float, float, float]:
    dlon, dlat = _row_dlon(county, row, side_m), _dlat(side_m)
    minlon, minlat = county.bbox[0] + col * dlon, county.bbox[1] + row * dlat
    return (minlon, minlat, minlon + dlon, minlat + dlat)


def parse_tile(code: str) -> Optional[tuple[County, int, int]]:
    """(county, row, col) of a tile code inside its county's grid — else None."""
    m = TILE_CODE.fullmatch(str(code))
    if m is None:
        return None
    try:
        county = by_code(m.group(1))
    except KeyError:
        return None
    row, col = int(m.group(2)), int(m.group(3))
    return (county, row, col) if row < tile_rows(county) and col < tile_cols(county, row) else None


def all_tiles(county: County) -> list[str]:
    """Every tile of the county's bounding-box grid, row by row (south to north, west to east)."""
    rows = tile_rows(county)
    if rows > 100 or max(tile_cols(county, r) for r in range(rows)) > 100:
        raise ValueError(f"{county.code}: the grid does not fit the tRR_CC tile code")
    return [tile_code(county.code, r, c) for r in range(rows) for c in range(tile_cols(county, r))]


def tile_aoi(code: str):
    """The AOI-shaped unit of one county tile (scripts/aois.AOI) — what the existing clip, MintPy,
    join and dataset-generation code is driven with. Raises KeyError for anything that is not a tile.

    Provisional attributes (module docstring): the reference is the tile centre with NO external
    anchor, so the join de-means to the tile's coherent-bulk median and velocities read as
    differential — the documented behaviour of the AOIs without a reachable anchor (South C,
    Kileleshwa, Kilimani). A real anchor per stack is a real-data decision."""
    from scripts import aois
    parsed = parse_tile(code)
    if parsed is None:
        raise KeyError(f"unknown AOI: {code}")
    county, row, col = parsed
    minlon, minlat, maxlon, maxlat = tile_bbox(county, row, col)
    stacks = stacks_of(county.code)
    both = {s.flight_direction for s in stacks} >= {"ASCENDING", "DESCENDING"}
    return aois.AOI(
        code=code, name=f"{county.name} county tile r{row:02d} c{col:02d}",
        center_lon=(minlon + maxlon) / 2.0, center_lat=(minlat + maxlat) / 2.0, side_m=TILE_SIDE_M,
        phenomenon=county.phenomenon, footprint_source="open_buildings", n_synthetic_buildings=0,
        narrative=(f"County-scale processing tile of {county.name} (M7 expansion; provisional {TILE_SIDE_M / 1000:.0f} km "
                   "grid). Velocities are anchored to an in-tile reference and read as differential."),
        reference_lon=(minlon + maxlon) / 2.0, reference_lat=(minlat + maxlat) / 2.0,
        reference_note="Provisional in-tile reference (tile centre): no external anchor is configured for county tiles.",
        external_anchor=False,
        processing_mode="decomposition" if both else "single_look",
        tracks=tuple((s.flight_direction, s.relative_orbit) for s in stacks),
    )
