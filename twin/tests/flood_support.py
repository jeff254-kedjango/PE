"""Test support of the M8 flood layers: a SYNTHETIC flood run built by the real dev/flood pipeline (system Python with
GDAL, like the synthetic M3 bundle) on hand-made terrain of the three counties and a synthetic TAMSAT bundle, and
helpers that change a copy of its bundle and sign it again. Synthetic results are not real-data evidence and are not
validation of any flood product."""
from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import text

from PE.twin import ingest_flood as F
from PE.twin import ingest_m3

from .conftest import REPO, m3_python, require_or_skip

TAMSAT = "flood_rainfall_upstream_volume_tamsat_v3_1"
IMERG = "flood_rainfall_upstream_volume_imerg_v07b"


@pytest.fixture(scope="session")
def flood_run(tmp_path_factory) -> dict:
    """{"bundle": the pe-flood-bundle/1 document, "run_dir": Path} of a synthetic three-county run."""
    py = m3_python()
    if py is None:
        require_or_skip("no Python with GDAL bindings (TWIN_M3_PYTHON) to build the synthetic flood run")
    out = tmp_path_factory.mktemp("flood-run")
    r = subprocess.run([str(py), str(REPO / "dev/flood/tests/make_bundle.py"), str(out)], cwd=str(REPO),
                       env={**os.environ, "PYTHONPATH": str(REPO / "dev")}, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        pytest.fail(f"synthetic flood run not built:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    res = json.loads(r.stdout.strip().splitlines()[-1])
    return {"bundle": json.loads(Path(res["bundle"]).read_text(encoding="utf-8")), "run_dir": Path(res["run_dir"])}


def sign(doc: dict) -> dict:
    doc["bundle_sha256"] = F.body_sha256(doc)
    return doc


def changed(bundle: dict, change) -> dict:
    """A signed copy of the bundle after `change(doc)`."""
    doc = copy.deepcopy(bundle)
    change(doc)
    return sign(doc)


def q(db, sql, **kw):
    with db.superuser().connect() as c:
        return c.execute(text(sql), kw).all()


def ingest_m3_units(db, m3_bundle, **kw) -> None:
    """The administrative units and boundaries of the counties (the synthetic M3 bundle): a flood bundle never
    creates geography."""
    eng = db.worker()
    try:
        ingest_m3.ingest(eng, copy.deepcopy(m3_bundle), **kw)
    finally:
        eng.dispose()


def ingest(db, doc, **kw):
    eng = db.worker()
    try:
        return F.ingest(eng, doc, **kw)
    finally:
        eng.dispose()


def measured(doc: dict, layer: str, iso: str, csi: float, evidence_class: str = "independent_real") -> None:
    """Marks one product as validated by a measured CSI (the fields a real validation record would supply)."""
    for p in doc["products"]:
        if p["layer"] == layer and p["county_iso"] == iso:
            p["validation"] = {"status": "MEASURED", "evidence_class": evidence_class, "csi": csi,
                               "method": p["validation"]["method"], "evidence_ref": "validation record (test)"}
            p["coverage_state"] = "validated_with_limitations" if csi >= 0.5 and evidence_class == "independent_real" \
                else "processed_awaiting_qc"
