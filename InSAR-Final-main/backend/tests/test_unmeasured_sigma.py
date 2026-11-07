"""An unmeasured building must never be served as a perfectly measured one.

The pipeline stores velocity_sigma_mm_yr = NULL for a building with no coherent InSAR
pixel ("dead" row — join_insar.py). Its danger tier was computed on a placeholder
velocity of 0 and lands on STABLE, so σ is the only thing that tells the frontend "this
STABLE is not an observation". Serving NULL σ as 0.0 erased that: the sidebar showed a
green "Ground stable" badge with a perfect-confidence pill. σ must arrive as NaN.
"""
import json
import shutil
import struct
from pathlib import Path

import duckdb
import numpy as np
import pytest

from app import main as app_main

def _active_db() -> Path:
    """The ACTIVE dataset generation's database (scripts/datasets.py); the legacy unversioned
    data/demo.duckdb only when no generation was ever published."""
    from scripts import datasets
    return datasets.active_db_path() or (Path(__file__).resolve().parents[1] / "data" / "demo.duckdb")


_DB = _active_db()


def _decode(payload: bytes) -> dict[str, np.ndarray]:
    (hlen,) = struct.unpack("<I", payload[:4])
    header = json.loads(payload[4:4 + hlen])
    body = payload[4 + hlen:]
    out = {}
    for a in header["arrays"]:
        raw = body[a["offset"]:a["offset"] + a["length"]]
        out[a["name"]] = np.frombuffer(raw, dtype="<" + a["dtype"]).reshape(a["shape"])
    return out


@pytest.fixture()
def con(tmp_path):
    if not _DB.exists():
        pytest.skip("demo.duckdb not built (python -m scripts.seed_synthetic)")
    copy = tmp_path / "demo.duckdb"
    shutil.copyfile(_DB, copy)      # (generation files are read-only; the copy must not be)
    c = duckdb.connect(str(copy))
    c.execute("LOAD spatial;")   # same as the app (main.py lifespan)
    try:
        yield c
    finally:
        c.close()


def test_null_sigma_is_served_as_nan_not_zero(con):
    aoi = con.execute("SELECT aoi_code FROM buildings LIMIT 1").fetchone()[0]
    bid = con.execute(
        "SELECT building_id FROM buildings WHERE aoi_code = ? ORDER BY building_id LIMIT 1",
        [aoi],
    ).fetchone()[0]
    # `buildings` is a view in the demo DB; materialise it in this throwaway copy so one
    # row can be turned into a "dead" (unmeasured) building.
    con.execute("CREATE TABLE buildings_mat AS SELECT * FROM buildings")
    con.execute("DROP VIEW buildings")
    con.execute("ALTER TABLE buildings_mat RENAME TO buildings")
    con.execute(
        "UPDATE buildings SET velocity_sigma_mm_yr = NULL, velocity_ew_sigma_mm_yr = NULL "
        "WHERE building_id = ?", [bid],
    )

    arrays = _decode(app_main._build_bundle(con, aoi))
    row = int(np.where(arrays["building_id"] == bid)[0][0])
    assert np.isnan(arrays["velocity_sigma_mm_yr"][row])
    assert np.isnan(arrays["velocity_ew_sigma_mm_yr"][row])
    # every other (measured) building keeps a finite σ
    others = np.delete(arrays["velocity_sigma_mm_yr"], row)
    assert np.isfinite(others).all()
