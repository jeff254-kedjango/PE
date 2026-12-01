"""SYNTHETIC provider files with each provider's exact STRUCTURE (never real observations).

  tamsat_file  netCDF-4 like rfeYYYY_MM.v3.1.nc: /rfe[time, lat, lon] in mm, _FillValue -9999, lat north-first,
               cells on TAMSAT's 0.0375° lattice (lon = -19.0125 + k·0.0375, lat = 38.025 - k·0.0375),
               time "days since YYYY-01-01" at the last day of the month — as the real file read on 2026-11-30.
  imerg_file   HDF5 (netCDF-4 container, opened by GDAL's HDF5 driver like the real .HDF5 granule):
               /Grid/precipitation[time, lon, lat] in mm/hr, _FillValue -9999.9, lat SOUTH-first, cells on IMERG's
               0.1° lattice (lon = -179.95 + k·0.1, lat = -89.95 + k·0.1), time "seconds since 1970-01-01".

Values encode the cell's own position, so a test can tell exactly which source cell landed where.
"""
from __future__ import annotations

import calendar
import datetime as dt
from pathlib import Path

import numpy as np
from osgeo import gdal

gdal.UseExceptions()
F32 = gdal.ExtendedDataType.Create(gdal.GDT_Float32)
F64 = gdal.ExtendedDataType.Create(gdal.GDT_Float64)
I32 = gdal.ExtendedDataType.Create(gdal.GDT_Int32)
STR = gdal.ExtendedDataType.CreateString()

# TAMSAT window around Nairobi: lon 34.9875 .. (+80 cells), lat 0.4875 .. (-80 cells)
TAMSAT_LON0, TAMSAT_LAT0, TAMSAT_N = 1440, 1001, 80
IMERG_LON0, IMERG_LAT0, IMERG_N = 2140, 860, 40         # lon 34.05.., lat -3.95..


def tamsat_value(row: int, col: int) -> float:
    return float(row * 10 + col * 0.01)


def imerg_value(i_lon: int, j_lat: int) -> float:
    return float(0.01 * i_lon + 0.0001 * j_lat)


def _str_attr(arr, name, value):
    arr.CreateAttribute(name, [], STR).Write(value)


TAMSAT_TITLE = "TAMSAT Rainfall Estimate (RFE) - Version 3.1"        # the title of the provider's real v3.1 files


def tamsat_file(path: Path, year: int, month: int, *, unit="mm", values=None, lat_step=-0.0375, time_day=None,
                nan_cells=(), fill_cells=(), title=TAMSAT_TITLE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ds = gdal.GetDriverByName("netCDF").CreateMultiDimensional(str(path), [], ["FORMAT=NC4"])
    rg = ds.GetRootGroup()
    if title is not None:
        _str_attr(rg, "title", title)
    n = TAMSAT_N
    dt_, dlat, dlon = (rg.CreateDimension("time", None, None, 1), rg.CreateDimension("lat", None, None, n),
                       rg.CreateDimension("lon", None, None, n))
    lon = rg.CreateMDArray("lon", [dlon], F64)
    lon.Write(np.array([-19.0125 + (TAMSAT_LON0 + k) * 0.0375 for k in range(n)]))
    _str_attr(lon, "units", "degrees_east")
    lat = rg.CreateMDArray("lat", [dlat], F64)
    lat.Write(np.array([38.025 - (TAMSAT_LAT0 + k) * 0.0375 for k in range(n)]) if lat_step < 0
              else np.array([38.025 - (TAMSAT_LAT0 + n - 1 - k) * 0.0375 for k in range(n)]))
    _str_attr(lat, "units", "degrees_north")
    t = rg.CreateMDArray("time", [dt_], I32)
    day = time_day if time_day is not None else calendar.monthrange(year, month)[1] - 1
    t.Write(np.array([(dt.date(year, month, 1) - dt.date(year, 1, 1)).days + day], dtype="int32"))
    _str_attr(t, "units", f"days since {year}-01-01 0:0:0")
    rfe = rg.CreateMDArray("rfe", [dt_, dlat, dlon], F32)
    _str_attr(rfe, "units", unit)
    rfe.SetNoDataValueDouble(-9999.0)
    if values is None:
        values = np.array([[tamsat_value(r if lat_step < 0 else n - 1 - r, c) for c in range(n)] for r in range(n)],
                          dtype="float32")
    v = values.astype("float32").copy()
    for r, c in nan_cells:
        v[r, c] = np.nan
    for r, c in fill_cells:
        v[r, c] = -9999.0
    rfe.Write(v[np.newaxis, :, :])
    ds = None
    return path


def imerg_file(path: Path, year: int, month: int, *, unit="mm/hr", values=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".nc")
    ds = gdal.GetDriverByName("netCDF").CreateMultiDimensional(str(tmp), [], ["FORMAT=NC4"])
    g = ds.GetRootGroup().CreateGroup("Grid")
    n = IMERG_N
    dt_, dlon, dlat = (g.CreateDimension("time", None, None, 1), g.CreateDimension("lon", None, None, n),
                       g.CreateDimension("lat", None, None, n))
    g.CreateMDArray("lon", [dlon], F32).Write(np.array([-179.95 + (IMERG_LON0 + k) * 0.1 for k in range(n)], dtype="float32"))
    g.CreateMDArray("lat", [dlat], F32).Write(np.array([-89.95 + (IMERG_LAT0 + k) * 0.1 for k in range(n)], dtype="float32"))
    t = g.CreateMDArray("time", [dt_], I32)
    t.Write(np.array([int(dt.datetime(year, month, 1, tzinfo=dt.timezone.utc).timestamp())], dtype="int32"))
    _str_attr(t, "units", "seconds since 1970-01-01 00:00:00 UTC")
    p = g.CreateMDArray("precipitation", [dt_, dlon, dlat], F32)
    _str_attr(p, "units", unit)
    p.SetNoDataValueDouble(-9999.9)
    if values is None:
        values = np.array([[imerg_value(i, j) for j in range(n)] for i in range(n)], dtype="float32")    # [lon, lat]
    p.Write(values.astype("float32")[np.newaxis, :, :])
    ds = None
    tmp.replace(path)                                    # a .HDF5 name: the HDF5 driver claims it, as for a real granule
    return path
