"""The served AOI bundle is byte-identical to the per-building builder it replaced
(tests/_bundle_reference.py, frozen from 7d30e6f): same arrays, dtypes, NULL defaults, rings, header
and therefore the same ETag — on the seeded fixture AND on rows exercising every NULL / NaN default
(unmeasured buildings, missing heights, flags, soil, coherence and environmental rows)."""
from __future__ import annotations

import shutil

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scripts import datasets

from . import _bundle_reference as reference
from ._dataset_helpers import TEMPLATE_AOIS, template  # noqa: F401 (template is a fixture)


def _db(tmp_path, template, mutate=None):
    gen = tmp_path / "gen"
    shutil.copytree(template, gen / "parquet")
    datasets.unseal_copy(gen / "parquet")
    if mutate:
        mutate(gen / "parquet")
    datasets.build_database(gen, "gen-equivalence", "now")
    con = datasets.connect_generation_db(gen / "demo.duckdb")
    datasets.load_spatial(con)
    return con


def _set(path, **cols):
    t = pq.read_table(path)
    for name, fn in cols.items():
        i = t.schema.get_field_index(name)
        t = t.set_column(i, name, fn(t.column(name), t.schema.field(i).type, t.num_rows))
    pq.write_table(t, path)


def _null_every_third(col, typ, n):
    vals = col.to_pylist()
    return pa.array([None if i % 3 == 0 else v for i, v in enumerate(vals)], typ)


def _nan_every_third(col, typ, n):
    vals = col.to_pylist()
    return pa.array([float("nan") if i % 3 == 0 else v for i, v in enumerate(vals)], typ)


def _edge_cases(parquet):
    b = parquet / "buildings" / "aoi=huruma" / "data.parquet"
    nullable = ["height_m", "insar_height_m", "insar_height_sigma_m", "fused_height_m", "height_imputed",
                "insar_pixel_share", "n_floors", "soil_class", "riparian_dist_m", "shoreline_dist_m",
                "reclaimed_land", "classification", "velocity_accel_mm_yr2", "trend_slope_mm_yr",
                "seasonal_amplitude_mm", "trend_r2", "failure_mode", "danger_level", "velocity_sigma_mm_yr",
                "velocity_ew_sigma_mm_yr", "cohort_composite_pct", "cohort_shear_pct", "cohort_size",
                "block_id", "cohort_block_pct", "closure_rms_rad", "dem_err_m", "dem_err_flag",
                "structural_flag_state"]
    _set(b, **{c: _null_every_third for c in nullable})
    _set(b, velocity_accel_mm_yr2=lambda c, t, n: pa.array(
        [float("nan") if i % 5 == 0 else v for i, v in enumerate(c.to_pylist())], t))
    s = parquet / "subsidence" / "aoi=huruma" / "data.parquet"
    _set(s, velocity_mm_yr=_nan_every_third, displacement_mm=_nan_every_third, coherence=_nan_every_third)
    e = parquet / "env_index" / "aoi=huruma" / "data.parquet"
    t = pq.read_table(e)
    first = t.column("building_id")[0].as_py()
    keep = np.asarray(t.column("building_id").to_numpy() != first)          # one building has no row
    t = t.filter(pa.array(keep))
    risk = t.column("composite_risk").to_pylist()
    i = t.schema.get_field_index("composite_risk")
    t = t.set_column(i, "composite_risk", pa.array([None if k % 7 == 0 else v for k, v in enumerate(risk)],
                                                     t.schema.field(i).type))
    pq.write_table(t, e)
    c = parquet / "coh_series" / "aoi=huruma" / "data.parquet"
    t = pq.read_table(c)
    pq.write_table(t.slice(1).replace_schema_metadata(t.schema.metadata), c)  # first building: no blob


@pytest.mark.parametrize("variant", ["seeded", "edge-cases"])
def test_vectorized_bundle_is_byte_identical_to_the_per_building_builder(tmp_path, template, variant):
    from app import main
    con = _db(tmp_path, template, _edge_cases if variant == "edge-cases" else None)
    try:
        for code in TEMPLATE_AOIS:
            prov = {"status": "synthetic", "generation_id": "gen-x", "layers": {"velocity": "synthetic"},
                    "processing_mode": "none"}
            assert main._build_bundle(con, code, prov) == reference._build_bundle(con, code, prov), code
            assert main._build_bundle(con, code, None) == reference._build_bundle(con, code, None), code
            # with an identity map: linked, unresolved, and two records linked to ONE wsp_id (kept apart)
            ids = [r[0] for r in con.execute("SELECT building_id FROM buildings WHERE aoi_code = ? ORDER BY 1 LIMIT 5",
                                             [code]).fetchall()]
            links = {(code, ids[0]): "wsp:building:01HZZZZZZZZZZZZZZZZZZZZZZA",
                     (code, ids[2]): "wsp:building:01HZZZZZZZZZZZZZZZZZZZZZZB",
                     (code, ids[3]): "wsp:building:01HZZZZZZZZZZZZZZZZZZZZZZA", ("other", ids[1]): "wsp:building:01HZZZZZZZZZZZZZZZZZZZZZZC"}
            assert (main._build_bundle(con, code, prov, links, "note")
                    == reference._build_bundle(con, code, prov, links, "note")), code
    finally:
        con.close()
