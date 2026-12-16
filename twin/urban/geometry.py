"""M11 — planar geometry for the geometric urban measurements: a local metric frame and the polygon operations the
sunlight / shadow / separation analyses need. Pure Python (no GEOS, no PROJ), deterministic.

Local frame: a tangent-plane approximation about an origin (lon0, lat0) on the WGS 84 ellipsoid —
    x = Δλ · N(φ0) · cos φ0 ,  y = Δφ · M(φ0)
with M, N the meridional and prime-vertical radii of curvature. For the analysis extents of this module (≤ ~1.5 km
from the origin, |latitude| ≤ 5° — Nairobi, Mombasa, Nakuru) the scale error stays below ~1.5 cm per km (the dominant
term is tan φ0 · Δφ); this is stated as a limitation in every answer and is far below the positional accuracy of any
building footprint source. Coordinates of a polygon: a list of rings, ring = list of (x, y), first ring the exterior,
the others holes; a ring may or may not repeat its first point.
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)
FRAME_NOTE = ("local tangent-plane frame on WGS 84 (meridional / prime-vertical radii at the origin); scale error "
              "< ~1.5 cm per km within the bounded analysis extent at |latitude| ≤ 5°")

Point = tuple
Ring = list
Polygon = list            # [exterior, hole, ...]


class LocalFrame:
    def __init__(self, lon0: float, lat0: float):
        self.lon0, self.lat0 = float(lon0), float(lat0)
        p = math.radians(self.lat0)
        w = math.sqrt(1.0 - WGS84_E2 * math.sin(p) ** 2)
        self.m = WGS84_A * (1.0 - WGS84_E2) / w ** 3           # meridional radius of curvature
        self.n = WGS84_A / w                                   # prime vertical radius of curvature
        self.kx = math.radians(1.0) * self.n * math.cos(p)     # metres per degree of longitude
        self.ky = math.radians(1.0) * self.m                   # metres per degree of latitude

    def to_xy(self, lon: float, lat: float) -> Point:
        return ((lon - self.lon0) * self.kx, (lat - self.lat0) * self.ky)

    def to_lonlat(self, x: float, y: float) -> Point:
        return (self.lon0 + x / self.kx, self.lat0 + y / self.ky)

    def polygon_xy(self, rings_lonlat: Sequence[Sequence[Sequence[float]]]) -> Polygon:
        return [_open([self.to_xy(p[0], p[1]) for p in ring]) for ring in rings_lonlat]

    def ring_lonlat(self, ring: Ring) -> list:
        pts = [list(self.to_lonlat(x, y)) for x, y in ring]
        if pts and pts[0] != pts[-1]:
            pts.append(pts[0])
        return pts


def _open(ring: list) -> list:
    return ring[:-1] if len(ring) > 1 and ring[0] == ring[-1] else ring


def polygons_from_geojson(geom: dict) -> list:
    """A GeoJSON Polygon / MultiPolygon (lon, lat) → list of polygons (each a list of rings of (lon, lat))."""
    t = geom.get("type")
    if t == "Polygon":
        return [geom["coordinates"]]
    if t == "MultiPolygon":
        return list(geom["coordinates"])
    raise ValueError(f"a building footprint must be a Polygon or MultiPolygon, not {t!r}")


def edges(ring: Ring) -> Iterable[tuple]:
    n = len(ring)
    for i in range(n):
        yield ring[i], ring[(i + 1) % n]


def ring_area(ring: Ring) -> float:
    """Signed area (shoelace): positive for counter-clockwise."""
    return 0.5 * sum(a[0] * b[1] - b[0] * a[1] for a, b in edges(ring))


def polygon_area(poly: Polygon) -> float:
    return abs(ring_area(poly[0])) - sum(abs(ring_area(h)) for h in poly[1:])


def centroid(poly: Polygon) -> Point:
    ring = poly[0]
    a = ring_area(ring)
    if abs(a) < 1e-12:
        xs, ys = zip(*ring)
        return (sum(xs) / len(xs), sum(ys) / len(ys))
    cx = sum((p[0] + q[0]) * (p[0] * q[1] - q[0] * p[1]) for p, q in edges(ring)) / (6 * a)
    cy = sum((p[1] + q[1]) * (p[0] * q[1] - q[0] * p[1]) for p, q in edges(ring)) / (6 * a)
    return (cx, cy)


def _in_ring(p: Point, ring: Ring) -> bool:
    x, y = p
    inside = False
    for (x1, y1), (x2, y2) in edges(ring):
        if (y1 > y) != (y2 > y):
            if x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def point_in_polygon(p: Point, poly: Polygon) -> bool:
    """Inside the exterior and outside every hole (a point exactly on an edge may go either way)."""
    return _in_ring(p, poly[0]) and not any(_in_ring(p, h) for h in poly[1:])


def point_segment_distance(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    ll = dx * dx + dy * dy
    if ll == 0.0:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _orient(a, b, c) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def segments_intersect(a, b, c, d) -> bool:
    d1, d2, d3, d4 = _orient(c, d, a), _orient(c, d, b), _orient(a, b, c), _orient(a, b, d)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 != 0 and d2 != 0 and d3 != 0 and d4 != 0:
        return True
    return (point_segment_distance(a, c, d) == 0 or point_segment_distance(b, c, d) == 0
            or point_segment_distance(c, a, b) == 0 or point_segment_distance(d, a, b) == 0)


def segment_distance(a, b, c, d) -> float:
    if segments_intersect(a, b, c, d):
        return 0.0
    return min(point_segment_distance(a, c, d), point_segment_distance(b, c, d),
               point_segment_distance(c, a, b), point_segment_distance(d, a, b))


def polygon_distance(p: Polygon, q: Polygon) -> float:
    """Minimum planar distance between two polygons (0 when they touch, overlap or one contains the other)."""
    if point_in_polygon(p[0][0], q) or point_in_polygon(q[0][0], p):
        return 0.0
    best = math.inf
    for rp in p:
        for a, b in edges(rp):
            for rq in q:
                for c, d in edges(rq):
                    dd = segment_distance(a, b, c, d)
                    if dd < best:
                        best = dd
                        if best == 0.0:
                            return 0.0
    return best


def boundary_distance(p: Polygon, ring: Ring) -> float:
    """Minimum distance from a polygon to a ring's boundary line (e.g. a footprint to its parcel boundary)."""
    return min(segment_distance(a, b, c, d) for rp in p for a, b in edges(rp) for c, d in edges(ring))


def bbox(poly: Polygon) -> tuple:
    xs = [x for x, _ in poly[0]]
    ys = [y for _, y in poly[0]]
    return (min(xs), min(ys), max(xs), max(ys))


def ray_entry_distance(p: Point, u: Point, poly: Polygon) -> float | None:
    """Horizontal distance t ≥ 0 at which the ray p + t·u (u a unit vector) first enters the polygon's solid, or None
    if it never does. 0 when p is inside the solid."""
    if point_in_polygon(p, poly):
        return 0.0
    best = None
    px, py = p
    ux, uy = u
    for ring in poly:
        for (x1, y1), (x2, y2) in edges(ring):
            ex, ey = x2 - x1, y2 - y1
            den = ux * ey - uy * ex
            if abs(den) < 1e-15:
                continue                                    # parallel: a grazing ray does not enter
            wx, wy = x1 - px, y1 - py
            t = (wx * ey - wy * ex) / den
            s = (wx * uy - wy * ux) / den
            if t >= 0.0 and -1e-12 <= s <= 1.0 + 1e-12 and (best is None or t < best):
                best = t
    return best


def sweep_parts(ring: Ring, v: Point) -> list:
    """The parts whose union is the Minkowski sum of a ring's polygon with the segment [0, v]: the polygon, the polygon
    translated by v, and one quadrilateral per edge. (The union is computed by the caller, e.g. PostGIS.)"""
    moved = [(x + v[0], y + v[1]) for x, y in ring]
    parts = [list(ring), moved]
    for a, b in edges(ring):
        parts.append([a, b, (b[0] + v[0], b[1] + v[1]), (a[0] + v[0], a[1] + v[1])])
    return parts


def sample_points(poly: Polygon, spacing_m: float, cap: int = 400) -> list:
    """Deterministic grid samples inside a polygon (cell centres), the centroid when the polygon is smaller than one
    cell. The spacing grows until at most `cap` samples remain."""
    x0, y0, x1, y1 = bbox(poly)
    s = max(spacing_m, 0.1)
    while ((x1 - x0) / s + 1) * ((y1 - y0) / s + 1) > cap * 4:
        s *= 1.5
    pts = []
    y = y0 + s / 2
    while y < y1:
        x = x0 + s / 2
        while x < x1:
            if point_in_polygon((x, y), poly):
                pts.append((x, y))
            x += s
        y += s
    if not pts:
        c = centroid(poly)
        pts = [c if point_in_polygon(c, poly) else poly[0][0]]
    return pts[:cap]


def ring_intersects_rect(ring: Ring, rect: tuple) -> bool:
    """Does a closed ring's polygon (exterior only, holes ignored — conservative) meet the rectangle (x0, y0, x1, y1)?
    True when they share any point: a vertex inside the rectangle, a rectangle corner inside the ring, or crossing
    edges. Coordinates in one plane (lon/lat degrees or a local frame)."""
    x0, y0, x1, y1 = rect
    ring = _open(list(ring))
    if not ring:
        return False
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    if max(xs) < x0 or min(xs) > x1 or max(ys) < y0 or min(ys) > y1:
        return False
    if any(x0 <= p[0] <= x1 and y0 <= p[1] <= y1 for p in ring):
        return True
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if any(_in_ring(c, ring) for c in corners):
        return True
    for a, b in edges(ring):
        for c, d in edges(corners):
            if segments_intersect(a, b, c, d):
                return True
    return False


def polygon_point_distance(poly: Polygon, p: Point) -> float:
    """Distance from a point to a polygon's solid (0 inside)."""
    if point_in_polygon(p, poly):
        return 0.0
    return min(point_segment_distance(p, a, b) for ring in poly for a, b in edges(ring))
