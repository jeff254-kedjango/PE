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


# ---- startup validation (forked validator or in-process), invalid generations ------------------------

def _tamper_checksum(gen, data):
    f = gen / "parquet" / "env_index" / "aoi=mombasa" / "data.parquet"
    for d in (gen, gen / "parquet", f.parent.parent, f.parent):
        d.chmod(0o755)
    f.chmod(0o644)
    f.write_bytes(f.read_bytes()[:-1] + b"\x00")


def _drop_artifact(gen, data):
    f = gen / "parquet" / "coh_series" / "aoi=huruma" / "data.parquet"
    for d in (gen, gen / "parquet", f.parent.parent, f.parent):
        d.chmod(0o755)
    f.unlink()


def _point_at_candidate(gen, data):
    cand = datasets.Candidate.create(data, base=None)
    ptr = json.loads((data / "active.json").read_text())
    ptr["generation_id"] = cand.generation_id
    (data / "active.json").write_text(json.dumps(ptr))


def _mark_failed(gen, data):
    gen.chmod(0o755)
    (gen / datasets.MARK_FAILED).write_text("x")


@pytest.mark.parametrize("mode", ["fork", "inprocess"])
@pytest.mark.parametrize("case, message", [
    (_tamper_checksum, "checksum mismatch"), (_drop_artifact, "missing"),
    (_point_at_candidate, "refusing to serve it"), (_mark_failed, "marked failed"),
])
def test_an_invalid_generation_is_refused_at_startup_in_either_validation_mode(data, template, monkeypatch,
                                                                                mode, case, message):
    monkeypatch.setenv("INSAR_STARTUP_VALIDATION", mode)
    gen = make_generation(data, template, activate=True)
    case(gen, data)
    client, main = _client()
    with pytest.raises(RuntimeError, match="refusing to serve it") as e:
        with client:
            pass
    assert message in str(e.value), str(e.value)
    assert main.db.con is None and not main.db.bundles


@pytest.mark.parametrize("failure", ["crash", "timeout", "raises"])
def test_a_validator_that_crashes_hangs_or_errors_refuses_to_serve(data, template, monkeypatch, failure):
    import os
    import time
    make_generation(data, template, activate=True)
    monkeypatch.setenv("INSAR_STARTUP_VALIDATION_TIMEOUT_S", "2")

    def bad(*a, **k):
        if failure == "crash":
            os._exit(9)                               # the forked validator dies
        if failure == "timeout":
            time.sleep(30)
        raise RuntimeError("unexpected validator bug")
    monkeypatch.setattr(datasets, "validate_generation", bad)
    client, main = _client()
    expect = {"crash": "exited abnormally", "timeout": "did not finish within 2 s",
              "raises": "validator failed: RuntimeError"}[failure]
    with pytest.raises(RuntimeError, match=expect):
        with client:
            pass


def test_startup_reports_how_it_validated_and_any_pending_publication(data, template, monkeypatch):
    gen = make_generation(data, template, activate=True)
    nxt = make_generation(data, template)

    def crash(stage):
        if stage == "commit:before":
            raise KeyboardInterrupt("process dies after the pointer was replaced")
    monkeypatch.setattr(datasets, "_checkpoint", crash)
    with pytest.raises(KeyboardInterrupt):
        datasets.activate(data, nxt)
    monkeypatch.undo()
    for var in ("INSAR_ENV", "INSAR_JWT_PUBLIC_KEY", "INSAR_JWT_PUBLIC_KEY_PATH", "REDIS_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("INSAR_DATA_DIR", str(data))
    client, main = _client()
    with client:
        s = client.get("/health/dataset").json()
        assert s["loaded_generation_id"] == nxt.name and s["data_ready"]          # the pointer's generation
        assert s["publication_pending"] is True and s["audit_at_startup"]["pending_intent"] is True
        assert main.db.dataset["startup_validation"]["mode"] == "fork"
        assert main.db.dataset["startup_validation"]["validator_peak_rss_mib"] > 0
        datasets.recover(data)                                                    # the operator resolves it
        assert client.get("/health/dataset").json()["publication_pending"] is False
    assert datasets.verify_audit(data)["consistent"] and gen.name != nxt.name


def test_a_running_process_never_mixes_generations_while_the_pointer_changes(data, template, tmp_path):
    """Publications and rollbacks race with requests: every answer of the process comes from the one
    generation it loaded, and /health/dataset says when it is stale."""
    import threading
    a = make_generation(data, template, activate=True)
    b = make_measured_generation(data, template, tmp_path)
    client, main = _client()
    stop, flips, errors = threading.Event(), [0], []

    def publisher():
        try:
            while not stop.is_set():
                datasets.activate(data, b)
                datasets.rollback(data)
                flips[0] += 2
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    with client:
        etags = {c: client.get(f"/aoi/{c}/bundle").headers["etag"] for c in TEMPLATE_AOIS}
        t = threading.Thread(target=publisher)
        t.start()
        try:
            for i in range(120):
                code = TEMPLATE_AOIS[i % 2]
                r = client.get(f"/aoi/{code}/bundle")
                assert r.status_code == 200 and r.headers["x-dataset-generation"] == a.name
                assert r.headers["etag"] == etags[code] and _header(r.content)["dataset"]["generation_id"] == a.name
                assert _header(r.content)["data_provenance"] == "synthetic"
                s = client.get("/health/dataset").json()
                assert s["loaded_generation_id"] == a.name and s["data_ready"]
                assert s["restart_required"] == (s["active_generation_id"] != a.name)
                assert client.get(f"/risk-summary?aoi={code}").status_code == 200
        finally:
            stop.set()
            t.join()
    assert not errors and flips[0] >= 2
    assert datasets.verify_audit(data)["consistent"]
