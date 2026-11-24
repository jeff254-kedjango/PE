"""Builds the SYNTHETIC fixture data root and runs the full validator on it, writing OUT/ingest-bundle.json
— used by the twin database tests (twin/tests/test_ingest_m3.py), which run in the twin virtualenv without
GDAL. Synthetic: never real-data evidence.

    PYTHONPATH=dev python3 dev/m3qa/tests/make_bundle.py OUT_DIR [--extent-method geodesic|epsg6933]
"""
import sys
from pathlib import Path
from unittest import mock

from m3qa import __main__ as cli
from m3qa import hydrology, spec
from m3qa.tests import fixtures as F


def main(out: Path, method: str) -> int:
    patches = []

    def monkey(obj, name, value):
        p = mock.patch.object(obj, name, value); p.start(); patches.append(p)
    F.patch_spec(monkey)
    info = F.build(out / "data", out / "work", extent_method=method)
    monkey(spec, "CHIRPS_GRID", {**spec.CHIRPS_GRID, "size": info["chirps_size"]})
    monkey(hydrology, "RIVERS_MEMBER", "rivers.shp")
    cli.run(out / "data", out / "work", out / "qa")
    for p in reversed(patches):
        p.stop()
    return 0 if (out / "qa" / "ingest-bundle.json").is_file() else 1


if __name__ == "__main__":
    args = sys.argv[1:]
    method = args[args.index("--extent-method") + 1] if "--extent-method" in args else "geodesic"
    sys.exit(main(Path(args[0]), method))
