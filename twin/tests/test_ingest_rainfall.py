"""Rainfall integration into the twin database (twin/ingest_rainfall.py, migration 0011), on throwaway clusters,
with SYNTHETIC bundles written here in the exact format dev/rainfall produces (pe-rainfall-bundle/1). Synthetic
bundles are not real-data evidence; the real TAMSAT bundle is ingested separately (dev/rainfall/README.md)."""
from __future__ import annotations

import copy
import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from PE.ops.db import privileges as P
from PE.twin import ingest_rainfall as R
from PE.twin import schema_check

TAMSAT, IMERG = "rainfall_tamsat_v3_1_monthly", "rainfall_imerg_v07b_monthly"


def _q(db, sql, **kw):
    with db.superuser().connect() as c:
        return c.execute(text(sql), kw).all()


def _ingest(db, doc, **kw):
    eng = db.worker()
    try:
        return R.ingest(eng, doc, **kw)
    finally:
        eng.dispose()


def _verify(db):
    eng = db.api()
    try:
        return R.verify(eng)
    finally:
        eng.dispose()


def _sign(doc):
    doc["bundle_sha256"] = R.body_sha256(doc)
    return doc


def _layer(name, source, units, gate="PASS", provider="tamsat"):
    return {"provider": provider, "source_id": source, "dataset": name.replace("rainfall_", ""), "product": "p",
            "version": "v", "units": units, "quantity": "q", "nodata": -9999.0, "resolution_deg": 0.0375,
            "resolution_m": 4174.5, "range": ["2020-01", "2020-02"], "gate": gate, "evidence_class": "satellite-derived estimate",
            "validation": {"status": gate, "checks": [{"id": f"{provider}.values", "status": gate}]},
            "limitations": ["SYNTHETIC test bundle"], "inputs": [f"source/{provider}/a", f"source/{provider}/b"]}


def bundle(gates=("PASS", "PASS")):
    files, assets = {}, []
    layers = {TAMSAT: _layer(TAMSAT, "rain.tamsat_v3_1", "mm", gates[0], "tamsat"),
              IMERG: _layer(IMERG, "rain.gpm_imerg_v07b", "mm/hr", gates[1], "imerg")}
    for name, lay in layers.items():
        for i, (src, month) in enumerate(zip(lay["inputs"], ("2020-01", "2020-02"))):
            tag = "1" if lay["provider"] == "tamsat" else "2"
            sha_src, sha_crop = f"{i}{tag}".ljust(64, "a"), f"{i}{tag}".ljust(64, "b")
            files[src] = {"sha256": sha_src, "bytes": 100}
            crop = f"processed/{lay['dataset']}/{lay['provider']}.{month}.tif"
            files[crop] = {"sha256": sha_crop, "bytes": 50}
            if lay["gate"] == "PASS":
                assets.append({"layer": name, "dataset": lay["dataset"], "area": R.STORAGE_AREA, "path": crop,
                               "sha256": sha_crop, "bytes": 50, "crs": "EPSG:4326", "bbox_wgs84": [35.15, -4.3, 39.8, 0.5],
                               "period": [f"{month}-01", "2020-02-01" if month == "2020-01" else "2020-03-01"],
                               "attributes": {"units": lay["units"], "month": month, "provider": lay["provider"]}})
    return _sign({"format": R.BUNDLE_FORMAT, "tool": "dev/rainfall test", "layers": layers, "files": files,
                  "raster_assets": assets, "rule": "never merged"})


def test_migration_0011_registers_two_separate_sources_and_the_rainfall_area(twin):
    with twin.superuser().connect() as c:
        assert schema_check.findings(c, twin.model) == []
        assert P.audit(c, twin.model) == []
        rows = {r[0]: r[1:] for r in c.execute(text(
            "SELECT source_id, origin_class::text, licence_verified, internal_use, distribution_clearance, legal_review "
            "FROM data_source WHERE source_id LIKE 'rain.%' ORDER BY 1")).all()}
        chirps = c.execute(text("SELECT count(*) FROM data_source WHERE source_id = 'm3.chirps_v3_mirror'")).scalar()
    assert rows == {"rain.gpm_imerg_v07b": ("external_reference", False, "authorized_internal_engineering",
                                            "pending_legal_review", "pending"),
                    "rain.tamsat_v3_1": ("external_reference", True, "authorized_internal_engineering",
                                         "pending_legal_review", "pending")}
    assert chirps == 1                                    # the M3 CHIRPS record is kept (history), not removed


def test_a_passing_bundle_registers_each_provider_as_its_own_layer(twin):
    out = _ingest(twin, bundle())
    assert out["registered"] and out["raster_assets"] == 4 and out["layers"] == {TAMSAT: "PASS", IMERG: "PASS"}
    rows = _q(twin, """SELECT a.layer, p.source_id, a.attributes ->> 'units', count(*), p.review_state,
                              p.origin_class::text, a.storage_area
                         FROM raster_asset a JOIN provenance p USING (provenance_uid) GROUP BY 1, 2, 3, 5, 6, 7 ORDER BY 1""")
    assert rows == [(IMERG, "rain.gpm_imerg_v07b", "mm/hr", 2, "auto_checked", "external_reference", R.STORAGE_AREA),
                    (TAMSAT, "rain.tamsat_v3_1", "mm", 2, "auto_checked", "external_reference", R.STORAGE_AREA)]
    assert _verify(twin) == {k: 0 for k in R.VERIFY}
    assert _q(twin, "SELECT count(*) FROM processing_input WHERE run_uid IN (SELECT run_uid FROM provenance "
                    "WHERE scope LIKE 'rainfall:%')")[0][0] == 8


def test_a_failing_provider_keeps_provenance_and_registers_no_asset(twin):
    out = _ingest(twin, bundle(gates=("PASS", "FAIL")))
    assert out["raster_assets"] == 2
    prov = dict(_q(twin, "SELECT layer, review_state FROM provenance WHERE scope LIKE 'rainfall:%'"))
    assert prov == {TAMSAT: "auto_checked", IMERG: "unreviewed"}
    assert _q(twin, f"SELECT count(*) FROM raster_asset WHERE layer = '{IMERG}'")[0][0] == 0
    lim = _q(twin, f"SELECT limitations FROM provenance WHERE layer = '{IMERG}'")[0][0]
    assert any("validation FAIL" in x for x in lim)


def test_reingest_is_a_no_op_and_ingestion_is_atomic(twin):
    doc = bundle()
    _ingest(twin, doc)
    n = _q(twin, "SELECT count(*) FROM raster_asset")[0][0]
    assert _ingest(twin, doc)["registered"] is False
    assert _q(twin, "SELECT count(*) FROM raster_asset")[0][0] == n
    broken = copy.deepcopy(doc)
    broken["raster_assets"][-1]["bbox_wgs84"] = [1, 1, 1, 1]          # an empty footprint fails a CHECK at the end
    with pytest.raises(DBAPIError):
        _ingest(twin, _sign(broken))
    assert _q(twin, "SELECT count(*) FROM dataset_generation WHERE source_system = 'rainfall'")[0][0] == 1


def test_tampered_mixed_or_foreign_bundles_are_refused(tmp_path):
    doc = bundle()
    p = tmp_path / "b.json"
    for mutate, why in ((lambda d: d["layers"][TAMSAT].update(units="mm/hr"), "declares unit"),
                        (lambda d: d["layers"][IMERG].update(source_id="rain.tamsat_v3_1"), "not a supported rainfall layer"),
                        (lambda d: d["raster_assets"][0]["attributes"].update(units="mm/hr"), "storage area or unit"),
                        (lambda d: d["layers"].update(chirps={"source_id": "m3.chirps_v3_mirror"}), "not a supported")):
        bad = copy.deepcopy(doc)
        mutate(bad)
        p.write_text(json.dumps(_sign(bad)))
        with pytest.raises(R.Refused, match=why):
            R.load_bundle(p)
    edited = copy.deepcopy(doc)
    edited["raster_assets"][0]["bytes"] = 51                        # edited after signing
    p.write_text(json.dumps(edited))
    with pytest.raises(R.Refused, match="SHA-256"):
        R.load_bundle(p)
    p.write_text(json.dumps(doc))
    with pytest.raises(R.Refused, match="missing or not the file"):
        R.load_bundle(p, data_root=tmp_path)                        # re-hash: the files are not there


def test_records_are_append_only_and_the_api_role_cannot_ingest(twin):
    _ingest(twin, bundle())
    for sql in ("UPDATE raster_asset SET bytes = 1", "DELETE FROM raster_asset",
                "INSERT INTO data_source (source_id, name, origin_class, provider, catalogue_ref, licence, permitted_use) "
                "VALUES ('rain.other', 'x', 'external_reference', 'x', 'x', 'x', 'x')"):
        with twin.worker().connect() as c, pytest.raises(DBAPIError, match="permission denied"):
            c.execute(text(sql))
    eng = twin.api()
    with pytest.raises(DBAPIError, match="permission denied"):
        R.ingest(eng, bundle(gates=("PASS", "FAIL")))
    eng.dispose()


def test_the_other_storage_areas_still_hold_and_an_unknown_one_is_refused(twin):
    _ingest(twin, bundle())
    copy_as = ("INSERT INTO raster_asset (generation_uid, layer, dataset, storage_area, rel_path, sha256, bytes, crs, "
               "footprint, period, attributes, provenance_uid) SELECT generation_uid, layer, dataset, :area, rel_path || '.x', "
               "sha256, bytes, crs, footprint, period, attributes, provenance_uid FROM raster_asset LIMIT 1")
    for area in ("PE_M3_DATA_ROOT", "PE_M3_DERIVED_ROOT", "PE_RAINFALL_DATA_ROOT"):      # the CHECK admits all three
        with twin.superuser().begin() as c:
            c.execute(text(copy_as), {"area": area})
    with twin.superuser().connect() as c, pytest.raises(DBAPIError, match="raster_asset_storage_area_check"):
        c.execute(text(copy_as), {"area": "ELSEWHERE"})                                  # (rows are append-only: no UPDATE)


def test_migration_0011_is_forward_only_and_earlier_migrations_are_untouched():
    import hashlib
    import re
    import subprocess
    from pathlib import Path
    repo = Path(__file__).resolve().parents[2]
    mig = repo / "twin" / "migrations"
    for name in sorted(p.name for p in mig.glob("00*.sql") if p.name < "0011"):
        committed = subprocess.run(["git", "-C", str(repo), "show", f"73e9999:twin/migrations/{name}"],
                                   capture_output=True, check=True).stdout
        assert hashlib.sha256(committed).hexdigest() == hashlib.sha256((mig / name).read_bytes()).hexdigest(), name
    sql = re.sub(r"--[^\n]*", "", (mig / "0011_rainfall_providers.sql").read_text()).upper()
    for destructive in ("DROP TABLE", "DROP COLUMN", "DROP INDEX", "DROP TRIGGER", "DROP FUNCTION", "DROP VIEW",
                        "TRUNCATE ", "DELETE FROM", "UPDATE ", "DISABLE TRIGGER", "GRANT ", "SECURITY DEFINER"):
        assert destructive not in sql, destructive
    # the one DROP is the storage-area CHECK, re-created at once as a superset of the old one
    assert sql.count("DROP CONSTRAINT") == 1 and "'PE_M3_DATA_ROOT', 'PE_M3_DERIVED_ROOT', 'PE_RAINFALL_DATA_ROOT'" in sql
