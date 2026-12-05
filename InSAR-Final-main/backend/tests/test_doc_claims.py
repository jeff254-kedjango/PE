"""Corrections D1, D2, D4, D8 of docs/insar-city-digital-twin/01-current-state-audit.md §6 (M7 §4.7):
the documents say what the code does — what is real, what is synthetic, what was demonstrated, what
was not run — and keep their history. Each claim is checked against the behaviour it describes.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from scripts import aois, datasets, hyp3_pipeline, quality
from scripts import provenance as prov

from ._dataset_helpers import template  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
INSAR = BACKEND.parent
REPO = INSAR.parent


def _text(path: Path) -> str:
    """The document as one line of words (line wrapping and block-quote markers removed)."""
    lines = (re.sub(r"^\s*>\s?", "", line) for line in path.read_text(encoding="utf-8").splitlines())
    return " ".join(" ".join(lines).split())


# ---- D1: real / synthetic / demonstrated -----------------------------------------------------------------

def test_d1_the_readme_separates_demonstrated_real_synthetic_and_not_run():
    t = _text(INSAR / "README.md")
    assert "are processed on real Sentinel-1 InSAR" not in t                 # the original overclaim is gone
    assert "Status (2026-12-04, M7 engineering)" in t
    for needle in ("**Demonstrated**", "**Real, in this repository today**", "**Synthetic**", "**Not run**",
                   "NOT RUN — DEFERRED BY OWNER", "Kilimani, South C, Huruma, Kilindini Harbour",
                   "never called real", "docs/Ref_One.md"):
        assert needle in t, needle
    assert "Status record of 2026-11-30 (kept for history)" in t             # history is preserved, not erased
    assert not re.search(r"\bunproven\b|\bnot proven\b|never worked", t, re.I)
    assert "not evidence of real-world, county-scale quality" in t


def test_d1_the_default_generation_really_is_synthetic_and_says_so(template):
    manifest = datasets.load_manifest(template.parent)
    for code, e in manifest["aois"].items():
        assert e["status"] == "synthetic" and prov.validate_aoi_entry(code, e) == []
        assert {e["layers"][n]["classification"] for n in prov.DEFORMATION} == {"synthetic"}
        assert quality.aoi_quality(e)["deformation_origin"] == "simulated"
        assert any("generated" in x or "synthetic" in x.lower() for x in e["limitations"])
    d = _text(INSAR / "docs" / "DATASETS.md")
    assert "Corrections, 2026-12-04 (M7; audit items D1 and D2" in d
    assert "the real-data MVP WAS built and demonstrated publicly" in d
    assert "The active generation (adopted from the legacy files) is **synthetic for all five AOIs**" in d   # the 2026-11 record


# ---- D2: the legacy sidecar ---------------------------------------------------------------------------------

def test_d2_the_sidecar_states_the_status_its_layers_support():
    sidecar = json.loads((BACKEND / "data" / "provenance.json").read_text())
    assert set(sidecar) == {a.code for a in aois.REGISTRY}
    for a in aois.REGISTRY:
        derived = prov.derive_status(datasets.seeded_entry(a, "synthetic")["layers"])
        assert sidecar[a.code] == derived == "synthetic"
    assert set(sidecar.values()) <= set(prov.STATUSES) and "insar" not in sidecar.values()


def test_d2_partial_is_still_the_derived_status_of_external_footprints_without_measured_deformation():
    e = datasets.seeded_entry(aois.HURUMA, "open_buildings")
    assert e["status"] == prov.derive_status(e["layers"]) == "partial"


def test_d2_history_is_kept():
    assert json.loads((BACKEND / "data" / "provenance_bak_20260605.json").read_text()) == {
        "huruma": "insar", "mombasa": "partial"}
    assert "`provenance_bak_20260605.json` is history and is unchanged" in _text(INSAR / "docs" / "DATASETS.md")


def test_d2_adopting_legacy_data_never_trusts_the_sidecar(template, tmp_path):
    import shutil
    d = tmp_path / "data"
    shutil.copytree(template, d / "parquet")
    for p in (d / "parquet").rglob("*"):
        p.chmod(0o755 if p.is_dir() else 0o644)
    (d / "parquet").chmod(0o755)
    (d / "provenance.json").write_text(json.dumps({"huruma": "partial", "mombasa": "synthetic"}))
    gen = datasets.adopt_legacy(d)
    m = datasets.load_manifest(gen)
    assert {c: e["status"] for c, e in m["aois"].items()} == {"huruma": "synthetic", "mombasa": "synthetic"}
    assert any("contradicted by row-level footprint_source='synthetic'" in x for x in m["aois"]["huruma"]["limitations"])
    (d / "provenance.json").write_text(json.dumps({"huruma": "insar"}))
    with pytest.raises(datasets.DatasetError, match="claims real InSAR"):
        datasets.adopt_legacy(d)


# ---- D4: the pipeline driver ----------------------------------------------------------------------------------

def test_d4_the_documents_describe_the_stages_that_exist():
    readme = _text(INSAR / "README.md")
    assert "python -m scripts.hyp3_pipeline process --aoi huruma --track ASCENDING/57" in readme
    assert "never falls back to synthetic data" in readme
    assert [s for s in hyp3_pipeline.STAGES] == ["clip", "reproject", "mintpy", "verify", "join"]
    pipeline = _text(BACKEND / "scripts" / "pipeline" / "README.md")
    assert "python -m scripts.hyp3_pipeline process" in pipeline and "≥ 24 epochs" in pipeline
    audit = _text(REPO / "docs" / "insar-city-digital-twin" / "01-current-state-audit.md")
    assert "Those functions raise `NotImplementedError`" in audit            # the finding, as recorded
    assert "no longer has `NotImplementedError` stages" in audit             # … and its dated resolution


# ---- D8: coverage ------------------------------------------------------------------------------------------------

def test_d8_no_document_says_every_building_is_scored():
    root = _text(REPO / "README.md")
    assert "scores every building" not in root
    assert "for the buildings of the dataset generation it serves" in root
    assert "reported as unobserved, never as stable" in root
    assert "where it has a measurement" in root
    readme = _text(INSAR / "README.md")
    assert "Scores exist only for the buildings of the generation being served" in readme
    assert "shown as *no data*, never as stable" in readme


def test_the_audit_keeps_its_findings_and_records_dated_resolutions():
    raw = (REPO / "docs" / "insar-city-digital-twin" / "01-current-state-audit.md").read_text(encoding="utf-8")
    assert "### 6.1 Resolution notes — 2026-12-04" in raw
    section = raw.split("### 6.1 Resolution notes — 2026-12-04")[1].split("## 7.")[0]
    for item in ("D1", "D2", "D4", "D8"):
        assert re.search(rf"^\| {item} \| \*\*Corrected\.\*\*", section, re.M), item
        assert re.search(rf"^\| {item} \| (?!\*\*Corrected)", raw.split("### 6.1")[0], re.M), item   # the original row is still there


# ---- thresholds in the documents are the ones in the code -----------------------------------------------------------

def test_documented_thresholds_match_the_code(monkeypatch):
    monkeypatch.delenv(quality.CLOSURE_THRESHOLD_ENV, raising=False)
    d = _text(INSAR / "docs" / "DATASETS.md")
    spec = _text(REPO / "docs" / "insar-city-digital-twin" / "05-performance-and-quality-specification.md")
    assert f"≥ {quality.MIN_EPOCHS} epochs per stack" in d and f"≤ {quality.MAX_GAP_DAYS} days between epochs" in d
    assert f"Freshness: {quality.FRESHNESS_DAYS} days" in d
    assert "**no threshold is set.**" in d and quality.closure_threshold() is None
    assert quality.CLOSURE_THRESHOLD_ENV in d and quality.CLOSURE_THRESHOLD_ENV in spec
    assert "status is exactly `NOT VALIDATED`" in d and quality.NOT_VALIDATED == "NOT VALIDATED"
    assert "Status note — 2026-12-04 (M7 engineering; the table above is unchanged)" in spec
    assert "**The threshold is NOT set**" in spec and "NOT RUN — DEFERRED BY OWNER" in spec
    assert "| Epoch count per stack | ≥ 24 (existing) |" in spec             # the specification itself is untouched


def test_the_frame_plan_document_is_the_configured_plan():
    from scripts import counties
    doc = (INSAR / "docs" / "COUNTY_FRAME_PLAN.md").read_text(encoding="utf-8")
    assert counties.FRAME_PLAN_ID in doc
    for needle in ("Catalogue metadata only", "NOT RUN — DEFERRED BY OWNER", "## Nairobi", "## Mombasa", "## Nakuru",
                   "not_acquired"):
        assert needle in doc, needle
    for s in counties.STACKS:
        assert s.track in doc
