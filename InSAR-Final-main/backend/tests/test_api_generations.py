"""The API serves exactly one validated dataset generation, says which, and notices when it is
stale (app/main.py _load_dataset, /health/dataset, bundle header `dataset`)."""
from __future__ import annotations

import importlib
import json
import struct

import pytest

from scripts import datasets

from ._dataset_helpers import TEMPLATE_AOIS, make_generation, make_measured_generation, template  # noqa: F401


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    for var in ("INSAR_ENV", "INSAR_JWT_PUBLIC_KEY", "INSAR_JWT_PUBLIC_KEY_PATH", "REDIS_URL"):
        monkeypatch.delenv(var, raising=False)
    return d


def _client():
    from fastapi.testclient import TestClient
    from app import config, main
    if hasattr(config, "_cache_clear"):
        config._cache_clear()
    importlib.reload(config)
    importlib.reload(main)
    return TestClient(main.app), main


def _header(payload: bytes) -> dict:
    (n,) = struct.unpack("<I", payload[:4])
    return json.loads(payload[4:4 + n])


def test_29_to_31_startup_loads_one_consistent_generation(data, template, tmp_path):
    gen = make_measured_generation(data, template, tmp_path, activate=True)
    client, main = _client()
    with client:
        h = client.get("/health/dataset")
        assert h.status_code == 200
        s = h.json()
        assert s["loaded_generation_id"] == s["database_generation_id"] == s["manifest_generation_id"] \
            == s["cache_generation_id"] == s["active_generation_id"] == gen.name
        assert s["manifest_valid"] and s["data_ready"] and s["serving_active_generation"]
        assert not s["restart_required"] and s["provenance"] == {"huruma": "insar", "mombasa": "synthetic"}
        assert client.get("/health").json()["dataset"]["loaded_generation_id"] == gen.name
        manifest = datasets.load_manifest(gen)
        for code in TEMPLATE_AOIS:
            r = client.get(f"/aoi/{code}/bundle")
            assert r.status_code == 200 and r.headers["x-dataset-generation"] == gen.name
            hdr = _header(r.content)
            assert hdr["dataset"]["generation_id"] == gen.name                       # test 30
            assert hdr["data_provenance"] == manifest["aois"][code]["status"]
            assert hdr["dataset"]["layers"] == {n: l["classification"]
                                                for n, l in manifest["aois"][code]["layers"].items()}
            assert hdr["n_buildings"] == manifest["aois"][code]["counts"]["buildings"]
        assert _header(client.get("/aoi/huruma/bundle").content)["dataset"]["layers"]["horizontal_drift"] == "unavailable"


def test_32_and_33_a_stale_process_says_so_and_a_restart_serves_the_new_generation(data, template, tmp_path):
    old = make_generation(data, template, activate=True)
    client, _ = _client()
    with client:
        etag_old = client.get("/aoi/huruma/bundle").headers["etag"]
        new = make_measured_generation(data, template, tmp_path, activate=True)     # published meanwhile
        s = client.get("/health/dataset").json()
        assert s["loaded_generation_id"] == old.name and s["active_generation_id"] == new.name
        assert s["restart_required"] and not s["serving_active_generation"]
        assert s["provenance"]["huruma"] == "synthetic"                             # what it serves
        r = client.get("/aoi/huruma/bundle")
        assert r.headers["x-dataset-generation"] == old.name
        assert _header(r.content)["data_provenance"] == "synthetic"                 # never the new claim
    client, _ = _client()                                                          # the restart
    with client:
        s = client.get("/health/dataset").json()
        assert s["loaded_generation_id"] == new.name and not s["restart_required"]
        for code in TEMPLATE_AOIS:
            assert _header(client.get(f"/aoi/{code}/bundle").content)["dataset"]["generation_id"] == new.name
        r = client.get("/aoi/huruma/bundle")
        assert _header(r.content)["data_provenance"] == "insar" and r.headers["etag"] != etag_old


def test_an_invalid_active_generation_is_refused_at_startup(data, template):
    gen = make_generation(data, template, activate=True)
    f = gen / "parquet" / "env_index" / "aoi=mombasa" / "data.parquet"
    f.chmod(0o644)
    f.write_bytes(f.read_bytes() + b"tamper")
    client, _ = _client()
    with pytest.raises(RuntimeError, match="failed validation; refusing to serve it"):
        with client:
            pass


def test_no_generation_in_production_is_refused_and_unversioned_data_is_never_ready(data, template, monkeypatch, tmp_path):
    import duckdb
    legacy = data / "demo.duckdb"
    duckdb.connect(str(legacy)).close()
    monkeypatch.setenv("INSAR_ENV", "production")
    monkeypatch.setenv("INSAR_JWT_PUBLIC_KEY", "x")
    monkeypatch.setenv("INSAR_SESSION_AUTHORITY", "disabled")
    client, main = _client()
    with pytest.raises(RuntimeError):
        with client:
            pass
    # Development may still serve a legacy, unversioned database: labelled synthetic, never "ready".
    for var in ("INSAR_ENV", "INSAR_JWT_PUBLIC_KEY", "INSAR_SESSION_AUTHORITY"):
        monkeypatch.delenv(var)
    gen = make_generation(data, template)                       # finalized, NOT activated
    client, main = _client()
    main.DB_PATH = gen / "demo.duckdb"                          # explicit unversioned override
    with client:
        h = client.get("/health/dataset")
        assert h.status_code == 503 and h.json()["mode"] == "unversioned" and not h.json()["data_ready"]
        assert _header(client.get("/aoi/huruma/bundle").content)["data_provenance"] == "synthetic"
