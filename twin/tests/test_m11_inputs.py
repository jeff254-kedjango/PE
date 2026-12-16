"""M11 — the independent effect of each input: changing ONE input changes only the products that depend on it
(solar position, per-building shadow, sunlight at a point, separation, building-to-parcel distance, privacy gate,
DSM surface elevation). Every footprint, height, parcel and terrain here is a TEST-ONLY fixture in an arbitrary local
frame; none represents a real building or place, and nothing here is real-data evidence. No database (the ward /
county boundary inputs are exercised through the API on disposable PostgreSQL in test_m11_api.py)."""
from __future__ import annotations

import copy
import datetime as dt
import json

import pytest

from PE.twin.urban import analysis as A
from PE.twin.urban import contract as C
from PE.twin.urban import geometry as G
from PE.twin.urban import surface as SF

from . import inventory_fixture as F
from . import tiles3d_support as TS

UTC = dt.timezone.utc
ORIGIN = (36.81, -1.29)                 # inside the fixture Nairobi box of inventory_fixture — not a real site
FRAME = G.LocalFrame(*ORIGIN)
AT = dt.datetime(2026, 12, 16, 9, 0, tzinfo=UTC)
DAY = dt.date(2026, 12, 16)


def box(x, y, w, h) -> dict:
    ring = [FRAME.to_lonlat(x, y), FRAME.to_lonlat(x + w, y), FRAME.to_lonlat(x + w, y + h), FRAME.to_lonlat(x, y + h)]
    return {"type": "Polygon", "coordinates": [[list(p) for p in ring] + [list(ring[0])]]}


def rec(bid, geom, *, height=12.0, sigma=0.5, kind="measured", admitted=True, rmse=0.4, basis="TEST FIXTURE basis"):
    h = None if height is None else {"value_m": height, "sigma_m": sigma, "height_kind": kind, "source": "TEST FIXTURE"}
    return {"id": bid, "geometry": geom, "height": h, "positional": {"rmse_m": rmse, "basis": basis},
            "identity": {"status": "admitted" if admitted else "not_admitted", "admitted": admitted, "synthetic": False},
            "provenance": "TEST FIXTURE (labelling-logic test only; not real data)"}


BASE = {"a": rec("a", box(0, 10, 10, 10)), "b": rec("b", box(14, 10, 10, 10)),
        "parcel": rec("p", box(-4, 6, 40, 20), height=None)}
POINT = FRAME.to_lonlat(5, -6)            # 16 m south of a: a's shadow can reach it only with a low sun


def products(inputs: dict, *, terrain=C.TERRAIN_DSM_ONLY, parcels=True, evidence=None) -> dict:
    """Every product's (quality, value) for one set of inputs."""
    bs = [inputs["a"], inputs["b"]]
    sh = {f["id"]: f for f in A.shadows(bs, AT, terrain_kind=terrain)["features"]}
    sl = A.sunlight_hours(*POINT, DAY, bs, terrain_kind=terrain)
    sep = A.separation(bs, max_distance_m=10)
    pd = A.parcel_distances(bs, [inputs["parcel"]] if parcels else [])
    pv = C.privacy_gate(evidence or {})
    sun = A.sun_answer(AT, ORIGIN[1], ORIGIN[0])
    pair = sep["pairs"][0]
    return {
        "sun": (sun["quality"], sun["sun"]["azimuth_deg"]),
        "shadow_a": (sh["a"]["quality"], sh["a"]["shadow_length_m"]),
        "shadow_b": (sh["b"]["quality"], sh["b"]["shadow_length_m"]),
        "sunlight": (sl["quality"], sl["direct_sun_hours"]),
        "separation": (pair["quality"], pair["distance_m"], pair["resolution_m"]),
        "setbacks": (pd["quality"], json.dumps([d["distance_to_parcel_boundary_m"] for d in pd["distances"]])),
        "privacy": (pv[1], pv[0]),
    }


BASELINE = products(BASE)


def changed(other: dict) -> set:
    return {k for k in BASELINE if BASELINE[k] != other[k]}


def test_baseline_has_a_value_for_every_product_except_privacy():
    assert BASELINE["sun"][0] == C.VERIFIED
    assert BASELINE["shadow_a"][0] == C.INDICATIVE and BASELINE["shadow_a"][1] > 0       # DSM ≠ DTM only
    assert BASELINE["separation"] == (C.VERIFIED, 4.0, 0.1)
    assert BASELINE["setbacks"][0] == C.VERIFIED and BASELINE["sunlight"][1] is not None
    assert BASELINE["privacy"] == (C.DATA_BLOCKED, "data_blocked")


def test_admission_changes_identity_labels_only_never_values():
    x = copy.deepcopy(BASE)
    x["a"]["identity"] = {"status": "not_admitted", "admitted": False, "synthetic": False}
    p = products(x)
    assert changed(p) == {"shadow_a", "sunlight", "separation", "setbacks"}
    for k in ("shadow_a", "sunlight", "separation", "setbacks"):
        assert p[k][0] == C.NOT_VERIFIED and p[k][1:] == BASELINE[k][1:], k        # same value, identity label only


def test_a_missing_source_height_blocks_that_buildings_shadow_only():
    x = copy.deepcopy(BASE)
    x["a"]["height"] = None
    p = products(x)
    assert p["shadow_a"] == (C.DATA_BLOCKED, None)
    assert p["shadow_b"] == BASELINE["shadow_b"] and p["separation"] == BASELINE["separation"]
    assert p["setbacks"] == BASELINE["setbacks"] and p["sun"] == BASELINE["sun"]
    # the point's sunlight: building a lies north of the point and no December sun ray crosses it → still computed
    assert p["sunlight"][1] is not None
    assert changed(p) <= {"shadow_a", "sunlight"}
    nominal = copy.deepcopy(BASE)
    nominal["a"]["height"] = {"value_m": 3.0, "height_kind": "nominal"}                  # a drawing height: never used
    assert products(nominal)["shadow_a"] == (C.DATA_BLOCKED, None)


def test_a_source_reported_height_without_sigma_is_indicative_and_named():
    x = copy.deepcopy(BASE)
    x["a"]["height"] = {"value_m": 12.0, "sigma_m": None, "height_kind": "source_reported", "source": "TEST FIXTURE source"}
    p = products(x)
    assert changed(p) <= {"shadow_a", "sunlight"} and p["shadow_a"] == (C.INDICATIVE, BASELINE["shadow_a"][1])
    f = next(f for f in A.shadows([x["a"]], AT)["features"])
    assert f["quality_by_input"]["height"] == C.INDICATIVE and f["inputs"][0]["height_source"] == "TEST FIXTURE source"
    assert any("source-reported" in r for r in f["quality_reasons"]) and any("σ not stated" in r for r in f["quality_reasons"])


def test_sigma_changes_the_height_component_only():
    x = copy.deepcopy(BASE)
    x["a"]["height"]["sigma_m"] = 2.5
    dtm = products(x, terrain=C.TERRAIN_DTM)
    base_dtm = products(BASE, terrain=C.TERRAIN_DTM)
    assert base_dtm["shadow_a"][0] == C.VERIFIED and dtm["shadow_a"] == (C.INDICATIVE, base_dtm["shadow_a"][1])
    assert {k for k in base_dtm if base_dtm[k] != dtm[k]} <= {"shadow_a", "sunlight"}
    assert dtm["separation"] == base_dtm["separation"] and dtm["setbacks"] == base_dtm["setbacks"]


def test_dsm_versus_dtm_changes_the_ground_dependent_products_only():
    dtm = products(BASE, terrain=C.TERRAIN_DTM)
    assert changed(dtm) == {"shadow_a", "shadow_b", "sunlight"}
    assert dtm["shadow_a"] == (C.VERIFIED, BASELINE["shadow_a"][1])
    f = A.shadows([BASE["a"]], AT)["features"][0]
    assert f["quality_by_input"] == {"identity": C.VERIFIED, "height": C.VERIFIED, "terrain": C.INDICATIVE,
                                     "solar": C.VERIFIED}


def test_positional_rmse_changes_separation_and_setbacks_only():
    x = copy.deepcopy(BASE)
    x["a"]["positional"] = {"rmse_m": None, "basis": None}
    p = products(x)
    assert changed(p) == {"separation", "setbacks"}
    assert p["separation"] == (C.INDICATIVE, 4.0, 1.0)                                    # whole metres, indicative
    y = copy.deepcopy(BASE)
    y["a"]["positional"] = {"rmse_m": 2.4, "basis": "TEST FIXTURE basis"}
    assert products(y)["separation"][2] == 3.0                                            # coarser than the RMSE
    z = copy.deepcopy(BASE)
    z["a"]["positional"] = {"rmse_m": 0.3, "basis": None}                                 # no basis → not accepted
    assert products(z)["separation"][0] == C.INDICATIVE


def test_parcels_change_setbacks_only():
    p = products(BASE, parcels=False)
    assert changed(p) == {"setbacks"} and p["setbacks"][0] == C.DATA_BLOCKED


def test_window_and_floor_evidence_change_privacy_only():
    one = products(BASE, evidence={"window_openings": True})
    assert changed(one) == set() and one["privacy"][0] == C.DATA_BLOCKED                  # both are needed
    both = products(BASE, evidence={"window_openings": True, "floor_levels": True})
    assert changed(both) == {"privacy"} and both["privacy"] == (C.NOT_VERIFIED, "evidence_present")


def test_no_building_data_never_touches_the_solar_position():
    assert A.sun_answer(AT, ORIGIN[1], ORIGIN[0])["quality"] == C.VERIFIED
    empty = A.shadows([], AT)
    assert empty["quality"] == C.DATA_BLOCKED                                             # no building: nothing cast
    assert A.sun_answer(AT, ORIGIN[1], ORIGIN[0])["sun"]["azimuth_deg"] == BASELINE["sun"][1]


def test_a_blocked_building_never_blocks_the_collection():
    x = copy.deepcopy(BASE)
    x["a"]["height"] = None
    out = A.shadows([x["a"], x["b"]], AT)
    assert out["quality"] == C.INDICATIVE and not out["value_withheld"]
    assert out["counts"][C.DATA_BLOCKED] == 1 and out["height_quality_counts"][C.DATA_BLOCKED] == 1
    assert "not affected" in out["quality_reasons"][0]


# ---- the DSM as a surface model ------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def terrain(tmp_path_factory):
    """ARTIFICIAL terrain output (tiles3d_support.write_terrain): a level surface at 1600 m over the fixture Nairobi box,
    converted to ellipsoidal heights with the SYNTHETIC geoid plane."""
    base = tmp_path_factory.mktemp("m11-terrain")
    geoid = TS.write_geoid(base / "geoid")
    return TS.write_terrain(base / "terrain", "nairobi", zoom=15, elevation_m=1600.0, geoid_dir=geoid)


def test_dsm_surface_elevation_is_given_labelled_and_independent_of_buildings(terrain):
    sf = SF.Surface(terrain)
    lon, lat = 36.81, -1.29
    s = sf.sample(lon, lat)
    assert s["quality"] == C.INDICATIVE and s["surface_kind"] == "dsm_not_dtm" and s["used_as_ground"] is False
    assert s["dsm_elevation_m"] == pytest.approx(1600.0, abs=0.01)
    n = float(TS.synthetic_n(lon, lat))
    assert s["scene_surface_h_m"] == pytest.approx(1600.0 + n, abs=0.3)                  # h = H + N (pixel N)
    assert any("DSM, not DTM" in r for r in s["quality_reasons"]) and s["surface"]["terrain_manifest_sha256"]
    outside = sf.sample(39.0, -3.0)
    assert outside["quality"] == C.UNAVAILABLE and outside["dsm_elevation_m"] is None and outside["value_withheld"]
    # the DSM is never a ground for shadows: the terrain component stays indicative with a DSM
    f = A.shadows([BASE["a"]], AT, terrain_kind=C.TERRAIN_DSM_ONLY)["features"][0]
    assert f["quality_by_input"]["terrain"] == C.INDICATIVE and any("NOT a DTM" in r for r in f["quality_reasons"])


def test_a_changed_terrain_tile_is_refused(terrain, tmp_path):
    import shutil

    from PE.twin.tiles3d.terrain import tile_bounds
    copy_dir = shutil.copytree(terrain, tmp_path / "t")
    import math
    lon, lat = 36.81, -1.29                                                               # inside the fixture grid
    z = 15
    x = int((lon + 180) / 360 * 2 ** z)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * 2 ** z)
    tile = copy_dir / "terrain" / str(z) / str(x) / f"{y}.png"
    data = bytearray(tile.read_bytes())
    data[-20] ^= 0xFF
    tile.write_bytes(bytes(data))
    w, s, e, n = tile_bounds(z, x, y)
    assert w <= lon <= e and s <= lat <= n and F.COUNTY_BOX["nairobi"][0] <= lon
    with pytest.raises(SF.SurfaceError, match="differs from the tile list"):
        SF.Surface(copy_dir).sample(lon, lat)
