"""Georeferencing for the M12 BIM profile: WGS 84 / UTM south zones 36 and 37 (EPSG:32736, EPSG:32737) <-> geographic,
by the Krüger series in the third flattening n to n^4 (Karney 2011, "Transverse Mercator with an accuracy of a few
nanometers", eqs. 7-11, 35-36: well below 0.01 mm inside a UTM zone), and the model -> scene placement.

No datum shift is implemented: only CRSs on the WGS 84 datum are supported. ellipsoid constants are those of
twin/tiles3d/geodesy.py (the scene's ECEF frame).
"""
from __future__ import annotations

import math

import numpy as np

from ..tiles3d import geodesy

K0 = 0.9996
FALSE_EASTING = 500_000.0
FALSE_NORTHING_SOUTH = 10_000_000.0
# EPSG code -> (zone, central meridian in degrees east); both are "WGS 84 / UTM zone NNS" (ADR-0002)
SUPPORTED_CRS = {"EPSG:32736": (36, 33.0), "EPSG:32737": (37, 39.0)}
# the deployment covers Kenyan counties: a broad envelope, lon/lat degrees
KENYA_ENVELOPE = (33.5, -5.0, 42.0, 5.5)

_N = geodesy.F / (2.0 - geodesy.F)
_E = math.sqrt(geodesy.E2)
_A_RECT = geodesy.A / (1.0 + _N) * (1.0 + _N ** 2 / 4.0 + _N ** 4 / 64.0)
_ALPHA = (_N / 2 - 2 * _N ** 2 / 3 + 5 * _N ** 3 / 16 + 41 * _N ** 4 / 180,
          13 * _N ** 2 / 48 - 3 * _N ** 3 / 5 + 557 * _N ** 4 / 1440,
          61 * _N ** 3 / 240 - 103 * _N ** 4 / 140,
          49561 * _N ** 4 / 161280)
_BETA = (_N / 2 - 2 * _N ** 2 / 3 + 37 * _N ** 3 / 96 - _N ** 4 / 360,
         _N ** 2 / 48 + _N ** 3 / 15 - 437 * _N ** 4 / 1440,
         17 * _N ** 3 / 480 - 37 * _N ** 4 / 840,
         4397 * _N ** 4 / 161280)


def central_meridian(crs: str) -> float:
    return SUPPORTED_CRS[crs][1]


def _taup(tau):
    """tan of the conformal latitude from tan of the geodetic latitude."""
    sigma = np.sinh(_E * np.arctanh(_E * tau / np.sqrt(1.0 + tau * tau)))
    return tau * np.sqrt(1.0 + sigma * sigma) - sigma * np.sqrt(1.0 + tau * tau)


def utm_south_forward(lon_deg, lat_deg, crs: str):
    """(lon°, lat°) on WGS 84 -> (easting, northing) metres in `crs` (a southern-hemisphere UTM zone: false northing
    10 000 000 m, so a point north of the equator has a northing above that)."""
    lam = np.radians(np.asarray(lon_deg, dtype=np.float64) - central_meridian(crs))
    phi = np.radians(np.asarray(lat_deg, dtype=np.float64))
    taup = _taup(np.tan(phi))
    xi_p = np.arctan2(taup, np.cos(lam))
    eta_p = np.arcsinh(np.sin(lam) / np.sqrt(taup * taup + np.cos(lam) ** 2))
    xi, eta = xi_p.copy(), eta_p.copy()
    for j, a in enumerate(_ALPHA, start=1):
        xi = xi + a * np.sin(2 * j * xi_p) * np.cosh(2 * j * eta_p)
        eta = eta + a * np.cos(2 * j * xi_p) * np.sinh(2 * j * eta_p)
    return FALSE_EASTING + K0 * _A_RECT * eta, FALSE_NORTHING_SOUTH + K0 * _A_RECT * xi


def utm_south_inverse(easting, northing, crs: str):
    """(easting, northing) metres in `crs` -> (lon°, lat°) on WGS 84. Scalars or arrays."""
    xi = (np.asarray(northing, dtype=np.float64) - FALSE_NORTHING_SOUTH) / (K0 * _A_RECT)
    eta = (np.asarray(easting, dtype=np.float64) - FALSE_EASTING) / (K0 * _A_RECT)
    xi_p, eta_p = xi.copy(), eta.copy()
    for j, b in enumerate(_BETA, start=1):
        xi_p = xi_p - b * np.sin(2 * j * xi) * np.cosh(2 * j * eta)
        eta_p = eta_p - b * np.cos(2 * j * xi) * np.sinh(2 * j * eta)
    taup = np.sin(xi_p) / np.sqrt(np.sinh(eta_p) ** 2 + np.cos(xi_p) ** 2)
    lam = np.arctan2(np.sinh(eta_p), np.cos(xi_p))
    tau = taup.copy()
    e2m = 1.0 - geodesy.E2
    for _ in range(6):                           # Newton on tau'(tau); converges quadratically
        tp = _taup(tau)
        tau = tau + (taup - tp) / np.sqrt(1.0 + tp * tp) * (1.0 + e2m * tau * tau) / (e2m * np.sqrt(1.0 + tau * tau))
    return np.degrees(lam) + central_meridian(crs), np.degrees(np.arctan(tau))


def inside_kenya(lon: float, lat: float) -> bool:
    w, s, e, n = KENYA_ENVELOPE
    return w <= lon <= e and s <= lat <= n


def compound_angle(value):
    """IfcCompoundPlaneAngleMeasure [degrees, minutes, seconds(, millionths of a second)] -> decimal degrees, or None
    when the value is not one (wrong length, non-integers, mixed signs, minutes / seconds out of range)."""
    if not isinstance(value, list) or len(value) not in (3, 4):
        return None
    if any(isinstance(v, bool) or not isinstance(v, int) for v in value):
        return None
    if any(v > 0 for v in value) and any(v < 0 for v in value):
        return None
    d, m, s = value[0], value[1], value[2]
    micro = value[3] if len(value) == 4 else 0
    if abs(d) > 360 or abs(m) >= 60 or abs(s) >= 60 or abs(micro) >= 1_000_000:
        return None
    return d + m / 60.0 + s / 3600.0 + micro / 3.6e9


def to_compound_angle(deg: float) -> list:
    """Decimal degrees -> [d, m, s, millionths], all of one sign (for fixtures)."""
    sign = -1 if deg < 0 else 1
    total = round(abs(deg) * 3.6e9)
    d, rem = divmod(total, 3_600_000_000)
    m, rem = divmod(rem, 60_000_000)
    s, micro = divmod(rem, 1_000_000)
    return [sign * int(d), sign * int(m), sign * int(s), sign * int(micro)]


def tile_frame(lon: float, lat: float, h: float) -> np.ndarray:
    """4x4 (east, north, up, 1) at the anchor -> ECEF: the tile transform, as twin/tiles3d places a tile."""
    return geodesy.enu_to_ecef_matrix(lon, lat, h)


def ecef_to_frame(ecef: np.ndarray, frame: np.ndarray) -> np.ndarray:
    """ECEF points -> (east, north, up) in the frame."""
    return (np.asarray(ecef, dtype=np.float64) - frame[:3, 3]) @ frame[:3, :3]


def frame_to_ecef(enu: np.ndarray, frame: np.ndarray) -> np.ndarray:
    return np.asarray(enu, dtype=np.float64) @ frame[:3, :3].T + frame[:3, 3]
