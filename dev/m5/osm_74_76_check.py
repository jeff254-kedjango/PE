"""M5.1c — OSM multipolygon relations 74 and 76 of the inventory fixture at the 1e-7° and the 1e-4° coordinate grid,
measured INDEPENDENTLY of the production code.

    /usr/bin/python3 dev/m5/osm_74_76_check.py --out EVIDENCE_DIR          # system Python: needs the GDAL/OGR bindings

Relation 74: an outer 40 m square with two 10 m holes that touch at ONE vertex. Relation 76: an outer 40 m square with
a 20 m hole and an island (a square on its corner, diagonals 8 m) whose lowest vertex lies on the hole's edge. Both
are valid multipolygons whose rings only touch. The M4 pipeline (twin/inventory, DuckDB spatial) builds them at its
default grid and refuses them on a coarse grid, where the normalisation changes their topology; its tests assert that
(twin/tests/test_inventory.py: …rings_only_touch_are_built_at_the_default_grid…, …normalisation_that_changes_polygons_
or_holes_is_excluded_with_evidence).

This script does not import or call that pipeline. It takes only the fixture's ring coordinates
(twin/tests/inventory_fixture.py — test data, not production code), snaps every vertex to the grid by rounding, and
assembles the polygons with OGR (outer rings minus inner rings, parts unioned). It reports, per relation and grid:
polygons, holes, validity and area, and whether they equal what the pipeline is expected to record.

HISTORY: the script that produced the Stage I evidence of 2026-11-28 (.ci-work/m5-1c/scripts/osm_74_76_investigation.py)
lived in an ignored directory and no longer exists; neither does the acceptance contract that defined gates A1 and A2.
This is a reconstruction of the documented check (m5-1c-verification.md §1), not that script: its PASS says the
measurement agrees with the documented outcome — it cannot say that the contract's wording of A1 / A2 is met.

Exit status 0: every measured outcome equals the expected one.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

from osgeo import gdal, ogr

ogr.UseExceptions()
REPO = Path(__file__).resolve().parents[2]
GRIDS = (1e-7, 1e-4)
# (polygons, holes) the pipeline is expected to end with, per grid — from the tracked tests named above
EXPECTED = {74: {1e-7: (1, 2), 1e-4: (1, 1)}, 76: {1e-7: (2, 1), 1e-4: (1, 1)}}
COUNTY, Y = "nairobi", 1500


def fixture():
    spec = importlib.util.spec_from_file_location("_inventory_fixture", REPO / "twin" / "tests" / "inventory_fixture.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rings(F) -> dict:
    sq = lambda x, y, w: F.rect(COUNTY, x, Y + y, w, w)      # noqa: E731
    return {74: [("outer", sq(1400, 0, 40)), ("inner", sq(1405, 5, 10)), ("inner", sq(1415, 15, 10))],
            76: [("outer", sq(1500, 0, 40)), ("inner", sq(1510, 10, 20)), ("outer", F.diamond(COUNTY, 1520, Y + 10, 4))]}


def snap(ring, grid: float):
    out = []
    for x, y in ring:
        p = (round(round(x / grid) * grid, 12), round(round(y / grid) * grid, 12))
        if not out or out[-1] != p:
            out.append(p)
    if out[0] != out[-1]:
        out.append(out[0])
    return out


def polygon(ring):
    if len(ring) < 4:
        return None                                              # collapsed to a point or a line on this grid
    r = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ring:
        r.AddPoint_2D(x, y)
    p = ogr.Geometry(ogr.wkbPolygon)
    p.AddGeometry(r)
    return p if p.GetArea() > 0 else None


def assemble(members, grid: float):
    """Outer rings minus the union of inner rings; an outer ring lying inside a hole is an island (added back)."""
    outers = [polygon(snap(r, grid)) for role, r in members if role == "outer"]
    inners = [polygon(snap(r, grid)) for role, r in members if role == "inner"]
    outers, inners = [g for g in outers if g is not None], [g for g in inners if g is not None]
    shell = max(outers, key=lambda g: g.GetArea())
    islands = [g for g in outers if g is not shell]
    geom = shell
    for h in inners:
        geom = geom.Difference(h)
    for i in islands:
        geom = geom.Union(i)
    return geom, {"outer_rings_left": len(outers), "inner_rings_left": len(inners)}


def describe(geom) -> dict:
    parts = [geom.GetGeometryRef(i) for i in range(geom.GetGeometryCount())] if geom.GetGeometryType() == ogr.wkbMultiPolygon else [geom]
    return {"type": geom.GetGeometryName(), "polygons": len(parts), "holes": sum(p.GetGeometryCount() - 1 for p in parts),
            "valid": bool(geom.IsValid()), "empty": bool(geom.IsEmpty())}


def area_m2(geom, F) -> float:
    return geom.GetArea() * F.M_PER_DEG_LON * F.M_PER_DEG_LAT       # the fixture's own planar metres (it sits at the equator)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    F = fixture()
    members = rings(F)
    doc = {"what": "OSM relations 74 and 76 of the inventory fixture at two coordinate grids, measured without the production "
                   "pipeline (vertex rounding + OGR polygon assembly)",
           "reconstruction": "the Stage I script and the acceptance contract are not available; see the module docstring",
           "gdal": gdal.__version__, "geos": "through OGR", "grids_deg": list(GRIDS), "relations": {}}
    ok = True
    for rid, mem in members.items():
        doc["relations"][rid] = {}
        reference = None
        for grid in GRIDS:
            geom, left = assemble(mem, grid)
            d = describe(geom)
            d.update(left)
            d["area_m2"] = round(area_m2(geom, F), 3)
            if reference is None:
                reference = d["area_m2"]
            d["area_change_m2_against_1e-7"] = round(d["area_m2"] - reference, 3)
            d["expected_polygons_holes"] = list(EXPECTED[rid][grid])
            d["agrees"] = (d["polygons"], d["holes"]) == EXPECTED[rid][grid] and d["valid"] and not d["empty"]
            d["topology_changed_against_1e-7"] = (d["polygons"], d["holes"]) != EXPECTED[rid][GRIDS[0]]
            ok &= d["agrees"]
            doc["relations"][rid][f"{grid:g}"] = d
    fx_area = {rid: F.R2_OSM_EXPECTED[rid][1][2] for rid in members}
    doc["fixture_expected_area_m2"] = fx_area
    for rid in members:
        fine = doc["relations"][rid]["1e-07"]
        fine["area_within_1pct_of_fixture"] = abs(fine["area_m2"] - fx_area[rid]) <= 0.01 * fx_area[rid]
        ok &= fine["area_within_1pct_of_fixture"]
    doc["status"] = "PASS" if ok else "FAIL"
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "osm-74-76-independent-check.json").write_text(json.dumps(doc, indent=1) + "\n")
    print(json.dumps(doc, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
