"""M11 — the solar ephemeris (twin/urban/solar.py) against PUBLISHED reference values. No database, no fixture data.

References:
  * J. Meeus, Astronomical Algorithms, 2nd ed. (1998), Example 25.a (the Sun, 1992 October 13.0 TD, JDE 2448908.5):
    true longitude 199.90988°, apparent longitude 199.90895°, mean obliquity ε0 = 23°26'24.83" (23.44023°), corrected
    ε = 23.43999°, apparent right ascension 198.38083° (13h13m31.4s), apparent declination −7.78507° (−7°47'06");
    Example 28.a / 28.b (same date): equation of time E = +13m42.6s ≈ +13.71 min.
    Example 7.a: 1957 October 4.81 → JD 2436116.31.
  * I. Reda, A. Andreas, "Solar Position Algorithm for Solar Radiation Applications", NREL/TP-560-34302 (2004, rev.
    2008), the worked example: 2003-10-17 12:30:30 local (UTC−7) at 39.742476° N, 105.1786° W: JD 2452930.312847,
    geocentric declination −9.31434°, right ascension 202.22741°, equation of time 14.641503 min, topocentric zenith
    angle 50.11162° (refracted, 820 mbar / 11 °C), azimuth 194.34024° (eastward from north).
Tolerances follow the NOAA algorithm's stated accuracy (~0.0167°); SPA is a higher-accuracy algorithm and its example
includes parallax and a non-standard atmosphere, which together account for < 0.006° of the zenith difference.
"""
from __future__ import annotations

import datetime as dt

import pytest

from PE.twin.urban import solar as S

UTC = dt.timezone.utc


def test_julian_day_meeus_example_7a_and_spa_example():
    # 1957 Oct 4.81 = 19:26:24 UT
    assert S.julian_day(dt.datetime(1957, 10, 4, 19, 26, 24, tzinfo=UTC)) == pytest.approx(2436116.31, abs=1e-6)
    assert S.julian_day(dt.datetime(2000, 1, 1, 12, tzinfo=UTC)) == pytest.approx(2451545.0, abs=1e-9)
    assert S.julian_day(dt.datetime(2003, 10, 17, 19, 30, 30, tzinfo=UTC)) == pytest.approx(2452930.312847, abs=1e-6)


def test_solar_coordinates_meeus_example_25a():
    c = S._sun_coordinates(2448908.5)
    assert c["true_longitude"] == pytest.approx(199.90988, abs=2e-5)
    assert c["apparent_longitude"] == pytest.approx(199.90895, abs=2e-5)
    assert c["mean_obliquity"] == pytest.approx(23.44023, abs=1e-5)
    assert c["obliquity"] == pytest.approx(23.43999, abs=1e-5)
    assert c["right_ascension"] == pytest.approx(198.38083, abs=2e-5)
    assert c["declination"] == pytest.approx(-7.78507, abs=2e-5)


def test_equation_of_time_meeus_example_28():
    assert S._sun_coordinates(2448908.5)["equation_of_time_min"] == pytest.approx(13.71, abs=0.01)   # +13m42.6s


def test_spa_reference_example_within_the_stated_accuracy():
    when = dt.datetime(2003, 10, 17, 12, 30, 30, tzinfo=dt.timezone(dt.timedelta(hours=-7)))
    p = S.sun_position(when, 39.742476, -105.1786)
    assert p.julian_day == pytest.approx(2452930.312847, abs=1e-6)
    assert p.declination_deg == pytest.approx(-9.31434, abs=S.STATED_ACCURACY_DEG / 2)
    assert p.right_ascension_deg == pytest.approx(202.22741, abs=S.STATED_ACCURACY_DEG / 2)
    assert p.equation_of_time_min == pytest.approx(14.641503, abs=0.02)
    assert 90.0 - p.apparent_elevation_deg == pytest.approx(50.11162, abs=S.STATED_ACCURACY_DEG)
    assert p.azimuth_deg == pytest.approx(194.34024, abs=S.STATED_ACCURACY_DEG)


def test_physical_invariants_at_the_equator_and_in_nairobi():
    # equinox-day local noon at the equator: the sun is near the zenith; at the June solstice it stands in the north
    noon_mar = S.sun_position(dt.datetime(2026, 3, 20, 12, 7, tzinfo=UTC), 0.0, 0.0)
    assert noon_mar.elevation_deg > 89.0
    june = S.sun_position(dt.datetime(2026, 6, 21, 9, 35, tzinfo=UTC), -1.2921, 36.8219)   # ≈ local solar noon, Nairobi
    assert june.declination_deg == pytest.approx(23.44, abs=0.01)
    assert june.azimuth_deg < 30.0 or june.azimuth_deg > 330.0            # north
    assert june.elevation_deg == pytest.approx(90 - (23.44 + 1.2921), abs=0.5)
    night = S.sun_position(dt.datetime(2026, 6, 21, 21, 0, tzinfo=UTC), -1.2921, 36.8219)  # local midnight
    assert night.elevation_deg < -60


def test_refraction_is_zero_overhead_and_about_half_a_degree_at_the_horizon():
    assert S.refraction_deg(89.0) == 0.0
    assert S.refraction_deg(0.0) == pytest.approx(0.48, abs=0.01)
    assert S.refraction_deg(45.0) == pytest.approx(0.016, abs=0.001)


def test_deterministic_and_refuses_a_naive_time():
    t = dt.datetime(2026, 12, 16, 6, 30, tzinfo=UTC)
    assert S.sun_position(t, -4.05, 39.67) == S.sun_position(t, -4.05, 39.67)
    with pytest.raises(ValueError, match="aware"):
        S.sun_position(dt.datetime(2026, 12, 16, 6, 30), -4.05, 39.67)
    with pytest.raises(ValueError):
        S.sun_position(t, -95.0, 39.67)
    assert S.within_stated_accuracy_domain(t, -4.05)
    assert not S.within_stated_accuracy_domain(t, 80.0)
