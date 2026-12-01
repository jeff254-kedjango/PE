"""The environmental-context rainfall series (scripts/fetch_env_context.py): read from the PE rainfall data root
(dev/rainfall; TAMSAT 3.1 / NASA GPM IMERG V07B, ADR-0013), ONE provider per series, never CHIRPS, nothing
downloaded. The manifest and the sampled values here are SYNTHETIC (a fake sampler stands in for rasterio)."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from scripts import fetch_env_context as fe
from scripts.aois import by_code


def _root(tmp_path: Path, crops: dict, *, validated: str = "PASS", stale: tuple = ()) -> Path:
    """A SYNTHETIC rainfall manifest. `validated`: the status of the validation that covers every crop ("PASS",
    "FAIL", or None for no validation record at all); `stale`: (provider, month) crops re-made after validation."""
    files, validations = {}, {}
    for (provider, month), factor in crops.items():
        rel = f"processed/{provider}/{provider}.{month}.tif"
        sha = f"{provider}-{month}".encode().hex().ljust(64, "0")[:64]
        files[rel] = {"role": "processed_crop", "provider": provider, "month": month, "to_monthly_total_mm_factor": factor,
                      "units": "mm" if provider == "tamsat" else "mm/hr",
                      "sha256": "f" * 64 if (provider, month) in stale else sha}
        if validated is not None:
            v = validations.setdefault(f"{provider}:all", {"provider": provider, "status": validated, "crops": {}})
            v["crops"][month] = sha
    (tmp_path / "manifest.json").write_text(json.dumps({"format": "pe-rainfall-manifest/1", "files": files,
                                                        "validations": validations}))
    return tmp_path


def _sampler(values: dict):
    return lambda path, lon, lat: values[Path(path).name]


def test_one_providers_crops_give_the_quarterly_anomaly(tmp_path):
    months = [f"2020-{m:02d}" for m in range(1, 7)]
    root = _root(tmp_path, {("tamsat", m): 1.0 for m in months} | {("imerg", m): 744.0 for m in months})
    vals = {f"tamsat.{m}.tif": float(v) for m, v in zip(months, (10, 20, 30, 40, 50, 60))}
    out, provider = fe.fetch_rainfall_anomaly(by_code("huruma"), [date(2020, 1, 1), date(2020, 4, 1)], provider="tamsat",
                                              root=root, sampler=_sampler(vals))
    assert provider == "tamsat"
    # monthly mean 35 mm; Q1 total 60 → -45; Q2 total 150 → +45
    assert [q.value for q in out] == [pytest.approx(-45.0), pytest.approx(45.0)]


def test_imerg_rates_are_converted_with_the_recorded_factor_and_never_mixed_with_tamsat(tmp_path):
    root = _root(tmp_path, {("imerg", "2020-01"): 744.0, ("imerg", "2020-02"): 696.0, ("imerg", "2020-03"): 744.0,
                            ("tamsat", "2020-01"): 1.0})
    vals = {"imerg.2020-01.tif": 0.1, "imerg.2020-02.tif": 0.2, "imerg.2020-03.tif": 0.1, "tamsat.2020-01.tif": 9999.0}
    out, provider = fe.fetch_rainfall_anomaly(by_code("huruma"), [date(2020, 1, 1)], provider="imerg", root=root,
                                              sampler=_sampler(vals))
    assert provider == "imerg"
    totals = [74.4, 139.2, 74.4]                           # mm/hr × hours in the month
    assert out[0].value == pytest.approx(sum(totals) - 3 * (sum(totals) / 3))


def test_missing_months_give_none_and_an_unknown_provider_or_chirps_is_refused(tmp_path):
    out, _ = fe.fetch_rainfall_anomaly(by_code("huruma"), [date(2020, 1, 1)], provider="tamsat", root=tmp_path,
                                       sampler=lambda *a: 1.0)
    assert out[0].value is None
    with pytest.raises(ValueError):
        fe.rainfall_crops(tmp_path, "chirps")


@pytest.mark.parametrize("validated", [None, "FAIL"])
def test_a_crop_that_is_not_covered_by_a_passing_validation_is_not_used(tmp_path, validated):
    """A file in the data root is not rainfall evidence: the series reads only crops that dev/rainfall validated
    (PASS) — not crops that were never validated, and not crops whose validation failed."""
    months = [f"2020-{m:02d}" for m in range(1, 4)]
    root = _root(tmp_path, {("tamsat", m): 1.0 for m in months}, validated=validated)
    assert fe.rainfall_crops(root, "tamsat") == {}
    out, _ = fe.fetch_rainfall_anomaly(by_code("huruma"), [date(2020, 1, 1)], provider="tamsat", root=root,
                                       sampler=lambda *a: 50.0)
    assert out[0].value is None


def test_a_crop_changed_after_its_validation_is_not_used_and_the_others_are(tmp_path):
    months = [f"2020-{m:02d}" for m in range(1, 4)]
    root = _root(tmp_path, {("tamsat", m): 1.0 for m in months}, stale=(("tamsat", "2020-02"),))
    assert sorted(fe.rainfall_crops(root, "tamsat")) == [(2020, 1), (2020, 3)]


def test_one_providers_validation_does_not_cover_the_other(tmp_path):
    root = _root(tmp_path, {("tamsat", "2020-01"): 1.0, ("imerg", "2020-01"): 744.0})
    doc = json.loads((root / "manifest.json").read_text())
    del doc["validations"]["imerg:all"]                       # only TAMSAT was validated
    (root / "manifest.json").write_text(json.dumps(doc))
    assert sorted(fe.rainfall_crops(root, "tamsat")) == [(2020, 1)] and fe.rainfall_crops(root, "imerg") == {}


def test_no_chirps_download_remains():
    src = Path(fe.__file__).read_text()
    assert not hasattr(fe, "fetch_chirps_anomaly") and not hasattr(fe, "CHIRPS_MONTHLY_URL")
    assert "chirps-v2.0.{year}" not in src and "requests.get(" not in src.split("def fetch_rainfall_anomaly")[1].split("\ndef ")[0]
