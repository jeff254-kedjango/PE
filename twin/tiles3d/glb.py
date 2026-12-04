"""Binary glTF 2.0 (GLB) content of one tile: a single indexed triangle primitive (positions only — no normals: the
faces of a prism are flat and glTF 2.0 has the renderer compute flat normals), per-vertex feature ids
(EXT_mesh_features) and one row of metadata per building (EXT_structural_metadata property table).

`encode` is deterministic: the same buildings give the same bytes. `decode` reads a tile back strictly (it is what the
validator and the resume check use) and raises Tiles3DError on anything that is not a well-formed tile.
"""
from __future__ import annotations

import json
import struct

import numpy as np

from . import FORMAT, GENERATOR, NO_ELEVATION, SCHEMA_ID, Tiles3DError

_FLOAT, _UINT, _ARRAY_BUFFER, _ELEMENT_ARRAY_BUFFER = 5126, 5125, 34962, 34963

# name -> (kind, description, required); kind: "string" or a numpy dtype + metadata component type
PROPERTIES = (
    ("building_ref", "string", "the identifier selection resolves: the permanent wsp_id when the building has one, "
                               "else the candidate reference. Stored only in a tile where some building has a "
                               "wsp_id; where the property is absent every building's reference IS its candidate_id",
     False),
    ("identity_kind", "string", "wsp_id = permanent Weespas identity; candidate = an M4 candidate reference, NOT a "
                                "permanent identity", True),
    ("wsp_id", "string", "permanent identity; empty (or the property absent) when none has been admitted", False),
    ("candidate_id", "string", "M4 candidate reference, scoped to the run", True),
    ("evidence_status", "string", "matched_across_sources | single_source_record | "
                                  "ambiguous_location_awaiting_verification | under_review", True),
    ("canonical_source", "string", "source whose footprint is drawn (the highest-priority source of the group that "
                                   "has one)", True),
    ("canonical_footprint_id", "string", "the source footprint drawn; its original provider polygon is preserved in "
                                         "the inventory", True),
    ("n_sources", ("u1", "UINT8"), "number of sources with a footprint in the group", True),
    ("height_m", ("<f4", "FLOAT32"), "height of the prism in metres; see height_kind — a nominal value is not a "
                                     "measurement", True),
    ("height_kind", "string", "source_reported (a source's height statement, unverified) | nominal_height_unknown "
                              "(fixed drawing height)", True),
    ("levels", ("<i2", "INT16"), "floors as asserted by OSM building:levels; never derived from a height", False),
    ("base_elevation_m", ("<f4", "FLOAT32"), "elevation of the displayed surface at the building's centroid "
                                             "(Copernicus GLO-30 DSM — a surface model, not bare earth; EGM2008 "
                                             "orthometric metres). noData = no surface value exists: the elevation "
                                             "is UNKNOWN, not zero", False),
    ("drawn_base_m", ("<f4", "FLOAT32"), "the height the prism is drawn from. Equal to base_elevation_m when that is "
                                         "known; otherwise a DRAWING FALLBACK (the nearest surface value of the "
                                         "grid, or 0) — not an elevation of the building. EGM2008 orthometric "
                                         "metres, like base_elevation_m", True),
    ("geoid_undulation_m", ("<f4", "FLOAT32"), "EGM2008 geoid undulation N at the building (metres): the prism's "
                                               "foot is at drawn_base_m + geoid_undulation_m (minus the skirt), a "
                                               "WGS 84 ellipsoidal height (h = H + N)", True),
)
NO_DATA = {"levels": -1, "base_elevation_m": NO_ELEVATION}
PROPERTY_NAMES = tuple(p[0] for p in PROPERTIES)
_KIND = {p[0]: p[1] for p in PROPERTIES}
_REQUIRED = {p[0] for p in PROPERTIES if p[3]}


def schema() -> dict:
    props = {}
    for name, kind, description, required in PROPERTIES:
        d = {"description": description}
        if kind == "string":
            d["type"] = "STRING"
        else:
            d["type"], d["componentType"] = "SCALAR", kind[1]
        if required:
            d["required"] = True
        if name in NO_DATA:
            d["noData"] = NO_DATA[name]
        props[name] = d
    return {"id": SCHEMA_ID, "classes": {"building": {"properties": props}}}


def encode(positions, feature_ids, indices, table: dict, extras: dict) -> bytes:
    """`table`: property name -> list (strings) or array (numbers), one entry per feature."""
    count = len(table["candidate_id"])
    chunks, views = [], []

    def view(data: bytes, target=None) -> int:
        offset = sum(len(c) for c in chunks)
        v = {"buffer": 0, "byteOffset": offset, "byteLength": len(data)}
        if target:
            v["target"] = target
        views.append(v)
        chunks.append(data + b"\x00" * (-len(data) % 4))
        return len(views) - 1

    pos = np.ascontiguousarray(positions, dtype="<f4").reshape(-1, 3)
    fid = np.ascontiguousarray(feature_ids, dtype="<f4").reshape(-1)
    idx = np.ascontiguousarray(indices, dtype="<u4").reshape(-1)
    if len(pos) != len(fid) or len(pos) == 0 or len(idx) == 0 or len(idx) % 3:
        raise Tiles3DError("glb: empty or inconsistent mesh arrays")
    accessors = [
        {"bufferView": view(pos.tobytes(), _ARRAY_BUFFER), "componentType": _FLOAT, "count": len(pos), "type": "VEC3",
         "min": [float(v) for v in pos.min(axis=0)], "max": [float(v) for v in pos.max(axis=0)]},
        {"bufferView": view(fid.tobytes(), _ARRAY_BUFFER), "componentType": _FLOAT, "count": len(fid), "type": "SCALAR"},
        {"bufferView": view(idx.tobytes(), _ELEMENT_ARRAY_BUFFER), "componentType": _UINT, "count": len(idx),
         "type": "SCALAR"},
    ]
    properties = {}
    for name in PROPERTY_NAMES:
        kind, col = _KIND[name], table.get(name)
        if col is None:
            if name in _REQUIRED:
                raise Tiles3DError(f"glb: required property {name} missing")
            continue
        if len(col) != count:
            raise Tiles3DError(f"glb: property {name} has {len(col)} values for {count} features")
        if kind == "string":
            encoded = [str(s).encode("utf-8") for s in col]
            blob = b"".join(encoded)
            if not blob:
                if name in _REQUIRED:
                    raise Tiles3DError(f"glb: required property {name} is empty for every feature")
                continue                 # a zero-length bufferView is not valid glTF: the optional property is absent
            offsets = np.zeros(count + 1, dtype="<u4")
            np.cumsum([len(e) for e in encoded], out=offsets[1:])
            properties[name] = {"values": view(blob), "stringOffsets": view(offsets.tobytes()),
                                "stringOffsetType": "UINT32"}
        else:
            properties[name] = {"values": view(np.ascontiguousarray(col, dtype=kind[0]).tobytes())}
    binary = b"".join(chunks)
    doc = {
        "asset": {"version": "2.0", "generator": GENERATOR, "extras": dict(extras, format=FORMAT)},
        "extensionsUsed": ["EXT_mesh_features", "EXT_structural_metadata"],
        "extensions": {"EXT_structural_metadata": {
            "schema": schema(),
            "propertyTables": [{"name": "buildings", "class": "building", "count": count, "properties": properties}]}},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
        "materials": [{"pbrMetallicRoughness": {"baseColorFactor": [0.82, 0.82, 0.8, 1.0], "metallicFactor": 0.0,
                                                "roughnessFactor": 1.0}}],
        "meshes": [{"primitives": [{
            "attributes": {"POSITION": 0, "_FEATURE_ID_0": 1}, "indices": 2, "material": 0, "mode": 4,
            "extensions": {"EXT_mesh_features": {"featureIds": [{"featureCount": count, "attribute": 0,
                                                                 "propertyTable": 0}]}}}]}],
        "buffers": [{"byteLength": len(binary)}], "bufferViews": views, "accessors": accessors,
    }
    js = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    js += b" " * (-len(js) % 4)
    total = 12 + 8 + len(js) + 8 + len(binary)
    return b"".join([struct.pack("<4sII", b"glTF", 2, total), struct.pack("<I4s", len(js), b"JSON"), js,
                     struct.pack("<I4s", len(binary), b"BIN\x00"), binary])


class Tile:
    """A decoded tile. Arrays are views on the file bytes (float32 / uint32 as stored)."""
    __slots__ = ("doc", "positions", "normals", "feature_ids", "indices", "count", "table", "extras", "issues")

    def refs(self) -> list:
        """The reference selection resolves, per building: `building_ref` where the tile stores it, else the
        candidate reference."""
        return self.table.get("building_ref") or self.table["candidate_id"]


_NP = {5126: "<f4", 5125: "<u4", 5123: "<u2", 5121: "u1", 5122: "<i2", 5120: "i1"}
_NCOMP = {"SCALAR": 1, "VEC3": 3}
_META = {"UINT8": "u1", "INT16": "<i2", "FLOAT32": "<f4", "UINT16": "<u2", "INT32": "<i4", "UINT32": "<u4",
         "FLOAT64": "<f8", "INT8": "i1"}


def decode(data: bytes) -> Tile:
    def bad(msg):
        raise Tiles3DError(f"glb: {msg}")

    if len(data) < 28:
        bad(f"{len(data)} bytes is not a GLB")
    magic, version, total = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or version != 2:
        bad("not a glTF 2.0 binary (bad magic or version)" + (": the file is all zero bytes" if not any(data[:64]) else ""))
    if total != len(data) or len(data) % 4:
        bad(f"header length {total} disagrees with the file ({len(data)} bytes)")
    jlen, jtype = struct.unpack_from("<I4s", data, 12)
    if jtype != b"JSON" or jlen % 4 or 20 + jlen + 8 > len(data):
        bad("bad JSON chunk")
    try:
        doc = json.loads(data[20:20 + jlen])
    except ValueError as exc:
        bad(f"JSON chunk does not parse ({exc})")
    off = 20 + jlen
    blen, btype = struct.unpack_from("<I4s", data, off)
    if btype != b"BIN\x00" or blen % 4 or off + 8 + blen != len(data):
        bad("bad BIN chunk, or chunks do not span the file")
    binary = memoryview(data)[off + 8: off + 8 + blen]
    try:
        if doc["asset"]["version"] != "2.0" or len(doc["buffers"]) != 1 or doc["buffers"][0].get("uri"):
            bad("expects glTF 2.0 with one embedded buffer")
        if not (0 < doc["buffers"][0]["byteLength"] <= blen):
            bad("buffer byteLength exceeds the BIN chunk")
        views = doc["bufferViews"]
        issues = []
        for i, v in enumerate(views):
            if v["byteLength"] < 1:          # readable, but not valid glTF 2.0: reported, not fatal (legacy tiles)
                issues.append(f"bufferView {i} has byteLength {v['byteLength']} (glTF 2.0 requires at least 1)")
            if v.get("byteOffset", 0) + v["byteLength"] > doc["buffers"][0]["byteLength"]:
                bad(f"bufferView {i} runs past the buffer")

        def raw(i):
            v = views[i]
            o = v.get("byteOffset", 0)
            return binary[o:o + v["byteLength"]]

        def accessor(i):
            a = doc["accessors"][i]
            dt, n = _NP[a["componentType"]], _NCOMP[a["type"]]
            buf = raw(a["bufferView"])
            need = a["count"] * n * np.dtype(dt).itemsize
            if a.get("byteOffset", 0) + need > len(buf):
                bad(f"accessor {i} runs past its bufferView")
            arr = np.frombuffer(buf, dtype=dt, count=a["count"] * n, offset=a.get("byteOffset", 0))
            return (arr.reshape(-1, n) if n > 1 else arr), a

        if len(doc["meshes"]) != 1 or len(doc["meshes"][0]["primitives"]) != 1:
            bad("expects one mesh with one primitive")
        prim = doc["meshes"][0]["primitives"][0]
        if prim.get("mode", 4) != 4:
            bad("primitive is not a triangle list")
        t = Tile()
        t.doc, t.issues = doc, issues
        t.positions, pa = accessor(prim["attributes"]["POSITION"])
        # normals are optional (format /3 stores none: flat faces, orientation by winding); read when present
        t.normals = accessor(prim["attributes"]["NORMAL"])[0] if "NORMAL" in prim["attributes"] else None
        t.feature_ids, _ = accessor(prim["attributes"]["_FEATURE_ID_0"])
        idx, _ = accessor(prim["indices"])
        if len(idx) % 3:
            bad("index count is not a multiple of 3")
        t.indices = idx.reshape(-1, 3)
        if pa["type"] != "VEC3" or "min" not in pa or "max" not in pa:
            bad("POSITION accessor lacks min/max")
        fids = prim["extensions"]["EXT_mesh_features"]["featureIds"]
        tables = doc["extensions"]["EXT_structural_metadata"]["propertyTables"]
        if len(fids) != 1 or len(tables) != 1 or fids[0].get("attribute") != 0 or fids[0].get("propertyTable") != 0:
            bad("expects one feature-id set bound to one property table")
        t.count = tables[0]["count"]
        if fids[0]["featureCount"] != t.count:
            bad("featureCount disagrees with the property table count")
        classes = doc["extensions"]["EXT_structural_metadata"]["schema"]["classes"]
        cls = classes[tables[0]["class"]]["properties"]
        t.table = {}
        for name, p in tables[0]["properties"].items():
            spec = cls[name]
            if spec["type"] == "STRING":
                if p.get("stringOffsetType", "UINT32") != "UINT32":
                    bad(f"property {name}: unsupported stringOffsetType")
                offs = np.frombuffer(raw(p["stringOffsets"]), dtype="<u4")
                vals = bytes(raw(p["values"]))
                if len(offs) != t.count + 1 or offs[0] != 0 or np.any(np.diff(offs.astype(np.int64)) < 0) \
                        or offs[-1] != len(vals):
                    bad(f"property {name}: string offsets are not a monotone cover of the values")
                o = offs.tolist()
                t.table[name] = [vals[o[k]:o[k + 1]].decode("utf-8") for k in range(t.count)]
            else:
                arr = np.frombuffer(raw(p["values"]), dtype=_META[spec["componentType"]])
                if len(arr) != t.count:
                    bad(f"property {name}: {len(arr)} values for {t.count} features")
                t.table[name] = arr
        for name, spec in cls.items():
            if spec.get("required") and name not in t.table:
                bad(f"required property {name} is absent from the property table")
        t.extras = doc["asset"].get("extras", {})
        return t
    except (KeyError, IndexError, TypeError, ValueError, UnicodeDecodeError) as exc:
        raise Tiles3DError(f"glb: malformed tile content ({type(exc).__name__}: {exc})") from None
