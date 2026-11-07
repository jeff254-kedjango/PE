"""Row-level scientific evidence must agree with the manifest (scripts/datasets.py
`_evidence_checks`, scripts/provenance.py): displacement time series, velocity, horizontal drift,
coherence and packed per-epoch coherence — unavailable, partial, contradictory — plus the
measured / external / derived / partial / synthetic distinctions and the rule that an absence of
observations is never a claim of safety. Every rejection leaves no publishable generation."""
from __future__ import annotations

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scripts import datasets, provenance

from ._dataset_helpers import (make_generation, make_measured_generation, make_rows_external, measured_entry,
                               synthetic_entries, template)  # noqa: F401 (template is a fixture)

NAN = float("nan")


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    d.mkdir()
    monkeypatch.setenv("INSAR_DATA_DIR", str(d))
    return d


# ---- Parquet editing helpers -------------------------------------------------------------

def edit(cand, table, code, fn):
    p = cand.parquet_dir / table / f"aoi={code}" / "data.parquet"
    t = pq.read_table(p)
    meta = t.schema.metadata
    t = fn(t)
    if meta and not t.schema.metadata:
        t = t.replace_schema_metadata(meta)
    pq.write_table(t, p)


def setcol(t, name, values):
    i = t.schema.get_field_index(name)
    return t.set_column(i, name, pa.array(values, t.schema.field(i).type))


def where_buildings(t, ids, name, value):
    """`name` := value on the rows of the given building ids."""
    hit = np.isin(t.column("building_id").to_numpy(), list(ids))
    vals = t.column(name).to_pylist()
    return setcol(t, name, [value if h else v for h, v in zip(hit, vals)])


def first_ids(cand, code, n):
    t = pq.read_table(cand.parquet_dir / "buildings" / f"aoi={code}" / "data.parquet", columns=["building_id"])
    return sorted(t.column("building_id").to_pylist())[:n]


def blobs(t):
    return [np.frombuffer(b, dtype="<f4").copy() for b in t.column("coh_series").to_pylist()]


def setblobs(t, arrays):
    return setcol(t, "coh_series", [a.astype("<f4").tobytes() for a in arrays])


def with_layers(**classes):
    entries = synthetic_entries()
    for name, cls in classes.items():
        entries["huruma"]["layers"][name]["classification"] = cls
    return entries


def make_unmeasured(cand, code, ids, *, stable=False):
    """What a real join writes for a building without a coherent pixel ("dead" rows)."""
    edit(cand, "buildings", code, lambda t: where_buildings(
        where_buildings(where_buildings(t, ids, "velocity_sigma_mm_yr", None), ids, "velocity_ew_sigma_mm_yr", None),
        ids, "classification", 3 if stable else 0))
    edit(cand, "subsidence", code, lambda t: where_buildings(where_buildings(where_buildings(where_buildings(
        where_buildings(t, ids, "velocity_mm_yr", NAN), ids, "displacement_mm", NAN), ids, "trend_displacement_mm", NAN),
        ids, "coherence", NAN), ids, "velocity_horizontal_ew_mm_yr", NAN))


def nan_all(cand, code, *cols):
    def fn(t):
        for c in cols:
            t = setcol(t, c, [NAN] * t.num_rows)
        return t
    edit(cand, "subsidence", code, fn)


def packed(cand, code, fn):
    edit(cand, "coh_series", code, lambda t: setblobs(t, fn(blobs(t))))


# ---- rejections ------------------------------------------------------------------------------

def _dup_ts(t):
    return pa.concat_tables([t, t.slice(0, 1)])


def _ragged(t):
    return t.slice(1)


def _dup_env(t):
    return pa.concat_tables([t, t.slice(0, 1)])


def _orphan_blob(t):
    extra = t.slice(0, 1)
    return pa.concat_tables([t, setcol(extra, "building_id", [10**12])])


def _dup_blob(t):
    return pa.concat_tables([t, t.slice(0, 1)])


def _null_blob(t):
    vals = t.column("coh_series").to_pylist()
    vals[0] = None
    return setcol(t, "coh_series", vals)


def _meta_epochs(t):
    return t.replace_schema_metadata({b"n_epochs": b"12"})


REJECTED = [
    # displacement time series
    ("disp-unavailable-with-values", with_layers(displacement_time_series="unavailable"), None,
     "displacement time series declared unavailable but"),
    ("disp-unavailable-with-trend", with_layers(displacement_time_series="unavailable"),
     lambda c: nan_all(c, "huruma", "displacement_mm"), "displacement time series declared unavailable but 0 displacement"),
    ("disp-declared-without-values", None, lambda c: nan_all(c, "huruma", "displacement_mm", "trend_displacement_mm"),
     "displacement time series declared synthetic but no row carries"),
    # coherence (time series)
    ("coh-unavailable-with-values", with_layers(coherence="unavailable"), None, "coherence declared unavailable but"),
    ("coh-declared-without-values", None, lambda c: nan_all(c, "huruma", "coherence"),
     "coherence declared synthetic but no row carries"),
    ("coh-out-of-range", None, lambda c: edit(c, "subsidence", "huruma", lambda t: setcol(
        t, "coherence", [1.5] + t.column("coherence").to_pylist()[1:])), "coherence value(s) outside [0, 1]"),
    ("ts-infinite", None, lambda c: edit(c, "subsidence", "huruma", lambda t: setcol(
        t, "velocity_mm_yr", [float("inf")] + t.column("velocity_mm_yr").to_pylist()[1:])), "carry an infinite value"),
    # packed per-epoch coherence
    ("packed-unavailable-with-samples", with_layers(coherence="unavailable"),
     lambda c: nan_all(c, "huruma", "coherence"), "packed per-epoch coherence sample(s) carry a value"),
    ("packed-negative", None, lambda c: packed(c, "huruma", lambda a: [x - 2 if i == 0 else x for i, x in enumerate(a)]),
     "packed coherence value(s) outside [0, 1]"),
    ("packed-infinite", None, lambda c: packed(c, "huruma", lambda a: [np.full_like(x, np.inf) if i == 0 else x
                                                                       for i, x in enumerate(a)]),
     "packed coherence value(s) are infinite"),
    ("packed-epochs-not-dates", None, lambda c: packed(c, "huruma", lambda a: [x[:-1] for x in a]),
     "packed coherence has 23 epochs but the time series has 24"),
    ("packed-ragged", None, lambda c: packed(c, "huruma", lambda a: [x[:-1] if i == 0 else x for i, x in enumerate(a)]),
     "packed coherence series have different lengths"),
    ("packed-metadata", None, lambda c: edit(c, "coh_series", "huruma", _meta_epochs), "metadata n_epochs=12"),
    ("packed-duplicate", None, lambda c: edit(c, "coh_series", "huruma", _dup_blob),
     "more than one packed coherence series"),
    ("packed-null", None, lambda c: edit(c, "coh_series", "huruma", _null_blob), "packed coherence series are NULL"),
    ("packed-unaligned", None, lambda c: edit(c, "coh_series", "huruma", lambda t: setcol(
        t, "coh_series", [b[:-1] for b in t.column("coh_series").to_pylist()])), "not a whole number of float32 epochs"),
    ("packed-orphan", None, lambda c: edit(c, "coh_series", "huruma", _orphan_blob), "building ids not in buildings"),
    # velocity
    ("vel-unavailable-with-sigma", with_layers(velocity="unavailable"),
     lambda c: nan_all(c, "huruma", "velocity_mm_yr"), "velocity declared unavailable but"),
    ("vel-unmeasured-with-values", None, lambda c: edit(c, "buildings", "huruma", lambda t: where_buildings(
        t, first_ids(c, "huruma", 3), "velocity_sigma_mm_yr", None)), "without a velocity uncertainty (unmeasured) carry velocity"),
    ("vel-sigma-without-values", None, lambda c: edit(c, "subsidence", "huruma", lambda t: where_buildings(
        t, first_ids(c, "huruma", 2), "velocity_mm_yr", NAN)), "carry a velocity uncertainty but no velocity value"),
    # drift
    ("drift-unavailable-with-sigma", with_layers(horizontal_drift="unavailable"),
     lambda c: nan_all(c, "huruma", "velocity_horizontal_ew_mm_yr"), "carry a drift uncertainty"),
    ("drift-decomposition-claim", None, lambda c: edit(c, "buildings", "huruma", lambda t: setcol(
        t, "decomposition_mode", ["decomposed_2look"] * t.num_rows)), "claim an ASC+DESC decomposition"),
    # grids and duplicates
    ("ts-duplicate", None, lambda c: edit(c, "subsidence", "huruma", _dup_ts),
     "duplicate (building_id, observation_date)"),
    ("ts-ragged", None, lambda c: edit(c, "subsidence", "huruma", _ragged), "not one row per building per date"),
    ("env-duplicate", None, lambda c: edit(c, "env_index", "huruma", _dup_env), "duplicate (building_id, period_start)"),
    # absence of observations is never "stable"
    ("unmeasured-stable", None, lambda c: make_unmeasured(c, "huruma", first_ids(c, "huruma", 4), stable=True),
     "unmeasured building(s) classified STABLE"),
]


@pytest.mark.parametrize("name, entries, mutate, message", REJECTED, ids=[r[0] for r in REJECTED])
def test_contradictory_or_unsupported_evidence_is_rejected(data, template, name, entries, mutate, message):
    with pytest.raises(datasets.DatasetError) as e:
        make_generation(data, template, entries=entries, mutate=mutate)
    assert message in str(e.value), str(e.value)
    assert datasets.read_pointer(data) is None
    assert all(g["state"] == "failed" for g in datasets.list_generations(data))


# ---- what IS legitimate --------------------------------------------------------------------------

def test_consistently_unavailable_layers_are_accepted(data, template):
    """Displacement, coherence (time series AND packed) and drift declared unavailable, with no
    value anywhere — and the 0 / NaN "no sample" sentinels of the packed series are not values."""
    entries = with_layers(displacement_time_series="unavailable", coherence="unavailable",
                          horizontal_drift="unavailable")

    def mutate(c):
        nan_all(c, "huruma", "displacement_mm", "trend_displacement_mm", "coherence", "velocity_horizontal_ew_mm_yr")
        edit(c, "buildings", "huruma", lambda t: setcol(t, "velocity_ew_sigma_mm_yr", [None] * t.num_rows))
        packed(c, "huruma", lambda a: [np.zeros_like(x) if i % 2 else np.full_like(x, np.nan) for i, x in enumerate(a)])
    gen = make_generation(data, template, entries=entries, mutate=mutate)
    m = datasets.validate_generation(gen)
    lay = m["aois"]["huruma"]["layers"]
    assert {n: lay[n]["record_count"] for n in ("displacement_time_series", "coherence", "horizontal_drift")} == \
        {"displacement_time_series": 0, "coherence": 0, "horizontal_drift": 0}
    assert m["aois"]["huruma"]["status"] == "synthetic"


def test_partial_observations_of_unmeasured_buildings_are_accepted(data, template, tmp_path):
    """Buildings without a coherent pixel (NaN series, NULL σ, INDETERMINATE) are a legitimate
    PARTIAL observation — in synthetic and in measured AOIs — and are never reported stable."""
    gen = make_generation(data, template, mutate=lambda c: make_unmeasured(c, "huruma", first_ids(c, "huruma", 25)))
    assert datasets.validate_generation(gen)["aois"]["huruma"]["status"] == "synthetic"
    entries = synthetic_entries()
    entries["huruma"] = measured_entry("huruma", tmp_path)

    def mutate(c):
        make_rows_external(c, "huruma")
        make_unmeasured(c, "huruma", first_ids(c, "huruma", 25))
    gen = make_generation(data, template, entries=entries, mutate=mutate)
    m = datasets.validate_generation(gen)
    assert m["aois"]["huruma"]["status"] == "insar"
    assert provenance.NO_SAFETY_CLAIM in m["aois"]["huruma"]["limitations"]


def test_measured_velocity_without_coherence_is_rejected(data, template, tmp_path):
    entries = synthetic_entries()
    entries["huruma"] = measured_entry("huruma", tmp_path)

    def mutate(c):
        make_rows_external(c, "huruma")
        edit(c, "subsidence", "huruma", lambda t: setcol(t, "coherence", [NAN] + t.column("coherence").to_pylist()[1:]))
    with pytest.raises(datasets.DatasetError, match="without coherence evidence"):
        make_generation(data, template, entries=entries, mutate=mutate)


def test_measured_drift_needs_values(data, template, tmp_path):
    entries = synthetic_entries()
    entries["mombasa"] = measured_entry("mombasa", tmp_path, mode="decomposition")
    with pytest.raises(datasets.DatasetError, match="east-west drift declared measured but no row"):
        make_generation(data, template, entries=entries,
                        mutate=lambda c: make_rows_external(c, "mombasa", drop_ew=True))


# ---- manifest-level provenance rules --------------------------------------------------------------

@pytest.mark.parametrize("mutation, message", [
    (lambda e: e["layers"]["velocity"].update(limitations=[]), "does not disclose that it is generated"),
    (lambda e: e["layers"]["coherence"].update(config_id="mintpy-cfg"), "carries measurement lineage"),
    (lambda e: e["layers"]["velocity"].update(inputs=[{"path": "x.h5", "sha256": "0" * 64}]),
     "carries measurement lineage"),
    (lambda e: e.update(limitations=[x for x in e["limitations"] if x != provenance.NO_SAFETY_CLAIM]),
     "lacks the disclosure"),
])
def test_synthetic_evidence_cannot_pass_for_measured_and_safety_is_never_claimed(mutation, message):
    e = datasets.seeded_entry(datasets.aoi_registry.by_code("huruma"), "synthetic")
    assert provenance.validate_aoi_entry("huruma", e) == []
    mutation(e)
    assert any(message in x for x in provenance.validate_aoi_entry("huruma", e)), provenance.validate_aoi_entry("huruma", e)


def test_every_producer_entry_carries_the_no_safety_disclosure(tmp_path):
    seeded = datasets.seeded_entry(datasets.aoi_registry.by_code("mombasa"), "open_buildings")
    measured = measured_entry("huruma", tmp_path)
    for e in (seeded, measured):
        assert provenance.NO_SAFETY_CLAIM in e["limitations"] and provenance.validate_aoi_entry(e["aoi_code"], e) == []


# ---- the same rules on every validation path ---------------------------------------------------------

def test_validation_from_disk_and_through_the_serving_connection_agree(data, template):
    """A finalized generation whose rows were altered afterwards (checksums deliberately skipped
    here) is rejected by the stand-alone validator AND through an API-style serving connection."""
    gen = make_generation(data, template)
    f = gen / "parquet" / "subsidence" / "aoi=huruma" / "data.parquet"
    for d in (gen, gen / "parquet", f.parent.parent, f.parent):
        d.chmod(0o755)
    f.chmod(0o644)
    t = pq.read_table(f)
    pq.write_table(setcol(t, "coherence", [7.0] * t.num_rows), f)
    with pytest.raises(datasets.DatasetError, match="outside"):
        datasets.validate_generation(gen, verify_checksums=False)
    con = datasets.connect_generation_db(gen / "demo.duckdb")
    datasets.load_spatial(con)
    try:
        with pytest.raises(datasets.DatasetError, match="outside"):
            datasets.validate_generation(gen, verify_checksums=False, con=con)
    finally:
        con.close()
    with pytest.raises(datasets.DatasetError, match="checksum mismatch"):
        datasets.validate_generation(gen)
