"""Test support of the M9 landslide layers: a SYNTHETIC landslide run built by the real dev/landslide pipeline (system
Python with GDAL, like the synthetic M3 bundle) on a hand-made surface for the three counties, and helpers that change a
copy of its bundle and sign it again. Synthetic results are a test of the software: they are not real-data evidence,
never accuracy and never validation of any landslide product."""
from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import text

from PE.twin import ingest_landslide as L
from PE.twin import ingest_m3

from .conftest import REPO, m3_python, require_or_skip

INDEX = "landslide_screening_index"
RELIEF = "landslide_factor_local_relief"


@pytest.fixture(scope="session")
def landslide_run(tmp_path_factory) -> dict:
    """{"bundle": the pe-landslide-bundle/1 document, "run_dir": Path} of a synthetic three-county run."""
    py = m3_python()
    if py is None:
        require_or_skip("no Python with GDAL bindings (TWIN_M3_PYTHON) to build the synthetic landslide run")
    out = tmp_path_factory.mktemp("landslide-run")
    r = subprocess.run([str(py), str(REPO / "dev/landslide/tests/make_bundle.py"), str(out)], cwd=str(REPO),
                       env={**os.environ, "PYTHONPATH": str(REPO / "dev")}, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        pytest.fail(f"synthetic landslide run not built:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    res = json.loads(r.stdout.strip().splitlines()[-1])
    return {"bundle": json.loads(Path(res["bundle"]).read_text(encoding="utf-8")), "run_dir": Path(res["run_dir"])}


def sign(doc: dict) -> dict:
    """Recomputes the bundle's integrity hash — what anyone can do: the hash shows a bundle was not altered, not who
    wrote it or whether what it says is true."""
    doc["bundle_sha256"] = L.body_sha256(doc)
    return doc


def changed(bundle: dict, change) -> dict:
    """A signed copy of the bundle after `change(doc)`."""
    doc = copy.deepcopy(bundle)
    change(doc)
    return sign(doc)


def product(doc: dict, layer: str = INDEX, iso: str = "KE-31") -> dict:
    return next(p for p in doc["products"] if p["layer"] == layer and p["county_iso"] == iso)


def q(db, sql, **kw):
    with db.superuser().connect() as c:
        return c.execute(text(sql), kw).all()


def ingest_m3_units(db, m3_bundle, **kw) -> None:
    """The administrative units and boundaries of the counties (the synthetic M3 bundle): a landslide bundle never
    creates geography."""
    eng = db.worker()
    try:
        ingest_m3.ingest(eng, copy.deepcopy(m3_bundle), **kw)
    finally:
        eng.dispose()


def ingest(db, doc, **kw):
    eng = db.worker()
    try:
        return L.ingest(eng, doc, **kw)
    finally:
        eng.dispose()
