"""M12 — BIM / IFC ingestion (`PE.twin.bim`): validate an uploaded IFC file against a small, declared, tested profile
and convert accepted content to OGC 3D Tiles 1.1 with the conventions and the validator of `twin/tiles3d`.

    validation = validate(content, declared_sha256=..., filename=...)
    if validation.status == "accepted":
        product = convert(validation, out_dir, product_id="...")
        verify_product(out_dir)

Outcomes of `validate` (never an exception for bad content):
  quarantined — the bytes cannot be trusted as what they claim (digest mismatch, not ISO 10303-21 clear text, a
                container, binary content, over a size / structure limit, a STEP syntax error). Keep the original
                isolated; do not process it.
  rejected    — well-formed STEP outside the supported profile, or failing a check. All or nothing: nothing of a
                rejected file is converted, and every reason says what the owner should change.
  accepted    — everything checked; `validation.model` is what `convert` writes.

No IFC toolkit is used (none is installed): `step.py` reads the exchange structure, `ifc.py` the profile below.
Anything outside the profile is rejected by name — see `describe_profile()`.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from . import georef, ifc, step
from .product import (CONVERTER, MANIFEST_FORMAT, MANIFEST_NAME, PROFILE_ID, TILE_FORMAT, BimError, ConversionFailed,
                      Product, convert, verify_product)

MAX_BYTES = 32 * 1024 * 1024
SCHEMAS = ("IFC2X3", "IFC4")
QUARANTINE_CODES = ("bim.too_large", "bim.empty", "bim.not_step", "bim.sha256_mismatch", "bim.binary_content",
                    "bim.unsupported_container", "bim.parse_error", "bim.limits_exceeded", "bim.internal_error")
REJECT_CODES = ("bim.unsupported_schema", "bim.dangling_reference", "bim.no_project", "bim.no_building",
                "bim.multiple_buildings", "bim.identity_invalid", "bim.units_missing", "bim.units_unsupported",
                "bim.georeferencing_missing", "bim.crs_unsupported", "bim.georeferencing_invalid",
                "bim.geometry_unsupported", "bim.geometry_invalid", "bim.no_geometry", "bim.no_exterior_shell")
REASON_CODES = QUARANTINE_CODES + REJECT_CODES
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_EXPORT = "export the model from the authoring tool as an IFC2x3 or IFC4 STEP file (.ifc) and upload that file"

__all__ = ["PROFILE_ID", "MAX_BYTES", "REASON_CODES", "QUARANTINE_CODES", "REJECT_CODES", "Validation", "Product",
           "BimError", "ConversionFailed", "describe_profile", "validate", "convert", "verify_product"]


@dataclass
class Validation:
    status: str                       # 'accepted' | 'rejected' | 'quarantined'
    reasons: list                     # [{'code', 'message', 'entity'?}]
    sha256: str
    bytes: int
    facts: dict = field(default_factory=dict)
    model: object | None = None


def describe_profile() -> dict:
    """The supported profile, machine-readable. It states what is implemented and tested — nothing more."""
    return {
        "profile": PROFILE_ID,
        "converter": dict(CONVERTER),
        "encoding": "ISO 10303-21 clear text (.ifc), UTF-8 / ASCII; one DATA section",
        "schemas": list(SCHEMAS),
        "limits": {"max_bytes_default": MAX_BYTES, "max_entities": step.MAX_ENTITIES,
                   "max_list_nesting": step.MAX_DEPTH, "max_string_length": step.MAX_STRING,
                   "max_elements": ifc.MAX_ELEMENTS, "max_vertices": ifc.MAX_VERTICES,
                   "max_triangles": ifc.MAX_TRIANGLES, "max_model_extent_m": ifc.MAX_EXTENT_M,
                   "max_distance_from_model_origin_m": ifc.MAX_OFFSET_M,
                   "max_placement_chain": ifc.MAX_PLACEMENT_CHAIN, "max_mapped_item_nesting": ifc.MAX_MAPPED_DEPTH,
                   "max_listed_problem_elements": ifc.MAX_REASON_ENTITIES},
        "units": {"length": "IfcSIUnit LENGTHUNIT METRE, prefix none / MILLI / CENTI / DECI (exactly one length unit)",
                  "plane_angle": "IfcSIUnit RADIAN, or IfcConversionBasedUnit 'DEGREE' with factor pi/180; may be "
                                 "absent (no angle measure is read by this profile)",
                  "rejected": "conversion-based length units (foot, inch), other SI prefixes, several length units"},
        "spatial_structure": {"project": "exactly one IfcProject with a valid GlobalId",
                              "building": "exactly one IfcBuilding with a valid GlobalId",
                              "site": "optional (required for site-reference georeferencing)",
                              "storeys": "IfcBuildingStorey, ordered by Elevation; an element's storey is found "
                                         "through IfcRelContainedInSpatialStructure / IfcRelAggregates, else none",
                              "element_identity": "every converted element has a valid GlobalId, unique in the file"},
        "georeferencing": {
            "options": [
                {"method": "map_conversion", "schema": "IFC4",
                 "entities": "IfcMapConversion (Eastings, Northings, OrthogonalHeight, XAxisAbscissa, XAxisOrdinate, "
                             "Scale) + IfcProjectedCRS",
                 "crs": sorted(georef.SUPPORTED_CRS), "requires": "project length unit METRE; MapUnit absent or SI "
                                                                  "METRE; Scale absent or within "
                                                                  f"{ifc.MAP_SCALE_RANGE[0]} – {ifc.MAP_SCALE_RANGE[1]} "
                                                                  "(applied to x and y only)",
                 "math": "inverse Transverse Mercator per vertex (Krüger series to n^4), WGS 84"},
                {"method": "site_reference", "schema": "IFC2X3, IFC4 (used when no IfcMapConversion is present)",
                 "entities": "IfcSite RefLatitude, RefLongitude (degrees, minutes, seconds[, millionths]), "
                             "RefElevation (required); IfcGeometricRepresentationContext.TrueNorth (default +Y)",
                 "math": "the model's world origin is the reference point; local east-north-up tangent frame"}],
            "envelope_lonlat": list(georef.KENYA_ENVELOPE),
            "world_coordinate_system": "must be the identity placement",
            "rejected": "no georeferencing; any other CRS (no datum shift is performed, e.g. Arc 1960 / EPSG:21037); "
                        "positions outside the Kenya envelope",
            "vertical": "heights are used as the file declares them and are NOT verified against any datum "
                        "(height_reference = ifc_declared_unverified)"},
        "placement": "IfcLocalPlacement chains (PlacementRelTo) with IfcAxis2Placement3D / 2D; IfcGridPlacement is "
                     "rejected",
        "elements": {"converted": list(ifc.ELEMENT_TYPES),
                     "rejected": "any other entity that carries an IfcProductDefinitionShape (IfcSite / IfcBuilding / "
                                 "IfcBuildingStorey geometry, distribution elements, annotations, grids …); any file "
                                 "with IfcOpeningElement or IfcRelVoidsElement (openings are not subtracted)"},
        "geometry": {
            "representations": "IfcShapeRepresentation with identifier 'Body' (all items converted); 'Axis', "
                               "'FootPrint', 'Box' are ignored as alternative views; any other identifier is rejected",
            "items": {
                "IfcExtrudedAreaSolid": "SweptArea IfcRectangleProfileDef, IfcArbitraryClosedProfileDef or "
                                        "IfcArbitraryProfileDefWithVoids (.AREA.) whose curves are IfcPolyline or "
                                        "IfcIndexedPolyCurve over IfcCartesianPointList2D with IfcLineIndex segments "
                                        "(or none); Position, ExtrudedDirection (not in the profile plane), Depth > 0",
                "IfcFacetedBrep": "IfcClosedShell of IfcFace with IfcFaceOuterBound / IfcFaceBound (inner loops) of "
                                  "IfcPolyLoop; faces planar within 1 mm; the shell must be closed and consistently "
                                  "oriented (inward-facing shells are turned over)",
                "IfcTriangulatedFaceSet": "IFC4; IfcCartesianPointList3D + CoordIndex (1-based); Normals ignored; "
                                          "PnIndex rejected; winding as exported",
                "IfcPolygonalFaceSet": "IFC4; IfcIndexedPolygonalFace and IfcIndexedPolygonalFaceWithVoids; PnIndex "
                                       "rejected",
                "IfcMappedItem": "IfcRepresentationMap of the items above; MappingTarget "
                                 "IfcCartesianTransformationOperator3D with translation and, optionally, all three "
                                 "axes as a right-handed orthonormal frame; Scale 1 only"},
            "rejected": "everything else, by entity type: IfcBooleanResult / IfcBooleanClippingResult, CSG solids, "
                        "IfcSweptDiskSolid, IfcRevolvedAreaSolid, IfcAdvancedBrep, IfcFaceBasedSurfaceModel, "
                        "IfcShellBasedSurfaceModel, curved or parametric profiles (IfcCircleProfileDef, "
                        "IfcIShapeProfileDef …), arcs (IfcArcIndex, IfcTrimmedCurve, IfcCompositeCurve)",
            "numerics": "finite coordinates; no zero-area triangle (also after float32 storage); model extent and "
                        "distance from the model origin within the limits"},
        "exterior_shell": {
            "shell": "IfcRoof; IfcSlab with PredefinedType ROOF or BASESLAB; IfcWall, IfcWallStandardCase, IfcSlab, "
                     "IfcCurtainWall, IfcColumn, IfcBeam whose Pset_*Common has IsExternal = IfcBoolean(.T.) through "
                     "IfcRelDefinesByProperties on the element itself",
            "interior": "everything else, including elements whose IsExternal is absent, false, contradictory, or "
                        "stated only on the element's type (fail closed)",
            "required": "at least one shell element (else bim.no_exterior_shell)"},
        "output": {"standard": "OGC 3D Tiles 1.1; glTF 2.0 (GLB) with EXT_mesh_features and EXT_structural_metadata",
                   "tile_format": TILE_FORMAT, "manifest": MANIFEST_NAME, "manifest_format": MANIFEST_FORMAT,
                   "files": ["tileset.json", "shell.glb", "interior.glb (omitted when empty)", MANIFEST_NAME],
                   "frame": "local east-north-up at the anchor, tile transform to ECEF; glTF axes x east, y up, "
                            "z -north; region bounding volumes",
                   "element_metadata": ["element_index", "ifc_type", "storey_index", "element_class"],
                   "never_copied": "names, descriptions, GlobalIds, property values, FILE_NAME author / organisation, "
                                   "owner history, colours and materials"},
        "outcomes": {"quarantined": list(QUARANTINE_CODES), "rejected": list(REJECT_CODES)},
    }


def _quarantine(code: str, message: str, sha: str, size: int, facts=None) -> Validation:
    return Validation("quarantined", [{"code": code, "message": message}], sha, size, facts or {}, None)


def _header_text(v, n: int = 200):
    if isinstance(v, list):
        v = " ".join(x for x in v if isinstance(x, str))
    if not isinstance(v, str):
        return None
    s = "".join(ch if ch.isprintable() else " " for ch in v).strip()
    return s[:n] if s else None


def validate(content: bytes, *, declared_sha256: str | None = None, filename: str | None = None,
             max_bytes: int = MAX_BYTES) -> Validation:
    """Check an uploaded file. Never raises for bad content; see the module docstring for the three outcomes."""
    if not isinstance(content, (bytes, bytearray, memoryview)):
        raise TypeError("content must be bytes")
    content = bytes(content)
    size = len(content)
    sha = hashlib.sha256(content).hexdigest()
    if size == 0:
        return _quarantine("bim.empty", f"the upload is empty (0 bytes); {_EXPORT}", sha, size)
    if size > max_bytes:
        return _quarantine("bim.too_large", f"the file is {size} bytes; the limit is {max_bytes} bytes — export a "
                                            f"single building at a lower level of detail, without embedded "
                                            f"documents or textures", sha, size)
    if declared_sha256 is not None:
        declared = declared_sha256.strip().lower() if isinstance(declared_sha256, str) else ""
        if not _SHA256.match(declared) or declared != sha:
            return _quarantine("bim.sha256_mismatch", "the SHA-256 of the received bytes is not the one declared for "
                                                      "the upload; the file changed in transit — upload it again",
                               sha, size)
    name = (filename or "").strip().lower()
    head = content[:1024].lstrip(b"\xef\xbb\xbf \t\r\n")
    if content[:4] in (b"PK\x03\x04", b"PK\x05\x06") or content[:2] == b"\x1f\x8b" or \
            name.endswith((".ifczip", ".zip", ".gz")):
        return _quarantine("bim.unsupported_container", f"the file is a compressed container (ifcZIP / zip / gzip), "
                                                        f"which is not opened here; {_EXPORT}", sha, size)
    if head[:5].lower() == b"<?xml" or head[:4].lower() in (b"<ifc", b"<iso") or name.endswith((".ifcxml", ".xml")):
        return _quarantine("bim.unsupported_container", f"the file is ifcXML, which is not supported; {_EXPORT}",
                           sha, size)
    if b"\x00" in content:
        return _quarantine("bim.binary_content", f"the file contains NUL bytes: it is not an IFC STEP text file; "
                                                 f"{_EXPORT}", sha, size)
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return _quarantine("bim.binary_content", f"the file is not ASCII / UTF-8 text; {_EXPORT} (non-ASCII "
                                                 f"characters must be written with STEP \\X2\\ escapes)", sha, size)
    if any(ord(ch) < 32 and ch not in "\t\n\r\f" for ch in set(text)) or "\x7f" in text:
        return _quarantine("bim.binary_content", f"the file contains control characters: it is not an IFC STEP text "
                                                 f"file; {_EXPORT}", sha, size)
    text = text.lstrip("\ufeff \t\r\n\f")
    if not text.startswith(step.MAGIC) or (name and not name.endswith(".ifc")):
        return _quarantine("bim.not_step", f"the file is not an ISO 10303-21 STEP file named *.ifc (it must start "
                                           f"with 'ISO-10303-21;'); {_EXPORT}", sha, size)
    try:
        parsed = step.parse(text)
    except step.StepError as exc:
        fix = ("export a simpler model (one building, lower level of detail)" if exc.code == "bim.limits_exceeded"
               else "the file is damaged or truncated — export it again and upload the new file")
        return _quarantine(exc.code, f"{exc.message}; {fix}", sha, size)
    del text

    facts: dict = {}
    header = parsed.header
    fd, fn, fs = header["FILE_DESCRIPTION"], header["FILE_NAME"], header["FILE_SCHEMA"]
    facts["file_description"] = _header_text(fd[0] if fd else None)
    # FILE_NAME(name, time_stamp, author, organization, preprocessor_version, originating_system, authorization):
    # only the originating system is kept; author and organisation are never copied anywhere
    facts["originating_system"] = _header_text(fn[5] if len(fn) > 5 else None, 80)
    schemas = fs[0] if fs and isinstance(fs[0], list) else []
    declared_schema = schemas[0].strip().upper() if len(schemas) == 1 and isinstance(schemas[0], str) else None
    if declared_schema not in SCHEMAS:
        shown = ", ".join(_header_text(s, 30) or "?" for s in schemas) or "none"
        return Validation("rejected", [{
            "code": "bim.unsupported_schema",
            "message": f"FILE_SCHEMA is {shown}; this profile supports IFC2X3 and IFC4 only (not IFC4X1 / IFC4X3 or "
                       f"other STEP schemas) — export as IFC2x3 or IFC4"}], sha, size, facts, None)
    facts["schema"] = declared_schema
    dangling = []
    for i in sorted(parsed.entities):
        ent = parsed.entities[i]
        for ref in step.iter_refs(ent.args):
            if ref.id not in parsed.entities:
                dangling.append({"code": "bim.dangling_reference", "entity": ifc.label(ent),
                                 "message": f"the entity refers to #{ref.id}, which the file does not define; the "
                                            f"export is incomplete — export the model again"})
                break
        if len(dangling) >= ifc.MAX_REASON_ENTITIES:
            break
    if dangling:
        return Validation("rejected", dangling, sha, size, facts, None)
    try:
        more, reasons, model = ifc.analyse(parsed, declared_schema)
    except Exception as exc:        # a structure this reader did not foresee: fail closed, never half-process
        return _quarantine("bim.internal_error",
                           f"the converter could not interpret the structure of this file ({type(exc).__name__}); "
                           f"it is kept isolated and nothing was converted — report it to the operator, or export "
                           f"the model again with the exporter's standard IFC2x3 / IFC4 coordination settings",
                           sha, size, facts)
    facts.update(more)
    if reasons or model is None:
        return Validation("rejected", reasons or [{"code": "bim.no_geometry",
                                                   "message": "nothing in the file could be converted"}],
                          sha, size, facts, None)
    return Validation("accepted", [], sha, size, facts, model)
