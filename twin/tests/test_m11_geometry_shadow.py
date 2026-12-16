"""M11 — shadow, sunlight and separation geometry (twin/urban/geometry.py, analysis.py) on ISOLATED SYNTHETIC
fixtures. Every footprint here is a TEST-ONLY box built in a local frame; none is a real building, and nothing here is
real-data evidence. No database."""
from __future__ import annotations

import datetime as dt
import math

import pytest

from PE.twin.urban import analysis as A
from PE.twin.urban import contract as C
from PE.twin.urban import geometry as G
from PE.twin.urban import solar as S

UTC = dt.timezone.utc
ORIGIN = (36.80, -1.30)          # an arbitrary test origin: no real place is represented
FRAME = G.LocalFrame(*ORIGIN)


def box(x: float, y: float, w: float, h: float) -> dict:
    """TEST-ONLY footprint: an axis-aligned w × h metre box with its south-west corner at (x, y) of the test frame."""
    ring = [FRAME.to_lonlat(x, y), FRAME.to_lonlat(x + w, y), FRAME.to_lonlat(x + w, y + h), FRAME.to_lonlat(x, y + h)]
    ring = [list(p) for p in ring] + [list(ring[0])]
    return {"type": "Polygon", "coordinates": [ring]}


def building(bid: str, geom: dict, *, height=None, sigma=None, kind="measured", rmse=None, basis=None, admitted=True,
             synthetic=False) -> dict:
    h = None if height is None else {"value_m": height, "sigma_m": sigma, "height_kind": kind, "source": "test fixture"}
    return {"id": bid, "geometry": geom, "height": h, "positional": {"rmse_m": rmse, "basis": basis},
            "identity": {"status": "synthetic" if synthetic else ("admitted" if admitted else "not_admitted"),
                         "admitted": admitted, "synthetic": synthetic}, "provenance": "test fixture"}


# ---- local frame -----------------------------------------------------------------------------------------------------
def test_local_frame_matches_published_degree_lengths_at_the_equator():
    f = G.LocalFrame(0.0, 0.0)
    # 1° of latitude at the equator = 110 574 m and 1° of longitude = 111 320 m (WGS 84; standard published values)
    assert f.ky == pytest.approx(110574.3, abs=0.5)
    assert f.kx == pytest.approx(111319.5, abs=0.5)
    x, y = FRAME.to_xy(*FRAME.to_lonlat(123.4, -567.8))
    assert (x, y) == pytest.approx((123.4, -567.8), abs=1e-6)


def test_polygon_area_distance_and_containment():
    sq = [[(0, 0), (10, 0), (10, 10), (0, 10)]]
    assert G.polygon_area(sq) == pytest.approx(100.0)
    assert G.polygon_area([sq[0], [(2, 2), (4, 2), (4, 4), (2, 4)]]) == pytest.approx(96.0)
    assert G.polygon_distance(sq, [[(15, 0), (20, 0), (20, 10), (15, 10)]]) == pytest.approx(5.0)
    assert G.polygon_distance(sq, [[(13, 14), (20, 14), (20, 20), (13, 20)]]) == pytest.approx(5.0)   # corner to corner 3-4-5
    assert G.polygon_distance(sq, [[(5, 5), (20, 5), (20, 20), (5, 20)]]) == 0.0                        # overlapping
    assert G.polygon_distance(sq, [[(2, 2), (3, 2), (3, 3), (2, 3)]]) == 0.0                            # contained
    assert G.point_in_polygon((3, 3), [sq[0], [(2, 2), (4, 2), (4, 4), (2, 4)]]) is False               # in a hole


def test_ray_entry_distance():
    sq = [[(10, -5), (20, -5), (20, 5), (10, 5)]]
    assert G.ray_entry_distance((0, 0), (1, 0), sq) == pytest.approx(10.0)
    assert G.ray_entry_distance((0, 0), (-1, 0), sq) is None
    assert G.ray_entry_distance((15, 0), (1, 0), sq) == 0.0


# ---- shadow geometry -------------------------------------------------------------------------------------------------
def test_shadow_length_is_height_over_tan_elevation_and_points_away_from_the_sun():
    when = dt.datetime(2026, 12, 16, 7, 0, tzinfo=UTC)
    b = building("t1", box(0, 0, 10, 10), height=12.0, sigma=0.5)
    out = A.shadows([b], when, terrain_kind=C.TERRAIN_DTM)
    sun = out["sun"]
    f = out["features"][0]
    expected = 12.0 / math.tan(math.radians(sun["apparent_elevation_deg"]))
    assert f["shadow_length_m"] == pytest.approx(expected, abs=0.01)
    assert f["shadow_azimuth_deg"] == pytest.approx((sun["azimuth_deg"] + 180) % 360, abs=1e-3)
    assert f["quality"] == C.VERIFIED and f["measurement_kind"] == "geometric"
    assert f["legal_status"] == C.LEGAL_STATUS
    assert f["lod"]["lod"].startswith("LoD1") and "no LoD2" in f["lod"]["lod_note"]
    # the drawn outline: footprint + translated footprint + one quad per edge
    assert len(f["shadow_parts"][0]) == 2 + 4


def test_sweep_parts_union_area_for_a_box_equals_minkowski_area():
    ring = [(0, 0), (10, 0), (10, 10), (0, 10)]
    v = (6.0, 8.0)
    parts = G.sweep_parts(ring, v)
    # Minkowski sum of a 10 × 10 square with a segment (6, 8): area = 100 + |v × e1|·10 + |v × e2|·10 = 100 + 80 + 60
    xs = [p for part in parts for p in part]
    assert min(x for x, _ in xs) == 0 and max(x for x, _ in xs) == 16 and max(y for _, y in xs) == 18
    quads = parts[2:]
    assert sum(abs(G.ring_area(q)) for q in quads) == pytest.approx(2 * (80 + 60))


def test_a_point_behind_a_tall_building_is_shadowed_and_in_front_is_not():
    # sun due north at elevation e: the shadow falls south. Build the sun by hand for an exact test.
    sun = S.SunPosition(julian_day=0, declination_deg=0, right_ascension_deg=0, apparent_longitude_deg=0,
                        equation_of_time_min=0, hour_angle_deg=0, zenith_deg=45, elevation_deg=45,
                        apparent_elevation_deg=45.0, azimuth_deg=0.0)
    caster = A.Prepared(building("c", box(-5, 0, 10, 10), height=10.0, sigma=0.3), FRAME, C.TERRAIN_DTM)
    # south of the building, 9 m from its south wall: tan(45°)·9 = 9 ≤ 10 → shadowed; 11 m: 11 > 10 → lit
    assert A.shadowed_by(FRAME.to_xy(*FRAME.to_lonlat(0, -9)), 0.0, [caster], sun) == "c"
    assert A.shadowed_by(FRAME.to_xy(*FRAME.to_lonlat(0, -11)), 0.0, [caster], sun) is None
    assert A.shadowed_by((0.0, 15.0), 0.0, [caster], sun) is None                      # north side: sun side
    # terrain: a receiver 2 m higher (genuine DTM) sees the shadow shorten by 2 m
    assert A.shadowed_by((0.0, -9.0), 2.0, [caster], sun) is None


def test_direct_sun_hours_drop_in_a_courtyard_and_are_deterministic():
    day = dt.date(2026, 6, 21)
    lon, lat = FRAME.to_lonlat(0, 0)
    open_ground = A.sunlight_hours(lon, lat, day, [], terrain_kind=C.TERRAIN_DTM, empty_means_open=True)
    assert open_ground["direct_sun_hours"] == pytest.approx(open_ground["sun_above_horizon_hours"])
    assert 11.5 < open_ground["sun_above_horizon_hours"] < 12.6                     # near the equator: ~12 h
    walls = [building("n", box(-20, 6, 40, 4), height=20.0, sigma=0.5), building("s", box(-20, -10, 40, 4), height=20.0, sigma=0.5),
             building("e", box(6, -6, 4, 12), height=20.0, sigma=0.5), building("w", box(-10, -6, 4, 12), height=20.0, sigma=0.5)]
    court = A.sunlight_hours(lon, lat, day, walls, terrain_kind=C.TERRAIN_DTM)
    assert court["direct_sun_hours"] < open_ground["direct_sun_hours"] / 2
    assert court["quality"] == C.VERIFIED
    assert A.sunlight_hours(lon, lat, day, walls, terrain_kind=C.TERRAIN_DTM) == court
    # without the caller's statement that the scene is complete, an empty neighbourhood gives no value
    unknown = A.sunlight_hours(lon, lat, day, [], terrain_kind=C.TERRAIN_DTM)
    assert unknown["quality"] == C.DATA_BLOCKED and unknown["direct_sun_hours"] is None


def test_sunlight_with_a_height_less_neighbour_follows_the_conservative_rule():
    """contract.UNKNOWN_HEIGHT_RULE: a height-less building ON a sun ray of the day withholds the point's value (only
    that point; bounds given); one that no sun ray crosses cannot change the value, which is computed from the
    buildings with heights. 16 December at 1.3° S: the sun stays in the southern half of the sky (azimuth ~113°–247°)."""
    day = dt.date(2026, 12, 16)
    lon, lat = FRAME.to_lonlat(0, 0)
    caster = building("h", box(8, -4, 5, 5), height=9.0, sigma=0.5)
    alone = A.sunlight_hours(lon, lat, day, [caster])
    north = A.sunlight_hours(lon, lat, day, [caster, building("n", box(-5, 20, 10, 5))])      # never on a sun ray
    assert north["direct_sun_hours"] == alone["direct_sun_hours"] is not None
    assert north["quality"] == alone["quality"] == C.INDICATIVE                               # DSM ≠ DTM only
    assert north["buildings_without_usable_height"] == 1 and north["obstruction_check"]["undetermined_samples"] == 0
    assert north["quality_by_input"]["height"] == C.VERIFIED
    assert any("cannot change the value" in r for r in north["quality_reasons"])
    south = A.sunlight_hours(lon, lat, day, [caster, building("s", box(-5, -25, 10, 5))])     # on the noon sun ray
    assert south["quality"] == C.DATA_BLOCKED and south["direct_sun_hours"] is None and south["value_withheld"]
    assert south["obstruction_check"]["could_obstruct"][0]["id"] == "s" and south["obstruction_check"]["undetermined_samples"] > 0
    b = south["direct_sun_hours_bounds"]
    assert b["min"] < b["max"] <= alone["direct_sun_hours"] + 1e-9 and south["sun_above_horizon_hours"] > 11
    inside = A.sunlight_hours(*FRAME.to_lonlat(7, 7), dt.date(2026, 6, 21), [building("h", box(5, 5, 5, 5), height=9.0, sigma=0.5)])
    assert inside["quality"] == C.DATA_BLOCKED and "inside building footprint" in inside["quality_reasons"][0]


def test_night_and_empty_area():
    night = A.shadows([building("t", box(0, 0, 5, 5), height=6.0, sigma=0.5)], dt.datetime(2026, 6, 21, 21, 0, tzinfo=UTC))
    assert night["features"][0]["shadow_length_m"] is None and night["features"][0]["quality"] == C.DATA_BLOCKED
    empty = A.shadows([], dt.datetime(2026, 6, 21, 9, 0, tzinfo=UTC))
    assert empty["quality"] == C.DATA_BLOCKED and empty["features"] == []


# ---- separation ------------------------------------------------------------------------------------------------------
def test_separation_metre_level_only_with_rmse_le_1m_and_a_basis():
    a = building("a", box(0, 0, 10, 10), rmse=0.4, basis="test reference sample")
    b = building("b", box(13.26, 0, 10, 10), rmse=0.3, basis="test reference sample")
    out = A.separation([a, b])
    p = out["pairs"][0]
    assert p["distance_m"] == pytest.approx(3.3, abs=1e-9) and p["resolution_m"] == 0.1
    assert p["uncertainty_m"] == pytest.approx(0.5, abs=1e-9) and p["quality"] == C.VERIFIED
    assert out["nearest"][0]["nearest_id"] == "b"
    # no RMSE → indicative, whole metres
    out = A.separation([building("a", box(0, 0, 10, 10)), building("b", box(13.26, 0, 10, 10))])
    p = out["pairs"][0]
    assert p["distance_m"] == 3.0 and p["resolution_m"] == 1.0 and p["quality"] == C.INDICATIVE and p["uncertainty_m"] is None
    assert any("not assessed" in r for r in p["quality_reasons"])
    # RMSE 2.4 m → indicative, reported to 3 m
    out = A.separation([building("a", box(0, 0, 10, 10), rmse=2.4, basis="ref"), building("b", box(14.0, 0, 10, 10), rmse=0.5, basis="ref")])
    assert out["pairs"][0]["resolution_m"] == 3.0 and out["pairs"][0]["distance_m"] == 3.0
    assert out["pairs"][0]["quality"] == C.INDICATIVE


def test_separation_of_synthetic_or_unadmitted_footprints_is_never_verified():
    out = A.separation([building("a", box(0, 0, 5, 5), rmse=0.2, basis="r", synthetic=True),
                        building("b", box(7, 0, 5, 5), rmse=0.2, basis="r")])
    assert out["pairs"][0]["quality"] == C.NOT_VERIFIED and C.SYNTHETIC_REASON in out["pairs"][0]["quality_reasons"]
    out = A.separation([building("a", box(0, 0, 5, 5), rmse=0.2, basis="r", admitted=False),
                        building("b", box(7, 0, 5, 5), rmse=0.2, basis="r")])
    assert out["pairs"][0]["quality"] == C.NOT_VERIFIED and C.NOT_ADMITTED_REASON in out["pairs"][0]["quality_reasons"]
    assert A.separation([building("a", box(0, 0, 5, 5))])["quality"] == C.DATA_BLOCKED


def test_far_pairs_are_not_listed_and_touching_is_zero():
    out = A.separation([building("a", box(0, 0, 5, 5)), building("b", box(5, 0, 5, 5)), building("c", box(100, 0, 5, 5))],
                       max_distance_m=20)
    assert [(p["a"], p["b"], p["distance_m"], p["touching_or_overlapping"]) for p in out["pairs"]] == [("a", "b", 0.0, True)]


def test_parcel_distance_requires_parcels_and_never_states_compliance():
    blocked = A.parcel_distances([building("a", box(0, 0, 5, 5))], [])
    assert blocked["quality"] == C.DATA_BLOCKED and blocked["distances"] == []
    parcel = {"id": "p", "geometry": box(-3, -3, 20, 20), "identity": {"admitted": True, "synthetic": True},
              "positional": {"rmse_m": None, "basis": None}}
    out = A.parcel_distances([building("a", box(0, 0, 5, 5))], [parcel])
    d = out["distances"][0]
    assert d["distance_to_parcel_boundary_m"] == 3.0 and d["quality"] == C.NOT_VERIFIED
    text = repr(out).lower()
    assert "compliant" not in text.replace("compliance with planning", "") and d["legal_status"] == C.LEGAL_STATUS
