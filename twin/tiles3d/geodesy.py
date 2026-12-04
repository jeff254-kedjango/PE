"""WGS 84 geodesy for the tile builder: geodetic <-> ECEF, local east-north-up frames, 3D Tiles regions.

Positions are computed on the ellipsoid (never in Web Mercator, 02 §6). Every `h` / `min_h` / `max_h` here is a
height ABOVE THE WGS 84 ELLIPSOID (EPSG:4979). Source elevations (the M3 Copernicus GLO-30 surface model) are EGM2008
orthometric; a caller converts them first, h = H + N (geoid.py; format /4, 14 §13) — passing an orthometric value
here is the defect corrected on 2026-12-04.
"""
from __future__ import annotations

import math

import numpy as np

A = 6378137.0
F = 1.0 / 298.257223563
E2 = F * (2.0 - F)
B = A * (1.0 - F)


def geodetic_to_ecef(lon_deg, lat_deg, h):
    """(lon°, lat°, h m above the WGS 84 ellipsoid) -> (n, 3) ECEF metres. Scalars or arrays."""
    lon = np.radians(np.asarray(lon_deg, dtype=np.float64))
    lat = np.radians(np.asarray(lat_deg, dtype=np.float64))
    h = np.asarray(h, dtype=np.float64)
    sin_lat, cos_lat = np.sin(lat), np.cos(lat)
    n = A / np.sqrt(1.0 - E2 * sin_lat * sin_lat)
    return np.stack([(n + h) * cos_lat * np.cos(lon), (n + h) * cos_lat * np.sin(lon), (n * (1.0 - E2) + h) * sin_lat],
                    axis=-1)


def ecef_to_geodetic(xyz):
    """(n, 3) ECEF metres -> (lon°, lat°, h m) arrays (Bowring's method, two refinements: < 1e-9° / 1e-6 m here)."""
    xyz = np.asarray(xyz, dtype=np.float64).reshape(-1, 3)
    x, y, z = xyz[:, 0], xyz[:, 1], xyz[:, 2]
    p = np.hypot(x, y)
    lon = np.arctan2(y, x)
    ep2 = (A * A - B * B) / (B * B)
    theta = np.arctan2(z * A, p * B)
    lat = np.arctan2(z + ep2 * B * np.sin(theta) ** 3, p - E2 * A * np.cos(theta) ** 3)
    for _ in range(2):
        n = A / np.sqrt(1.0 - E2 * np.sin(lat) ** 2)
        h = p / np.cos(lat) - n
        lat = np.arctan2(z, p * (1.0 - E2 * n / (n + h)))
    n = A / np.sqrt(1.0 - E2 * np.sin(lat) ** 2)
    h = p / np.cos(lat) - n
    return np.degrees(lon), np.degrees(lat), h


def enu_axes(lon_deg: float, lat_deg: float):
    """Unit east, north, up vectors (ECEF) at a geodetic position."""
    lon, lat = math.radians(lon_deg), math.radians(lat_deg)
    sl, cl, sp, cp = math.sin(lon), math.cos(lon), math.sin(lat), math.cos(lat)
    return (np.array([-sl, cl, 0.0]), np.array([-sp * cl, -sp * sl, cp]), np.array([cp * cl, cp * sl, sp]))


def enu_to_ecef_matrix(lon_deg: float, lat_deg: float, h: float) -> np.ndarray:
    """4x4 matrix taking local (east, north, up, 1) at the origin to ECEF; `h` ellipsoidal."""
    e, n, u = enu_axes(lon_deg, lat_deg)
    m = np.eye(4)
    m[:3, 0], m[:3, 1], m[:3, 2] = e, n, u
    m[:3, 3] = geodetic_to_ecef(lon_deg, lat_deg, h)
    return m


def column_major(m: np.ndarray) -> list:
    """A 4x4 matrix as the 16 numbers of a 3D Tiles / glTF `transform` (column-major)."""
    return [float(v) for v in np.asarray(m, dtype=np.float64).T.reshape(16)]


def from_column_major(values) -> np.ndarray:
    return np.asarray(values, dtype=np.float64).reshape(4, 4).T


def region(west_deg, south_deg, east_deg, north_deg, min_h, max_h) -> list:
    """A 3D Tiles bounding `region`: [west, south, east, north] in radians, [min, max] ellipsoidal height in metres."""
    return [math.radians(west_deg), math.radians(south_deg), math.radians(east_deg), math.radians(north_deg),
            float(min_h), float(max_h)]


def region_union(regions) -> list:
    rs = [r for r in regions if r]
    return [min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs),
            min(r[4] for r in rs), max(r[5] for r in rs)]


def region_contains(outer, inner, tol_rad: float = 1e-9, tol_m: float = 1e-3) -> bool:
    return (outer[0] <= inner[0] + tol_rad and outer[1] <= inner[1] + tol_rad and outer[2] >= inner[2] - tol_rad
            and outer[3] >= inner[3] - tol_rad and outer[4] <= inner[4] + tol_m and outer[5] >= inner[5] - tol_m)


def region_diagonal_m(r) -> float:
    """Ground diagonal of a region in metres (geodesic-scale: mean meridional / parallel radii at its centre)."""
    lat = 0.5 * (r[1] + r[3])
    s = math.sin(lat)
    w = math.sqrt(1.0 - E2 * s * s)
    m_radius, n_radius = A * (1.0 - E2) / (w ** 3), A / w
    return math.hypot((r[2] - r[0]) * n_radius * math.cos(lat), (r[3] - r[1]) * m_radius)
