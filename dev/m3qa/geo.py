"""Geometry helpers. Areas in EPSG:6933 (equal-area); distances in a local azimuthal-equidistant CRS
centred on each geometry (metric to < 0.1 % within a few hundred km of its centre). Archives are read
in place through /vsizip/ — never extracted into the data root."""
from __future__ import annotations

import math
from typing import Dict, List, Tuple

from osgeo import gdal, ogr, osr

from . import spec

gdal.UseExceptions()
ogr.UseExceptions()
osr.UseExceptions()
WARNINGS = {"count": 0}


def _quiet(err_class, err_no, msg):
    """GEOS validity and degenerate-overlay warnings are expected and counted; errors still raise."""
    if err_class == gdal.CE_Warning:
        WARNINGS["count"] += 1


gdal.PushErrorHandler(_quiet)


def srs_epsg(code: int) -> osr.SpatialReference:
    s = osr.SpatialReference()
    s.ImportFromEPSG(code)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


WGS84 = srs_epsg(4326)
EQUAL_AREA = srs_epsg(6933)
_TO_EA = osr.CoordinateTransformation(WGS84, EQUAL_AREA)


def surface_area(g) -> float:
    """Area of the polygonal part only (an intersection of touching counties is a line: area 0)."""
    if g is None or g.IsEmpty():
        return 0.0
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t in (ogr.wkbPolygon, ogr.wkbMultiPolygon):
        return g.GetArea()
    if t == ogr.wkbGeometryCollection:
        return sum(surface_area(g.GetGeometryRef(i)) for i in range(g.GetGeometryCount()))
    return 0.0


def to_equal_area(g: ogr.Geometry) -> ogr.Geometry:
    h = g.Clone()
    h.Transform(_TO_EA)
    return h


def area_km2(g: ogr.Geometry) -> float:
    return to_equal_area(g).GetArea() / 1e6


def aeqd_for(g: ogr.Geometry) -> osr.SpatialReference:
    c = g.Centroid()
    s = osr.SpatialReference()
    s.ImportFromProj4(f"+proj=aeqd +lat_0={c.GetY():.6f} +lon_0={c.GetX():.6f} +datum=WGS84 +units=m +no_defs")
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


IGH = osr.SpatialReference()
IGH.ImportFromProj4("+proj=igh +datum=WGS84 +units=m +no_defs")
IGH.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)


def raster_srs(wkt: str) -> osr.SpatialReference:
    """The raster's CRS for transformations. SoilGrids' WKT1 'Interrupted_Goode_Homolosine' cannot be
    instantiated by PROJ 8 through GDAL 3.4 ('Unsupported SRS'); it is the same CRS as +proj=igh on
    WGS84 (ISRIC's definition, also used at acquisition), which is used instead."""
    if "Interrupted_Goode_Homolosine" in wkt:
        return IGH
    s = osr.SpatialReference(wkt=wkt)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def transformed(g: ogr.Geometry, dst: osr.SpatialReference, src: osr.SpatialReference = WGS84) -> ogr.Geometry:
    h = g.Clone()
    h.Transform(osr.CoordinateTransformation(src, dst))
    return h


def make_valid(g: ogr.Geometry) -> ogr.Geometry:
    return g if g.IsValid() else g.Buffer(0)


def multipolygon(geoms: List[ogr.Geometry]) -> ogr.Geometry:
    m = ogr.Geometry(ogr.wkbMultiPolygon)
    for g in geoms:
        t = ogr.GT_Flatten(g.GetGeometryType())
        if t == ogr.wkbPolygon:
            m.AddGeometry(g)
        elif t == ogr.wkbMultiPolygon:
            for i in range(g.GetGeometryCount()):
                m.AddGeometry(g.GetGeometryRef(i))
    return m


def union(geoms: List[ogr.Geometry]) -> ogr.Geometry:
    return multipolygon(geoms).UnionCascaded()


def read_layer(path: str, layer=0, where: str = None) -> List[Tuple[dict, ogr.Geometry]]:
    ds = ogr.Open(path, 0)
    if ds is None:
        raise RuntimeError(f"cannot open {path}")
    lyr = ds.GetLayer(layer) if not isinstance(layer, str) else ds.GetLayerByName(layer)
    if where:
        lyr.SetAttributeFilter(where)
    out = []
    for f in lyr:
        g = f.GetGeometryRef()
        out.append(({k: f.GetField(k) for k in f.keys()}, g.Clone() if g is not None else None))
    srs = lyr.GetSpatialRef()
    ds = None
    return out, srs


def boundaries(root) -> Dict[str, dict]:
    """Both county references: {'geoboundaries': {...}, 'ocha': {...}} with features, codes, names."""
    gb, gb_srs = read_layer(f"/vsizip/{root / spec.GEOBOUNDARIES_ARCHIVE}/geoBoundaries-KEN-ADM1.shp")
    oc, oc_srs = read_layer(f"/vsizip/{root / spec.OCHA_ARCHIVE}/ken_admin1.geojson")
    a0, a0_srs = read_layer(f"/vsizip/{root / spec.OCHA_ARCHIVE}/ken_admin0.geojson")
    return {
        "geoboundaries": {"features": [{"name": a["shapeName"], "code": a["shapeISO"], "source_id": a["shapeID"], "geom": g}
                                       for a, g in gb], "srs": gb_srs, "code_field": "shapeISO", "name_field": "shapeName",
                          "source_id": "boundaries.geoboundaries_ken_adm1"},
        "ocha": {"features": [{"name": a["adm1_name"], "code": a["adm1_pcode"], "source_id": a["adm1_pcode"],
                               "valid_on": a.get("valid_on"), "version": a.get("version"), "geom": g} for a, g in oc],
                 "srs": oc_srs, "code_field": "adm1_pcode", "name_field": "adm1_name", "source_id": "boundaries.ocha_codab_ken"},
        "ocha_admin0": {"features": [{"name": a.get("adm0_name"), "code": a.get("adm0_pcode"), "geom": g} for a, g in a0],
                        "srs": a0_srs},
    }


def norm_name(n: str) -> str:
    return "".join(ch for ch in (n or "").lower().replace("-", " ").replace("'", "") if ch.isalnum() or ch == " ").strip()


def extents(root) -> List[dict]:
    feats, srs = read_layer(str(root / spec.EXTENTS))
    return [{**a, "geom": g} for a, g in feats], srs


def mask_for_window(geom: ogr.Geometry, gt, xsize: int, ysize: int, srs_wkt: str, *, all_touched=False):
    """uint8 mask of the window: 1 where the pixel CENTRE falls inside `geom` (GDAL rasterisation,
    ALL_TOUCHED=FALSE — the documented inclusion rule), `geom` given in the raster's CRS."""
    import numpy as np
    drv = gdal.GetDriverByName("MEM")
    ds = drv.Create("", xsize, ysize, 1, gdal.GDT_Byte)
    ds.SetGeoTransform(gt)
    ds.SetProjection(srs_wkt)
    mem = ogr.GetDriverByName("Memory").CreateDataSource("m")
    lyr = mem.CreateLayer("g")           # geometry is already in the raster CRS: no SRS, so GDAL never reprojects
    f = ogr.Feature(lyr.GetLayerDefn())
    f.SetGeometry(geom)
    lyr.CreateFeature(f)
    gdal.RasterizeLayer(ds, [1], lyr, burn_values=[1], options=["ALL_TOUCHED=TRUE" if all_touched else "ALL_TOUCHED=FALSE"])
    arr = ds.GetRasterBand(1).ReadAsArray().astype(np.bool_)
    ds = None
    return arr


def footprint(ds) -> ogr.Geometry:
    """Raster footprint polygon in its own CRS (edges densified for later reprojection)."""
    gt = ds.GetGeoTransform()
    x0, y0 = gt[0], gt[3]
    x1, y1 = gt[0] + ds.RasterXSize * gt[1], gt[3] + ds.RasterYSize * gt[5]
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)):
        ring.AddPoint_2D(x, y)
    p = ogr.Geometry(ogr.wkbPolygon)
    p.AddGeometry(ring)
    p.Segmentize(max(abs(x1 - x0), abs(y1 - y0)) / 64.0)
    return p


def geodesic_buffer_distance_stats(extent: ogr.Geometry, core: ogr.Geometry, samples: int = 4000) -> dict:
    """Ground distances (m) between the extent boundary and the core (county ∪ catchments): sampled
    along the extent's exterior boundary in a local azimuthal-equidistant CRS. For a correct 2 km buffer
    every sample is ~2000 m from the core, in every direction."""
    s = aeqd_for(core)
    ext = transformed(extent, s)
    cor = transformed(core, s)
    bnd = ext.GetBoundary()
    length = bnd.Length()
    step = max(length / samples, 1.0)
    pts = []
    for i in range(bnd.GetGeometryCount() or 1):
        line = bnd.GetGeometryRef(i) if bnd.GetGeometryCount() else bnd
        line = line.Clone()
        line.Segmentize(step)
        for j in range(line.GetPointCount()):
            pts.append(line.GetPoint_2D(j))
    # outer boundary points only: inner rings (holes) of the extent are measured too, which is correct
    ds = []
    for x, y in pts[:: max(1, len(pts) // samples)]:
        p = ogr.Geometry(ogr.wkbPoint)
        p.AddPoint_2D(x, y)
        ds.append(p.Distance(cor))
    ds.sort()

    def q(f):
        return ds[min(len(ds) - 1, max(0, int(math.ceil(f * len(ds))) - 1))]
    return {"samples": len(ds), "min_m": ds[0], "p01_m": q(0.01), "p05_m": q(0.05), "median_m": q(0.5),
            "p95_m": q(0.95), "max_m": ds[-1]}
