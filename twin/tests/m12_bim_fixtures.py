"""SYNTHETIC IFC fixtures for the M12 BIM tests (twin/bim). Pure Python, deterministic: the same arguments give the
same bytes. Every file says in its header that it is a SYNTHETIC TEST FIXTURE — not a real building, not an owner's
file. Nothing here is evidence about a real building.

    synthetic_ifc4(easting=..., northing=..., zone=37, ...)   IFC4, IfcMapConversion + IfcProjectedCRS EPSG:327xx, metres
    synthetic_ifc2x3(lat=..., lon=..., ...)                   IFC2X3, IfcSite RefLatitude / RefLongitude, millimetres
    ifc_at_lonlat(lon, lat)                                   an accepted IFC4 file anchored at that position
    invalid_variants()                                        reason code -> {content, kwargs, status}

The building (metres; x east, y north when unrotated): a 10 x 8 footprint, two storeys of 3 m.
"""
from __future__ import annotations

import hashlib

from PE.twin.bim import georef

SYNTHETIC_NOTE = "SYNTHETIC TEST FIXTURE — not a real building, not an owner's file"
_NOTE_STEP = "SYNTHETIC TEST FIXTURE \\X2\\2014\\X0\\ not a real building, not an owner''s file"
AUTHOR_MARKER = "PRIVATE-AUTHOR-MARKER-7Q"
ORGANISATION_MARKER = "PRIVATE-ORGANISATION-MARKER-7Q"
PERSON_MARKER = "PRIVATE-PERSON-MARKER-7Q"
ELEMENT_NAME_MARKER = "PRIVATE-ELEMENT-NAME-MARKER-7Q"
ROOM_LABEL_MARKER = "PRIVATE-ROOM-LABEL-MARKER-7Q"
PROPERTY_MARKER = "PRIVATE-PROPERTY-MARKER-7Q"
BUILDING_NAME_MARKER = "PRIVATE-BUILDING-NAME-MARKER-7Q"
MARKERS = (AUTHOR_MARKER, ORGANISATION_MARKER, PERSON_MARKER, ELEMENT_NAME_MARKER, ROOM_LABEL_MARKER, PROPERTY_MARKER,
           BUILDING_NAME_MARKER)
_GID_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"

NAIROBI_E, NAIROBI_N = 257000.0, 9857000.0          # EPSG:32737; about lon 36.816, lat -1.293


def real(x: float) -> str:
    """A STEP real: always with a decimal point."""
    s = repr(float(x))
    if "e" in s:
        mantissa, exponent = s.split("e")
        return (mantissa if "." in mantissa else mantissa + ".") + "E" + exponent
    return s


def step_string(s: str) -> str:
    out = []
    for ch in s:
        if ch == "'":
            out.append("''")
        elif ch == "\\":
            out.append("\\\\")
        elif 32 <= ord(ch) < 127:
            out.append(ch)
        else:
            out.append("\\X2\\%04X\\X0\\" % ord(ch))
    return "'" + "".join(out) + "'"


class Writer:
    """A tiny IFC writer. Lengths are given in METRES and written in the file's length unit."""

    def __init__(self, schema: str, unit_prefix=None):
        self.schema = schema
        self.u = {None: 1.0, "MILLI": 1000.0, "CENTI": 100.0, "DECI": 10.0}[unit_prefix]
        self.lines: list = []
        self.n = 0
        self._gid = 0
        self.owner_history = "$"
        self.body_context = "$"
        self.storeys: list = []            # entity refs
        self.storey_placements: list = []
        self.contained: dict = {}          # storey index -> [element refs]
        self.elements: list = []

    def add(self, body: str) -> str:
        self.n += 1
        self.lines.append(f"#{self.n}={body};")
        return f"#{self.n}"

    def gid(self) -> str:
        self._gid += 1
        digest = hashlib.sha256(f"pe-m12-fixture-{self._gid}".encode()).digest()
        return "'" + _GID_ALPHABET[digest[0] % 4] + "".join(_GID_ALPHABET[b % 64] for b in digest[1:22]) + "'"

    def L(self, metres: float) -> str:
        return real(metres * self.u)

    # ---- geometry resources --------------------------------------------------------------------------------------
    def point(self, *xyz) -> str:
        return self.add("IFCCARTESIANPOINT((" + ",".join(self.L(v) for v in xyz) + "))")

    def direction(self, *ratios) -> str:
        return self.add("IFCDIRECTION((" + ",".join(real(v) for v in ratios) + "))")

    def axis3(self, origin=(0.0, 0.0, 0.0), axis=None, ref=None) -> str:
        a = self.direction(*axis) if axis is not None else "$"
        r = self.direction(*ref) if ref is not None else "$"
        return self.add(f"IFCAXIS2PLACEMENT3D({self.point(*origin)},{a},{r})")

    def axis2d(self, origin=(0.0, 0.0), ref=None) -> str:
        r = self.direction(*ref) if ref is not None else "$"
        return self.add(f"IFCAXIS2PLACEMENT2D({self.point(*origin)},{r})")

    def local_placement(self, origin=(0.0, 0.0, 0.0), rel="$", axis=None, ref=None) -> str:
        return self.add(f"IFCLOCALPLACEMENT({rel},{self.axis3(origin, axis, ref)})")

    def polyline(self, pts) -> str:
        refs = [self.point(*p) for p in pts]
        return self.add("IFCPOLYLINE((" + ",".join(refs + refs[:1]) + "))")

    def indexed_curve(self, pts, segments=True) -> str:
        rows = ",".join("(" + ",".join(self.L(v) for v in p) + ")" for p in list(pts) + [pts[0]])
        pl = self.add(f"IFCCARTESIANPOINTLIST2D(({rows}))")
        n = len(pts) + 1
        segs = "(" + ",".join(f"IFCLINEINDEX(({i},{i + 1}))" for i in range(1, n)) + ")" if segments else "$"
        return self.add(f"IFCINDEXEDPOLYCURVE({pl},{segs},.F.)")

    def rect_profile(self, xdim, ydim, center=(0.0, 0.0), ref=None) -> str:
        return self.add(f"IFCRECTANGLEPROFILEDEF(.AREA.,$,{self.axis2d(center, ref)},{self.L(xdim)},{self.L(ydim)})")

    def poly_profile(self, pts, holes=(), indexed=False) -> str:
        curve = self.indexed_curve if indexed else self.polyline
        if holes:
            inner = ",".join(curve(h) for h in holes)
            return self.add(f"IFCARBITRARYPROFILEDEFWITHVOIDS(.AREA.,$,{curve(pts)},({inner}))")
        return self.add(f"IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$,{curve(pts)})")

    def extrusion(self, profile: str, depth: float, direction=(0.0, 0.0, 1.0), origin=(0.0, 0.0, 0.0), axis=None,
                  ref=None) -> str:
        return self.add(f"IFCEXTRUDEDAREASOLID({profile},{self.axis3(origin, axis, ref)},"
                        f"{self.direction(*direction)},{self.L(depth)})")

    def face(self, loops) -> str:
        """`loops`: [outer, hole, ...] as lists of point refs."""
        bounds = []
        for k, loop in enumerate(loops):
            pl = self.add("IFCPOLYLOOP((" + ",".join(loop) + "))")
            bounds.append(self.add(f"{'IFCFACEOUTERBOUND' if k == 0 else 'IFCFACEBOUND'}({pl},.T.)"))
        return self.add("IFCFACE((" + ",".join(bounds) + "))")

    def brep(self, points, faces) -> str:
        """`points`: xyz tuples; `faces`: lists of loops, each loop a list of point indices (outward-facing)."""
        refs = [self.point(*p) for p in points]
        fs = [self.face([[refs[i] for i in loop] for loop in loops]) for loops in faces]
        shell = self.add("IFCCLOSEDSHELL((" + ",".join(fs) + "))")
        return self.add(f"IFCFACETEDBREP({shell})")

    def point_list(self, points) -> str:
        return self.add("IFCCARTESIANPOINTLIST3D((" + ",".join(
            "(" + ",".join(self.L(v) for v in p) + ")" for p in points) + "))")

    def triangulated(self, points, triangles) -> str:
        idx = ",".join("(" + ",".join(str(i + 1) for i in t) + ")" for t in triangles)
        return self.add(f"IFCTRIANGULATEDFACESET({self.point_list(points)},$,.T.,({idx}),$)")

    def polygonal(self, points, faces) -> str:
        fs = []
        for loops in faces:
            outer = "(" + ",".join(str(i + 1) for i in loops[0]) + ")"
            if len(loops) > 1:
                inner = ",".join("(" + ",".join(str(i + 1) for i in h) + ")" for h in loops[1:])
                fs.append(self.add(f"IFCINDEXEDPOLYGONALFACEWITHVOIDS({outer},({inner}))"))
            else:
                fs.append(self.add(f"IFCINDEXEDPOLYGONALFACE({outer})"))
        return self.add(f"IFCPOLYGONALFACESET({self.point_list(points)},.T.,({','.join(fs)}),$)")

    # ---- elements ----------------------------------------------------------------------------------------------------
    def shape(self, items, rep_id="Body", rep_type="SweptSolid") -> str:
        rep = self.add(f"IFCSHAPEREPRESENTATION({self.body_context},{step_string(rep_id)},{step_string(rep_type)},"
                       f"({','.join(items)}))")
        return self.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,({rep}))")

    def element(self, ifc_type: str, items, *, storey=0, origin=(0.0, 0.0, 0.0), axis=None, ref=None, external=None,
                predefined=None, name="element", rep_id="Body", rep_type="SweptSolid", pset="Pset_WallCommon",
                gid=None, shape=None) -> str:
        """Add an element with a Body representation of `items`, placed relative to its storey. `external`:
        True / False writes Pset IsExternal on the element; None writes no property set."""
        rel = self.storey_placements[storey] if storey is not None and self.storey_placements else "$"
        lp = self.local_placement(origin, rel, axis, ref)
        pds = shape or self.shape(items, rep_id, rep_type)
        head = f"{ifc_type}({gid or self.gid()},{self.owner_history},{step_string(name)},$,$,{lp},{pds}"
        ifc4 = self.schema == "IFC4"
        pre = f".{predefined}." if predefined else ".NOTDEFINED."
        if ifc_type == "IFCSPACE":
            tail = f",{step_string(ROOM_LABEL_MARKER)},.ELEMENT.,.INTERNAL.,$)"
        elif ifc_type == "IFCSLAB":
            tail = f",$,{pre})"
        elif ifc_type == "IFCROOF":
            tail = ",$,.FLAT_ROOF.)"
        elif ifc_type == "IFCBUILDINGELEMENTPROXY":
            tail = ",$,.NOTDEFINED.)" if ifc4 else ",$,$)"
        elif ifc_type == "IFCFURNISHINGELEMENT":
            tail = ",$)"
        elif ifc_type == "IFCDOOR":
            tail = (f",$,{self.L(2.1)},{self.L(0.9)},.DOOR.,.SINGLE_SWING_LEFT.,$)" if ifc4
                    else f",$,{self.L(2.1)},{self.L(0.9)})")
        else:
            tail = f",$,{pre})" if ifc4 else ",$)"
        el = self.add(head + tail)
        self.elements.append(el)
        if storey is not None and self.storeys:
            self.contained.setdefault(storey, []).append(el)
        if external is not None:
            self.is_external(el, external, pset)
        return el

    def is_external(self, element: str, value: bool, pset="Pset_WallCommon") -> None:
        p1 = self.add(f"IFCPROPERTYSINGLEVALUE('IsExternal',$,IFCBOOLEAN(.{'T' if value else 'F'}.),$)")
        p2 = self.add(f"IFCPROPERTYSINGLEVALUE('Reference',$,IFCIDENTIFIER({step_string(PROPERTY_MARKER)}),$)")
        ps = self.add(f"IFCPROPERTYSET({self.gid()},{self.owner_history},{step_string(pset)},$,({p1},{p2}))")
        self.add(f"IFCRELDEFINESBYPROPERTIES({self.gid()},{self.owner_history},$,$,({element}),{ps})")

    # ---- ready-made solids (metres) ----------------------------------------------------------------------------------
    def box_brep(self, x0, y0, z0, x1, y1, z1) -> str:
        return self.brep(*box(x0, y0, z0, x1, y1, z1))

    def tube_brep(self, **kw) -> str:
        return self.brep(*tube(**kw))


def box(x0, y0, z0, x1, y1, z1):
    """-> (points, faces): 8 corners and 6 outward-facing quads (each a single loop)."""
    pts = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1),
           (x0, y1, z1)]
    faces = [[[0, 3, 2, 1]], [[4, 5, 6, 7]], [[0, 1, 5, 4]], [[1, 2, 6, 5]], [[2, 3, 7, 6]], [[3, 0, 4, 7]]]
    return pts, faces


def tube(size=4.0, hole=(1.0, 3.0), height=1.0):
    """A square block with a square through-hole: top and bottom faces have an inner loop.
    Volume = (size^2 - (hole[1]-hole[0])^2) * height."""
    a, b = hole
    o = [(0, 0), (size, 0), (size, size), (0, size)]
    i = [(a, a), (b, a), (b, b), (a, b)]
    pts = [(x, y, 0.0) for x, y in o] + [(x, y, height) for x, y in o] + \
          [(x, y, 0.0) for x, y in i] + [(x, y, height) for x, y in i]
    faces = [[[4, 5, 6, 7], [15, 14, 13, 12]],            # top: outer counter-clockwise from above, hole clockwise
             [[3, 2, 1, 0], [8, 9, 10, 11]]]              # bottom
    for k in range(4):
        n = (k + 1) % 4
        faces.append([[k, n, n + 4, k + 4]])               # outer walls, facing out
        faces.append([[8 + n, 8 + k, 12 + k, 12 + n]])     # walls of the hole, facing into the hole
    return pts, faces


PYRAMID_POINTS = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 8.0, 0.0), (0.0, 8.0, 0.0), (5.0, 4.0, 2.0)]
PYRAMID_TRIANGLES = [(0, 2, 1), (0, 3, 2), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)]


def build(schema: str = "IFC4", *, unit_prefix=None, georef_method="map", easting=NAIROBI_E, northing=NAIROBI_N,
          crs_name="EPSG:32737", orthogonal_height=1700.0, rotation_deg=0.0, scale=None, lat=-1.2921, lon=36.8219,
          elevation=1700.0, true_north=None, length_unit="METRE", with_project=True, n_buildings=1,
          with_geometry=True, with_shell=True, building_gid=None, author=AUTHOR_MARKER,
          organisation=ORGANISATION_MARKER, element_name=ELEMENT_NAME_MARKER, file_schema=None, extra=None) -> bytes:
    """The synthetic building. `georef_method`: 'map' (IfcMapConversion; IFC4), 'site' (IfcSite reference point) or
    None. `extra(writer)`: add more entities / elements (called after the standard elements)."""
    import math

    w = Writer(schema, unit_prefix)
    person = w.add(f"IFCPERSON($,{step_string(PERSON_MARKER)},$,$,$,$,$,$)")
    org = w.add(f"IFCORGANIZATION($,{step_string(ORGANISATION_MARKER)},$,$,$)")
    pando = w.add(f"IFCPERSONANDORGANIZATION({person},{org},$)")
    app = w.add(f"IFCAPPLICATION({org},'1.0','PE synthetic fixture generator','PE-M12-FIXTURE')")
    w.owner_history = w.add(f"IFCOWNERHISTORY({pando},{app},$,.ADDED.,$,$,$,1767225600)")

    units = []
    if length_unit == "METRE":
        units.append(w.add(f"IFCSIUNIT(*,.LENGTHUNIT.,{'.' + unit_prefix + '.' if unit_prefix else '$'},.METRE.)"))
    elif length_unit == "FOOT":
        si = w.add("IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.)")
        dim = w.add("IFCDIMENSIONALEXPONENTS(1,0,0,0,0,0,0)")
        mwu = w.add(f"IFCMEASUREWITHUNIT(IFCLENGTHMEASURE(0.3048),{si})")
        units.append(w.add(f"IFCCONVERSIONBASEDUNIT({dim},.LENGTHUNIT.,'FOOT',{mwu})"))
    units.append(w.add("IFCSIUNIT(*,.AREAUNIT.,$,.SQUARE_METRE.)"))
    radian = w.add("IFCSIUNIT(*,.PLANEANGLEUNIT.,$,.RADIAN.)")
    if schema == "IFC4":
        units.append(radian)
    else:                                     # the IFC2X3 variant declares degrees, as most exports do
        dim = w.add("IFCDIMENSIONALEXPONENTS(0,0,0,0,0,0,0)")
        mwu = w.add(f"IFCMEASUREWITHUNIT(IFCPLANEANGLEMEASURE(0.017453292519943295),{radian})")
        units.append(w.add(f"IFCCONVERSIONBASEDUNIT({dim},.PLANEANGLEUNIT.,'DEGREE',{mwu})"))
    unit_assignment = w.add("IFCUNITASSIGNMENT((" + ",".join(units) + "))")

    north = w.direction(*true_north) if true_north is not None else "$"
    context = w.add(f"IFCGEOMETRICREPRESENTATIONCONTEXT($,'Model',3,1.E-5,{w.axis3()},{north})")
    w.body_context = w.add(f"IFCGEOMETRICREPRESENTATIONSUBCONTEXT('Body','Model',*,*,*,*,{context},$,.MODEL_VIEW.,$)")
    project = None
    if with_project:
        project = w.add(f"IFCPROJECT({w.gid()},{w.owner_history},'Synthetic project',$,$,$,$,({context}),"
                        f"{unit_assignment})")
    if georef_method == "map":
        zone = "".join(ch for ch in crs_name if ch.isdigit())[-2:]
        crs = w.add(f"IFCPROJECTEDCRS({step_string(crs_name)},'synthetic','WGS84',$,'UTM','{zone}S',$)")
        rot = math.radians(rotation_deg)
        w.add(f"IFCMAPCONVERSION({context},{crs},{real(easting)},{real(northing)},{real(orthogonal_height)},"
              f"{real(math.cos(rot))},{real(math.sin(rot))},{real(scale) if scale is not None else '$'})")
    if georef_method == "site":
        la = "(" + ",".join(str(v) for v in georef.to_compound_angle(lat)) + ")"
        lo = "(" + ",".join(str(v) for v in georef.to_compound_angle(lon)) + ")"
        site_ref = f"{la},{lo},{w.L(elevation)}"
    else:
        site_ref = "$,$,$"
    site_lp = w.local_placement()
    site = w.add(f"IFCSITE({w.gid()},{w.owner_history},'Synthetic site',$,$,{site_lp},$,$,.ELEMENT.,{site_ref},$,$)")
    if project:
        w.add(f"IFCRELAGGREGATES({w.gid()},{w.owner_history},$,$,{project},({site}))")
    buildings = []
    building_lp = w.local_placement(rel=site_lp)
    for k in range(n_buildings):
        g = step_string(building_gid) if (building_gid is not None and k == 0) else w.gid()
        buildings.append(w.add(f"IFCBUILDING({g},{w.owner_history},{step_string(BUILDING_NAME_MARKER)},$,$,"
                               f"{building_lp},$,$,.ELEMENT.,$,$,$)"))
    if buildings:
        w.add(f"IFCRELAGGREGATES({w.gid()},{w.owner_history},$,$,{site},({','.join(buildings)}))")
        for k, z in enumerate((0.0, 3.0)):
            lp = w.local_placement((0.0, 0.0, z), building_lp)
            w.storey_placements.append(lp)
            w.storeys.append(w.add(f"IFCBUILDINGSTOREY({w.gid()},{w.owner_history},'Level {k}',$,$,{lp},$,$,.ELEMENT.,"
                                   f"{w.L(z)})"))
        w.add(f"IFCRELAGGREGATES({w.gid()},{w.owner_history},$,$,{buildings[0]},({','.join(w.storeys)}))")
    else:
        w.storey_placements = [w.local_placement((0.0, 0.0, 0.0)), w.local_placement((0.0, 0.0, 3.0))]

    ifc4 = schema == "IFC4"
    if with_geometry:
        ext = True if with_shell else None
        for s in (0, 1):
            wall = "IFCWALLSTANDARDCASE" if s == 0 else "IFCWALL"
            # south: rectangle profile positioned by the profile's own placement
            w.element(wall, [w.extrusion(w.rect_profile(10.0, 0.2, (5.0, 0.1)), 3.0)], storey=s, external=ext,
                      name=element_name)
            # north: rectangle profile centred on the element placement
            w.element(wall, [w.extrusion(w.rect_profile(10.0, 0.2), 3.0)], storey=s, origin=(5.0, 7.9, 0.0),
                      external=ext, name=element_name)
            # west: polyline profile
            w.element(wall, [w.extrusion(w.poly_profile([(0.0, 0.2), (0.2, 0.2), (0.2, 7.8), (0.0, 7.8)]), 3.0)],
                      storey=s, external=ext, name=element_name)
            # east: a rotated element placement (local x = world north); IFC4: an indexed poly curve
            w.element(wall, [w.extrusion(w.poly_profile([(0.0, 0.0), (7.6, 0.0), (7.6, 0.2), (0.0, 0.2)],
                                                        indexed=ifc4), 3.0)],
                      storey=s, origin=(10.0, 0.2, 0.0), axis=(0.0, 0.0, 1.0), ref=(0.0, 1.0, 0.0), external=ext,
                      name=element_name)
        # internal walls: one says IsExternal FALSE, one says nothing (unknown -> interior)
        w.element("IFCWALL", [w.extrusion(w.rect_profile(0.1, 7.6, (5.0, 4.0)), 3.0)], storey=0, external=False,
                  name=element_name)
        w.element("IFCWALL", [w.extrusion(w.rect_profile(9.6, 0.1, (5.0, 4.0)), 3.0)], storey=1, external=None,
                  name=element_name)
        footprint = [(0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0)]
        if with_shell:
            w.element("IFCSLAB", [w.extrusion(w.poly_profile(footprint), 0.3)], storey=0, origin=(0.0, 0.0, -0.3),
                      predefined="BASESLAB", name=element_name)
            # the roof slab is extruded DOWNWARDS from its top
            w.element("IFCSLAB", [w.extrusion(w.poly_profile(footprint), 0.2, direction=(0.0, 0.0, -1.0))], storey=1,
                      origin=(0.0, 0.0, 3.2), predefined="ROOF", name=element_name)
        w.element("IFCSLAB", [w.extrusion(w.poly_profile([(0.2, 0.2), (9.8, 0.2), (9.8, 7.8), (0.2, 7.8)]), 0.2)],
                  storey=1, origin=(0.0, 0.0, -0.2), predefined="FLOOR", external=False, pset="Pset_SlabCommon",
                  name=element_name)
        w.element("IFCBUILDINGELEMENTPROXY", [w.box_brep(2.0, 2.0, 0.0, 3.0, 3.0, 1.0)], storey=0, rep_type="Brep",
                  name=element_name)
        w.element("IFCSPACE", [w.extrusion(w.poly_profile([(0.2, 0.2), (4.9, 0.2), (4.9, 7.8), (0.2, 7.8)]), 2.8)],
                  storey=0, name=ROOM_LABEL_MARKER)
        if with_shell:
            if ifc4:
                w.element("IFCROOF", [w.triangulated(PYRAMID_POINTS, PYRAMID_TRIANGLES)], storey=1,
                          origin=(0.0, 0.0, 3.2), rep_type="Tessellation", name=element_name)
            else:
                w.element("IFCROOF", [w.box_brep(0.0, 0.0, 0.0, 10.0, 8.0, 0.2)], storey=1, origin=(0.0, 0.0, 3.2),
                          rep_type="Brep", name=element_name)
        if ifc4:
            w.element("IFCFURNISHINGELEMENT", [w.polygonal(*box(6.0, 2.0, 0.0, 7.0, 3.0, 0.8))], storey=1,
                      rep_type="Tessellation", name=element_name)
    if extra is not None:
        extra(w)
    for s, els in sorted(w.contained.items()):
        w.add(f"IFCRELCONTAINEDINSPATIALSTRUCTURE({w.gid()},{w.owner_history},$,$,({','.join(els)}),{w.storeys[s]})")

    header = [
        "ISO-10303-21;", "HEADER;",
        f"FILE_DESCRIPTION(('ViewDefinition [CoordinationView]','{_NOTE_STEP}'),'2;1');",
        f"FILE_NAME('synthetic-test-fixture.ifc','2026-01-01T00:00:00',({step_string(author)}),"
        f"({step_string(organisation)}),'PE m12 fixture builder',"
        f"'PE synthetic fixture generator ({_NOTE_STEP})','none');",
        f"FILE_SCHEMA(('{file_schema or schema}'));", "ENDSEC;", "DATA;",
        "/* SYNTHETIC TEST FIXTURE: not a real building, not an owner's file */"]
    return ("\n".join(header + w.lines + ["ENDSEC;", "END-ISO-10303-21;"]) + "\n").encode("ascii")


def synthetic_ifc4(*, easting=NAIROBI_E, northing=NAIROBI_N, zone=37, **kw) -> bytes:
    """A valid IFC4 file: IfcMapConversion + IfcProjectedCRS EPSG:327<zone> (WGS 84 / UTM south), metres, two storeys,
    external walls (rectangle / polyline / indexed-poly-curve extrusions, IsExternal TRUE), internal walls (IsExternal
    FALSE; and unknown), BASESLAB / FLOOR / ROOF slabs, an IfcFacetedBrep proxy, an IfcTriangulatedFaceSet roof, an
    IfcPolygonalFaceSet furnishing element and an IfcSpace."""
    kw.setdefault("crs_name", f"EPSG:327{int(zone):02d}")
    return build("IFC4", easting=easting, northing=northing, **kw)


def synthetic_ifc2x3(*, lat=-1.2921, lon=36.8219, unit_prefix="MILLI", **kw) -> bytes:
    """A valid IFC2X3 file georeferenced by IfcSite RefLatitude / RefLongitude / RefElevation, millimetres."""
    kw.setdefault("georef_method", "site")
    return build("IFC2X3", lat=lat, lon=lon, unit_prefix=unit_prefix, **kw)


def ifc_at_lonlat(lon: float, lat: float, **kw) -> bytes:
    """An accepted IFC4 file whose anchor (model origin) is at that longitude / latitude (WGS 84)."""
    zone = 37 if lon >= 36.0 else 36
    e, n = georef.utm_south_forward(lon, lat, f"EPSG:327{zone}")
    return synthetic_ifc4(easting=float(e), northing=float(n), zone=zone, **kw)


def _unsupported_item(w: Writer) -> None:
    solid = w.extrusion(w.rect_profile(1.0, 1.0), 1.0)
    plane = w.add(f"IFCPLANE({w.axis3((0.0, 0.0, 0.5))})")
    half = w.add(f"IFCHALFSPACESOLID({plane},.F.)")
    clip = w.add(f"IFCBOOLEANCLIPPINGRESULT(.DIFFERENCE.,{solid},{half})")
    w.element("IFCWALL", [clip], storey=0, rep_type="Clipping", external=True)


def _zero_depth(w: Writer) -> None:
    w.element("IFCWALL", [w.extrusion(w.rect_profile(1.0, 1.0), 0.0)], storey=0, external=True)


def invalid_variants() -> dict:
    """reason code -> {'content': bytes, 'kwargs': validate() keyword arguments, 'status': expected status}.
    One synthetic invalid file per reason code."""
    good = synthetic_ifc4()
    deep = good.replace(b"ENDSEC;\nEND-ISO", b"#900000=IFCTEXT(" + b"(" * 100 + b")" * 100 + b");\nENDSEC;\nEND-ISO")
    first_point = good.index(b"IFCLOCALPLACEMENT($,#")
    dangling = good[:first_point] + good[first_point:].replace(b"IFCLOCALPLACEMENT($,#", b"IFCLOCALPLACEMENT($,#9", 1)
    q, r = "quarantined", "rejected"
    v = {
        "bim.too_large": (good, {"max_bytes": 1000}, q),
        "bim.empty": (b"", {}, q),
        "bim.not_step": (b"This is a text file, not STEP.\n" + good, {}, q),
        "bim.sha256_mismatch": (good, {"declared_sha256": "0" * 64}, q),
        "bim.binary_content": (good[:400] + b"\x00\x01\x02" + good[400:], {}, q),
        "bim.unsupported_container": (b"PK\x03\x04" + b"\x14\x00" * 40, {"filename": "model.ifczip"}, q),
        "bim.parse_error": (good[: len(good) // 2], {}, q),
        "bim.limits_exceeded": (deep, {}, q),
        "bim.unsupported_schema": (synthetic_ifc4(file_schema="IFC4X3_ADD2"), {}, r),
        "bim.dangling_reference": (dangling, {}, r),
        "bim.no_project": (synthetic_ifc4(with_project=False), {}, r),
        "bim.no_building": (synthetic_ifc4(n_buildings=0), {}, r),
        "bim.multiple_buildings": (synthetic_ifc4(n_buildings=2), {}, r),
        "bim.identity_invalid": (synthetic_ifc4(building_gid="not-a-global-id"), {}, r),
        "bim.units_missing": (synthetic_ifc4(length_unit=None), {}, r),
        "bim.units_unsupported": (synthetic_ifc4(length_unit="FOOT"), {}, r),
        "bim.georeferencing_missing": (synthetic_ifc4(georef_method=None), {}, r),
        "bim.crs_unsupported": (synthetic_ifc4(crs_name="EPSG:21037"), {}, r),
        "bim.georeferencing_invalid": (synthetic_ifc2x3(lat=52.52, lon=13.405), {}, r),
        "bim.geometry_unsupported": (synthetic_ifc4(extra=_unsupported_item), {}, r),
        "bim.geometry_invalid": (synthetic_ifc4(extra=_zero_depth), {}, r),
        "bim.no_geometry": (synthetic_ifc4(with_geometry=False), {}, r),
        "bim.no_exterior_shell": (synthetic_ifc4(with_shell=False), {}, r),
    }
    return {code: {"content": c, "kwargs": k, "status": s} for code, (c, k, s) in v.items()}
