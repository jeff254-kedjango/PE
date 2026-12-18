"""An accepted IFC model -> a validated product directory: OGC 3D Tiles 1.1 `tileset.json`, `shell.glb` (exterior shell
only), `interior.glb` (everything else; omitted when empty) and `bim-manifest.json`.

Reuse of twin/tiles3d: the tile frame and ECEF geodesy (`geodesy`), the tileset conventions (asset.version 1.1, region
bounding volumes, a column-major `transform` from the local east-north-up frame to ECEF, glTF axes x east / y up /
z -north), durable file publication (`durable`), and the project's readers and checks (`glb.decode`,
`validate.check_tile`, `validate.check_tileset_tree`, `mesh.triangle_measures`).

`glb.encode` cannot be reused: it writes the fixed M6 per-building property table (candidate_id, heights, geoid
undulation — required columns that do not exist for a BIM element). `encode_glb` below is the smallest adapter: the
SAME binary layout (one indexed triangle primitive, float32 POSITION with min/max, float32 `_FEATURE_ID_0`, uint32
indices, EXT_mesh_features + one EXT_structural_metadata property table), with the BIM element table instead — and
every GLB written is read back with the project's own `glb.decode`.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import struct
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..tiles3d import BUILDER_VERSION as TILES3D_VERSION
from ..tiles3d import Tiles3DError, durable, geodesy, glb, mesh as tmesh, tileset as ttileset, validate as tvalidate
from . import georef, ifc

PROFILE_ID = "pe-bim-ifc-profile/1"
CONVERTER = {"name": "PE twin/bim", "version": "1.0.0"}
TILE_FORMAT = "pe-bim-ifc-tileset/1"           # asset.extras.format of the tileset and of each GLB
MANIFEST_FORMAT = "pe-bim-ifc-product/1"
MANIFEST_NAME = "bim-manifest.json"
SCHEMA_ID = "pe_bim_ifc_element_1"
SHELL, INTERIOR = "shell", "interior"
CONTENT = {SHELL: "shell.glb", INTERIOR: "interior.glb"}
CONTENT_CLASS = {"shell.glb": "exterior_shell", "interior.glb": "interior_c3_not_public"}
NO_STOREY = -1
REGION_PAD_RAD, REGION_PAD_M = 1e-9, 0.01
_PRODUCT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

LIMITATIONS = (
    "vertical_datum_unverified: heights are used exactly as the IFC file declares them (IfcMapConversion."
    "OrthogonalHeight or IfcSite.RefElevation plus model z) and written as scene heights; the file's vertical datum "
    "is NOT verified and no geoid correction is applied (height_reference = ifc_declared_unverified). The scene "
    "convention of twin/tiles3d is WGS 84 ellipsoidal height (EPSG:4979); near Nairobi an orthometric height used "
    "this way stands about 16 – 18 m low.",
    "horizontal_position_declared: the position is the file's own georeferencing (EPSG:32736 / 32737 map conversion, "
    "or IfcSite reference latitude / longitude with TrueNorth); it is not checked against a survey or a footprint.",
    "exterior_shell_by_declaration: shell.glb holds IfcRoof elements, IfcSlab elements of type ROOF / BASESLAB and "
    "walls / slabs / curtain walls / columns / beams whose Pset_*Common.IsExternal is TRUE on the element itself; an "
    "element whose IsExternal is absent, FALSE, contradictory or stated only on its type is INTERIOR.",
    "interior_not_public: interior.glb is C3 content and must not be served publicly.",
    "no_openings: openings are not subtracted (files with IfcOpeningElement / IfcRelVoidsElement are rejected).",
    "no_appearance: colours, materials, textures and stored normals of the IFC file are not carried over.",
    "metadata_minimal: per element only its index, IFC type, storey index and shell / interior class are stored — "
    "no names, GlobalIds, property values or authorship.",
)

VALIDATOR = {
    "name": f"PE.twin.tiles3d {TILES3D_VERSION} structural checks + PE.twin.bim {CONVERTER['version']} content checks",
    "functions": [
        "PE.twin.tiles3d.validate.check_tileset_tree (3D Tiles 1.1 structure: version, regions, parent encloses "
        "children, geometric error, transforms, relative content URIs that resolve)",
        "PE.twin.tiles3d.glb.decode (strict GLB / glTF 2.0 reader: chunks, bufferViews, accessors, EXT_mesh_features, "
        "EXT_structural_metadata property table)",
        "PE.twin.tiles3d.validate.check_tile(deep=False) (attribute lengths, index range, POSITION min/max)",
        "PE.twin.tiles3d.mesh.triangle_measures (no degenerate triangle, DEGENERATE_ALTITUDE_M of the project "
        "validator)",
        "PE.twin.tiles3d.geodesy.ecef_to_geodetic (every vertex inside its tile's bounding region, the tolerances "
        "of validate.check_tile)",
        "PE.twin.bim.product.check_bim_tile (feature ids, property table = element_index / ifc_type / storey_index / "
        "element_class only, class matches the file, tile format)",
    ],
    "not_applicable": [
        "PE.twin.tiles3d.validate.validate: requires tileset-manifest.json of format pe-m6-lod1-tileset/4 (counties, "
        "M4 run, tiling and height parameters, geoid record)",
        "PE.twin.tiles3d.validate.inspect: reads the M6 candidate_id column of every tile",
        "PE.twin.tiles3d.validate.check_tile(deep=True) and _check_table: LoD1-prism rules (roof / wall / foot "
        "vertices, closed prism of height_m, candidate identity, drawn_base_m + geoid_undulation_m) that a general "
        "BIM mesh does not and should not satisfy",
    ],
}


class BimError(RuntimeError):
    """A request this package refuses (never a silent skip)."""


class ConversionFailed(BimError):
    """The product did not pass validation and was not published. `findings`: the validator's lines."""

    def __init__(self, findings: list):
        super().__init__("the converted product failed validation: " + "; ".join(findings[:5]))
        self.findings = list(findings)


@dataclass
class Product:
    out_dir: Path
    manifest: dict
    manifest_sha256: str
    files: dict
    validation_report: dict


def element_schema() -> dict:
    return {"id": SCHEMA_ID, "classes": {"element": {"properties": {
        "element_index": {"type": "SCALAR", "componentType": "UINT32", "required": True,
                          "description": "index of the element in the converted model (shell and interior share "
                                         "one numbering)"},
        "ifc_type": {"type": "STRING", "required": True, "description": "IFC entity type of the element"},
        "storey_index": {"type": "SCALAR", "componentType": "INT16", "required": True, "noData": NO_STOREY,
                         "description": "index of the element's storey, lowest first; noData = not assigned to a "
                                        "storey"},
        "element_class": {"type": "STRING", "required": True,
                          "description": "shell (exterior shell) | interior (everything else; not public)"},
    }}}}


def encode_glb(positions, feature_ids, indices, elements: list, extras: dict) -> bytes:
    """One GLB in the binary layout of twin/tiles3d/glb.py with the BIM element table. Deterministic."""
    count = len(elements)
    chunks, views = [], []

    def view(data: bytes, target=None) -> int:
        v = {"buffer": 0, "byteOffset": sum(len(c) for c in chunks), "byteLength": len(data)}
        if target:
            v["target"] = target
        views.append(v)
        chunks.append(data + b"\x00" * (-len(data) % 4))
        return len(views) - 1

    pos = np.ascontiguousarray(positions, dtype="<f4").reshape(-1, 3)
    fid = np.ascontiguousarray(feature_ids, dtype="<f4").reshape(-1)
    idx = np.ascontiguousarray(indices, dtype="<u4").reshape(-1)
    if len(pos) != len(fid) or len(pos) == 0 or len(idx) == 0 or len(idx) % 3 or count == 0:
        raise BimError("glb: empty or inconsistent mesh arrays")
    accessors = [
        {"bufferView": view(pos.tobytes(), 34962), "componentType": 5126, "count": len(pos), "type": "VEC3",
         "min": [float(v) for v in pos.min(axis=0)], "max": [float(v) for v in pos.max(axis=0)]},
        {"bufferView": view(fid.tobytes(), 34962), "componentType": 5126, "count": len(fid), "type": "SCALAR"},
        {"bufferView": view(idx.tobytes(), 34963), "componentType": 5125, "count": len(idx), "type": "SCALAR"},
    ]

    def strings(values) -> dict:
        encoded = [str(s).encode("ascii") for s in values]
        offsets = np.zeros(count + 1, dtype="<u4")
        np.cumsum([len(e) for e in encoded], out=offsets[1:])
        return {"values": view(b"".join(encoded)), "stringOffsets": view(offsets.tobytes()),
                "stringOffsetType": "UINT32"}

    properties = {
        "element_index": {"values": view(np.array([e["index"] for e in elements], dtype="<u4").tobytes())},
        "ifc_type": strings(e["ifc_type"] for e in elements),
        "storey_index": {"values": view(np.array([e["storey_index"] for e in elements], dtype="<i2").tobytes())},
        "element_class": strings(e["class"] for e in elements),
    }
    binary = b"".join(chunks)
    doc = {
        "asset": {"version": "2.0", "generator": CONVERTER["name"], "extras": dict(extras, format=TILE_FORMAT)},
        "extensionsUsed": ["EXT_mesh_features", "EXT_structural_metadata"],
        "extensions": {"EXT_structural_metadata": {
            "schema": element_schema(),
            "propertyTables": [{"name": "elements", "class": "element", "count": count, "properties": properties}]}},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
        # double sided: the winding of a tessellated face set is the exporter's and is not verified
        "materials": [{"doubleSided": True, "pbrMetallicRoughness": {
            "baseColorFactor": [0.82, 0.82, 0.8, 1.0], "metallicFactor": 0.0, "roughnessFactor": 1.0}}],
        "meshes": [{"primitives": [{
            "attributes": {"POSITION": 0, "_FEATURE_ID_0": 1}, "indices": 2, "material": 0, "mode": 4,
            "extensions": {"EXT_mesh_features": {"featureIds": [{"featureCount": count, "attribute": 0,
                                                                 "propertyTable": 0}]}}}]}],
        "buffers": [{"byteLength": len(binary)}], "bufferViews": views, "accessors": accessors,
    }
    js = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    js += b" " * (-len(js) % 4)
    total = 12 + 8 + len(js) + 8 + len(binary)
    return b"".join([struct.pack("<4sII", b"glTF", 2, total), struct.pack("<I4s", len(js), b"JSON"), js,
                     struct.pack("<I4s", len(binary), b"BIN\x00"), binary])


def _geodetic(positions: np.ndarray, frame: np.ndarray):
    """Stored glTF positions of a tile -> (lon°, lat°, h) through the tile transform."""
    p = np.asarray(positions, dtype=np.float64)
    enu = np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1)
    return geodesy.ecef_to_geodetic(georef.frame_to_ecef(enu, frame))


def _region(positions: np.ndarray, frame: np.ndarray) -> list:
    lon, lat, h = _geodetic(positions, frame)
    r = geodesy.region(float(lon.min()), float(lat.min()), float(lon.max()), float(lat.max()), float(h.min()),
                       float(h.max()))
    return [r[0] - REGION_PAD_RAD, r[1] - REGION_PAD_RAD, r[2] + REGION_PAD_RAD, r[3] + REGION_PAD_RAD,
            r[4] - REGION_PAD_M, r[5] + REGION_PAD_M]


def _split(model: ifc.Model, cls: str):
    """-> (positions, feature ids renumbered from 0, triangles, element rows) of one class, or None when empty."""
    rows = [e for e in model.elements if e["class"] == cls]
    if not rows:
        return None
    new_id = np.full(len(model.elements), -1, dtype=np.int64)
    new_id[[e["index"] for e in rows]] = np.arange(len(rows))
    keep = new_id[model.feature] >= 0
    remap = np.cumsum(keep) - 1
    tri_keep = keep[model.triangles[:, 0]]
    return (model.positions[keep], new_id[model.feature[keep]], remap[model.triangles[tri_keep]], rows)


def check_bim_tile(t: glb.Tile, transform, region, expect_class: str) -> list:
    """Findings of one decoded BIM tile beyond `validate.check_tile(deep=False)`."""
    f = []
    if t.extras.get("format") != TILE_FORMAT:
        f.append(f"tile format {t.extras.get('format')!r} is not {TILE_FORMAT!r}")
    if set(t.table) != {"element_index", "ifc_type", "storey_index", "element_class"}:
        return f + [f"the property table has columns {sorted(t.table)}; a BIM tile carries only element_index, "
                    f"ifc_type, storey_index, element_class"]
    if any(c != expect_class for c in t.table["element_class"]):
        f.append(f"an element of another class is in the {expect_class} tile")
    if any(x not in ifc.ELEMENT_TYPES for x in t.table["ifc_type"]):
        f.append("an ifc_type value is not an element type of the profile")
    if np.any(np.asarray(t.table["storey_index"]) < NO_STOREY):
        f.append("a storey_index is below the noData value")
    if len(set(np.asarray(t.table["element_index"]).tolist())) != t.count:
        f.append("an element_index appears twice")
    pos, tri, fid = t.positions, t.indices, t.feature_ids
    if not np.isfinite(pos).all():
        return f + ["non-finite position"]
    fi = fid.astype(np.int64)
    if len(fi) != len(pos) or np.any(fid != fi) or fi.min() < 0 or fi.max() >= t.count:
        return f + ["feature ids are not integers in [0, featureCount)"]
    if np.any(np.diff(fi) < 0):
        f.append("vertices are not grouped by feature")
    if np.any(np.bincount(fi, minlength=t.count) == 0):
        f.append("a feature of the property table has no geometry")
    if int(tri.max()) >= len(pos):
        return f + ["an index points past the vertex array"]
    tf = fi[tri]
    if np.any((tf[:, 0] != tf[:, 1]) | (tf[:, 0] != tf[:, 2])):
        f.append("a triangle joins vertices of different features")
    _g, altitude = tmesh.triangle_measures(pos, tri)
    if np.any(altitude <= tvalidate.DEGENERATE_ALTITUDE_M):
        f.append(f"{int(np.sum(altitude <= tvalidate.DEGENERATE_ALTITUDE_M))} degenerate triangle(s)")
    if transform is None or region is None:
        f.append("the tile is not placed by the tileset (no transform or region)")
    else:
        lon, lat, h = _geodetic(pos, np.asarray(transform, dtype=np.float64))
        tol = 1e-7
        out = ((np.radians(lon) < region[0] - tol) | (np.radians(lon) > region[2] + tol)
               | (np.radians(lat) < region[1] - tol) | (np.radians(lat) > region[3] + tol)
               | (h < region[4] - 0.05) | (h > region[5] + 0.05))
        if out.any():
            f.append(f"{int(out.sum())} vertex/vertices lie outside the tile's bounding region")
    return f


def validate_product_dir(directory: Path) -> tuple:
    """Run the project's 3D Tiles / GLB checks over a product directory. -> (findings, per-file summary)."""
    directory = Path(directory)
    f: list = []
    summary: dict = {}
    path = directory / "tileset.json"
    try:
        doc = json.loads(path.read_bytes())
    except (OSError, ValueError) as exc:
        return [f"tileset.json: unreadable ({type(exc).__name__})"], summary
    placed = tvalidate.check_tileset_tree(doc, "tileset.json", directory, f)
    asset = doc.get("asset") if isinstance(doc, dict) else None
    extras = (asset.get("extras") if isinstance(asset, dict) else None) or {}
    if extras.get("format") != TILE_FORMAT:
        f.append(f"tileset.json: asset.extras.format is not {TILE_FORMAT!r}")
    if CONTENT[SHELL] not in placed:
        f.append("tileset.json: does not reference shell.glb")
    for uri in sorted(placed):
        if uri not in CONTENT.values():
            f.append(f"tileset.json: unexpected content {uri}")
            continue
        transform, region, _leaf = placed[uri]
        try:
            t = glb.decode((directory / uri).read_bytes())
        except (OSError, Tiles3DError) as exc:
            f.append(f"{uri}: {exc}")
            continue
        cls = SHELL if uri == CONTENT[SHELL] else INTERIOR
        found = tvalidate.check_tile(t, deep=False) + check_bim_tile(t, transform, region, cls)
        f.extend(f"{uri}: {msg}" for msg in found)
        summary[uri] = {"features": int(t.count), "vertices": int(len(t.positions)), "triangles": int(len(t.indices))}
    for stray in sorted(p.name for p in directory.glob("*.glb") if p.name not in placed):
        f.append(f"{stray}: a GLB the tileset does not reference")
    return f, summary


def _tileset(model: ifc.Model, regions: dict, product_id: str) -> dict:
    error = round(float(model.extent_m), 3)
    children = [{"boundingVolume": {"region": regions[name]}, "geometricError": 0.0, "content": {"uri": name}}
                for name in (CONTENT[SHELL], CONTENT[INTERIOR]) if name in regions]
    return {
        "asset": {"version": "1.1", "tilesetVersion": product_id,
                  "extras": {"format": TILE_FORMAT, "profile": PROFILE_ID, "product_id": product_id,
                             "height_reference": model.anchor["height_reference"],
                             "content_classes": {n: CONTENT_CLASS[n] for n in regions}}},
        # nothing is drawn until the root is refined: its error is the size of the building that is then missing
        "geometricError": error,
        "root": {"boundingVolume": {"region": geodesy.region_union(regions.values())}, "geometricError": error,
                 "refine": "ADD", "transform": geodesy.column_major(model.frame), "children": children},
    }


def _json_bytes(obj) -> bytes:
    return (json.dumps(obj, indent=1, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def _is_product_dir(path: Path) -> bool:
    return path.is_dir() and ((path / MANIFEST_NAME).is_file() or not any(path.iterdir()))


def convert(validation, out_dir: Path, *, product_id: str) -> Product:
    """Write the product of an ACCEPTED validation to `out_dir`. The directory is built and validated beside
    `out_dir` and swapped in only when it passes; on any failure `out_dir` is as it was."""
    if getattr(validation, "status", None) != "accepted" or not isinstance(validation.model, ifc.Model):
        raise BimError(f"only an accepted validation can be converted (status: {getattr(validation, 'status', None)})")
    if not isinstance(product_id, str) or not _PRODUCT_ID.match(product_id):
        raise BimError("product_id must be 1-128 characters of A-Z a-z 0-9 . _ : -")
    out_dir = Path(out_dir)
    if out_dir.exists() and not _is_product_dir(out_dir):
        raise BimError(f"{out_dir} exists and is not a BIM product directory (no {MANIFEST_NAME}); refusing to "
                       f"replace it")
    model: ifc.Model = validation.model
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_dir.parent / f".{out_dir.name}.building-{secrets.token_hex(8)}"
    tmp.mkdir()
    try:
        files, regions, per_file = {}, {}, {}
        extras = {"profile": PROFILE_ID, "product_id": product_id,
                  "height_reference": model.anchor["height_reference"]}
        for cls in (SHELL, INTERIOR):
            part = _split(model, cls)
            if part is None:
                continue
            positions, fids, tris, rows = part
            data = encode_glb(positions, fids, tris, rows, dict(extras, element_class=cls))
            name = CONTENT[cls]
            files[name] = {"sha256": durable.publish(tmp / name, data), "bytes": len(data)}
            regions[name] = _region(positions, model.frame)
            per_file[cls] = {"features": len(rows), "vertices": int(len(positions)), "triangles": int(len(tris))}
        if CONTENT[SHELL] not in files:
            raise ConversionFailed(["the model has no exterior shell element"])
        data = _json_bytes(_tileset(model, regions, product_id))
        files["tileset.json"] = {"sha256": durable.publish(tmp / "tileset.json", data), "bytes": len(data)}
        findings, summary = validate_product_dir(tmp)
        if findings:
            raise ConversionFailed(findings)
        facts = validation.facts
        manifest = {
            "format": MANIFEST_FORMAT, "profile": PROFILE_ID, "converter": dict(CONVERTER), "product_id": product_id,
            "source": {"sha256": validation.sha256, "bytes": validation.bytes, "schema": model.schema},
            "files": dict(sorted(files.items())),
            "anchor": dict(model.anchor),
            "georeferencing": facts.get("georeferencing"),
            "footprint_lonlat_bbox": facts.get("footprint_lonlat_bbox"),
            "height_range_m": facts.get("height_range_m"),
            "tileset": {"standard": "OGC 3D Tiles 1.1; glTF 2.0 with EXT_mesh_features and EXT_structural_metadata",
                        "tile_format": TILE_FORMAT, "content_classes": {n: CONTENT_CLASS[n] for n in regions}},
            "limitations": list(LIMITATIONS),
            "counts": {"elements": len(model.elements), "exterior_elements": facts.get("exterior_elements"),
                       "interior_elements": facts.get("interior_elements"),
                       "element_counts": facts.get("element_counts"), "storeys": model.storeys,
                       "vertices": int(len(model.positions)), "triangles": int(len(model.triangles)),
                       "by_file": {CONTENT[c]: v for c, v in per_file.items()}},
            "validator": dict(VALIDATOR, result={"findings": 0, "tiles": summary}),
        }
        mbytes = _json_bytes(manifest)
        manifest_sha = durable.publish(tmp / MANIFEST_NAME, mbytes)
        _swap(tmp, out_dir)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return Product(out_dir=out_dir, manifest=manifest, manifest_sha256=manifest_sha, files=dict(sorted(files.items())),
                   validation_report={"ok": True, "problems": [], "validator": manifest["validator"]})


def _swap(tmp: Path, out_dir: Path) -> None:
    """Put the finished directory at `out_dir`. A directory cannot be renamed over a non-empty one, so an existing
    product is first renamed aside (and put back if the second rename fails), then removed."""
    if not out_dir.exists():
        os.replace(tmp, out_dir)
    else:
        old = out_dir.parent / f".{out_dir.name}.old-{secrets.token_hex(8)}"
        os.replace(out_dir, old)
        try:
            os.replace(tmp, out_dir)
        except BaseException:
            os.replace(old, out_dir)
            raise
        shutil.rmtree(old, ignore_errors=True)
    durable._fsync_dir(out_dir.parent)


def verify_product(out_dir: Path) -> dict:
    """Integrity (every file against the manifest, nothing unlisted) and the project validator, again.
    -> {'ok': bool, 'problems': [...], 'validator': {...}}."""
    out_dir = Path(out_dir)
    problems: list = []
    try:
        manifest = json.loads((out_dir / MANIFEST_NAME).read_bytes())
        listed = manifest["files"]
        if manifest.get("format") != MANIFEST_FORMAT or manifest.get("profile") != PROFILE_ID:
            problems.append(f"{MANIFEST_NAME}: not a {MANIFEST_FORMAT} manifest of profile {PROFILE_ID}")
        if not isinstance(listed, dict) or "tileset.json" not in listed or CONTENT[SHELL] not in listed:
            raise KeyError("files")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {"ok": False, "problems": [f"{MANIFEST_NAME}: missing or unreadable ({type(exc).__name__})"],
                "validator": dict(VALIDATOR, result=None)}
    for name, rec in sorted(listed.items()):
        path = out_dir / name
        if "/" in name or "\\" in name or name.startswith(".") or not path.is_file():
            problems.append(f"{name}: missing")
            continue
        data = path.read_bytes()
        if not isinstance(rec, dict) or len(data) != rec.get("bytes") or \
                hashlib.sha256(data).hexdigest() != rec.get("sha256"):
            problems.append(f"{name}: size or SHA-256 differs from the manifest")
    for p in sorted(out_dir.iterdir()):
        if p.name != MANIFEST_NAME and p.name not in listed:
            problems.append(f"{p.name}: file is not in the manifest")
    findings, summary = validate_product_dir(out_dir)
    problems.extend(findings)
    by_file = (manifest.get("counts") or {}).get("by_file") or {}
    if not findings and {k: v for k, v in summary.items()} != by_file:
        problems.append("the tiles' feature / vertex / triangle counts differ from the manifest")
    return {"ok": not problems, "problems": problems,
            "validator": dict(VALIDATOR, result={"findings": len(findings), "tiles": summary})}
