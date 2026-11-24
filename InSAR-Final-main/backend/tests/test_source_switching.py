"""Source switching between simulated and real InSAR (docs/insar-city-digital-twin/08-m2-spatial-foundation.md §3):
the same Candidate / validation / publication path serves both producers, a real-source failure
never falls back to synthetic data, and a simulated generation records what generated it so it can
be reproduced — and is never mistaken for an observation. Private data directories only.
"""
from __future__ import annotations

import pytest

from scripts import aois, datasets, join_insar, provenance, seed_synthetic

from ._dataset_helpers import make_generation, template  # noqa: F401 (template is a fixture)


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    return d


def _ptr_bytes(d):
    return (d / "active.json").read_bytes()


@pytest.mark.parametrize("missing", ["mintpy", "footprints"])
def test_real_source_failure_is_reported_and_never_falls_back_to_synthetic(data, template, tmp_path,
                                                                            monkeypatch, missing, capsys):
    """A real join whose inputs are absent FAILS (exit 1), marks its candidate failed, and leaves the
    served generation byte for byte as it was: no synthetic data is produced in its place."""
    make_generation(data, template, activate=True)
    before = _ptr_bytes(data)
    mintpy, footprints = tmp_path / "mintpy", tmp_path / "footprints"
    mintpy.mkdir()
    footprints.mkdir()
    if missing == "footprints":                               # MintPy run present, footprints absent
        (mintpy / "huruma_ASCENDING_57").mkdir()
    monkeypatch.setattr(join_insar, "MINTPY_DIR", mintpy)
    monkeypatch.setattr(join_insar, "FOOTPRINT_DIR", footprints)
    gens_before = {g["generation_id"] for g in datasets.list_generations(data)}

    assert join_insar.main(["--aoi", "huruma", "--rebuild-db", "--publish"]) == 1
    err = capsys.readouterr().err
    assert "FAILED" in err and ("missing MintPy run dir" in err or "missing footprints" in err)
    assert _ptr_bytes(data) == before                          # nothing published
    new = [g for g in datasets.list_generations(data) if g["generation_id"] not in gens_before]
    assert [g["state"] for g in new] == ["failed"]             # the attempt is recorded, not hidden
    assert provenance.get_provenance("huruma") == "synthetic"  # unchanged; no new synthetic generation
    assert all(g["state"] != "finalized" for g in new)


def test_simulated_generation_records_its_generator_and_reproduces_byte_for_byte(template, tmp_path):
    """Same generator version + seed + parameters ⇒ identical Parquet; the record says so, and two
    runs are two distinct, identifiable generations (history is never overwritten)."""
    gen = seed_synthetic.seed(["huruma"], data_dir=tmp_path / "again")
    m = datasets.load_manifest(gen)
    sim = m["aois"]["huruma"]["simulation"]
    assert sim["classification"] == "simulated"
    assert sim["generator"] == "scripts.seed_synthetic"
    assert sim["generator_version"] == seed_synthetic.generator_version()
    assert sim["random_seed"] == __import__("zlib").crc32(b"huruma")
    assert sim["scenario"] == aois.by_code("huruma").phenomenon
    assert sim["crs"] == "EPSG:4326" and sim["units"]["velocity_mm_yr"] == "mm/yr"
    assert m["aois"]["huruma"]["status"] == "synthetic"
    # Every deformation layer is classified synthetic and says it is not a measurement.
    for name in provenance.DEFORMATION:
        lay = m["aois"]["huruma"]["layers"][name]
        assert lay["classification"] == "synthetic" and "NOT a satellite measurement" in lay["limitations"][0]
    # Byte-for-byte reproduction against the session template (seeded independently, same code).
    for table in datasets.TABLES:
        a = gen / "parquet" / table / "aoi=huruma" / "data.parquet"
        b = template / table / "aoi=huruma" / "data.parquet"
        assert datasets.sha256_file(a) == datasets.sha256_file(b), table
    assert gen.name != template.parent.name                   # a new, separately identified generation


def test_generator_version_changes_when_generator_code_changes(tmp_path, monkeypatch):
    v1 = seed_synthetic.generator_version()
    fake = tmp_path / "scripts"
    fake.mkdir()
    for name in seed_synthetic._GENERATOR_FILES:
        src = (datasets.BACKEND_DIR / "scripts" / name).read_bytes()
        (fake / name).write_bytes(src + (b"# changed\n" if name == "phenomena.py" else b""))
    monkeypatch.setattr(seed_synthetic, "__file__", str(fake / "seed_synthetic.py"))
    assert seed_synthetic.generator_version() != v1
