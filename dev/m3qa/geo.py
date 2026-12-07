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


# PROJ objects are not safe to share between threads: the common SRS objects and the equal-area transformation are
# created once PER THREAD (the QA phases run concurrently). `geo.WGS84` etc. still work: module __getattr__ below.
import threading
_TLS = threading.local()


def _igh() -> osr.SpatialReference:
    s = osr.SpatialReference()
    s.ImportFromProj4("+proj=igh +datum=WGS84 +units=m +no_defs")
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def _tl(name: str):
    v = getattr(_TLS, name, None)
    if v is None:
        if name == "WGS84":
            v = srs_epsg(4326)
        elif name == "EQUAL_AREA":
            v = srs_epsg(6933)
        elif name == "IGH":
            v = _igh()
        elif name == "_TO_EA":
            v = osr.CoordinateTransformation(_tl("WGS84"), _tl("EQUAL_AREA"))
        setattr(_TLS, name, v)
    return v


def __getattr__(name: str):
    if name in ("WGS84", "EQUAL_AREA", "IGH"):
        return _tl(name)
    raise AttributeError(name)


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
    h.Transform(_tl("_TO_EA"))
    return h


def area_km2(g: ogr.Geometry) -> float:
    return to_equal_area(g).GetArea() / 1e6


def aeqd_for(g: ogr.Geometry) -> osr.SpatialReference:
    c = g.Centroid()
    s = osr.SpatialReference()
    s.ImportFromProj4(f"+proj=aeqd +lat_0={c.GetY():.6f} +lon_0={c.GetX():.6f} +datum=WGS84 +units=m +no_defs")
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s




def raster_srs(wkt: str) -> osr.SpatialReference:
    """The raster's CRS for transformations. SoilGrids' WKT1 'Interrupted_Goode_Homolosine' cannot be
    instantiated by PROJ 8 through GDAL 3.4 ('Unsupported SRS'); it is the same CRS as +proj=igh on
    WGS84 (ISRIC's definition, also used at acquisition), which is used instead."""
    if "Interrupted_Goode_Homolosine" in wkt:
        return _tl("IGH")
    s = osr.SpatialReference(wkt=wkt)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


class CRSError(ValueError):
    """An input has no CRS, a CRS that cannot be read, or not the CRS the operation needs. A CRS is never assumed."""


def _crs_label(s: osr.SpatialReference) -> str:
    code = s.GetAuthorityCode(None)
    return f"{s.GetAuthorityName(None)}:{code}" if code else (s.GetName() or "unnamed CRS")


def verified_srs(wkt: str, what: str) -> osr.SpatialReference:
    """The CRS an input DECLARES, or CRSError: missing and unreadable CRS metadata are refused, never defaulted."""
    if not wkt or not wkt.strip():
        raise CRSError(f"{what}: no CRS is declared — refused (a CRS is never assumed)")
    try:
        s = raster_srs(wkt)
    except RuntimeError as exc:
        raise CRSError(f"{what}: the declared CRS cannot be read ({str(exc)[:120]}) — refused (a CRS is never assumed)") from None
    return s


def require_crs(wkt: str, expected: osr.SpatialReference, what: str) -> osr.SpatialReference:
    """`verified_srs`, and CRSError unless it is the same CRS as `expected` (OSR IsSame)."""
    s = verified_srs(wkt, what)
    if not s.IsSame(expected):
        raise CRSError(f"{what}: CRS is {_crs_label(s)}, the operation needs {_crs_label(expected)} — refused, not reprojected")
    return s


def transformed(g: ogr.Geometry, dst: osr.SpatialReference, src: osr.SpatialReference = None) -> ogr.Geometry:
    src = src if src is not None else _tl("WGS84")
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


def mask_for_window(geom: ogr.Geometry, gt, xsize: int, ysize: int, srs_wkt: str, *, geom_srs: osr.SpatialReference,
                    all_touched=False, what: str = "raster"):
    """uint8 mask of the window: 1 where the pixel CENTRE falls inside `geom` (GDAL rasterisation,
    ALL_TOUCHED=FALSE — the documented inclusion rule).

    `srs_wkt` is the CRS the raster declares and `geom_srs` the CRS `geom` is in; both are explicit and must be the
    SAME CRS. A raster with no / an unreadable CRS, or a geometry in another CRS, raises CRSError: nothing is assumed
    and nothing is reprojected here. The verified CRS is set on both sides, so GDAL has no transformation to build."""
    import numpy as np
    rs = require_crs(srs_wkt, geom_srs, what)
    drv = gdal.GetDriverByName("MEM")
    ds = drv.Create("", xsize, ysize, 1, gdal.GDT_Byte)
    ds.SetGeoTransform(gt)
    ds.SetProjection(rs.ExportToWkt())
    mem = ogr.GetDriverByName("Memory").CreateDataSource("m")
    lyr = mem.CreateLayer("g", srs=rs)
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


# ---- remediation: exact ground distances and geodesic buffers ------------------------------------------

def aeqd_at(lon: float, lat: float) -> osr.SpatialReference:
    """Azimuthal equidistant CRS centred on (lon, lat). On the ellipsoid PROJ computes the radial distance
    from the centre geodesically, so |(x, y)| of any point IS its geodesic distance from the centre."""
    s = osr.SpatialReference()
    s.ImportFromProj4(f"+proj=aeqd +lat_0={lat:.10f} +lon_0={lon:.10f} +datum=WGS84 +units=m +no_defs")
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


def vincenty_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Geodesic distance on WGS84 (Vincenty inverse). Independent reference for the AEQD measurement."""
    a, f = 6378137.0, 1 / 298.257223563
    b = a * (1 - f)
    L = math.radians(lon2 - lon1)
    U1, U2 = math.atan((1 - f) * math.tan(math.radians(lat1))), math.atan((1 - f) * math.tan(math.radians(lat2)))
    sU1, cU1, sU2, cU2 = math.sin(U1), math.cos(U1), math.sin(U2), math.cos(U2)
    lam = L
    for _ in range(200):
        sl, cl = math.sin(lam), math.cos(lam)
        ss = math.hypot(cU2 * sl, cU1 * sU2 - sU1 * cU2 * cl)
        if ss == 0:
            return 0.0
        cs = sU1 * sU2 + cU1 * cU2 * cl
        sig = math.atan2(ss, cs)
        sa = cU1 * cU2 * sl / ss
        c2a = 1 - sa * sa
        c2sm = cs - 2 * sU1 * sU2 / c2a if c2a else 0.0
        C = f / 16 * c2a * (4 + f * (4 - 3 * c2a))
        prev, lam = lam, L + (1 - C) * f * sa * (sig + C * ss * (c2sm + C * cs * (-1 + 2 * c2sm * c2sm)))
        if abs(lam - prev) < 1e-13:
            break
    u2 = c2a * (a * a - b * b) / (b * b)
    A = 1 + u2 / 16384 * (4096 + u2 * (-768 + u2 * (320 - 175 * u2)))
    B = u2 / 1024 * (256 + u2 * (-128 + u2 * (74 - 47 * u2)))
    ds = B * ss * (c2sm + B / 4 * (cs * (-1 + 2 * c2sm * c2sm) - B / 6 * c2sm * (-3 + 4 * ss * ss) * (-3 + 4 * c2sm * c2sm)))
    return b * A * (sig - ds)


def polygonal(g: ogr.Geometry) -> ogr.Geometry:
    """The polygonal part of a geometry (MakeValid may return a collection with stray lines/points)."""
    return multipolygon([g.GetGeometryRef(i) for i in range(g.GetGeometryCount())]
                        if ogr.GT_Flatten(g.GetGeometryType()) == ogr.wkbGeometryCollection else [g])


def repair(g: ogr.Geometry) -> Tuple[ogr.Geometry, dict]:
    """GEOS MakeValid (keeps every part of the input, unlike buffer(0)); returns the repaired multipolygon and
    a before/after record. Valid input is returned unchanged."""
    if g.IsValid():
        return geo_multi(g), {"repaired": False}
    fixed = polygonal(g.MakeValid())
    b0 = g.Buffer(0)
    rec = {"repaired": True, "method": "GEOS MakeValid (polygonal parts kept)", "valid_after": fixed.IsValid(),
           "area_km2_after": area_km2(fixed), "area_km2_buffer0_alternative": area_km2(b0),
           "vertices_before": _vertices(g), "vertices_after": _vertices(fixed)}
    return fixed, rec


def geo_multi(g: ogr.Geometry) -> ogr.Geometry:
    return g.Clone() if ogr.GT_Flatten(g.GetGeometryType()) == ogr.wkbMultiPolygon else multipolygon([g])


def _vertices(g: ogr.Geometry) -> int:
    n = g.GetPointCount()
    return n + sum(_vertices(g.GetGeometryRef(i)) for i in range(g.GetGeometryCount()))


def geodesic_buffer(core: ogr.Geometry, distance_m: float, segments: int) -> Tuple[ogr.Geometry, dict]:
    """Buffer `core` (EPSG:4326) by `distance_m` on the ground: built in an azimuthal-equidistant CRS centred on
    the core's centroid, `segments` per quadrant. Returns the buffer and its construction parameters."""
    a = aeqd_for(core)
    out = make_valid(transformed(transformed(core, a).Buffer(distance_m, segments), _tl("WGS84"), a))
    c = core.Centroid()
    return geo_multi(out), {"method": "buffer in a local azimuthal-equidistant CRS centred on the core centroid",
                            "aeqd_centre_lonlat": [round(c.GetX(), 6), round(c.GetY(), 6)], "distance_m": distance_m,
                            "segments_per_quadrant": segments,
                            "max_chord_sag_m": distance_m * (1 - math.cos(math.pi / (4 * segments)))}


def _rings(g: ogr.Geometry):
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t == ogr.wkbLinearRing or t == ogr.wkbLineString:
        yield g
    for i in range(g.GetGeometryCount()):
        yield from _rings(g.GetGeometryRef(i))


def _chunks(g: ogr.Geometry, size: int = 64, densify_deg: float = 0.0005):
    """Boundary of `g` as short linestrings (≤ `size` segments) with their envelopes, for local queries. Edges are
    first densified in lon/lat (≤ `densify_deg`, ≈ 55 m): an EPSG:4326 edge is a straight line in lon/lat, which a
    projection of its end points alone would not represent for long edges."""
    out = []
    for r in _rings(g):
        r = r.Clone()
        r.Segmentize(densify_deg)
        pts = [r.GetPoint_2D(i) for i in range(r.GetPointCount())]
        for i in range(0, max(1, len(pts) - 1), size):
            seg = pts[i:i + size + 1]
            if len(seg) < 2:
                continue
            ls = ogr.Geometry(ogr.wkbLineString)
            for x, y in seg:
                ls.AddPoint_2D(x, y)
            out.append((ls, ls.GetEnvelope()))
    return out


def ground_distance_to_boundary(lon: float, lat: float, chunks, search_deg: float) -> Tuple[float, float]:
    """Exact ground distance (m) from (lon, lat) to the nearest boundary chunk within `search_deg`, measured in an
    AEQD centred on the point (radial distance = geodesic distance), and the azimuth (deg) of that nearest point."""
    s = aeqd_at(lon, lat)
    t = osr.CoordinateTransformation(_tl("WGS84"), s)
    best, az = math.inf, float("nan")
    o = ogr.Geometry(ogr.wkbPoint)
    o.AddPoint_2D(0.0, 0.0)
    for ls, e in chunks:
        if e[0] > lon + search_deg or e[1] < lon - search_deg or e[2] > lat + search_deg or e[3] < lat - search_deg:
            continue
        h = ls.Clone()
        h.Transform(t)
        d = h.Distance(o)
        if d < best:
            best = d
            # nearest point on the chunk: project the origin onto each segment
            for i in range(h.GetPointCount() - 1):
                (x1, y1), (x2, y2) = h.GetPoint_2D(i), h.GetPoint_2D(i + 1)
                dx, dy = x2 - x1, y2 - y1
                tt = 0.0 if dx == dy == 0 else max(0.0, min(1.0, -(x1 * dx + y1 * dy) / (dx * dx + dy * dy)))
                px, py = x1 + tt * dx, y1 + tt * dy
                if abs(math.hypot(px, py) - d) < 1e-6:
                    az = (math.degrees(math.atan2(px, py)) + 360.0) % 360.0
                    break
    return best, az


def measure_ground_buffer(extent: ogr.Geometry, core: ogr.Geometry, *, spacing_m: float = 250.0,
                          search_m: float = 6000.0) -> dict:
    """For a buffer EXTENT of a CORE, the ground distance from points sampled every `spacing_m` along every ring
    of the extent (outer and inner) to the core boundary — measured exactly per sample (AEQD centred on the
    sample), independent of the projection the buffer was built in. Distances are summarised overall and per
    45° sector of the direction from the sample to its nearest core point; samples inside the core score 0."""
    loc = aeqd_for(extent)
    to_loc = osr.CoordinateTransformation(_tl("WGS84"), loc)
    back = osr.CoordinateTransformation(loc, _tl("WGS84"))
    chunks = _chunks(core)
    search_deg = search_m / 110000.0 * 1.2
    samples = []
    for ring in _rings(extent):
        r = ring.Clone()
        r.Transform(to_loc)
        ls = ogr.Geometry(ogr.wkbLineString)
        for i in range(r.GetPointCount()):
            ls.AddPoint_2D(*r.GetPoint_2D(i))
        ls.Segmentize(spacing_m)
        n = ls.GetPointCount()
        acc, last = 0.0, None
        for i in range(n):
            p = ls.GetPoint_2D(i)
            if last is not None:
                acc += math.hypot(p[0] - last[0], p[1] - last[1])
            if last is None or acc >= spacing_m * 0.999:
                x, y, _ = back.TransformPoint(p[0], p[1])
                samples.append((x, y))
                acc = 0.0
            last = p
    # sequential on purpose: per-sample PROJ transformations created from several threads serialise on PROJ's
    # database / context locks and were measured ~12× slower than this loop (M3 final remediation, perf evidence)
    measured = []
    for x, y in samples:
        pt = ogr.Geometry(ogr.wkbPoint)
        pt.AddPoint_2D(x, y)
        if core.Contains(pt):
            measured.append((x, y, 0.0, float("nan"), True))
        else:
            d_, az_ = ground_distance_to_boundary(x, y, chunks, search_deg)
            measured.append((x, y, d_, az_, False))
    pts_in_core = 0
    ds, sectors, worst = [], {}, []
    for x, y, d, az, inside in measured:
        pts_in_core += inside
        ds.append(d)
        key = "unknown" if math.isnan(az) else ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int(((az + 22.5) % 360) // 45)]
        s = sectors.setdefault(key, {"n": 0, "min_m": math.inf, "max_m": -math.inf})
        s["n"] += 1
        s["min_m"] = min(s["min_m"], d)
        s["max_m"] = max(s["max_m"], d)
        worst.append((d, round(x, 7), round(y, 7)))
    srt = sorted(ds)

    def q(f):
        return srt[min(len(srt) - 1, max(0, int(math.ceil(f * len(srt))) - 1))] if srt else None
    worst.sort()
    return {"samples": len(ds), "spacing_m": spacing_m, "samples_inside_core": pts_in_core,
            "mean_m": (sum(ds) / len(ds)) if ds else None,
            "min_m": srt[0] if srt else None, "p01_m": q(0.01), "median_m": q(0.5), "p99_m": q(0.99),
            "max_m": srt[-1] if srt else None, "sectors": dict(sorted(sectors.items())),
            "closest_samples": [{"d_m": d, "lon": x, "lat": y} for d, x, y in worst[:3]],
            "farthest_samples": [{"d_m": d, "lon": x, "lat": y} for d, x, y in worst[-3:]],
            "method": "every extent ring sampled at a fixed ground spacing; each sample's distance to the core boundary "
                      "measured in an azimuthal-equidistant CRS centred on that sample (radial distance = geodesic)"}


def export_valid(g: ogr.Geometry, precision: int = 9, rec: list = None) -> dict:
    """GeoJSON geometry at `precision` decimals that is still VALID after the rounding (rounding can create
    self-intersections): an invalid rounded geometry is repaired (MakeValid, polygonal parts) and re-rounded."""
    import json
    cur = g
    for _ in range(4):
        gj = json.loads(cur.ExportToJson([f"COORDINATE_PRECISION={precision}"]))
        back = ogr.CreateGeometryFromJson(json.dumps(gj))
        if back.IsValid() and not back.IsEmpty():
            return gj
        if rec is not None:
            rec.append({"precision": precision, "area_km2_before": area_km2(g), "repair": "MakeValid after rounding"})
        cur = polygonal(back.MakeValid())
    raise ValueError("geometry cannot be exported valid at this precision")
