"""Shared, deterministic fixtures for the dataset-generation tests (no network, no credentials).

`template` seeds Huruma + Mombasa ONCE per session into a private data directory with the real
seeder. Tests then assemble their own generations from those Parquet files — Parquet is path
independent, the DuckDB (views with absolute paths) is always rebuilt by Candidate.finalize.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scripts import aois, datasets

TEMPLATE_AOIS = ("huruma", "mombasa")


@pytest.fixture(scope="session")
def template(tmp_path_factory) -> Path:
    """The parquet/ directory of a seeded, validated, published 2-AOI generation."""
    from scripts import seed_synthetic
    d = tmp_path_factory.mktemp("template-data")
    gen = seed_synthetic.seed(list(TEMPLATE_AOIS), publish=True, data_dir=d)
    return gen / "parquet"


def copy_parquet(template: Path, cand: datasets.Candidate, codes=TEMPLATE_AOIS) -> None:
    for table in datasets.TABLES:
        for code in codes:
            shutil.copytree(template / table / f"aoi={code}", cand.parquet_dir / table / f"aoi={code}")
            datasets.unseal_copy(cand.parquet_dir / table / f"aoi={code}")    # copies of sealed partitions


def synthetic_entries(codes=TEMPLATE_AOIS) -> dict:
    return {c: datasets.seeded_entry(aois.by_code(c), "synthetic") for c in codes}


def make_generation(data_dir: Path, template: Path, *, codes=TEMPLATE_AOIS, entries=None,
                    mutate=None, activate: bool = False) -> Path:
    """A finalized (validated) generation; `mutate(candidate)` edits its Parquet first."""
    cand = datasets.Candidate.create(data_dir, base=None)
    copy_parquet(template, cand, codes)
    if mutate:
        mutate(cand)
    gen = cand.finalize(producer={"tool": "test"}, aoi_entries=entries or synthetic_entries(codes))
    if activate:
        datasets.activate(data_dir, gen)
    return gen


def make_rows_external(cand: datasets.Candidate, code: str, *, drop_ew: bool = True) -> None:
    """Turn one AOI's rows into what a REAL join writes: Open Buildings footprints with ids, and
    (single look) no east-west drift — neither a drift value per row nor a drift uncertainty or a
    two-look decomposition per building (join_insar: sig_ew NaN, decomposition_mode 'los_1look')."""
    b = cand.parquet_dir / "buildings" / f"aoi={code}" / "data.parquet"
    t = pq.read_table(b)
    n = t.num_rows
    t = t.set_column(t.schema.get_field_index("footprint_source"), "footprint_source",
                     pa.array(["open_buildings"] * n, pa.string()))
    t = t.set_column(t.schema.get_field_index("open_buildings_id"), "open_buildings_id",
                     pa.array([f"ob-{code}-{i}" for i in range(n)], pa.string()))
    if drop_ew:
        i = t.schema.get_field_index("velocity_ew_sigma_mm_yr")
        t = t.set_column(i, "velocity_ew_sigma_mm_yr", pa.nulls(n, t.schema.field(i).type))
        i = t.schema.get_field_index("decomposition_mode")
        t = t.set_column(i, "decomposition_mode", pa.array(["los_1look"] * n, t.schema.field(i).type))
    pq.write_table(t, b)
    if drop_ew:
        s = cand.parquet_dir / "subsidence" / f"aoi={code}" / "data.parquet"
        t = pq.read_table(s)
        i = t.schema.get_field_index("velocity_horizontal_ew_mm_yr")
        t = t.set_column(i, "velocity_horizontal_ew_mm_yr", pa.array([float("nan")] * t.num_rows, pa.float64()))
        pq.write_table(t, s)


def fake_mintpy_run(root: Path, name: str) -> Path:
    """A MintPy run directory whose four products are HDF5-signature files (deterministic bytes)."""
    run = root / name
    (run / "inputs").mkdir(parents=True, exist_ok=True)
    for rel in ("timeseries.h5", "velocity.h5", "avgSpatialCoh.h5", "inputs/geometryGeo.h5"):
        (run / rel).write_bytes(b"\x89HDF\r\n\x1a\n" + rel.encode() * 64)
    (run / f"{name}.txt").write_text("mintpy.troposphericDelay.method = gacos\n")
    return run


def monthly_dates(first: str = "2024-06-01", n: int = 24) -> list[str]:
    """`n` first-of-month ISO dates from `first` — 24 from 2024-06-01 end on 2026-05-01: a stack that
    meets the ≥ 24-epoch gate with no interval above 36 days (scripts/quality.py)."""
    y, m = int(first[:4]), int(first[5:7])
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}-01")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def twelve_day_dates(first: str = "2025-04-01", last: str = "2026-05-01") -> list[str]:
    """12-day revisit dates from `first`, closed with `last` (34 epochs by default)."""
    from datetime import date, timedelta
    d, end, out = date.fromisoformat(first), date.fromisoformat(last), []
    while d < end:
        out.append(d.isoformat())
        d += timedelta(days=12)
    return out + [last]


def measured_entry(code: str, tmp: Path, *, mode: str = "single_look", asc_dates=None, desc_dates=None) -> dict:
    """A REAL join_insar manifest entry (join_insar.measured_entry) over fake, hashed inputs. The
    default stacks meet the epoch gate (24 monthly ascending epochs 2024-06-01 … 2026-05-01)."""
    from scripts import join_insar
    aoi = aois.by_code(code)
    tmp.mkdir(parents=True, exist_ok=True)
    fp = tmp / f"{code}-footprints.parquet"
    fp.write_bytes(b"PAR1-footprints-" + code.encode())
    stacks = [(fake_mintpy_run(tmp, f"{code}_ASCENDING_57"),
               SimpleNamespace(orbit_direction="ASCENDING", dates=list(asc_dates or monthly_dates()),
                               coherence=np.array([[0.6, 0.7]])))]
    fused = {"mode": "los_1look", "decomposed_frac": 0.0}
    n_drift = 0
    if mode == "decomposition":
        stacks.append((fake_mintpy_run(tmp, f"{code}_DESCENDING_79"),
                       SimpleNamespace(orbit_direction="DESCENDING", dates=list(desc_dates or twelve_day_dates()),
                                       coherence=np.array([[0.6]]))))
        fused, n_drift = {"mode": "decomposed_2look", "decomposed_frac": 0.8}, 10
    # the pre-join gate records a real join keeps (scripts/_verify_prejoin.gate_record — the REAL gate code, here
    # on a plausible synthetic velocity field: GACOS, EPSG:4326, −5 … +1 mm/yr)
    from scripts import _verify_prejoin
    vel_m = np.linspace(-0.005, 0.001, 16).reshape(4, 4)
    gates = [_verify_prejoin.gate_record(run.name, "gacos", 4326, vel_m, st.dates) for run, st in stacks]
    return join_insar.measured_entry(aoi, fp_path=fp, stacks=stacks, fused=fused, n_drift=n_drift, gates=gates)


def make_measured_generation(data_dir: Path, template: Path, tmp: Path, *, code="huruma",
                             activate: bool = False) -> Path:
    """A generation whose `code` carries measured (single-look) InSAR, the others synthetic."""
    entries = synthetic_entries()
    entries[code] = measured_entry(code, tmp)
    return make_generation(data_dir, template, entries=entries,
                           mutate=lambda c: make_rows_external(c, code), activate=activate)
