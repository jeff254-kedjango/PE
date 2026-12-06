"""Builds a SYNTHETIC flood run for the twin's ingestion tests (twin/tests/test_ingest_flood.py): the real dev/flood
pipeline on the synthetic fixture terrain of three counties and a synthetic TAMSAT bundle.

    PYTHONPATH=dev /usr/bin/python3 dev/flood/tests/make_bundle.py OUT_DIR

Prints {"bundle": path, "run_dir": path}. Synthetic results are not real-data evidence."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from flood import pipeline
from flood.tests import fixtures as F


def main(out: Path) -> dict:
    fx = F.derived_root(out / "derived", counties=(("Nairobi", "KE-30"), ("Mombasa", "KE-28"), ("Nakuru", "KE-31")))
    rb = F.rainfall_bundle(out / "rain")
    res = pipeline.run(fx["root"], out / "flood", rainfall_bundle=rb, rainfall_root=out / "rain")
    return {"bundle": res["bundle"], "run_dir": res["directory"]}


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1]))))
