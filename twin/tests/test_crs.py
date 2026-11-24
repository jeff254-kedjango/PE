"""E. CRS transformation and accuracy at representative locations of the three counties, including
western Nakuru beyond the UTM 37 zone boundary (PE.twin.crs_validation; ADR-0002)."""
from __future__ import annotations

import pytest

from PE.twin import crs_validation as CV


@pytest.fixture(scope="module")
def crs_db(cluster):
    cluster.admin("CREATE DATABASE crs_validation")
    cluster.admin("CREATE EXTENSION postgis", db="crs_validation")
    yield cluster.url("crs_validation")
    cluster.admin("DROP DATABASE crs_validation WITH (FORCE)")


@pytest.fixture(scope="module")
def report(crs_db):
    return CV.run(crs_db)


def test_at_least_four_locations_including_western_nakuru(report):
    names = {r["name"] for r in report["locations"]}
    assert len(names) >= 4
    counties = {r["county"] for r in report["locations"]}
    assert counties == {"Nairobi", "Mombasa", "Nakuru"}
    west = [r for r in report["locations"] if r["county"] == "Nakuru" and r["lon"] < 36.0]
    assert west and all(r["zone_by_longitude"] == 36 for r in west)


def test_no_transformation_fails_and_round_trips_are_sub_millimetre(report):
    assert report["failures"] == [] and report["checks"]["transformation_failures"] == 0
    assert report["checks"]["max_round_trip_error_m"] < 1e-3
    assert report["checks"]["max_drift_after_round_trips_m"] < 1e-3
    assert report["checks"]["max_insar_cell_round_trip_m"] < 1e-3
    assert report["ok"]


def test_postgis_geodesic_agrees_with_independent_vincenty(report):
    assert report["checks"]["max_postgis_vs_vincenty_mm"] < 1.0


def test_vincenty_reference_against_known_values():
    """Self-check of the reference: 1° of longitude on the equator is 111,319.4908 m on WGS 84; and
    a geodesic of zero length is zero."""
    assert abs(CV.vincenty_m(0, 0, 1, 0) - 111319.4908) < 1e-3
    assert CV.vincenty_m(36.8, -1.3, 36.8, -1.3) == 0.0


def test_planar_32737_distortion_is_measured_and_grows_west(report):
    """Recorded, not asserted against a target: the scale error of EPSG:32737 grows with distance from
    its central meridian (39°E); western Nakuru is the worst case of the three counties. These bounds
    encode the measured behaviour so a PROJ / data change that alters it is noticed."""
    by = {r["name"]: r for r in report["locations"]}
    ew = lambda n: by[n]["baseline_east_west"]["planar_32737_error_m_per_km"]  # noqa: E731
    assert abs(ew("mombasa_island")) < 0.5
    assert 0.2 < ew("nairobi_cbd") < 0.5
    assert ew("nakuru_west_kuresoi") > ew("nakuru_town") > ew("nairobi_cbd")
    assert ew("nakuru_west_kuresoi") < 2.0                      # < 0.2 % in the worst case measured
    # Zone 36S is better there, worse everywhere east: no single UTM zone is best for all three counties.
    assert abs(by["nakuru_west_kuresoi"]["baseline_east_west"]["planar_32736_error_m_per_km"]) < abs(ew("nakuru_west_kuresoi"))
    assert abs(by["mombasa_island"]["baseline_east_west"]["planar_32736_error_m_per_km"]) > abs(ew("mombasa_island"))


def test_arc1960_mislabelled_as_wgs84_is_hundreds_of_metres_off(report):
    """A partner dataset in Arc 1960 (EPSG:4210/21037) read as WGS 84 would be displaced ~0.3 km —
    the datum must be recorded and transformed on ingest, never assumed."""
    for r in report["locations"]:
        assert 200 < r["arc1960_vs_wgs84_offset_m"] < 400, r["name"]
