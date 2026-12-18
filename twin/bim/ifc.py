"""IFC semantics of the M12 BIM profile (`pe-bim-ifc-profile/1`) on top of the STEP reader: units, spatial structure,
georeferencing, placements, tessellation of the supported geometry, exterior-shell classification.

`analyse(step, schema)` -> (facts, reasons, model). Any reason means the file is REJECTED (all or nothing: an element
whose geometry is outside the profile is named, never dropped). Entity attribute positions are those common to
IFC2X3 TC1 and IFC4 ADD2 for every entity read here (an IfcProduct's ObjectPlacement / Representation are attributes
6 / 7 in both).
"""
from __future__ import annotations

import math
import re
from collections import defaultdict

import numpy as np

from ..tiles3d import earcut, geodesy, mesh as tmesh
from . import georef
from .step import DERIVED, Entity, Enum, Ref, StepFile, Typed

MAX_REASON_ENTITIES = 50          # geometry reasons listed per file; the rest are counted in one closing reason
MAX_VERTICES = 2_000_000
MAX_TRIANGLES = 2_000_000
MAX_ELEMENTS = 100_000
MAX_EXTENT_M = 2_000.0            # diagonal of the model's bounding box
MAX_OFFSET_M = 10_000.0           # farthest vertex from the georeferenced model origin (float32 tile coordinates)
MAX_PLACEMENT_CHAIN = 64
MAX_MAPPED_DEPTH = 4
MAP_SCALE_RANGE = (0.999, 1.001)
PLANARITY_TOL_M = 1e-3
DEGENERATE_ALTITUDE_M = 1e-9      # as twin/tiles3d/validate.py

SI_PREFIX = {None: 1.0, "MILLI": 1e-3, "CENTI": 1e-2, "DECI": 1e-1}
# element types whose geometry is converted; ObjectPlacement / Representation are attributes 6 / 7 of every one
ELEMENT_TYPES = ("IFCWALL", "IFCWALLSTANDARDCASE", "IFCSLAB", "IFCROOF", "IFCCURTAINWALL", "IFCCOLUMN", "IFCBEAM",
                 "IFCDOOR", "IFCWINDOW", "IFCSTAIR", "IFCSTAIRFLIGHT", "IFCRAMP", "IFCRAMPFLIGHT", "IFCRAILING",
                 "IFCCOVERING", "IFCPLATE", "IFCMEMBER", "IFCFOOTING", "IFCBUILDINGELEMENTPROXY",
                 "IFCFURNISHINGELEMENT", "IFCSPACE")
SHELL_ALWAYS = ("IFCROOF",)
SHELL_IF_EXTERNAL = ("IFCWALL", "IFCWALLSTANDARDCASE", "IFCSLAB", "IFCCURTAINWALL", "IFCCOLUMN", "IFCBEAM")
SHELL_SLAB_TYPES = ("ROOF", "BASESLAB")
SPATIAL_TYPES = ("IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY")
IGNORED_REPRESENTATIONS = ("axis", "footprint", "box")   # alternative representations of the same element
GEOMETRY_ITEMS = ("IFCEXTRUDEDAREASOLID", "IFCFACETEDBREP", "IFCTRIANGULATEDFACESET", "IFCPOLYGONALFACESET",
                  "IFCMAPPEDITEM")
_GLOBAL_ID = re.compile(r"^[0-3][0-9A-Za-z_$]{21}$")
_COMMON_PSET = re.compile(r"^Pset_[A-Za-z0-9]+Common$")
_EPSG = re.compile(r"^\s*EPSG\s*:\s*([0-9]{4,6})\s*$", re.I)


class Reject(Exception):
    def __init__(self, code: str, message: str, entity: Entity | None = None):
        super().__init__(message)
        self.code, self.message, self.entity = code, message, entity


class _Abort(Exception):
    """A whole-file limit was reached while tessellating."""

    def __init__(self, reason: dict):
        self.reason = reason


class Model:
    """What `convert` needs of an accepted file. Positions are float32 in the tile frame's glTF axes (x east, y up,
    z -north) at the anchor; `feature` is the element index of each vertex (vertices grouped by element)."""
    __slots__ = ("schema", "anchor", "frame", "elements", "positions", "feature", "triangles", "storeys", "region",
                 "extent_m")


def label(ent: Entity) -> str:
    return f"#{ent.id} {ent.type}"


def _clip(text, n: int = 60) -> str:
    s = "".join(ch if ch.isprintable() else "?" for ch in str(text))
    return s if len(s) <= n else s[: n - 1] + "…"


def _arg(ent: Entity, i: int):
    v = ent.args[i] if i < len(ent.args) else None
    return None if v is DERIVED else v


def _number(v, what: str, ent: Entity | None = None) -> float:
    if isinstance(v, Typed):
        v = v.value
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise Reject("bim.geometry_invalid", f"{what} is not a number; re-export the model", ent)
    f = float(v)
    if not math.isfinite(f):
        raise Reject("bim.geometry_invalid", f"{what} is not a finite number; re-export the model", ent)
    return f


def _text(v):
    if isinstance(v, Typed):
        v = v.value
    return v if isinstance(v, str) and not isinstance(v, Enum) else None


class _Analysis:
    def __init__(self, step: StepFile, schema: str):
        self.E = step.entities
        self.schema = schema
        self.scale = 1.0                       # project length unit -> metres
        self._placements: dict = {}
        self.n_vertices = self.n_triangles = 0

    # ---- access --------------------------------------------------------------------------------------------------
    def ent(self, ref, types=None, what: str = "value", owner: Entity | None = None,
            code: str = "bim.geometry_unsupported") -> Entity:
        if not isinstance(ref, Ref):
            raise Reject("bim.geometry_invalid", f"{what} is missing or is not an entity reference; re-export the "
                                                 f"model", owner)
        e = self.E[ref.id]
        if types is not None and e.type not in types:
            raise Reject(code, f"{what} is an {e.type}, which is outside the supported profile (supported: "
                               f"{', '.join(types)}); re-export with that geometry simplified", e)
        return e

    def refs(self, v, what: str, owner: Entity | None = None) -> list:
        if not isinstance(v, list) or any(not isinstance(r, Ref) for r in v):
            raise Reject("bim.geometry_invalid", f"{what} is not a list of entity references; re-export the model",
                         owner)
        return v

    def coords(self, ref, owner: Entity | None = None, dims=(2, 3)) -> tuple:
        p = self.ent(ref, ("IFCCARTESIANPOINT",), "a point", owner)
        c = _arg(p, 0)
        if not isinstance(c, list) or len(c) not in dims:
            raise Reject("bim.geometry_invalid", f"a point does not have {' or '.join(map(str, dims))} coordinates", p)
        return tuple(_number(v, "a coordinate", p) * self.scale for v in c)

    def direction(self, ref, owner: Entity | None = None, dims=(2, 3)) -> np.ndarray:
        d = self.ent(ref, ("IFCDIRECTION",), "a direction", owner)
        c = _arg(d, 0)
        if not isinstance(c, list) or len(c) not in dims:
            raise Reject("bim.geometry_invalid", "a direction does not have 2 or 3 ratios", d)
        v = np.array([_number(x, "a direction ratio", d) for x in c] + [0.0] * (3 - len(c)))
        n = float(np.linalg.norm(v))
        if not n > 1e-12:
            raise Reject("bim.geometry_invalid", "a direction has zero length", d)
        return v / n

    # ---- placements ----------------------------------------------------------------------------------------------
    def axis2(self, ref, owner: Entity | None = None) -> np.ndarray:
        """IfcAxis2Placement3D / 2D -> 4x4 (metres)."""
        p = self.ent(ref, ("IFCAXIS2PLACEMENT3D", "IFCAXIS2PLACEMENT2D"), "a placement", owner)
        m = np.eye(4)
        loc = self.coords(_arg(p, 0), p)
        m[:len(loc), 3] = loc
        if p.type == "IFCAXIS2PLACEMENT2D":
            x = self.direction(_arg(p, 1), p) if _arg(p, 1) is not None else np.array([1.0, 0.0, 0.0])
            z = np.array([0.0, 0.0, 1.0])
            if abs(x[2]) > 1e-12:
                raise Reject("bim.geometry_invalid", "a 2D placement has a 3D direction", p)
        else:
            z = self.direction(_arg(p, 1), p) if _arg(p, 1) is not None else np.array([0.0, 0.0, 1.0])
            x = self.direction(_arg(p, 2), p) if _arg(p, 2) is not None else np.array([1.0, 0.0, 0.0])
            x = x - float(x @ z) * z
            n = float(np.linalg.norm(x))
            if not n > 1e-9:
                raise Reject("bim.geometry_invalid", "a placement's RefDirection is parallel to its Axis", p)
            x = x / n
        m[:3, 0], m[:3, 1], m[:3, 2] = x, np.cross(z, x), z
        return m

    def placement(self, ref, owner: Entity | None = None) -> np.ndarray:
        """IfcLocalPlacement chain -> 4x4 to the world coordinate system (iterative, cycle-safe)."""
        if ref is None:
            return np.eye(4)
        chain, cur, seen, base = [], ref, set(), np.eye(4)
        while cur is not None:
            if not isinstance(cur, Ref):
                raise Reject("bim.geometry_invalid", "an ObjectPlacement is not an entity reference", owner)
            if cur.id in self._placements:
                base = self._placements[cur.id]
                break
            e = self.ent(cur, ("IFCLOCALPLACEMENT",), "an ObjectPlacement", owner)
            if cur.id in seen or len(chain) >= MAX_PLACEMENT_CHAIN:
                raise Reject("bim.geometry_invalid", f"a placement chain is cyclic or longer than "
                                                     f"{MAX_PLACEMENT_CHAIN}; re-export the model", e)
            seen.add(cur.id)
            chain.append(e)
            cur = _arg(e, 0)
        for e in reversed(chain):
            base = base @ self.axis2(_arg(e, 1), e)
            self._placements[e.id] = base
        return self._placements[ref.id]

    # ---- polygons ------------------------------------------------------------------------------------------------
    def _count(self, n_vertices: int, n_triangles: int):
        self.n_vertices += n_vertices
        self.n_triangles += n_triangles
        if self.n_vertices > MAX_VERTICES or self.n_triangles > MAX_TRIANGLES:
            raise _Abort({"code": "bim.geometry_invalid",
                          "message": f"the model has more than {MAX_VERTICES} vertices or {MAX_TRIANGLES} triangles; "
                                     f"export a simplified model (lower level of detail)"})

    @staticmethod
    def _planar_face(points: np.ndarray, outer: list, holes: list, owner: Entity) -> list:
        """Triangles (index triples into `points`) of one planar face; wound as the outer loop is."""
        if len(outer) < 3 or any(len(h) < 3 for h in holes):
            raise Reject("bim.geometry_invalid", "a face loop has fewer than 3 vertices", owner)
        p = points[outer]
        nxt = np.roll(p, -1, axis=0)
        normal = np.array([np.sum((p[:, 1] - nxt[:, 1]) * (p[:, 2] + nxt[:, 2])),
                           np.sum((p[:, 2] - nxt[:, 2]) * (p[:, 0] + nxt[:, 0])),
                           np.sum((p[:, 0] - nxt[:, 0]) * (p[:, 1] + nxt[:, 1]))])      # Newell: 2 x area vector
        area2 = float(np.linalg.norm(normal))
        if not area2 > 1e-10:
            raise Reject("bim.geometry_invalid", "a face has no area (degenerate loop)", owner)
        n = normal / area2
        axis = np.eye(3)[int(np.argmin(np.abs(n)))]
        u = np.cross(n, axis)
        u /= np.linalg.norm(u)
        v = np.cross(n, u)                                   # u x v = n
        used = list(outer) + [i for h in holes for i in h]
        rel = points[used] - p[0]
        size = float(np.max(np.linalg.norm(rel, axis=1)))
        if float(np.max(np.abs(rel @ n))) > PLANARITY_TOL_M + 1e-4 * size:
            raise Reject("bim.geometry_invalid", "a face is not planar (more than 1 mm off its plane)", owner)
        X, Y = {}, {}
        for k, i in enumerate(used):
            X[i], Y[i] = float(rel[k] @ u), float(rel[k] @ v)
        tris = earcut.triangulate(X, Y, list(outer), [list(h) for h in holes])
        want = abs(earcut.ring_area2(X, Y, outer)) - sum(abs(earcut.ring_area2(X, Y, h)) for h in holes)
        got = sum((X[b] - X[a]) * (Y[c] - Y[a]) - (X[c] - X[a]) * (Y[b] - Y[a]) for a, b, c in tris)
        if not tris or want <= 0 or abs(got - want) > 1e-6 * want + 1e-9:
            raise Reject("bim.geometry_invalid", "a face cannot be triangulated (self-intersecting loop, or an inner "
                                                 "loop outside the outer loop)", owner)
        return tris

    # ---- profiles and extrusions ---------------------------------------------------------------------------------
    def _curve_ring(self, ref, owner: Entity) -> list:
        """A closed 2D curve -> list of (x, y) metres without the closing duplicate."""
        c = self.ent(ref, ("IFCPOLYLINE", "IFCINDEXEDPOLYCURVE"), "a profile curve", owner)
        if c.type == "IFCPOLYLINE":
            pts = [self.coords(r, c, dims=(2,)) for r in self.refs(_arg(c, 0), "IfcPolyline.Points", c)]
        else:
            pl = self.ent(_arg(c, 0), ("IFCCARTESIANPOINTLIST2D",), "IfcIndexedPolyCurve.Points", c)
            rows = _arg(pl, 0)
            if not isinstance(rows, list) or any(not isinstance(r, list) or len(r) != 2 for r in rows):
                raise Reject("bim.geometry_invalid", "IfcCartesianPointList2D.CoordList is not a list of 2D points", pl)
            all_pts = [tuple(_number(v, "a coordinate", pl) * self.scale for v in r) for r in rows]
            segs = _arg(c, 1)
            if segs is None:
                pts = all_pts
            else:
                idx: list = []
                if not isinstance(segs, list):
                    raise Reject("bim.geometry_invalid", "IfcIndexedPolyCurve.Segments is not a list", c)
                for s in segs:
                    if not isinstance(s, Typed) or s.type != "IFCLINEINDEX":
                        kind = s.type if isinstance(s, Typed) else "a value that is not IfcLineIndex"
                        raise Reject("bim.geometry_unsupported",
                                     f"a profile curve has a {kind} segment; only straight segments (IfcLineIndex) are "
                                     f"supported — export arcs as polylines", c)
                    seg = s.value
                    if not isinstance(seg, list) or len(seg) < 2 or any(isinstance(i, bool) or not isinstance(i, int)
                                                                        for i in seg):
                        raise Reject("bim.geometry_invalid", "an IfcLineIndex is not a list of point indices", c)
                    if idx and idx[-1] != seg[0]:
                        raise Reject("bim.geometry_invalid", "the segments of a profile curve are not connected", c)
                    idx.extend(seg if not idx else seg[1:])
                if any(i < 1 or i > len(all_pts) for i in idx):
                    raise Reject("bim.geometry_invalid", "a profile curve index is outside its point list", c)
                pts = [all_pts[i - 1] for i in idx]
        if len(pts) < 4 or pts[0] != pts[-1]:
            raise Reject("bim.geometry_invalid", "a profile curve is not closed (its last point must equal its first)",
                         c)
        return pts[:-1]

    def _profile(self, ref, owner: Entity) -> tuple:
        """-> (outer ring, [hole rings]) as lists of (x, y) metres in the profile's plane."""
        p = self.ent(ref, ("IFCRECTANGLEPROFILEDEF", "IFCARBITRARYCLOSEDPROFILEDEF", "IFCARBITRARYPROFILEDEFWITHVOIDS"),
                     "the swept profile", owner)
        if not isinstance(_arg(p, 0), Enum) or _arg(p, 0) != "AREA":
            raise Reject("bim.geometry_unsupported", "the swept profile is not an .AREA. profile; only area profiles are supported", p)
        if p.type == "IFCRECTANGLEPROFILEDEF":
            xd, yd = _number(_arg(p, 3), "XDim", p) * self.scale, _number(_arg(p, 4), "YDim", p) * self.scale
            if not (xd > 0 and yd > 0):
                raise Reject("bim.geometry_invalid", "a rectangle profile has a non-positive dimension", p)
            ring = [(-xd / 2, -yd / 2), (xd / 2, -yd / 2), (xd / 2, yd / 2), (-xd / 2, yd / 2)]
            if _arg(p, 2) is not None:
                m = self.axis2(self.ent(_arg(p, 2), ("IFCAXIS2PLACEMENT2D",), "a profile position", p) and _arg(p, 2), p)
                ring = [(m[0, 0] * x + m[0, 1] * y + m[0, 3], m[1, 0] * x + m[1, 1] * y + m[1, 3]) for x, y in ring]
            return ring, []
        outer = self._curve_ring(_arg(p, 2), p)
        holes = []
        if p.type == "IFCARBITRARYPROFILEDEFWITHVOIDS":
            holes = [self._curve_ring(r, p) for r in self.refs(_arg(p, 3), "InnerCurves", p)]
        return outer, holes

    def _extrusion(self, item: Entity) -> tuple:
        outer, holes = self._profile(_arg(item, 0), item)
        pos = self.axis2(_arg(item, 1), item) if _arg(item, 1) is not None else np.eye(4)
        if _arg(item, 1) is not None and self.E[_arg(item, 1).id].type != "IFCAXIS2PLACEMENT3D":
            raise Reject("bim.geometry_invalid", "IfcExtrudedAreaSolid.Position is not an IfcAxis2Placement3D", item)
        d = self.direction(_arg(item, 2), item, dims=(3,))
        depth = _number(_arg(item, 3), "Depth", item) * self.scale
        if not depth > 0:
            raise Reject("bim.geometry_invalid", "an extrusion has a non-positive Depth", item)
        if abs(d[2]) < 1e-6:
            raise Reject("bim.geometry_invalid", "an extrusion direction lies in the plane of its profile", item)
        rings = [outer] + holes
        flat = [pt for r in rings for pt in r]
        n = len(flat)
        X = {i: flat[i][0] for i in range(n)}
        Y = {i: flat[i][1] for i in range(n)}
        idx, k = [], 0
        for r in rings:
            idx.append(list(range(k, k + len(r))))
            k += len(r)
        base = np.array([[x, y, 0.0] for x, y in flat])
        cap = self._planar_face(base, idx[0], idx[1:], item)
        # _planar_face winds as the outer loop: make the cap counter-clockwise seen from +z
        if earcut.ring_area2(X, Y, idx[0]) < 0:
            cap = [(a, c, b) for a, b, c in cap]
        tris = [(a, c, b) for a, b, c in cap] + [(a + n, b + n, c + n) for a, b, c in cap]
        for ri, ring in enumerate(idx):
            ccw = earcut.ring_area2(X, Y, ring) > 0
            order = ring if ccw == (ri == 0) else ring[::-1]          # outer counter-clockwise, holes clockwise
            for a, b in zip(order, order[1:] + order[:1]):
                tris.append((a, b, b + n))
                tris.append((a, b + n, a + n))
        if d[2] < 0:
            tris = [(a, c, b) for a, b, c in tris]
        verts = np.vstack([base, base + d * depth])
        return verts @ pos[:3, :3].T + pos[:3, 3], np.array(tris, dtype=np.int64)

    # ---- face-based geometry ---------------------------------------------------------------------------------------
    def _brep(self, item: Entity) -> tuple:
        shell = self.ent(_arg(item, 0), ("IFCCLOSEDSHELL",), "IfcFacetedBrep.Outer", item)
        index: dict = {}
        pts: list = []
        loops_by_face = []
        for fr in self.refs(_arg(shell, 0), "IfcClosedShell.CfsFaces", shell):
            face = self.ent(fr, ("IFCFACE",), "a shell face", shell)
            outer, holes, n_bounds = None, [], 0
            for br in self.refs(_arg(face, 0), "IfcFace.Bounds", face):
                bound = self.ent(br, ("IFCFACEOUTERBOUND", "IFCFACEBOUND"), "a face bound", face)
                loop = self.ent(_arg(bound, 0), ("IFCPOLYLOOP",), "a face bound's loop", bound)
                ring = []
                for pr in self.refs(_arg(loop, 0), "IfcPolyLoop.Polygon", loop):
                    c = self.coords(pr, loop, dims=(3,))
                    if c not in index:
                        index[c] = len(pts)
                        pts.append(c)
                    if not ring or ring[-1] != index[c]:
                        ring.append(index[c])
                if len(ring) > 1 and ring[0] == ring[-1]:
                    ring.pop()
                if _arg(bound, 1) == "F":
                    ring.reverse()
                n_bounds += 1
                if bound.type == "IFCFACEOUTERBOUND":
                    if outer is not None:
                        raise Reject("bim.geometry_invalid", "a face has two outer bounds", face)
                    outer = ring
                else:
                    holes.append(ring)
            if outer is None and n_bounds == 1:
                outer, holes = holes[0], []
            if outer is None:
                raise Reject("bim.geometry_invalid", "a face with several bounds has no IfcFaceOuterBound", face)
            loops_by_face.append((outer, holes, face))
            self._count(0, sum(len(r) for r in [outer] + holes))
        if not pts:
            raise Reject("bim.geometry_invalid", "an IfcFacetedBrep has no faces", item)
        P = np.array(pts, dtype=np.float64)
        tris: list = []
        for outer, holes, face in loops_by_face:
            tris.extend(self._planar_face(P, outer, holes, face))
        T = np.array(tris, dtype=np.int64)
        return self._closed_outward(P, T, item, "IfcFacetedBrep (IfcClosedShell)")

    @staticmethod
    def _signed_volume(P: np.ndarray, T: np.ndarray) -> float:
        a, b, c = P[T[:, 0]] - P[0], P[T[:, 1]] - P[0], P[T[:, 2]] - P[0]
        return float(np.sum(np.einsum("ij,ij->i", a, np.cross(b, c))) / 6.0)

    def _closed_outward(self, P, T, item: Entity, what: str) -> tuple:
        """A shell that is declared closed must be: every edge used once in each direction. Faces pointing inwards
        (negative enclosed volume) are turned over."""
        n = len(P)
        keys = np.concatenate([T[:, 0] * n + T[:, 1], T[:, 1] * n + T[:, 2], T[:, 2] * n + T[:, 0]])
        back = np.concatenate([T[:, 1] * n + T[:, 0], T[:, 2] * n + T[:, 1], T[:, 0] * n + T[:, 2]])
        if len(tmesh.directed_edge_conflicts(T)) or not np.array_equal(np.sort(keys), np.sort(back)):
            raise Reject("bim.geometry_invalid", f"an {what} is not a closed, consistently oriented surface (open "
                                                 f"edges, or faces wound inconsistently); repair the solid and "
                                                 f"re-export", item)
        vol = self._signed_volume(P, T)
        if not abs(vol) > 1e-12:
            raise Reject("bim.geometry_invalid", f"an {what} encloses no volume", item)
        return P, (T if vol > 0 else T[:, ::-1].copy())

    def _point_list(self, ref, owner: Entity) -> np.ndarray:
        pl = self.ent(ref, ("IFCCARTESIANPOINTLIST3D",), "Coordinates", owner)
        rows = _arg(pl, 0)
        if not isinstance(rows, list) or not rows or any(not isinstance(r, list) or len(r) != 3 for r in rows):
            raise Reject("bim.geometry_invalid", "IfcCartesianPointList3D.CoordList is not a list of 3D points", pl)
        self._count(len(rows), 0)
        return np.array([[_number(v, "a coordinate", pl) for v in r] for r in rows], dtype=np.float64) * self.scale

    @staticmethod
    def _indices(rows, n_points: int, owner: Entity, exact=None) -> list:
        if not isinstance(rows, list) or not rows:
            raise Reject("bim.geometry_invalid", "a face index list is empty or not a list", owner)
        out = []
        for r in rows:
            if (not isinstance(r, list) or (exact is not None and len(r) != exact) or len(r) < 3
                    or any(isinstance(i, bool) or not isinstance(i, int) or i < 1 or i > n_points for i in r)):
                raise Reject("bim.geometry_invalid", "a face index is malformed or outside the point list (indices "
                                                     "are 1-based)", owner)
            out.append([i - 1 for i in r])
        return out

    def _triangulated(self, item: Entity) -> tuple:
        P = self._point_list(_arg(item, 0), item)
        extra = _arg(item, 4)
        if isinstance(extra, list) and extra and not isinstance(extra[0], list):
            raise Reject("bim.geometry_unsupported", "IfcTriangulatedFaceSet.PnIndex is not supported; export the "
                                                     "face set with CoordIndex referring to the point list directly",
                         item)
        T = np.array(self._indices(_arg(item, 3), len(P), item, exact=3), dtype=np.int64)
        self._count(0, len(T))
        return P, T

    def _polygonal(self, item: Entity) -> tuple:
        P = self._point_list(_arg(item, 0), item)
        if _arg(item, 3) is not None:
            raise Reject("bim.geometry_unsupported", "IfcPolygonalFaceSet.PnIndex is not supported; export the face "
                                                     "set with CoordIndex referring to the point list directly", item)
        tris: list = []
        for fr in self.refs(_arg(item, 2), "IfcPolygonalFaceSet.Faces", item):
            face = self.ent(fr, ("IFCINDEXEDPOLYGONALFACE", "IFCINDEXEDPOLYGONALFACEWITHVOIDS"), "a face", item)
            outer = self._indices([_arg(face, 0)], len(P), face)[0]
            holes = self._indices(_arg(face, 1), len(P), face) if face.type.endswith("WITHVOIDS") else []
            self._count(0, len(outer) + sum(len(h) for h in holes))
            tris.extend(self._planar_face(P, outer, holes, face))
        if not tris:
            raise Reject("bim.geometry_invalid", "an IfcPolygonalFaceSet has no faces", item)
        return P, np.array(tris, dtype=np.int64)

    def _operator(self, ref, owner: Entity) -> np.ndarray:
        op = self.ent(ref, ("IFCCARTESIANTRANSFORMATIONOPERATOR3D",), "IfcMappedItem.MappingTarget", owner)
        m = np.eye(4)
        axes = [_arg(op, 0), _arg(op, 1), _arg(op, 4)]
        if any(a is not None for a in axes):
            if any(a is None for a in axes):
                raise Reject("bim.geometry_unsupported", "a mapping target gives only some of Axis1 / Axis2 / Axis3; "
                                                         "the profile needs all three or none", op)
            r = np.stack([self.direction(a, op, dims=(3,)) for a in axes], axis=1)
            if not np.allclose(r.T @ r, np.eye(3), atol=1e-6) or np.linalg.det(r) < 0:
                raise Reject("bim.geometry_unsupported", "a mapping target's axes are not a right-handed orthonormal "
                                                         "frame (mirrored or skewed instances are not supported)", op)
            m[:3, :3] = r
        m[:3, 3] = self.coords(_arg(op, 2), op, dims=(3,))
        s = _arg(op, 3)
        if s is not None and abs(_number(s, "Scale", op) - 1.0) > 1e-9:
            raise Reject("bim.geometry_unsupported", "a mapped item is scaled; only Scale 1 is supported", op)
        return m

    def _items(self, rep: Entity, depth: int) -> list:
        """Meshes [(vertices (n,3) metres, triangles (m,3))] of a representation's items, in its coordinate system."""
        out = []
        items = self.refs(_arg(rep, 3), "IfcShapeRepresentation.Items", rep)
        if not items:
            raise Reject("bim.geometry_invalid", "a Body representation has no items", rep)
        for r in items:
            item = self.E[r.id]
            if item.type == "IFCEXTRUDEDAREASOLID":
                part = self._extrusion(item)
                self._count(len(part[0]), len(part[1]))
            elif item.type == "IFCFACETEDBREP":
                part = self._brep(item)
                self._count(len(part[0]), 0)
            elif item.type == "IFCTRIANGULATEDFACESET":
                part = self._triangulated(item)
            elif item.type == "IFCPOLYGONALFACESET":
                part = self._polygonal(item)
            elif item.type == "IFCMAPPEDITEM":
                if depth >= MAX_MAPPED_DEPTH:
                    raise Reject("bim.geometry_unsupported", f"mapped items are nested deeper than {MAX_MAPPED_DEPTH}",
                                 item)
                source = self.ent(_arg(item, 0), ("IFCREPRESENTATIONMAP",), "IfcMappedItem.MappingSource", item)
                m = self._operator(_arg(item, 1), item) @ self.axis2(_arg(source, 0), source)
                sub = self.ent(_arg(source, 1), ("IFCSHAPEREPRESENTATION",), "a mapped representation", source)
                for V, T in self._items(sub, depth + 1):
                    out.append((V @ m[:3, :3].T + m[:3, 3], T))
                continue
            else:
                raise Reject("bim.geometry_unsupported",
                             f"{item.type} is outside the supported profile (supported: IfcExtrudedAreaSolid with "
                             f"rectangle / polyline profiles, IfcFacetedBrep, IfcTriangulatedFaceSet, "
                             f"IfcPolygonalFaceSet, IfcMappedItem of those); export this geometry as a tessellation "
                             f"or a faceted BREP", item)
            out.append(part)
        return out

    def element_mesh(self, ent: Entity) -> tuple:
        """-> (vertices (n,3) metres in world coordinates, triangles (m,3)), compacted to the vertices used."""
        m = self.placement(_arg(ent, 5), ent)
        shape = self.E[_arg(ent, 6).id]
        bodies = []
        for r in self.refs(_arg(shape, 2), "IfcProductDefinitionShape.Representations", shape):
            rep = self.ent(r, ("IFCSHAPEREPRESENTATION",), "a representation", shape)
            ident = _text(_arg(rep, 1))
            if ident is not None and ident.strip().lower() == "body":
                bodies.append(rep)
            elif ident is None or ident.strip().lower() not in IGNORED_REPRESENTATIONS:
                raise Reject("bim.geometry_unsupported",
                             f"a representation with identifier {_clip(ident, 24)!r} is outside the supported profile "
                             f"(only 'Body' is converted; 'Axis', 'FootPrint' and 'Box' are ignored as alternative "
                             f"views of the same element); remove it from the export", ent)
        if not bodies:
            raise Reject("bim.geometry_unsupported", "the element has a shape but no 'Body' representation; export "
                                                     "its solid geometry", ent)
        parts = [p for rep in bodies for p in self._items(rep, 0)]
        V = np.vstack([p[0] for p in parts])
        offsets = np.cumsum([0] + [len(p[0]) for p in parts[:-1]])
        T = np.vstack([p[1] + o for p, o in zip(parts, offsets)])
        if not np.isfinite(V).all():
            raise Reject("bim.geometry_invalid", "the element has a non-finite coordinate", ent)
        used, inverse = np.unique(T, return_inverse=True)
        V, T = V[used], inverse.reshape(-1, 3)
        _g, altitude = tmesh.triangle_measures(V, T)
        if np.any(altitude <= DEGENERATE_ALTITUDE_M):
            raise Reject("bim.geometry_invalid", f"the element has {int(np.sum(altitude <= DEGENERATE_ALTITUDE_M))} "
                                                 f"degenerate (zero-area) triangle(s); repair the geometry and "
                                                 f"re-export", ent)
        return V @ m[:3, :3].T + m[:3, 3], T


def _units(an: _Analysis, project: Entity, facts: dict, reasons: list) -> bool:
    fix = ("set the project's length unit to SI metres or millimetres (IfcSIUnit LENGTHUNIT METRE, optional prefix "
           "MILLI / CENTI / DECI) and re-export")
    try:
        ua = an.ent(_arg(project, 8), ("IFCUNITASSIGNMENT",), "IfcProject.UnitsInContext", project)
        units = [an.E[r.id] for r in an.refs(_arg(ua, 0), "IfcUnitAssignment.Units", ua)]
    except Reject:
        reasons.append({"code": "bim.units_missing", "message": f"the IfcProject has no unit assignment; {fix}",
                        "entity": label(project)})
        return False

    def unit_type(u):
        return _arg(u, 1) if u.type in ("IFCSIUNIT", "IFCCONVERSIONBASEDUNIT", "IFCCONTEXTDEPENDENTUNIT") else None

    lengths = [u for u in units if unit_type(u) == "LENGTHUNIT"]
    if not lengths:
        reasons.append({"code": "bim.units_missing", "message": f"the IfcProject declares no length unit; {fix}",
                        "entity": label(project)})
        return False
    ok = True
    u = lengths[0]
    prefix = _arg(u, 2) if u.type == "IFCSIUNIT" else None
    if len(lengths) > 1 or u.type != "IFCSIUNIT" or _arg(u, 3) != "METRE" or prefix not in SI_PREFIX:
        what = (f"{len(lengths)} length units" if len(lengths) > 1 else
                f"a {u.type} length unit ({_clip(_arg(u, 2) if u.type != 'IFCSIUNIT' else str(prefix) + ' ' + str(_arg(u, 3)), 30)})")
        reasons.append({"code": "bim.units_unsupported",
                        "message": f"the project declares {what}; imperial and other conversion-based length units "
                                   f"are not converted — {fix}", "entity": label(u)})
        ok = False
    else:
        an.scale = SI_PREFIX[prefix]
        facts["length_unit"] = {"name": "METRE", "prefix": None if prefix is None else str(prefix),
                                "to_metres": an.scale}
    for a in (x for x in units if unit_type(x) == "PLANEANGLEUNIT"):
        radian = a.type == "IFCSIUNIT" and _arg(a, 3) == "RADIAN" and _arg(a, 2) is None
        degree = False
        if a.type == "IFCCONVERSIONBASEDUNIT" and (_text(_arg(a, 2)) or "").strip().upper() == "DEGREE":
            try:
                mwu = an.ent(_arg(a, 3), ("IFCMEASUREWITHUNIT",), "ConversionFactor", a)
                degree = abs(_number(_arg(mwu, 0), "the conversion factor", mwu) - math.pi / 180.0) < 1e-6
            except Reject:
                degree = False
        if not (radian or degree):
            reasons.append({"code": "bim.units_unsupported",
                            "message": "the project's plane angle unit is neither SI RADIAN nor a conversion-based "
                                       "DEGREE (pi/180 rad); set it to one of those and re-export",
                            "entity": label(a)})
            ok = False
    return ok


_GEOREF_FIX = ("export with IfcMapConversion + IfcProjectedCRS named EPSG:32737 (WGS 84 / UTM zone 37S) or EPSG:32736 "
               "(zone 36S), or set IfcSite RefLatitude / RefLongitude / RefElevation")


def _georeference(an: _Analysis, project: Entity, by_type: dict, facts: dict, reasons: list):
    """-> a dict describing how model coordinates (metres) become scene positions, or None (a reason was added)."""
    def bad(code, message, ent=None):
        r = {"code": code, "message": message}
        if ent is not None:
            r["entity"] = label(ent)
        reasons.append(r)
        return None

    # the model context: true north, and a world coordinate system that must be the identity
    contexts = []
    for r in (_arg(project, 7) if isinstance(_arg(project, 7), list) else []):
        if isinstance(r, Ref) and an.E[r.id].type == "IFCGEOMETRICREPRESENTATIONCONTEXT":
            c = an.E[r.id]
            if _arg(c, 2) == 3 or (_text(_arg(c, 1)) or "").strip().lower() == "model":
                contexts.append(c)
    north = np.array([0.0, 1.0])
    try:
        for c in contexts[:1]:
            if _arg(c, 4) is not None:
                if not np.allclose(an.axis2(_arg(c, 4), c), np.eye(4), atol=1e-9):
                    return bad("bim.georeferencing_invalid",
                               "the model context's WorldCoordinateSystem is not the identity placement (origin 0,0,0, "
                               "axes unrotated); this profile places the model by its georeferencing only — export "
                               "with an identity world coordinate system", c)
            if _arg(c, 5) is not None:
                d = an.direction(_arg(c, 5), c)
                if abs(d[2]) > 1e-9 or not np.hypot(d[0], d[1]) > 1e-9:
                    return bad("bim.georeferencing_invalid", "TrueNorth is not a direction in the XY plane; set a 2D "
                                                             "TrueNorth and re-export", c)
                north = d[:2] / np.hypot(d[0], d[1])
    except Reject as exc:
        return bad("bim.georeferencing_invalid", f"the model context cannot be read: {exc.message}", exc.entity)

    conversions = by_type.get("IFCMAPCONVERSION", []) if an.schema == "IFC4" else []
    if conversions:
        try:
            params = []
            for mc in conversions:
                crs = an.ent(_arg(mc, 1), None, "IfcMapConversion.TargetCRS", mc)
                name = _text(_arg(crs, 0)) if crs.type == "IFCPROJECTEDCRS" else None
                m = _EPSG.match(name or "")
                code = f"EPSG:{int(m.group(1))}" if m else None
                if code not in georef.SUPPORTED_CRS:
                    return bad("bim.crs_unsupported",
                               f"the target CRS is {_clip(name if name is not None else crs.type, 40)!r}; only "
                               f"EPSG:32737 and EPSG:32736 (WGS 84 / UTM zones 37S, 36S) are supported — a CRS on "
                               f"another datum (e.g. Arc 1960, EPSG:21037) needs a datum shift this converter does "
                               f"not perform. Reproject the survey origin and {_GEOREF_FIX}", crs)
                if _arg(crs, 6) is not None:
                    mu = an.E[_arg(crs, 6).id] if isinstance(_arg(crs, 6), Ref) else None
                    if mu is None or mu.type != "IFCSIUNIT" or _arg(mu, 3) != "METRE" or _arg(mu, 2) is not None:
                        return bad("bim.georeferencing_invalid", "IfcProjectedCRS.MapUnit is not SI metres; state the "
                                                                 "map coordinates in metres and re-export", crs)
                vals = [_number(_arg(mc, i), n, mc) for i, n in ((2, "Eastings"), (3, "Northings"),
                                                                 (4, "OrthogonalHeight"))]
                ax, ay = _arg(mc, 5), _arg(mc, 6)
                if (ax is None) != (ay is None):
                    return bad("bim.georeferencing_invalid", "IfcMapConversion gives only one of XAxisAbscissa / "
                                                             "XAxisOrdinate; give both or neither", mc)
                a, o = (1.0, 0.0) if ax is None else (_number(ax, "XAxisAbscissa", mc), _number(ay, "XAxisOrdinate", mc))
                if not math.hypot(a, o) > 1e-9:
                    return bad("bim.georeferencing_invalid", "IfcMapConversion's X axis direction has zero length", mc)
                a, o = a / math.hypot(a, o), o / math.hypot(a, o)
                s = 1.0 if _arg(mc, 7) is None else _number(_arg(mc, 7), "Scale", mc)
                params.append((code, vals[0], vals[1], vals[2], a, o, s))
            if len(set(params)) != 1:
                return bad("bim.georeferencing_invalid", "the file has several IfcMapConversion entities that "
                                                         "disagree; keep one map conversion and re-export",
                           conversions[1])
        except Reject as exc:
            return bad("bim.georeferencing_invalid", f"the IfcMapConversion cannot be read: {exc.message}", exc.entity)
        code, e0, n0, h0, a, o, s = params[0]
        mc = conversions[0]
        if an.scale != 1.0:
            return bad("bim.georeferencing_invalid",
                       "IfcMapConversion is supported only when the project length unit is METRE (map coordinates and "
                       "model coordinates in the same unit); export in metres, or georeference a millimetre model "
                       "with IfcSite RefLatitude / RefLongitude / RefElevation", mc)
        if not MAP_SCALE_RANGE[0] <= s <= MAP_SCALE_RANGE[1]:
            return bad("bim.georeferencing_invalid",
                       f"IfcMapConversion.Scale is {s:g}; only a grid scale factor between {MAP_SCALE_RANGE[0]} and "
                       f"{MAP_SCALE_RANGE[1]} is supported (no unit conversion through Scale)", mc)
        if not (100_000.0 <= e0 <= 900_000.0 and 0.0 <= n0 <= 10_700_000.0):
            return bad("bim.georeferencing_invalid",
                       f"Eastings {e0:.3f} / Northings {n0:.3f} are not UTM coordinates of {code} (easting 100 000 – "
                       f"900 000 m, southern-hemisphere northing with false northing 10 000 000 m); check the survey "
                       f"origin and re-export", mc)
        lon, lat = (float(v) for v in georef.utm_south_inverse(e0, n0, code))
        if not georef.inside_kenya(lon, lat):
            return bad("bim.georeferencing_invalid", _outside(lon, lat), mc)
        facts["georeferencing"] = {"method": "map_conversion", "crs": code, "eastings": e0, "northings": n0,
                                   "orthogonal_height": h0, "rotation_deg": math.degrees(math.atan2(o, a)), "scale": s}
        return {"method": "map_conversion", "crs": code, "e0": e0, "n0": n0, "h0": h0, "a": a, "o": o, "s": s,
                "lon": lon, "lat": lat}

    sites = by_type.get("IFCSITE", [])
    site = next((x for x in sites if _arg(x, 9) is not None or _arg(x, 10) is not None), None)
    if site is None:
        return bad("bim.georeferencing_missing", f"the file says nowhere on Earth the building stands; {_GEOREF_FIX}")
    lat, lon = georef.compound_angle(_arg(site, 9)), georef.compound_angle(_arg(site, 10))
    if lat is None or lon is None:
        return bad("bim.georeferencing_invalid",
                   "IfcSite RefLatitude / RefLongitude are not both degrees-minutes-seconds values (3 or 4 integers "
                   "of one sign, e.g. (-1,17,31,560000) for 1° 17' 31.56\" S); set both and re-export", site)
    if _arg(site, 11) is None:
        return bad("bim.georeferencing_invalid", "IfcSite.RefElevation is not set; state the elevation of the site "
                                                 "reference point and re-export", site)
    try:
        elevation = _number(_arg(site, 11), "IfcSite.RefElevation", site) * an.scale
    except Reject as exc:
        return bad("bim.georeferencing_invalid", exc.message, site)
    if not georef.inside_kenya(lon, lat):
        return bad("bim.georeferencing_invalid", _outside(lon, lat), site)
    # angle from the model's +Y axis to true north, counter-clockwise positive
    facts["georeferencing"] = {"method": "site_reference", "ref_latitude": lat, "ref_longitude": lon,
                               "ref_elevation": elevation,
                               "true_north_deg": math.degrees(math.atan2(-north[0], north[1]))}
    return {"method": "site_reference", "lon": lon, "lat": lat, "h0": elevation, "north": north}


def _outside(lon: float, lat: float) -> str:
    w, s, e, n = georef.KENYA_ENVELOPE
    return (f"the georeferencing places the model at longitude {lon:.5f}, latitude {lat:.5f}, outside Kenya "
            f"(longitude {w} to {e}, latitude {s} to {n}); this deployment covers Kenyan counties — check the sign and "
            f"order of the coordinates (latitude south of the equator is negative; UTM 37S / 36S eastings and "
            f"northings) and re-export")


def _to_scene(geo: dict, world: np.ndarray):
    """World model coordinates (metres) -> (ECEF, tile frame). Heights are used as the IFC file declares them."""
    frame = georef.tile_frame(geo["lon"], geo["lat"], geo["h0"])
    if geo["method"] == "map_conversion":
        a, o, s = geo["a"], geo["o"], geo["s"]
        east = geo["e0"] + s * (a * world[:, 0] - o * world[:, 1])
        north = geo["n0"] + s * (o * world[:, 0] + a * world[:, 1])
        lon, lat = georef.utm_south_inverse(east, north, geo["crs"])
        return geodesy.geodetic_to_ecef(lon, lat, geo["h0"] + world[:, 2]), frame
    tx, ty = geo["north"]
    enu = np.stack([world[:, 0] * ty - world[:, 1] * tx, world[:, 0] * tx + world[:, 1] * ty, world[:, 2]], axis=1)
    return georef.frame_to_ecef(enu, frame), frame


def analyse(step: StepFile, schema: str) -> tuple:
    """-> (facts, reasons, Model or None)."""
    E = step.entities
    facts: dict = {"unsupported": []}
    reasons: list = []
    by_type = defaultdict(list)
    for i in sorted(E):
        by_type[E[i].type].append(E[i])
    an = _Analysis(step, schema)

    def global_id(ent):
        g = _text(_arg(ent, 0))
        return g if g is not None and _GLOBAL_ID.match(g) else None

    projects, buildings = by_type.get("IFCPROJECT", []), by_type.get("IFCBUILDING", [])
    project = projects[0] if len(projects) == 1 else None
    if project is None:
        reasons.append({"code": "bim.no_project", "message": f"the file has {len(projects)} IfcProject entities; "
                                                             f"export exactly one project per file"})
    elif global_id(project) is None:
        reasons.append({"code": "bim.identity_invalid", "message": "the IfcProject has no valid 22-character GlobalId; "
                                                                   "re-export from the authoring tool",
                        "entity": label(project)})
    else:
        facts["project_global_id"] = global_id(project)
    if not buildings:
        reasons.append({"code": "bim.no_building", "message": "the file has no IfcBuilding; export the building with "
                                                              "its spatial structure (IfcProject > IfcSite > "
                                                              "IfcBuilding > IfcBuildingStorey)"})
    elif len(buildings) > 1:
        reasons.append({"code": "bim.multiple_buildings",
                        "message": f"the file has {len(buildings)} IfcBuilding entities; upload one file per building",
                        "entity": label(buildings[1])})
    elif global_id(buildings[0]) is None:
        reasons.append({"code": "bim.identity_invalid", "message": "the IfcBuilding has no valid 22-character "
                                                                   "GlobalId; re-export from the authoring tool",
                        "entity": label(buildings[0])})
    else:
        facts["building_global_id"] = global_id(buildings[0])
        name = _text(_arg(buildings[0], 2))
        facts["building_name"] = _clip(name, 200) if name else None

    units_ok = project is not None and _units(an, project, facts, reasons)
    geo = _georeference(an, project, by_type, facts, reasons) if units_ok else None

    storeys = sorted(by_type.get("IFCBUILDINGSTOREY", []),
                     key=lambda s: (_arg(s, 9) if isinstance(_arg(s, 9), (int, float)) else math.inf, s.id))
    storey_index = {s.id: k for k, s in enumerate(storeys)}
    if units_ok:
        facts["storeys"] = [{"global_id": global_id(s), "name": (_clip(_text(_arg(s, 2)), 200)
                                                                 if _text(_arg(s, 2)) else None),
                             "elevation_m": (float(_arg(s, 9)) * an.scale
                                             if isinstance(_arg(s, 9), (int, float)) and not isinstance(_arg(s, 9), bool)
                                             else None)} for s in storeys]

    # ---- products that bear geometry: every entity whose 7th attribute is an IfcProductDefinitionShape -----------
    products = [e for i in sorted(E) for e in (E[i],)
                if len(e.args) >= 7 and isinstance(e.args[6], Ref) and E[e.args[6].id].type == "IFCPRODUCTDEFINITIONSHAPE"]
    geometry_reasons: list = []
    for kind in ("IFCOPENINGELEMENT", "IFCRELVOIDSELEMENT"):
        for e in by_type.get(kind, [])[:1]:
            n = len(by_type[kind])
            geometry_reasons.append({"code": "bim.geometry_unsupported", "entity": label(e),
                                     "message": f"the file has {n} {kind} entit{'y' if n == 1 else 'ies'}: openings "
                                                f"are not subtracted by this converter, so the element would be drawn "
                                                f"without its voids; export with openings already cut into the element "
                                                f"geometry (tessellated or faceted-BREP bodies, no IfcOpeningElement)"})
    seen_ids: dict = {}
    meshes: list = []
    aborted = None
    if len(products) > MAX_ELEMENTS:
        geometry_reasons.append({"code": "bim.geometry_invalid",
                                 "message": f"the file has more than {MAX_ELEMENTS} elements with geometry; export a "
                                            f"simplified model"})
        products = []
    for e in products if units_ok else []:
        try:
            if e.type == "IFCOPENINGELEMENT":
                continue                                           # reported once above
            if e.type in SPATIAL_TYPES:
                raise Reject("bim.geometry_unsupported",
                             f"geometry attached to an {e.type} (terrain or site surfaces, building or storey "
                             f"outlines) is outside the supported profile; export building elements only", e)
            if e.type not in ELEMENT_TYPES:
                raise Reject("bim.geometry_unsupported",
                             f"elements of type {e.type} are outside the supported profile (supported: "
                             f"{', '.join(ELEMENT_TYPES)}); exclude them from the export or export them as "
                             f"IfcBuildingElementProxy", e)
            gid = global_id(e)
            if gid is None or gid in seen_ids:
                raise Reject("bim.identity_invalid",
                             "the element has no valid GlobalId" if gid is None else
                             f"the element has the same GlobalId as #{seen_ids[gid]}; GlobalIds must be unique — "
                             f"re-export from the authoring tool", e)
            seen_ids[gid] = e.id
            meshes.append((e, *an.element_mesh(e)))
        except Reject as exc:
            # the entity named is the ELEMENT; the offending item is in the message
            where = f" [{label(exc.entity)}]" if exc.entity is not None and exc.entity is not e else ""
            geometry_reasons.append({"code": exc.code, "message": f"{exc.message}{where}", "entity": label(e)})
        except _Abort as stop:
            aborted = stop.reason
            break
    if aborted:
        geometry_reasons.append(aborted)
    if len(geometry_reasons) > MAX_REASON_ENTITIES:
        extra = len(geometry_reasons) - MAX_REASON_ENTITIES
        geometry_reasons = geometry_reasons[:MAX_REASON_ENTITIES] + [{
            "code": geometry_reasons[MAX_REASON_ENTITIES]["code"],
            "message": f"{extra} further element(s) have problems that are not listed here; fix the listed ones and "
                       f"upload again to see the rest"}]
    reasons.extend(geometry_reasons)
    facts["unsupported"] = [{"entity": r["entity"], "code": r["code"]} for r in geometry_reasons if "entity" in r]
    if units_ok and not products and not geometry_reasons:
        reasons.append({"code": "bim.no_geometry", "message": "no building element in the file has a shape "
                                                              "representation; export the model with 'Body' geometry"})

    # ---- storey and exterior classification (fail closed: unknown is interior) -------------------------------------
    contained, parent = {}, {}
    for rel in by_type.get("IFCRELCONTAINEDINSPATIALSTRUCTURE", []):
        if isinstance(_arg(rel, 4), list) and isinstance(_arg(rel, 5), Ref):
            for r in _arg(rel, 4):
                if isinstance(r, Ref):
                    contained.setdefault(r.id, _arg(rel, 5).id)
    for rel in by_type.get("IFCRELAGGREGATES", []):
        if isinstance(_arg(rel, 5), list) and isinstance(_arg(rel, 4), Ref):
            for r in _arg(rel, 5):
                if isinstance(r, Ref):
                    parent.setdefault(r.id, _arg(rel, 4).id)
    external: dict = defaultdict(set)
    for rel in by_type.get("IFCRELDEFINESBYPROPERTIES", []):
        pdef = _arg(rel, 5)
        if not isinstance(pdef, Ref) or E[pdef.id].type != "IFCPROPERTYSET" or not isinstance(_arg(rel, 4), list):
            continue
        pset = E[pdef.id]
        if not _COMMON_PSET.match(_text(_arg(pset, 2)) or "") or not isinstance(_arg(pset, 4), list):
            continue
        for pr in _arg(pset, 4):
            prop = E[pr.id] if isinstance(pr, Ref) else None
            if prop is None or prop.type != "IFCPROPERTYSINGLEVALUE" or _text(_arg(prop, 0)) != "IsExternal":
                continue
            v = _arg(prop, 2)
            value = (v.value == "T") if isinstance(v, Typed) and v.type == "IFCBOOLEAN" and v.value in ("T", "F") else None
            for r in _arg(rel, 4):
                if isinstance(r, Ref):
                    external[r.id].add(value)

    def storey_of(eid: int) -> int:
        cur = eid
        for _ in range(32):
            if cur in storey_index:
                return storey_index[cur]
            cur = contained.get(cur, parent.get(cur))
            if cur is None:
                break
        return -1

    def is_shell(e: Entity) -> bool:
        if e.type in SHELL_ALWAYS:
            return True
        if e.type == "IFCSLAB" and isinstance(_arg(e, 8), Enum) and _arg(e, 8) in SHELL_SLAB_TYPES:
            return True
        return e.type in SHELL_IF_EXTERNAL and external.get(e.id) == {True}

    counts: dict = defaultdict(int)
    elements = []
    for k, (e, _v, _t) in enumerate(meshes):
        counts[e.type] += 1
        elements.append({"index": k, "ifc_type": e.type, "storey_index": storey_of(e.id),
                         "class": "shell" if is_shell(e) else "interior"})
    facts["element_counts"] = dict(sorted(counts.items()))
    facts["exterior_elements"] = sum(1 for x in elements if x["class"] == "shell")
    facts["interior_elements"] = len(elements) - facts["exterior_elements"]
    if meshes and not reasons and facts["exterior_elements"] == 0:
        reasons.append({"code": "bim.no_exterior_shell",
                        "message": "no element is identified as part of the exterior shell, so nothing could be shown "
                                   "as the building's outline: set IsExternal = TRUE in Pset_WallCommon / "
                                   "Pset_SlabCommon / … on the external walls, slabs, columns and beams, or model the "
                                   "roof as IfcRoof or an IfcSlab with PredefinedType ROOF, and re-export"})
    if reasons or geo is None or not meshes:
        return facts, reasons, None

    # ---- scene placement and whole-model numerics -----------------------------------------------------------------
    world = np.vstack([v for _e, v, _t in meshes])
    sizes = [len(v) for _e, v, _t in meshes]
    offsets = np.cumsum([0] + sizes[:-1])
    tris = np.vstack([t + o for (_e, _v, t), o in zip(meshes, offsets)])
    feature = np.repeat(np.arange(len(meshes)), sizes)
    lo, hi = world.min(axis=0), world.max(axis=0)
    extent = float(np.linalg.norm(hi - lo))
    if extent > MAX_EXTENT_M or float(np.abs(world).max()) > MAX_OFFSET_M:
        reasons.append({"code": "bim.geometry_invalid",
                        "message": f"the model spans {extent:.0f} m and reaches {float(np.abs(world).max()):.0f} m from "
                                   f"its origin; a single building must fit in {MAX_EXTENT_M:.0f} m and lie within "
                                   f"{MAX_OFFSET_M:.0f} m of the georeferenced model origin — move the survey / project "
                                   f"base point to the building (do not model in map coordinates) and re-export"})
        return facts, reasons, None
    ecef, frame = _to_scene(geo, world)
    local = georef.ecef_to_frame(ecef, frame)
    positions = np.ascontiguousarray((local @ tmesh.TO_GLTF.T).astype("<f4"))
    _g, altitude = tmesh.triangle_measures(positions, tris)
    flat = altitude <= DEGENERATE_ALTITUDE_M
    if not np.isfinite(positions).all() or flat.any():
        for k in sorted(set(feature[tris[flat][:, 0]].tolist()))[:MAX_REASON_ENTITIES]:
            reasons.append({"code": "bim.geometry_invalid", "entity": label(meshes[k][0]),
                            "message": "the element has a triangle that collapses to zero area at the precision of "
                                       "the output (sub-0.1 mm slivers); simplify the geometry and re-export"})
        if not reasons:
            reasons.append({"code": "bim.geometry_invalid", "message": "the model has a non-finite coordinate"})
        return facts, reasons, None
    # what the tiles will hold: the stored float32 values, taken back to geographic coordinates
    stored = np.stack([positions[:, 0], -positions[:, 2], positions[:, 1]], axis=1).astype(np.float64)
    lon, lat, h = geodesy.ecef_to_geodetic(georef.frame_to_ecef(stored, frame))
    anchor = {"lon": geo["lon"], "lat": geo["lat"], "height_m": geo["h0"],
              "height_reference": "ifc_declared_unverified"}
    facts["anchor"] = anchor
    facts["footprint_lonlat_bbox"] = [float(lon.min()), float(lat.min()), float(lon.max()), float(lat.max())]
    facts["height_range_m"] = [float(h.min() - geo["h0"]), float(h.max() - geo["h0"])]
    facts["triangle_count"], facts["vertex_count"] = int(len(tris)), int(len(positions))
    model = Model()
    model.schema, model.anchor, model.frame, model.elements = schema, anchor, frame, elements
    model.positions, model.feature, model.triangles = positions, feature.astype(np.int64), tris.astype(np.int64)
    model.storeys = len(storeys)
    model.region = [float(lon.min()), float(lat.min()), float(lon.max()), float(lat.max()), float(h.min()),
                    float(h.max())]
    model.extent_m = extent
    return facts, reasons, model
