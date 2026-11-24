"""Builds the SYNTHETIC fixture data root, runs the M3 remediation path on it and then the full validator, writing
OUT/qa/ingest-bundle.json — used by the twin database tests (twin/tests/test_ingest_m3.py), which run in the twin
virtualenv without GDAL. Synthetic: never real-data evidence, and its approvals are SYNTHETIC test approvals.

    PYTHONPATH=dev python3 dev/m3qa/tests/make_bundle.py OUT_DIR [--approve all|none] [--break-extents]

  --approve all     every requested owner decision approved by a synthetic test file → every gate can be accepted
  --approve none    no approvals (the real project's state): limitation checks are NOT_VERIFIED
  --break-extents   the derived extents are replaced by a 2000-unit EPSG:6933 buffer (re-registered): extent gate FAILS
"""
import json
import sys
from pathlib import Path
from unittest import mock

from m3qa import __main__ as cli
from m3qa import approvals, derived, geo, hydrology, spec
from m3qa.tests import fixtures as F


def break_extents(droot: Path, data_root: Path) -> None:
    """Replace the derived extents by the acquisition stage's construction: the same core buffered by 2000 units in
    EPSG:6933 (equal-area, not equidistant) — then re-register, as a careless regeneration would."""
    from osgeo import ogr
    from m3qa import boundaries
    targets = boundaries.targets_only(data_root)
    cat = json.loads((droot / spec.DERIVED_CATCHMENTS).read_text())
    basins = {f["properties"]["hybas_id"]: ogr.CreateGeometryFromJson(json.dumps(f["geometry"])) for f in cat["features"]}
    p = droot / spec.DERIVED_EXTENTS
    doc = json.loads(p.read_text())
    for f in doc["features"]:
        c = f["properties"]["county"]
        core = geo.union([targets["geoboundaries"][c], targets["ocha"][c]] + [basins[i] for i in f["properties"]["basin_ids"]])
        f["geometry"] = geo.export_valid(geo.transformed(geo.to_equal_area(core).Buffer(2000), geo.WGS84, geo.EQUAL_AREA), 9)
    p.write_text(json.dumps(doc, sort_keys=True) + "\n")
    rec = derived.load(droot)["products"][spec.EXTENTS_PRODUCT]
    derived.register(droot, spec.EXTENTS_PRODUCT, [p], inputs=rec["inputs"], parameters=rec["parameters"],
                     description="BROKEN FOR TESTS: EPSG:6933 buffer", kind="vector")


def main(out: Path, approve: str, broken: bool) -> int:
    patches = []

    def monkey(obj, name, value):
        p = mock.patch.object(obj, name, value); p.start(); patches.append(p)
    F.patch_spec(monkey)
    info = F.build(out / "data", out / "work")
    monkey(spec, "CHIRPS_GRID", {**spec.CHIRPS_GRID, "size": info["chirps_size"]})
    monkey(hydrology, "RIVERS_MEMBER", "rivers.shp")
    r = F.remediate(out / "data", out / "derived")
    monkey(spec, "CHIRPS_GRID", {**spec.CHIRPS_GRID, "size": r["chirps_v2_size"]})
    if broken:
        break_extents(out / "derived", out / "data")
    ap = approvals.Approvals.load(F.approve_all(out / "approvals.json")) if approve == "all" else approvals.Approvals({"approvals": []})
    cli.run(out / "data", out / "work", out / "qa", derived_root=out / "derived", approvals=ap)
    for p in reversed(patches):
        p.stop()
    return 0 if (out / "qa" / "ingest-bundle.json").is_file() else 1


if __name__ == "__main__":
    args = sys.argv[1:]
    approve = args[args.index("--approve") + 1] if "--approve" in args else "all"
    sys.exit(main(Path(args[0]), approve, "--break-extents" in args))
