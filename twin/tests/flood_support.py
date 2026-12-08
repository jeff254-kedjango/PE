"""Test support of the M8 flood layers: a SYNTHETIC flood run built by the real dev/flood pipeline (system Python with
GDAL, like the synthetic M3 bundle) on hand-made terrain of the three counties and a synthetic TAMSAT bundle, and
helpers that change a copy of its bundle and sign it again. Synthetic results are not real-data evidence and are not
validation of any flood product."""
from __future__ import annotations

import copy
import hashlib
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
    """DECLARES one product validated by a measured CSI — what the rule before the M8 closure believed. Under the rule
    now it is a self-assertion (a bundle cannot carry its own validation): a bundle changed like this is REFUSED."""
    for p in doc["products"]:
        if p["layer"] == layer and p["county_iso"] == iso:
            p["validation"] = {"status": "MEASURED", "evidence_class": evidence_class, "csi": csi,
                               "method": p["validation"]["method"], "evidence_ref": "validation record (test)"}
            p["coverage_state"] = "validated_with_limitations" if csi >= 0.5 and evidence_class == "independent_real" \
                else "processed_awaiting_qc"


# ---- M8 closure: validation records and TEST-ONLY approvals ----------------------------------------------------------

TWI = "flood_terrain_twi"


@pytest.fixture(scope="session")
def flood_validation(flood_run, tmp_path_factory) -> dict:
    """TEST FIXTURES: {"records": {name: pe-flood-validation/2 record}, "approvals": {...}, "rule_value", …} made by the
    real dev/flood harness (dev/flood/tests/make_validation.py) for the synthetic run. The "observations" and the
    "approvals" behind the formal records are invented test stand-ins — not evidence, not Owner decisions."""
    py = m3_python()
    if py is None:
        require_or_skip("no Python with GDAL bindings (TWIN_M3_PYTHON) to build the synthetic validation records")
    out = tmp_path_factory.mktemp("flood-validation")
    r = subprocess.run([str(py), str(REPO / "dev/flood/tests/make_validation.py"), str(flood_run["run_dir"]), str(out)],
                       cwd=str(REPO), env={**os.environ, "PYTHONPATH": str(REPO / "dev")}, capture_output=True, text=True,
                       timeout=600)
    if r.returncode != 0:
        pytest.fail(f"synthetic validation records not built:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def rehash(record: dict, change=None) -> dict:
    """A copy of a validation record after `change(rec)`, with its integrity hash computed again — what anyone can do:
    the hash proves a record was not altered, not who wrote it."""
    from PE.twin import flood_contract as C
    rec = copy.deepcopy(record)
    if change:
        change(rec)
    rec["record_sha256"] = hashlib.sha256(C.validation_record_text(rec).encode("utf-8")).hexdigest()
    return rec


def register(db, record: dict, *, owner_path: bool = False, **kw):
    """Registers a validation record: with the runtime credential (twin_worker), or through the owner path (the
    migration credential, as an operator would)."""
    eng = db.migration_engine() if owner_path else db.worker()
    try:
        return F.register_validation(eng, record, **kw)
    finally:
        eng.dispose()


_TEST_APPROVAL = """
    INSERT INTO flood_validation_approval (action, kind, metric, threshold, rule_layer, rule_op, rule_value, approved_by,
                                           decision_reference, decided_on)
    VALUES ('approve', :kind, :metric, :threshold, :layer, :op, :value,
            'TEST FIXTURE: stands in for the Project Owner (not a decision)', 'TEST-ONLY', DATE '2020-01-01')
    RETURNING approval_uid::text"""


def add_test_only_approvals(db, flood_validation, *, threshold=True, rule=True) -> dict:
    """TEST FIXTURE: writes TEST-ONLY approval rows into the registry of a DISPOSABLE test database, with the migration
    credential (the only path that can) — the threshold and the rule the fixture records were scored under. They stand
    in for decisions the Project Owner has NOT taken; no approval ships in any migration or file."""
    a, out = flood_validation["approvals"], {}
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            if threshold:
                out["threshold"] = c.execute(text(_TEST_APPROVAL), {"kind": "csi_threshold", "metric": "csi", "layer": None, "op": None,
                                                                  "threshold": a["threshold"]["threshold"], "value": None}).scalar()
            if rule:
                out["rule"] = c.execute(text(_TEST_APPROVAL), {"kind": "binary_extent_rule", "metric": None, "threshold": None,
                                                             "layer": a["rule"]["layer"], "op": a["rule"]["op"],
                                                             "value": a["rule"]["value"]}).scalar()
    finally:
        eng.dispose()
    return out


def withdraw_approval(db, approval_uid: str, kind: str) -> None:
    eng = db.migration_engine()
    try:
        with eng.begin() as c:
            c.execute(text("INSERT INTO flood_validation_approval (action, kind, withdraws, approved_by, decision_reference, decided_on) "
                           "VALUES ('withdraw', :k, CAST(:u AS uuid), 'TEST FIXTURE (not a decision)', 'TEST-ONLY', DATE '2020-01-02')"),
                      {"k": kind, "u": approval_uid})
    finally:
        eng.dispose()
