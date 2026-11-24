"""Builds the InSAR dataset generations the twin publication tests read — with the InSAR system's OWN
code, in the InSAR virtualenv (run by twin/tests/conftest.py; never imported by the twin suite):

    <insar venv>/bin/python twin/tests/insar_fixture_builder.py OUT_DIR

  OUT_DIR/synthetic   scripts/seed_synthetic.seed(huruma, mombasa) published → generation A, then the
                      flag-rebuild path re-seeds huruma → generation B (A stays on disk: history)
  OUT_DIR/measured    a generation whose huruma entry is a REAL join_insar.measured_entry over
                      FAKE, hashed MintPy inputs (tests/_dataset_helpers.make_measured_generation):
                      the shape a real Sentinel-1 join produces. It is a CONTRACT FIXTURE — its
                      values are the synthetic template's, it is not an observation, and nothing
                      derived from it may be reported as real-data verification.

Writes OUT_DIR/fixtures.json. Deterministic apart from generation ids and timestamps.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "InSAR-Final-main" / "backend"
sys.path.insert(0, str(BACKEND))


def main(out: Path) -> int:
    from scripts import datasets, seed_synthetic
    from tests import _dataset_helpers as H

    syn = out / "synthetic"
    syn.mkdir(parents=True)
    gen_a = seed_synthetic.seed(["huruma", "mombasa"], publish=True, data_dir=syn)
    gen_b = seed_synthetic.seed(["huruma"], publish=True, data_dir=syn)        # mombasa carried over
    meas = out / "measured"
    meas.mkdir()
    gen_m = H.make_measured_generation(meas, gen_a / "parquet", out / "fake-mintpy", code="huruma",
                                       activate=True)
    doc = {"synthetic_dir": str(syn), "generation_a": gen_a.name, "generation_b": gen_b.name,
           "measured_dir": str(meas), "generation_m": gen_m.name,
           "generator_version": seed_synthetic.generator_version(),
           "counts": {g.name: {c: e["counts"] for c, e in datasets.load_manifest(g)["aois"].items()}
                      for g in (gen_a, gen_b, gen_m)}}
    (out / "fixtures.json").write_text(json.dumps(doc, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
