"""Builds a SYNTHETIC landslide run for the twin's ingestion tests (twin/tests/test_ingest_landslide.py): the real
dev/landslide pipeline on the synthetic fixture surface of three counties.

    PYTHONPATH=dev /usr/bin/python3 dev/landslide/tests/make_bundle.py OUT_DIR

Prints {"bundle": path, "run_dir": path}. Synthetic results are not real-data evidence and never accuracy."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from landslide import pipeline
from landslide.tests import fixtures as F


def main(out: Path) -> dict:
    fx = F.derived_root(out / "derived", counties=F.COUNTIES)
    res = pipeline.run(fx["root"], out / "landslide")
    return {"bundle": res["bundle"], "run_dir": res["directory"]}


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1]))))
