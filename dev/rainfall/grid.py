"""Read a provider file, find its grid from its own coordinate arrays, cut the processing window, write a GeoTIFF.

No resampling, no reprojection, no interpolation, no unit conversion: the output cells are the provider's cells and
values, on the provider's lattice, in the provider's unit. The only changes are (1) the array is oriented north-up /
west-to-east (IMERG stores [time, lon, lat], TAMSAT [time, lat, lon] north-first), (2) provider fill values and
non-finite values become NODATA, and (3) only the window covering the processing bounds plus one cell is kept.

Each file is opened with the GDAL multidimensional API and ONLY with the provider's driver (netCDF for TAMSAT, HDF5
for IMERG). The rainfall array, its unit and its fill value, the lat / lon coordinate arrays and the time are all read
from the file; anything that differs from the provider specification is refused (GridError), never guessed.
"""
from __future__ import annotations

import calendar
import datetime as dt
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

import numpy as np
from osgeo import gdal, osr

from .providers import Provider

gdal.UseExceptions()
NODATA = -9999.0
SPACING_TOL = 1e-6


class GridError(ValueError):
    pass


@dataclass
class Window:
    x0: int
    y0: int
    width: int
    height: int


def _attr(arr, *names):
    for name in names:
        a = arr.GetAttribute(name)
        if a is not None:
            v = a.Read()
            if isinstance(v, (list, tuple)):
                v = v[0] if len(v) == 1 else v
            return v.decode() if isinstance(v, bytes) else v
    return None


def _unit(arr) -> str:
    u = arr.GetUnit() or _attr(arr, "units", "Units") or ""
    return str(u).strip()


def _fill(arr) -> Optional[float]:
    nd = arr.GetNoDataValueAsDouble()
    if nd is not None and math.isfinite(nd):
        return float(nd)
    v = _attr(arr, "_FillValue", "missing_value", "CodeMissingValue")
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _dim_names(arr) -> list:
    names = [d.GetName().lower() for d in arr.GetDimensions()]
    declared = _attr(arr, "DimensionNames")                 # HDF5-EOS style: "time,lon,lat"
    if isinstance(declared, str) and len(declared.split(",")) == len(names):
        names = [n.strip().lower() for n in declared.split(",")]
    return names


def on_lattice(coord: np.ndarray, origin: float, res: float, what: str) -> np.ndarray:
    """The coordinate array snapped to the provider's lattice (origin + k·res), after checking that every value IS a
    lattice point within the precision it is stored in (IMERG stores float32: ≈1e-5° at 180°) and that consecutive
    values are consecutive lattice points. Returns exact float64 lattice values; raises GridError otherwise."""
    if coord.ndim != 1 or coord.size < 2:
        raise GridError(f"{what}: not a 1-D coordinate array")
    tol = 1e-4 if coord.dtype == np.float32 else SPACING_TOL
    c = coord.astype("float64")
    k = np.round((c - origin) / res)
    if np.max(np.abs(c - (origin + k * res))) > tol:
        raise GridError(f"{what}: values are not on the provider's {res}° lattice (worst offset "
                        f"{float(np.max(np.abs(c - (origin + k * res)))):.2e}°)")
    step = np.diff(k)
    if not (np.all(step == 1) or np.all(step == -1)):
        raise GridError(f"{what}: not a regular {res}° spacing (cells skipped or repeated)")
    return origin + k * res


def _decode_time(arr, value: float) -> dt.datetime:
    unit = _unit(arr)
    m = re.match(r"^\s*(days|hours|minutes|seconds) since (\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?",
                 unit)
    if not m:
        raise GridError(f"time unit {unit!r} not understood")
    base = dt.datetime(int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5) or 0), int(m.group(6) or 0),
                       int(m.group(7) or 0))
    return base + dt.timedelta(**{m.group(1): float(value)})


def declared_identity(p: Provider, root, name: str) -> dict:
    """What the file says about itself (root attributes `title`, `institution`), checked against the provider:
    a file that DECLARES another product version is refused; one that declares nothing is recorded as such."""
    out = {}
    for key in ("title", "institution"):
        try:
            a = root.GetAttribute(key)
            v = a.Read() if a is not None else None
        except RuntimeError:
            v = None
        if v is not None:
            out[key] = str(v).strip()[:200]
    if p.identity_attribute is None:
        out["version_check"] = "not asserted: no real file of this provider has been read yet"
        return out
    attr, must_contain = p.identity_attribute
    try:
        a = root.GetAttribute(attr)
        value = a.Read() if a is not None else None
    except RuntimeError:
        value = None
    if value is None:
        out["version_check"] = f"not declared: the file has no root attribute {attr!r}"
    elif must_contain not in str(value):
        raise GridError(f"{name}: the file declares {attr} = {str(value)[:120]!r}; {p.key} {p.version} files declare "
                        f"{must_contain!r} — another product or version, refused")
    else:
        out["version_check"] = f"declared: {attr} contains {must_contain!r}"
    return out


def read(p: Provider, path: Path, year: int, month: int):
    """(lat[desc], lon[asc], field[lat, lon] float64 with NaN for missing, info). Only metadata is read in full."""
    try:
        ds = gdal.OpenEx(str(path), gdal.OF_MULTIDIM_RASTER, allowed_drivers=[p.driver])
    except RuntimeError as exc:
        raise GridError(f"{path.name}: cannot be opened as {p.driver} ({str(exc)[:160]})") from None
    if ds is None:
        raise GridError(f"{path.name}: cannot be opened as {p.driver}")
    root = ds.GetRootGroup()
    declared = declared_identity(p, root, path.name)
    try:
        arr = root.OpenMDArrayFromFullname(p.array)
        lat = root.OpenMDArrayFromFullname(p.lat).ReadAsArray()
        lon = root.OpenMDArrayFromFullname(p.lon).ReadAsArray()
        tarr = root.OpenMDArrayFromFullname(p.time)
    except (RuntimeError, AttributeError) as exc:
        raise GridError(f"{path.name}: expected arrays {p.array}, {p.lat}, {p.lon}, {p.time} ({str(exc)[:160]})") from None
    if arr is None:
        raise GridError(f"{path.name}: no array {p.array}")
    unit = _unit(arr)
    if unit != p.units:
        raise GridError(f"{path.name}: {p.array} is in {unit!r}; {p.key} must be {p.units!r} — refused, not converted")
    dims = [d.GetSize() for d in arr.GetDimensions()]
    names = _dim_names(arr)
    if len(dims) != 3:
        raise GridError(f"{path.name}: {p.array} has {len(dims)} dimensions, expected (time, lat/lon, lon/lat)")
    t_ax = next((i for i, n in enumerate(names) if n.startswith("time")), None)
    lat_ax = next((i for i, n in enumerate(names) if n.startswith("lat")), None)
    lon_ax = next((i for i, n in enumerate(names) if n.startswith("lon")), None)
    if None in (t_ax, lat_ax, lon_ax) and lat.size != lon.size:       # unnamed axes: identify by length
        t_ax = dims.index(1) if dims.count(1) == 1 else t_ax
        lat_ax = dims.index(lat.size) if dims.count(lat.size) == 1 else lat_ax
        lon_ax = dims.index(lon.size) if dims.count(lon.size) == 1 else lon_ax
    if None in (t_ax, lat_ax, lon_ax) or len({t_ax, lat_ax, lon_ax}) != 3:
        raise GridError(f"{path.name}: cannot identify the time / lat / lon axes of {p.array} ({names}, {dims})")
    if dims[t_ax] != 1 or dims[lat_ax] != lat.size or dims[lon_ax] != lon.size:
        raise GridError(f"{path.name}: {p.array} shape {dims} does not match time=1, lat={lat.size}, lon={lon.size}")
    tvals = tarr.ReadAsArray()
    when = _decode_time(tarr, float(np.ravel(tvals)[0]))
    first = dt.datetime(year, month, 1)
    after = dt.datetime(year + (month == 12), month % 12 + 1, 1)
    if not first <= when < after:
        raise GridError(f"{path.name}: time {when.isoformat()} is not in {year}-{month:02d}")
    lat = on_lattice(lat, p.lattice[1], p.resolution_deg, "latitude")
    lon = on_lattice(lon, p.lattice[0], p.resolution_deg, "longitude")
    lat_step = float(lat[1] - lat[0])
    if lon[1] < lon[0]:
        raise GridError(f"{path.name}: longitude decreases")
    if lat.min() < -90 or lat.max() > 90 or lon.min() < -180 or lon.max() > 180:
        raise GridError(f"{path.name}: coordinates outside the geographic range")
    fill = _fill(arr)
    return arr, (t_ax, lat_ax, lon_ax), lat, lon, lat_step, fill, {"time": when.isoformat(), "unit": unit,
                                                                  "fill_value": fill, "dims": names,
                                                                  "driver": ds.GetDriver().ShortName,
                                                                  "declared_identity": declared}


def window_for(lat_desc: np.ndarray, lon: np.ndarray, res: float, bounds: Tuple[float, float, float, float]) -> Window:
    """Whole cells covering `bounds` (minx, miny, maxx, maxy) plus one cell, on a north-up grid."""
    minx, miny, maxx, maxy = bounds
    west, north = lon[0] - res / 2, lat_desc[0] + res / 2
    x0 = math.floor((minx - west) / res) - 1
    x1 = math.ceil((maxx - west) / res) + 1
    y0 = math.floor((north - maxy) / res) - 1
    y1 = math.ceil((north - miny) / res) + 1
    if x0 < 0 or y0 < 0 or x1 > lon.size or y1 > lat_desc.size:
        raise GridError(f"processing bounds {bounds} are not inside the provider grid")
    return Window(int(x0), int(y0), int(x1 - x0), int(y1 - y0))


def crop(p: Provider, src: Path, out: Path, year: int, month: int, bounds) -> dict:
    """Write the window of month (year, month) of provider file `src` to GeoTIFF `out`. Returns its facts."""
    arr, (t_ax, lat_ax, lon_ax), lat, lon, lat_step, fill, info = read(p, src, year, month)
    res = p.resolution_deg
    north_up = lat_step < 0
    lat_desc = lat if north_up else lat[::-1]
    win = window_for(lat_desc, lon, res, bounds)
    # source indices of the window along each stored axis
    y_src0 = win.y0 if north_up else lat.size - (win.y0 + win.height)
    start, count = [0, 0, 0], [1, 1, 1]
    start[lat_ax], count[lat_ax] = y_src0, win.height
    start[lon_ax], count[lon_ax] = win.x0, win.width
    block = arr.ReadAsArray(array_start_idx=start, count=count).astype("float64")
    block = np.squeeze(block, axis=t_ax)                                    # 2-D, axes in stored order (lat/lon)
    if lat_ax > lon_ax:                                                     # stored [lon, lat] -> [lat, lon]
        block = block.T
    if not north_up:
        block = block[::-1, :]
    missing = ~np.isfinite(block)
    if fill is not None:
        missing |= np.isclose(block, fill, rtol=0, atol=1e-3)
    values = np.where(missing, NODATA, block).astype("float32")
    gt = (float(lon[win.x0] - res / 2), res, 0.0, float(lat_desc[win.y0] + res / 2), 0.0, -res)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    drv = gdal.GetDriverByName("GTiff")
    dst = drv.Create(str(tmp), win.width, win.height, 1, gdal.GDT_Float32, options=["COMPRESS=DEFLATE", "TILED=NO"])
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(4326)
    dst.SetProjection(srs.ExportToWkt())
    dst.SetGeoTransform(gt)
    band = dst.GetRasterBand(1)
    band.SetNoDataValue(NODATA)
    band.WriteArray(values)
    band.SetUnitType(p.units)
    dst.SetMetadata({"PROVIDER": p.producer, "PRODUCT": p.product, "VERSION": p.version, "UNITS": p.units,
                     "QUANTITY": p.quantity, "ESTIMATION_METHOD": p.estimation_method, "MONTH": f"{year}-{month:02d}",
                     "SOURCE_FILE": src.name, "SOURCE_TIME": info["time"], "EVIDENCE_CLASS": "satellite-derived estimate"})
    dst.FlushCache()
    dst = None
    tmp.replace(out)
    valid = values[values != NODATA]
    return {"window": [win.x0, win.y0, win.width, win.height], "geotransform": list(gt), "cells": int(values.size),
            "cells_nodata": int(values.size - valid.size), "min": float(valid.min()) if valid.size else None,
            "max": float(valid.max()) if valid.size else None, "mean": float(valid.mean()) if valid.size else None,
            "source_file_facts": info, "north_up_source": north_up, "stored_axes": info["dims"]}


def read_band(path: Path) -> np.ndarray:
    """Band 1 as an array. The dataset is held until the read completes: with GDAL 3.4's bindings a band whose dataset
    is garbage-collected mid-read crashes the process (`gdal.Open(p).GetRasterBand(1).ReadAsArray()` segfaults)."""
    ds = gdal.Open(str(path))
    try:
        return ds.GetRasterBand(1).ReadAsArray()
    finally:
        ds = None


def month_period(year: int, month: int) -> Tuple[str, str]:
    """[first day, first day of next month) — the period a monthly value covers."""
    return f"{year}-{month:02d}-01", (f"{year + 1}-01-01" if month == 12 else f"{year}-{month + 1:02d}-01")


def days_in_month(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]
