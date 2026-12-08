"""Terrain factor derivations on a metric grid (numpy only; no I/O). Deterministic: plain array arithmetic, no threads.

The surface is a Digital SURFACE Model: every function here describes the geometry of that surface, buildings and
canopy included — never bare-earth terrain.

Inputs: `z` surface heights in metres (2-D float, NaN = no value), `dx` / `dy` positive cell sizes in metres. Rows run
NORTH → SOUTH and columns WEST → EAST (a north-up grid). Outputs are float64 with NaN where the quantity has no value;
a missing height is never read as zero and never as a level surface.

  horn_gradient     ∂z/∂x (east) and ∂z/∂y (SOUTH), Horn (1981) on the 3 × 3 window — exactly the derivatives of the
                    accepted M3 slope product (dev/m3qa/slope.py): slope_from_gradient(…) reproduces that product.
  aspect            direction of steepest descent, degrees clockwise from grid north in [0, 360); NaN where the gradient
                    is exactly zero (no direction).
  curvatures        (profile, plan) in 1/m from the 3 × 3 second derivatives of Zevenbergen & Thorne (1987):
                      profile = (z_xx p² + 2 z_xy p q + z_yy q²) / (p² + q²)      second derivative ALONG the slope
                      plan    = (z_xx q² − 2 z_xy p q + z_yy p²) / (p² + q²)      second derivative ACROSS the slope
                    with p = ∂z/∂x, q = ∂z/∂y (central differences). Positive = concave: a profile easing downhill, a
                    convergent hollow. Negative = convex: a crest, a divergent spur. NaN where p = q = 0.
  local_relief      max − min of z in the (2r + 1)² window; NaN unless every cell of the window has a value.
  screening_index   the documented weighted sum (spec.INDEX_FORMULA); NaN where any term is NaN.

Edge rule (as the M3 slope): a cell whose window leaves the array or contains a missing height has NO value.
"""
from __future__ import annotations

from typing import Tuple

import numpy as np


def _windows3(z: np.ndarray):
    """The nine shifted views of the 3 × 3 window of every interior cell: a b c / d e f / g h i (north-west first)."""
    return (z[:-2, :-2], z[:-2, 1:-1], z[:-2, 2:], z[1:-1, :-2], z[1:-1, 1:-1], z[1:-1, 2:], z[2:, :-2], z[2:, 1:-1], z[2:, 2:])


def _interior(shape, value: np.ndarray) -> np.ndarray:
    out = np.full(shape, np.nan, dtype=np.float64)
    if shape[0] >= 3 and shape[1] >= 3:
        out[1:-1, 1:-1] = value
    return out


def horn_gradient(z: np.ndarray, dx: float, dy: float) -> Tuple[np.ndarray, np.ndarray]:
    """(∂z/∂x towards EAST, ∂z/∂y towards SOUTH) by Horn (1981). NaN on the array edge and wherever one of the nine
    cells is NaN."""
    z = np.asarray(z, dtype=np.float64)
    if z.ndim != 2:
        raise ValueError("z must be a 2-D array")
    if z.shape[0] < 3 or z.shape[1] < 3:
        nan = np.full(z.shape, np.nan)
        return nan, nan.copy()
    a, b, c, d, e, f, g, h, i = _windows3(z)
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * dx)
    dzdy = ((g + 2 * h + i) - (a + 2 * b + c)) / (8.0 * dy)
    # Horn's sums do not contain the centre cell: a missing centre must still make the cell missing (the M3 rule)
    whole = np.isfinite(e) & np.isfinite(dzdx) & np.isfinite(dzdy)
    return _interior(z.shape, np.where(whole, dzdx, np.nan)), _interior(z.shape, np.where(whole, dzdy, np.nan))


def slope_from_gradient(dzdx: np.ndarray, dzdy: np.ndarray) -> np.ndarray:
    """atan(|∇z|) in degrees — the definition of the M3 slope product (used to CHECK that product, not to replace it)."""
    return np.degrees(np.arctan(np.sqrt(dzdx * dzdx + dzdy * dzdy)))


def aspect(dzdx: np.ndarray, dzdy_south: np.ndarray) -> np.ndarray:
    """Degrees clockwise from grid north of the steepest DESCENT. The descent vector is (−∂z/∂x east, −∂z/∂y north) and
    ∂z/∂y north = −∂z/∂y south."""
    with np.errstate(invalid="ignore"):
        a = np.degrees(np.arctan2(-dzdx, dzdy_south)) % 360.0
        a = np.where(a >= 360.0, 0.0, a)                      # −1e-17 % 360 rounds to 360.0: the same direction as 0
        flat = (dzdx == 0) & (dzdy_south == 0)
    return np.where(flat | ~np.isfinite(dzdx) | ~np.isfinite(dzdy_south), np.nan, a)


def curvatures(z: np.ndarray, dx: float, dy: float) -> Tuple[np.ndarray, np.ndarray]:
    """(profile, plan) curvature in 1/m — see the module text for the definitions and signs."""
    z = np.asarray(z, dtype=np.float64)
    if z.ndim != 2:
        raise ValueError("z must be a 2-D array")
    if z.shape[0] < 3 or z.shape[1] < 3:
        nan = np.full(z.shape, np.nan)
        return nan, nan.copy()
    a, b, c, d, e, f, g, h, i = _windows3(z)
    p = (f - d) / (2.0 * dx)                                  # ∂z/∂x, east
    q = (b - h) / (2.0 * dy)                                  # ∂z/∂y, north
    zxx = (d + f - 2.0 * e) / (dx * dx)
    zyy = (b + h - 2.0 * e) / (dy * dy)
    zxy = (c - a - i + g) / (4.0 * dx * dy)
    g2 = p * p + q * q
    with np.errstate(invalid="ignore", divide="ignore"):
        prof = (zxx * p * p + 2.0 * zxy * p * q + zyy * q * q) / g2
        plan = (zxx * q * q - 2.0 * zxy * p * q + zyy * p * p) / g2
    # the corner cells enter only z_xy: a missing corner must still make the cell missing (the full 3 × 3 rule)
    whole = np.isfinite(a) & np.isfinite(c) & np.isfinite(g) & np.isfinite(i) & np.isfinite(g2) & (g2 > 0)
    return (_interior(z.shape, np.where(whole & np.isfinite(prof), prof, np.nan)),
            _interior(z.shape, np.where(whole & np.isfinite(plan), plan, np.nan)))


def local_relief(z: np.ndarray, radius: int) -> np.ndarray:
    """max − min of z in the (2·radius + 1)² window. NaN where the window leaves the array or holds a NaN."""
    z = np.asarray(z, dtype=np.float64)
    if z.ndim != 2:
        raise ValueError("z must be a 2-D array")
    if radius < 1:
        raise ValueError("radius is at least one cell")
    rows, cols = z.shape
    w = 2 * radius + 1
    out = np.full(z.shape, np.nan, dtype=np.float64)
    if rows < w or cols < w:
        return out
    missing = ~np.isfinite(z)
    hi = np.where(missing, -np.inf, z)
    lo = np.where(missing, np.inf, z)
    # separable running max / min: along the columns, then along the rows
    n = cols - w + 1
    hmax, hmin, hbad = hi[:, :n].copy(), lo[:, :n].copy(), missing[:, :n].copy()
    for k in range(1, w):
        np.maximum(hmax, hi[:, k:k + n], out=hmax)
        np.minimum(hmin, lo[:, k:k + n], out=hmin)
        hbad |= missing[:, k:k + n]
    m = rows - w + 1
    vmax, vmin, vbad = hmax[:m].copy(), hmin[:m].copy(), hbad[:m].copy()
    for k in range(1, w):
        np.maximum(vmax, hmax[k:k + m], out=vmax)
        np.minimum(vmin, hmin[k:k + m], out=vmin)
        vbad |= hbad[k:k + m]
    with np.errstate(invalid="ignore"):
        out[radius:rows - radius, radius:cols - radius] = np.where(vbad, np.nan, vmax - vmin)
    return out


def index_terms(slope_deg: np.ndarray, relief_m: np.ndarray, plan_curvature: np.ndarray, *, cell_m: float,
                window_m: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(S, R, C), each in [0, 1] or NaN: S = sin β; R = min(relief / window width, 1); C = clip(plan × cell, 0, 1)."""
    s = np.sin(np.radians(np.asarray(slope_deg, dtype=np.float64)))
    r = np.minimum(np.asarray(relief_m, dtype=np.float64) / window_m, 1.0)
    c = np.clip(np.asarray(plan_curvature, dtype=np.float64) * cell_m, 0.0, 1.0)
    return s, r, c


def screening_index(slope_deg: np.ndarray, relief_m: np.ndarray, plan_curvature: np.ndarray, *, cell_m: float,
                    window_m: float, weights: dict) -> np.ndarray:
    """The unitless screening index in [0, 1]; NaN where slope, relief or plan curvature has no value. `weights`:
    {"slope", "relief", "convergence"}, non-negative, summing to 1. NOT a probability and not a class."""
    w = (float(weights["slope"]), float(weights["relief"]), float(weights["convergence"]))
    if min(w) < 0 or abs(sum(w) - 1.0) > 1e-12:
        raise ValueError("the index weights are non-negative and sum to 1")
    s, r, c = index_terms(slope_deg, relief_m, plan_curvature, cell_m=cell_m, window_m=window_m)
    with np.errstate(invalid="ignore"):
        out = w[0] * s + w[1] * r + w[2] * c
        ok = np.isfinite(out) & (np.asarray(slope_deg, dtype=np.float64) >= 0) & (np.asarray(slope_deg, dtype=np.float64) <= 90)
    return np.where(ok, out, np.nan)
