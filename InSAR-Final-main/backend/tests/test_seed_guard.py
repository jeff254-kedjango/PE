"""Safety guard: the synthetic seeder must never overwrite MEASURED InSAR (without explicit intent).

The invariant is unchanged; its source of truth moved from the old provenance sidecar to the
active generation's validated manifest (scripts/seed_synthetic._measured_aois). The full
seed-into-a-generation behaviour (carry-over byte for byte, logged override, rollback) is
tests/test_datasets.py 18–20; these pin the gate itself, fast and side-effect free.
"""
import pytest

from scripts import aois, datasets, seed_synthetic as seed


def _manifest(status: str) -> dict:
    entry = datasets.seeded_entry(aois.by_code("huruma"), "synthetic")
    if status != "synthetic":
        entry["status"] = status
    if status == "measured-layer":
        entry["status"] = "synthetic"
        entry["layers"]["velocity"]["classification"] = "measured"
    return {"generation_id": "gen-x", "aois": {"huruma": entry}}


@pytest.mark.parametrize("state, gated", [
    ("insar", True),             # real data → MUST be skipped
    ("measured-layer", True),    # any measured layer counts, whatever the status says
    ("partial", False),          # synthetic deformation stand-in → re-seed OK
    ("synthetic", False),        # fully synthetic → re-seed OK
])
def test_skip_decision(state, gated):
    assert ("huruma" in seed._measured_aois(_manifest(state))) is gated


def test_reseed_skips_a_measured_aoi(monkeypatch):
    """reseed_aoi (the flag-triggered rebuild) must not even start a candidate for it."""
    monkeypatch.setattr(datasets, "load_active_manifest", lambda *a, **k: _manifest("insar"))
    started = []
    monkeypatch.setattr(seed, "seed", lambda *a, **k: started.append(a))
    assert seed.reseed_aoi("huruma", rebuild_db=True) is False and started == []
    assert seed.reseed_aoi("huruma", force=True, rebuild_db=False) is True and started
