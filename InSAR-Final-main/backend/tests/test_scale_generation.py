"""Dataset generation and validation of the SYNTHETIC scale fixtures (dev/bench/insar_fixture.py:
K copies of every building of the representative fixture, same 5 AOIs and relationships).

CI runs K=2 (seconds). The benchmark scales run the same test explicitly, e.g.
    INSAR_SCALE_TEST_FACTORS=10,50,100 python -m pytest tests/test_scale_generation.py
(dev/bench/RESULTS.md records those runs)."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from scripts import aois, datasets

REPO = Path(__file__).resolve().parents[3]
FACTORS = [int(x) for x in os.environ.get("INSAR_SCALE_TEST_FACTORS", "2").split(",") if x.strip()]


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory):
    sys.path.insert(0, str(REPO / "dev" / "bench"))
    import insar_fixture
    out = tmp_path_factory.mktemp("scale-fixtures")
    return insar_fixture, out


@pytest.mark.parametrize("k", FACTORS)
def test_a_scaled_generation_finalizes_validates_publishes_and_serves(fixtures, tmp_path, monkeypatch, k):
    insar_fixture, out = fixtures
    paths = insar_fixture.build(out, sorted({1, k}))
    base = insar_fixture.json.loads((paths[1].parent / "fixture.json").read_text())["rows"]
    data = tmp_path / "data"
    cand = datasets.Candidate.create(data, base=None)
    for t in datasets.TABLES:
        shutil.copytree(paths[k] / t, cand.parquet_dir / t, copy_function=shutil.copyfile)
    codes = sorted(p.name.split("=")[1] for p in (paths[k] / "buildings").iterdir())
    entries = {a: datasets.seeded_entry(aois.by_code(a), "synthetic") for a in codes}
    timings = cand.finalize_timed(producer={"tool": "test_scale_generation"}, aoi_entries=entries)
    m = datasets.validate_generation(cand.dir)
    assert m["totals"] == {"buildings": k * base["buildings"], "time_series": k * base["subsidence"],
                           "environmental": k * base["env_index"], "coh_series": k * base["coh_series"]}
    assert all(e["status"] == "synthetic" for e in m["aois"].values())
    assert datasets.protection_state(cand.dir)["sealed"] and timings["total_ms"] > 0
    datasets.activate(data, cand.dir)
    assert datasets.verify_audit(data)["consistent"]
    # The API serves it: one bundle per AOI, K× the buildings of the representative fixture.
    monkeypatch.setenv("INSAR_DATA_DIR", str(data))
    for var in ("INSAR_ENV", "INSAR_JWT_PUBLIC_KEY", "INSAR_JWT_PUBLIC_KEY_PATH", "REDIS_URL"):
        monkeypatch.delenv(var, raising=False)
    from .test_api_generations import _client, _header
    client, main = _client()
    with client:
        n = sum(_header(client.get(f"/aoi/{a}/bundle").content)["n_buildings"] for a in entries)
        assert n == k * base["buildings"]
        assert client.get("/health/dataset").json()["loaded_generation_id"] == cand.generation_id
