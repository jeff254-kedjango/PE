"""Unmeasured buildings are "no data", never a measured zero.

A building with no coherent InSAR pixel (join_insar.py `dead` row) has no movement
reading. It used to be scored on a placeholder velocity of 0 — i.e. as a building
measured NOT to move — so it got a reassuringly low collapse score, ranked at the
bottom of its cohort / block, and painted green on the heat-map. These tests pin the
contract end to end on the backend:

  * scorer:   NaN velocity ⇒ no score (NaN), except an UNSAFE / AUTH_UNSAFE structural
              flag, whose floor still applies; a measured 0 mm/yr still scores normally
  * tier:     NaN velocity ⇒ no motion-derived tier; flag escalation (HIGH / CRITICAL)
              is unaffected
  * storage:  env_index rows carry NULL (not NaN, not 0) for "no score"
  * ranking:  unmeasured buildings are not ranked and don't shift measured ranks
  * blocks:   one unmeasured building can't mask a mover; an all-unmeasured block is NaN
  * serving:  the bundle carries NaN score + an explicit insar_measured=0 flag; the JSON
              endpoints return null and /risk-summary excludes and counts them
"""
import json
import math
import shutil
import struct
from datetime import date
from pathlib import Path

import duckdb
import numpy as np
import pytest

from scripts import postprocess as pp
from scripts.postprocess import (
    CLASS_INDETERMINATE,
    CLASS_MIXED_SIGNAL,
    CLASS_STABLE_ANCHOR,
    DANGER_CRITICAL,
    DANGER_HIGH,
    DANGER_STABLE,
    FAILURE_ELASTIC,
    STRUCT_AUTH_UNSAFE,
    STRUCT_AUTH_UNSAFE_FLOOR,
    STRUCT_CLEARED,
    STRUCT_NONE,
    STRUCT_UNSAFE,
    STRUCT_UNSAFE_FLOOR,
    composite_risk,
    danger_level,
)

NAN = float("nan")


def _risk(vel, *, flag=STRUCT_NONE, cls=CLASS_STABLE_ANCHOR, age=NAN):
    return composite_risk(
        soil_class="black_cotton", riparian_dist_m=200.0, shoreline_dist_m=None,
        vel=vel, v_ew=NAN if not math.isfinite(vel) else 0.0, accel=NAN, trend_slope=NAN,
        failure_mode=FAILURE_ELASTIC, classification=cls, fused_h_m=12.0,
        structural_flag_state=flag, flag_age_days=age,
    )


# ---- scorer -----------------------------------------------------------------

def test_measured_zero_velocity_is_a_valid_low_score():
    score = _risk(0.0)
    assert math.isfinite(score)
    assert 0.0 <= score < 0.1


def test_unmeasured_building_has_no_score():
    assert math.isnan(_risk(NAN, cls=CLASS_INDETERMINATE))


def test_unmeasured_is_never_scored_as_the_measured_zero():
    assert not (_risk(NAN, cls=CLASS_INDETERMINATE) == _risk(0.0))


@pytest.mark.parametrize("flag,floor", [
    (STRUCT_UNSAFE, STRUCT_UNSAFE_FLOOR),
    (STRUCT_AUTH_UNSAFE, STRUCT_AUTH_UNSAFE_FLOOR),
])
def test_unsafe_flag_still_floors_an_unmeasured_building(flag, floor):
    assert _risk(NAN, flag=flag, cls=CLASS_INDETERMINATE) == pytest.approx(floor)


def test_cleared_flag_does_not_turn_missing_data_into_a_low_score():
    assert math.isnan(_risk(NAN, flag=STRUCT_CLEARED, cls=CLASS_INDETERMINATE, age=0.0))


def test_measured_buildings_still_score_by_movement():
    # The new branch is only taken for non-finite vel; measured buildings keep the
    # movement-driven score (un-gated class, so the STABLE_ANCHOR cap doesn't flatten it).
    r = {v: _risk(v, cls=CLASS_MIXED_SIGNAL) for v in (0.0, -3.0, -12.0, -30.0, 2.0)}
    assert all(math.isfinite(x) for x in r.values())
    assert r[-30.0] > r[-12.0] > r[-3.0] > r[0.0]


# ---- absolute tier ----------------------------------------------------------

def _tier(vel, flag=STRUCT_NONE):
    return danger_level(vel=vel, v_ew=NAN, accel=NAN, failure_mode=FAILURE_ELASTIC,
                        classification=CLASS_INDETERMINATE, structural_flag_state=flag)


def test_unmeasured_tier_comes_only_from_structural_flags():
    assert _tier(NAN) == DANGER_STABLE            # "no motion signal" default (shown as NO DATA)
    assert _tier(NAN, STRUCT_UNSAFE) == DANGER_HIGH
    assert _tier(NAN, STRUCT_AUTH_UNSAFE) == DANGER_CRITICAL
    assert _tier(NAN, STRUCT_CLEARED) == DANGER_STABLE


def test_measured_movers_keep_their_tier():
    assert _tier(-30.0) == DANGER_CRITICAL
    assert _tier(-16.0) == DANGER_HIGH
    assert _tier(0.0) == DANGER_STABLE


# ---- env_index storage ------------------------------------------------------

def test_env_index_stores_null_not_zero_for_unmeasured():
    n = 3
    tbl, comp, dang = pp.synthesize_env_index_rows(
        aoi_code="t", building_ids=np.arange(n),
        soil_class=np.array(["black_cotton"] * n, dtype=object),
        riparian_dist_m=np.full(n, 200.0), shoreline_dist_m=np.full(n, np.nan),
        vel=np.array([0.0, np.nan, np.nan]),          # measured zero, unmeasured, unmeasured+UNSAFE
        v_ew=np.full(n, np.nan), accel=np.full(n, np.nan), trend_slope=np.full(n, np.nan),
        failure_mode=np.full(n, FAILURE_ELASTIC, dtype=np.uint8),
        classification=np.array([CLASS_STABLE_ANCHOR, CLASS_INDETERMINATE, CLASS_INDETERMINATE], dtype=np.uint8),
        fused_h_m=np.full(n, 10.0), periods=[date(2026, 1, 1)],
        structural_flag_state=np.array([STRUCT_NONE, STRUCT_NONE, STRUCT_UNSAFE], dtype=np.uint8),
    )
    stored = {r["building_id"]: r["composite_risk"] for r in tbl.to_pylist()}
    assert stored[0] is not None and math.isfinite(stored[0])
    assert stored[1] is None
    assert stored[2] == pytest.approx(STRUCT_UNSAFE_FLOOR)
    assert math.isfinite(comp[0]) and math.isnan(comp[1])
    assert list(dang) == [DANGER_STABLE, DANGER_STABLE, DANGER_HIGH]


# ---- percentile ranking -----------------------------------------------------

def test_unmeasured_is_not_ranked_and_does_not_shift_measured_ranks():
    comp = np.array([0.1, 0.5, 0.9, np.nan], dtype=np.float32)
    pct, _, _ = pp._cohort_percentiles(comp, np.full(4, np.nan, dtype=np.float32),
                                       np.full(4, 10.0, dtype=np.float32), ["s"] * 4)
    assert list(pct) == [0, 50, 100, 50]     # NaN → neutral 50 (shown as unranked in the UI)
    blk = pp._rank_within_groups(comp, np.zeros(4, dtype=np.int64), 1)
    assert list(blk) == [0, 50, 100, 50]


# ---- block aggregation ------------------------------------------------------

def test_one_unmeasured_building_cannot_mask_a_mover_in_its_block():
    agg = pp.aggregate_blocks(
        np.array([0, 0, 1, 1]), 3,
        np.array([-30.0, np.nan, np.nan, np.nan], dtype=np.float32),   # block 1: all unmeasured
        np.array([0.8, np.nan, np.nan, np.nan], dtype=np.float32),
        np.zeros(4, dtype=np.uint8),
    )
    assert agg["worst_velocity"][0] == pytest.approx(-30.0)   # was NaN → 0 ("stable")
    assert agg["mean_risk"][0] == pytest.approx(0.8)          # mean over measured only
    assert agg["max_risk"][0] == pytest.approx(0.8)
    assert math.isnan(agg["worst_velocity"][1])               # no data, not 0
    assert math.isnan(agg["mean_risk"][1]) and math.isnan(agg["max_risk"][1])
    assert agg["count"][1] == 2
    assert agg["worst_velocity"][2] == 0.0 and agg["count"][2] == 0   # empty block unchanged


# ---- serving layer ----------------------------------------------------------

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
    return {
        a["name"]: np.frombuffer(body[a["offset"]:a["offset"] + a["length"]],
                                 dtype="<" + a["dtype"]).reshape(a["shape"])
        for a in header["arrays"]
    }


@pytest.fixture()
def dead_building(tmp_path):
    """A throwaway copy of the demo DB in which one building is turned into exactly what
    the pipeline now writes for an unmeasured building: NULL σ, NaN velocity/coherence,
    NULL composite_risk."""
    if not _DB.exists():
        pytest.skip("demo.duckdb not built (python -m scripts.seed_synthetic)")
    copy = tmp_path / "demo.duckdb"
    shutil.copyfile(_DB, copy)      # (generation files are read-only; the copy must not be)
    con = duckdb.connect(str(copy))
    con.execute("LOAD spatial;")
    for t in ("buildings", "environmental_index", "subsidence_time_series"):
        con.execute(f"CREATE TABLE {t}_mat AS SELECT * FROM {t}")
        con.execute(f"DROP VIEW {t}")
        con.execute(f"ALTER TABLE {t}_mat RENAME TO {t}")
    aoi = con.execute("SELECT aoi_code FROM buildings ORDER BY aoi_code LIMIT 1").fetchone()[0]
    bid = con.execute("SELECT MIN(building_id) FROM buildings WHERE aoi_code = ?", [aoi]).fetchone()[0]
    con.execute("UPDATE buildings SET velocity_sigma_mm_yr = NULL, velocity_ew_sigma_mm_yr = NULL "
                "WHERE building_id = ?", [bid])
    con.execute("UPDATE environmental_index SET composite_risk = NULL WHERE building_id = ?", [bid])
    con.execute("UPDATE subsidence_time_series SET velocity_mm_yr = 'NaN'::DOUBLE, "
                "coherence = 'NaN'::DOUBLE WHERE building_id = ?", [bid])
    try:
        yield con, aoi, bid
    finally:
        con.close()


def test_bundle_marks_unmeasured_explicitly_and_serves_no_score(dead_building):
    from app import main as app_main
    con, aoi, bid = dead_building
    arrays = _decode(app_main._build_bundle(con, aoi))
    row = int(np.where(arrays["building_id"] == bid)[0][0])
    measured = arrays["insar_measured"]
    assert measured[row] == 0
    assert (np.delete(measured, row) == 1).all()
    assert math.isnan(arrays["composite_risk"][row])             # was risk_map default 0.0
    assert np.isfinite(np.delete(arrays["composite_risk"], row)).all()


def test_json_endpoints_return_null_and_summary_excludes_unmeasured(dead_building, monkeypatch):
    from app import main as app_main
    con, aoi, bid = dead_building
    monkeypatch.setattr(app_main.db, "con", con)
    monkeypatch.setattr(app_main.db, "aoi_codes", {aoi})

    total, measured_avg = con.execute(
        "SELECT COUNT(*), AVG(latest_composite_risk) FROM v_building_latest "
        "WHERE aoi_code = ? AND building_id <> ?", [aoi, bid]).fetchone()
    s = app_main.risk_summary(aoi=aoi)
    assert s["n_unmeasured"] == 1
    assert s["n_buildings"] == total + 1
    assert s["avg_composite_risk"] == pytest.approx(measured_avg)
    assert all(v is None or math.isfinite(v) for v in s.values() if isinstance(v, float))

    lon, lat = con.execute(
        "SELECT ST_X(ST_Centroid(geom)), ST_Y(ST_Centroid(geom)) FROM buildings WHERE building_id = ?",
        [bid]).fetchone()
    rows = app_main.buildings_in_bbox(
        aoi=aoi, minlon=lon - 1e-4, minlat=lat - 1e-4, maxlon=lon + 1e-4, maxlat=lat + 1e-4, limit=50,
    )
    dead = [b for b in rows if b.building_id == bid]
    assert dead and dead[0].latest_composite_risk is None
    assert dead[0].latest_velocity_mm_yr is None and dead[0].latest_coherence is None
    json.dumps([b.model_dump() for b in rows], allow_nan=False)   # strict JSON serialisable


def test_an_unmeasured_building_has_no_tier_in_the_bundle_unless_a_structural_flag_gives_one(dead_building):
    """2026-12-05: a building without a measured pixel and without an UNSAFE / AUTH_UNSAFE flag is served with
    danger_level DANGER_NO_DATA (255) — whether the generation stores NULL (joins since then) or the legacy 0."""
    from app import main as app_main
    con, aoi, bid = dead_building
    for stored in (0, None):
        con.execute("UPDATE buildings SET danger_level = ?, structural_flag_state = 0 WHERE building_id = ?", [stored, bid])
        arrays = _decode(app_main._build_bundle(con, aoi))
        row = int(np.where(arrays["building_id"] == bid)[0][0])
        assert arrays["danger_level"][row] == app_main.DANGER_NO_DATA == 255
        assert (np.delete(arrays["danger_level"], row) <= 4).all()      # measured buildings keep their tier
    # a CLEARED flag (1) gives no tier either; an UNSAFE flag (2) keeps the tier the flag set (HIGH)
    con.execute("UPDATE buildings SET danger_level = 0, structural_flag_state = 1 WHERE building_id = ?", [bid])
    arrays = _decode(app_main._build_bundle(con, aoi))
    assert arrays["danger_level"][int(np.where(arrays["building_id"] == bid)[0][0])] == 255
    con.execute("UPDATE buildings SET danger_level = 3, structural_flag_state = 2 WHERE building_id = ?", [bid])
    arrays = _decode(app_main._build_bundle(con, aoi))
    assert arrays["danger_level"][int(np.where(arrays["building_id"] == bid)[0][0])] == 3
