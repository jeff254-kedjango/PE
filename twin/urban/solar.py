"""M11 — deterministic solar position (ephemeris) for geometric sunlight and shadow analysis.

Algorithm: the NOAA Global Monitoring Laboratory "General Solar Position Calculations" / NOAA Solar Calculator
spreadsheet (NOAA ESRL GML, https://gml.noaa.gov/grad/solcalc/), which implements the low-accuracy Sun of
J. Meeus, *Astronomical Algorithms* (2nd ed., Willmann-Bell, 1998), chapters 7 (Julian Day), 22 (obliquity),
25 (solar coordinates, "lower accuracy") and 28 (equation of time), plus NOAA's approximate atmospheric refraction.
NOAA states the result is accurate to about 0.0167° (1 arc-minute) for dates between 1800 and 2100 and latitudes
within ±72°. Tests: twin/tests/test_m11_solar.py against published reference values (Meeus Example 25.a and 28.a;
the NREL SPA report NREL/TP-560-34302, Reda & Andreas, worked example of 2003-10-17).

Conventions:
  * time is UTC (a naive datetime is refused — no silent local-time guess). UT is used for TT (ΔT ≈ 69 s is ignored:
    < 0.001° in solar longitude, inside the stated accuracy);
  * azimuth is degrees clockwise from geographic north (0 = N, 90 = E, 180 = S, 270 = W);
  * `elevation_deg` is geometric (no refraction); `apparent_elevation_deg` adds NOAA's refraction (standard
    atmosphere). Shadow analysis uses the APPARENT elevation — that is where the light comes from;
  * no topocentric parallax (≤ 0.0025°) and no local pressure/temperature: both inside the stated accuracy.

Pure Python, no I/O, deterministic: the same inputs give bit-identical results.
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

ALGORITHM = "NOAA GML General Solar Position Calculations (Meeus, Astronomical Algorithms, 2nd ed., ch. 7, 22, 25, 28)"
ALGORITHM_REF = "https://gml.noaa.gov/grad/solcalc/ ; Meeus 1998 ; verified against Meeus Ex. 25.a / 28.a and NREL/TP-560-34302"
STATED_ACCURACY_DEG = 0.0167          # NOAA: ~1 arc-minute, years 1800–2100, |latitude| ≤ 72°
VALID_YEARS = (1800, 2100)
VALID_ABS_LATITUDE = 72.0


@dataclass(frozen=True)
class SunPosition:
    julian_day: float
    declination_deg: float
    right_ascension_deg: float
    apparent_longitude_deg: float
    equation_of_time_min: float
    hour_angle_deg: float
    zenith_deg: float
    elevation_deg: float              # geometric
    apparent_elevation_deg: float     # with refraction
    azimuth_deg: float                # clockwise from north

    def as_dict(self) -> dict:
        return {k: round(v, 6) for k, v in self.__dict__.items()}


def julian_day(when: dt.datetime) -> float:
    """Julian Day of a UTC instant (Meeus ch. 7; valid for the Gregorian calendar)."""
    if when.tzinfo is None:
        raise ValueError("a solar position needs an aware datetime (UTC); a naive time is refused")
    u = when.astimezone(dt.timezone.utc)
    y, m = u.year, u.month
    d = u.day + (u.hour + (u.minute + (u.second + u.microsecond / 1e6) / 60.0) / 60.0) / 24.0
    if m <= 2:
        y, m = y - 1, m + 12
    a = y // 100
    b = 2 - a + a // 4
    return math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1)) + d + b - 1524.5


def _sun_coordinates(jd: float) -> dict:
    """Geocentric apparent coordinates of the Sun for a Julian Day (Meeus ch. 25 low accuracy, ch. 22, ch. 28)."""
    t = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360.0
    m = 357.52911 + t * (35999.05029 - 0.0001537 * t)
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    mr = math.radians(m)
    c = (math.sin(mr) * (1.914602 - t * (0.004817 + 0.000014 * t)) + math.sin(2 * mr) * (0.019993 - 0.000101 * t)
         + math.sin(3 * mr) * 0.000289)
    true_long = l0 + c
    omega = 125.04 - 1934.136 * t
    app_long = true_long - 0.00569 - 0.00478 * math.sin(math.radians(omega))
    eps0 = 23.0 + (26.0 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60.0) / 60.0
    eps = eps0 + 0.00256 * math.cos(math.radians(omega))
    er, lr = math.radians(eps), math.radians(app_long)
    ra = math.degrees(math.atan2(math.cos(er) * math.sin(lr), math.cos(lr))) % 360.0
    dec = math.degrees(math.asin(math.sin(er) * math.sin(lr)))
    y = math.tan(er / 2.0) ** 2
    l0r = math.radians(l0)
    eot = 4.0 * math.degrees(y * math.sin(2 * l0r) - 2 * e * math.sin(mr) + 4 * e * y * math.sin(mr) * math.cos(2 * l0r)
                             - 0.5 * y * y * math.sin(4 * l0r) - 1.25 * e * e * math.sin(2 * mr))
    return {"true_longitude": true_long % 360.0, "apparent_longitude": app_long % 360.0, "obliquity": eps,
            "mean_obliquity": eps0, "right_ascension": ra, "declination": dec, "equation_of_time_min": eot}


def refraction_deg(elevation_deg: float) -> float:
    """NOAA's approximate atmospheric refraction (degrees) for a geometric elevation."""
    e = elevation_deg
    if e > 85.0:
        return 0.0
    te = math.tan(math.radians(e))
    if e > 5.0:
        arcsec = 58.1 / te - 0.07 / te ** 3 + 0.000086 / te ** 5
    elif e > -0.575:
        arcsec = 1735.0 + e * (-518.2 + e * (103.4 + e * (-12.79 + e * 0.711)))
    else:
        arcsec = -20.772 / te
    return arcsec / 3600.0


def sun_position(when: dt.datetime, lat: float, lon: float) -> SunPosition:
    """Solar position for a UTC instant at a latitude / longitude (degrees, WGS 84; east positive)."""
    if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        raise ValueError("latitude must be within [-90, 90] and longitude within [-180, 180]")
    jd = julian_day(when)
    s = _sun_coordinates(jd)
    u = when.astimezone(dt.timezone.utc)
    minutes = u.hour * 60.0 + u.minute + (u.second + u.microsecond / 1e6) / 60.0
    tst = (minutes + s["equation_of_time_min"] + 4.0 * lon) % 1440.0
    ha = tst / 4.0 - 180.0 if tst / 4.0 >= 0 else tst / 4.0 + 180.0
    latr, decr, har = math.radians(lat), math.radians(s["declination"]), math.radians(ha)
    cosz = max(-1.0, min(1.0, math.sin(latr) * math.sin(decr) + math.cos(latr) * math.cos(decr) * math.cos(har)))
    zen = math.degrees(math.acos(cosz))
    elev = 90.0 - zen
    zr = math.radians(zen)
    denom = math.cos(latr) * math.sin(zr)
    if abs(denom) < 1e-12:
        az = 180.0 if lat > s["declination"] else 0.0          # sun at zenith / pole: azimuth undefined, fixed by rule
    else:
        ca = max(-1.0, min(1.0, (math.sin(latr) * math.cos(zr) - math.sin(decr)) / denom))
        a = math.degrees(math.acos(ca))
        az = (a + 180.0) % 360.0 if ha > 0 else (540.0 - a) % 360.0
    return SunPosition(julian_day=jd, declination_deg=s["declination"], right_ascension_deg=s["right_ascension"],
                       apparent_longitude_deg=s["apparent_longitude"], equation_of_time_min=s["equation_of_time_min"],
                       hour_angle_deg=ha, zenith_deg=zen, elevation_deg=elev,
                       apparent_elevation_deg=elev + refraction_deg(elev), azimuth_deg=az)


def within_stated_accuracy_domain(when: dt.datetime, lat: float) -> bool:
    return VALID_YEARS[0] <= when.astimezone(dt.timezone.utc).year <= VALID_YEARS[1] and abs(lat) <= VALID_ABS_LATITUDE
