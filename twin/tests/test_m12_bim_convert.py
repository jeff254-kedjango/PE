"""M12 — BIM / IFC ingestion: conversion of an accepted file to a validated 3D Tiles product (twin/bim/product.py):
the project validator, the shell / interior split, determinism, atomic replacement, privacy of the product, integrity.
Pure — no database. Every IFC file here is a SYNTHETIC TEST FIXTURE (tests/m12_bim_fixtures.py).
"""
from __future__ import annotations

import hashlib
import json
import struct

import numpy as np
import pytest

from PE.twin import bim
from PE.twin.bim import product as P
from PE.twin.tiles3d import geodesy, glb, tileset, validate as tvalidate

from . import m12_bim_fixtures as F

M6_TILE_FORMAT = "pe-m6-lod1-tileset/4"      # what frontend/src/lib/twin3d/glb.ts accepts today (TILE_FORMAT)


@pytest.fixture(scope="module")
def v4():
    v = bim.validate(F.synthetic_ifc4())
    assert v.status == "accepted", v.reasons
    return v


@pytest.fixture(scope="module")
def product(v4, tmp_path_factory):
    return bim.convert(v4, tmp_path_factory.mktemp("m12-bim") / "product", product_id="synthetic-product-1")


def tree(path) -> dict:
    return {p.name: p.read_bytes() for p in sorted(path.iterdir())}


def hidden(parent) -> list:
    return sorted(p.name for p in parent.iterdir() if p.name.startswith("."))


def scene(positions, transform):
    """Stored glTF positions -> (lon, lat, h) through the tile transform, as a 3D Tiles client does."""
    p = np.asarray(positions, dtype=np.float64)
    local = np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1)
    return geodesy.ecef_to_geodetic(local @ transform[:3, :3].T + transform[:3, 3])


def frontend_parse(data: bytes, tile_format: str) -> dict:
    """The checks of InSAR-Final-main/frontend/src/lib/twin3d/glb.ts `parseTile`, in the same order, in Python.
    Raises ValueError with the decoder's message."""
    def fail(msg):
        raise ValueError(msg)
    if len(data) < 28:
        fail("not a GLB file")
    magic, version, total = struct.unpack_from("<III", data, 0)
    if magic != 0x46546C67 or version != 2:
        fail("not a glTF 2.0 binary")
    if total != len(data):
        fail("the file is truncated")
    jlen, jtype = struct.unpack_from("<II", data, 12)
    if jtype != 0x4E4F534A or 20 + jlen + 8 > len(data):
        fail("bad JSON chunk")
    doc = json.loads(data[20:20 + jlen].decode("utf-8"))
    blen, btype = struct.unpack_from("<II", data, 20 + jlen)
    start = 20 + jlen + 8
    if btype != 0x004E4942:
        fail("bad BIN chunk")
    if start + blen != len(data):
        fail("the chunks do not span the file")
    views = doc["bufferViews"]

    def raw(i):
        v = views[i]
        s = start + v.get("byteOffset", 0)
        if s + v["byteLength"] > len(data):
            fail("a bufferView runs past the file")
        return data[s:s + v["byteLength"]]

    prim = doc["meshes"][0]["primitives"][0]
    if len(doc["meshes"]) != 1 or len(doc["meshes"][0]["primitives"]) != 1 or prim.get("mode", 4) != 4:
        fail("expects one triangle primitive")
    pa, fa, ia = (doc["accessors"][i] for i in (prim["attributes"]["POSITION"], prim["attributes"]["_FEATURE_ID_0"],
                                                prim["indices"]))
    if (pa["componentType"], fa["componentType"], ia["componentType"]) != (5126, 5126, 5125):
        fail("unexpected component types")
    positions = np.frombuffer(raw(pa["bufferView"]), dtype="<f4")
    fids = np.frombuffer(raw(fa["bufferView"]), dtype="<f4")
    indices = np.frombuffer(raw(ia["bufferView"]), dtype="<u4")
    if len(positions) != pa["count"] * 3 or len(fids) != pa["count"] or len(indices) != ia["count"] or len(indices) % 3:
        fail("mesh arrays disagree with their accessors")
    meta = doc["extensions"]["EXT_structural_metadata"]
    table = meta["propertyTables"][0]
    fid = prim["extensions"]["EXT_mesh_features"]["featureIds"][0]
    if len(meta["propertyTables"]) != 1 or fid["propertyTable"] != 0 or fid["featureCount"] != table["count"]:
        fail("expects one property table bound to the feature ids")
    count = table["count"]
    spec = meta["schema"]["classes"][table["class"]]["properties"]
    dtypes = {"UINT8": "u1", "INT8": "i1", "INT16": "<i2", "UINT16": "<u2", "INT32": "<i4", "UINT32": "<u4",
              "FLOAT32": "<f4", "FLOAT64": "<f8"}
    columns = {}
    for name, p in table["properties"].items():
        s = spec[name]
        if s["type"] == "STRING":
            offsets = np.frombuffer(raw(p["stringOffsets"]), dtype="<u4")
            values = raw(p["values"])
            if len(offsets) != count + 1 or offsets[count] != len(values):
                fail(f"property {name}: bad string offsets")
            columns[name] = [values[offsets[k]:offsets[k + 1]].decode("utf-8") for k in range(count)]
        else:
            if s.get("componentType") not in dtypes:
                fail(f"property {name}: unsupported component type")
            col = np.frombuffer(raw(p["values"]), dtype=dtypes[s["componentType"]])
            if len(col) != count:
                fail(f"property {name}: wrong number of values")
            columns[name] = col
    for name, s in spec.items():
        if s.get("required") and name not in columns:
            fail(f"required property {name} is absent")
    extras = doc.get("asset", {}).get("extras", {})
    if extras.get("format") != tile_format:
        fail(f"tile format {extras.get('format')} is not {tile_format}")
    return {"positions": positions, "featureIds": fids, "indices": indices, "count": count, "columns": columns,
            "extras": extras}


# ---------------------------------------------------------------------------------------------------------------------
# the product
# ---------------------------------------------------------------------------------------------------------------------
def test_product_directory_and_manifest(product, v4):
    out = product.out_dir
    assert sorted(p.name for p in out.iterdir()) == ["bim-manifest.json", "interior.glb", "shell.glb", "tileset.json"]
    assert hidden(out.parent) == []
    m = product.manifest
    assert json.loads((out / "bim-manifest.json").read_bytes()) == m
    assert product.manifest_sha256 == hashlib.sha256((out / "bim-manifest.json").read_bytes()).hexdigest()
    assert m["profile"] == bim.PROFILE_ID and m["format"] == "pe-bim-ifc-product/1"
    assert m["converter"] == {"name": "PE twin/bim", "version": "1.0.0"} == bim.describe_profile()["converter"]
    assert m["product_id"] == "synthetic-product-1"
    assert m["source"] == {"sha256": v4.sha256, "bytes": v4.bytes, "schema": "IFC4"}
    assert set(m["files"]) == {"tileset.json", "shell.glb", "interior.glb"} and m["files"] == product.files
    for name, rec in m["files"].items():
        data = (out / name).read_bytes()
        assert rec == {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    assert m["anchor"] == v4.facts["anchor"] and m["anchor"]["height_reference"] == "ifc_declared_unverified"
    assert any(l.startswith("vertical_datum_unverified") and "NOT verified" in l for l in m["limitations"])
    assert any(l.startswith("interior_not_public") for l in m["limitations"])
    c = m["counts"]
    assert (c["elements"], c["exterior_elements"], c["interior_elements"], c["storeys"]) == (17, 11, 6, 2)
    assert c["element_counts"] == v4.facts["element_counts"]
    assert c["by_file"]["shell.glb"]["features"] == 11 and c["by_file"]["interior.glb"]["features"] == 6
    assert c["vertices"] == sum(x["vertices"] for x in c["by_file"].values()) == v4.facts["vertex_count"]
    assert c["triangles"] == sum(x["triangles"] for x in c["by_file"].values()) == v4.facts["triangle_count"]
    assert m["validator"]["result"]["findings"] == 0 and len(m["validator"]["functions"]) >= 5
    assert any("check_tileset_tree" in f for f in m["validator"]["functions"])
    assert any("validate.validate" in f for f in m["validator"]["not_applicable"])
    assert product.validation_report["ok"] is True and product.validation_report["problems"] == []


def test_tileset_follows_the_tiles3d_conventions(product, v4):
    doc = json.loads((product.out_dir / "tileset.json").read_bytes())
    assert doc["asset"]["version"] == "1.1" and doc["asset"]["tilesetVersion"] == "synthetic-product-1"
    assert doc["asset"]["extras"]["format"] == "pe-bim-ifc-tileset/1"
    assert doc["asset"]["extras"]["height_reference"] == "ifc_declared_unverified"
    assert doc["asset"]["extras"]["content_classes"] == {"shell.glb": "exterior_shell",
                                                         "interior.glb": "interior_c3_not_public"}
    root = doc["root"]
    assert "content" not in root and root["refine"] == "ADD"
    assert [c["content"]["uri"] for c in root["children"]] == ["shell.glb", "interior.glb"]
    assert doc["geometricError"] == root["geometricError"] > 10 and all(c["geometricError"] == 0 for c in root["children"])
    # the transform is the east-north-up frame at the anchor, column-major, as twin/tiles3d writes it
    a = v4.facts["anchor"]
    want = geodesy.enu_to_ecef_matrix(a["lon"], a["lat"], a["height_m"])
    assert np.allclose(geodesy.from_column_major(root["transform"]), want, atol=1e-9)
    # regions: radians and metres, the root encloses its children, children enclose the model
    w, s, e, n = np.radians(v4.facts["footprint_lonlat_bbox"])
    r = root["boundingVolume"]["region"]
    assert r[0] <= w and r[1] <= s and r[2] >= e and r[3] >= n
    assert r[4] == pytest.approx(1699.7 - 0.01, abs=1e-3) and r[5] == pytest.approx(1708.2 + 0.01, abs=1e-3)
    assert all(geodesy.region_contains(r, c["boundingVolume"]["region"]) for c in root["children"])


def test_product_passes_the_project_validator(product):
    out = product.out_dir
    findings: list = []
    placed = tvalidate.check_tileset_tree(json.loads((out / "tileset.json").read_bytes()), "tileset.json", out, findings)
    assert findings == [] and set(placed) == {"shell.glb", "interior.glb"}
    for uri, (transform, region, leaf) in placed.items():
        t = glb.decode((out / uri).read_bytes())                     # the project's strict GLB reader
        assert t.issues == [] and leaf
        assert tvalidate.check_tile(t, deep=False) == []
        assert P.check_bim_tile(t, transform, region, "shell" if uri == "shell.glb" else "interior") == []
        lon, lat, h = scene(t.positions, transform)                  # every vertex inside its bounding region
        assert np.all(np.radians(lon) >= region[0]) and np.all(np.radians(lon) <= region[2])
        assert np.all(np.radians(lat) >= region[1]) and np.all(np.radians(lat) <= region[3])
        assert np.all(h >= region[4]) and np.all(h <= region[5])
    assert P.validate_product_dir(out)[0] == []
    report = bim.verify_product(out)
    assert report["ok"] is True and report["problems"] == [] and report["validator"]["result"]["findings"] == 0
    # walk() of the project composes the transform as a client does
    tiles = list(tileset.walk(json.loads((out / "tileset.json").read_bytes())["root"]))
    assert len(tiles) == 3 and all(m is not None for _t, _p, m in tiles)


def test_glb_is_what_the_frontend_decoder_reads_except_for_the_format_name(product):
    """lib/twin3d/glb.ts needs: GLB v2 with a JSON and a BIN chunk spanning the file, one mesh with one triangle
    primitive, float32 POSITION, float32 _FEATURE_ID_0, uint32 indices, EXT_mesh_features bound to the single
    EXT_structural_metadata property table, every required property present — and asset.extras.format equal to its
    TILE_FORMAT. A BIM tile satisfies all of it but the last: it does not pretend to be an M6 building tile."""
    for name in ("shell.glb", "interior.glb"):
        data = (product.out_dir / name).read_bytes()
        t = frontend_parse(data, P.TILE_FORMAT)
        assert set(t["columns"]) == {"element_index", "ifc_type", "storey_index", "element_class"}
        assert t["count"] == len(t["columns"]["ifc_type"]) and len(t["positions"]) % 3 == 0
        with pytest.raises(ValueError, match="tile format pe-bim-ifc-tileset/1 is not pe-m6-lod1-tileset/4"):
            frontend_parse(data, M6_TILE_FORMAT)
        doc = json.loads(data[20:20 + struct.unpack_from("<I", data, 12)[0]])
        assert "NORMAL" not in doc["meshes"][0]["primitives"][0]["attributes"]
        assert sorted(doc["extensionsUsed"]) == ["EXT_mesh_features", "EXT_structural_metadata"]
        assert all(v["byteLength"] >= 1 for v in doc["bufferViews"])


def test_positions_are_where_the_file_says(product, v4):
    out = product.out_dir
    transform = geodesy.from_column_major(json.loads((out / "tileset.json").read_bytes())["root"]["transform"])
    lon, lat, h = (np.concatenate(x) for x in zip(*(scene(glb.decode((out / n).read_bytes()).positions, transform)
                                                    for n in ("shell.glb", "interior.glb"))))
    w, s, e, n = v4.facts["footprint_lonlat_bbox"]
    assert (lon.min(), lat.min(), lon.max(), lat.max()) == pytest.approx((w, s, e, n), abs=1e-10)
    assert (h.min() - 1700.0, h.max() - 1700.0) == pytest.approx(v4.facts["height_range_m"], abs=1e-6)
    assert abs(lon.min() - 36.8162) < 1e-4 and abs(lat.min() + 1.29282) < 1e-4            # Nairobi, as the fixture says


def test_shell_never_contains_interior_elements(product, v4):
    shell = glb.decode((product.out_dir / "shell.glb").read_bytes())
    interior = glb.decode((product.out_dir / "interior.glb").read_bytes())
    assert set(shell.table["element_class"]) == {"shell"} and set(interior.table["element_class"]) == {"interior"}
    by_index = {e["index"]: e for e in v4.model.elements}
    s_idx, i_idx = shell.table["element_index"].tolist(), interior.table["element_index"].tolist()
    assert not set(s_idx) & set(i_idx) and sorted(s_idx + i_idx) == list(range(17))
    assert all(by_index[k]["class"] == "shell" for k in s_idx) and all(by_index[k]["class"] == "interior" for k in i_idx)
    assert [by_index[k]["ifc_type"] for k in s_idx] == shell.table["ifc_type"]
    assert shell.table["storey_index"].tolist() == [by_index[k]["storey_index"] for k in s_idx]
    assert set(shell.table["ifc_type"]) == {"IFCWALLSTANDARDCASE", "IFCWALL", "IFCSLAB", "IFCROOF"}
    assert sorted(interior.table["ifc_type"]) == ["IFCBUILDINGELEMENTPROXY", "IFCFURNISHINGELEMENT", "IFCSLAB",
                                                  "IFCSPACE", "IFCWALL", "IFCWALL"]
    # geometry too: the shell's vertices are exactly the model's shell vertices, nothing of the interior
    m = v4.model
    is_shell = np.array([e["class"] == "shell" for e in m.elements])[m.feature]
    assert np.array_equal(shell.positions, m.positions[is_shell])
    assert np.array_equal(interior.positions, m.positions[~is_shell])
    # the internal wall at x = 5 is not in the shell: no shell vertex strictly inside the building's plan and storeys
    x, y, z = shell.positions[:, 0], shell.positions[:, 1], -shell.positions[:, 2]
    inside = (x > 0.3) & (x < 9.7) & (z > 0.3) & (z < 7.7) & (y > 0.1) & (y < 5.9)
    assert not inside.any()
    assert shell.extras["element_class"] == "shell" and interior.extras["element_class"] == "interior"


def test_interior_file_is_omitted_when_there_is_no_interior_element(tmp_path):
    def only_shell(w):
        w.element("IFCWALL", [w.extrusion(w.rect_profile(4.0, 0.2), 3.0)], storey=0, external=True)
        w.element("IFCSLAB", [w.extrusion(w.rect_profile(4.0, 4.0), 0.2)], storey=0, predefined="ROOF",
                  origin=(0.0, 0.0, 3.0))
    v = bim.validate(F.build("IFC4", with_geometry=False, extra=only_shell))
    assert v.status == "accepted" and (v.facts["exterior_elements"], v.facts["interior_elements"]) == (2, 0)
    p = bim.convert(v, tmp_path / "p", product_id="shell-only")
    assert sorted(x.name for x in p.out_dir.iterdir()) == ["bim-manifest.json", "shell.glb", "tileset.json"]
    doc = json.loads((p.out_dir / "tileset.json").read_bytes())
    assert [c["content"]["uri"] for c in doc["root"]["children"]] == ["shell.glb"]
    assert "interior.glb" not in p.manifest["files"] and bim.verify_product(p.out_dir)["ok"]


def test_ifc2x3_millimetre_file_converts_and_verifies(tmp_path):
    v = bim.validate(F.synthetic_ifc2x3())
    p = bim.convert(v, tmp_path / "nested" / "dir" / "p", product_id="ifc2x3:1")
    assert p.manifest["source"]["schema"] == "IFC2X3" and p.manifest["georeferencing"]["method"] == "site_reference"
    assert bim.verify_product(p.out_dir) == {"ok": True, "problems": [], "validator": p.manifest["validator"]}


# ---------------------------------------------------------------------------------------------------------------------
# determinism, atomic replacement
# ---------------------------------------------------------------------------------------------------------------------
def test_conversion_is_deterministic(tmp_path, product):
    a = bim.convert(bim.validate(F.synthetic_ifc4()), tmp_path / "a", product_id="synthetic-product-1")
    b = bim.convert(bim.validate(F.synthetic_ifc4()), tmp_path / "elsewhere" / "b", product_id="synthetic-product-1")
    assert tree(a.out_dir) == tree(b.out_dir) == tree(product.out_dir)
    assert a.manifest_sha256 == b.manifest_sha256 == product.manifest_sha256 and a.manifest == b.manifest
    text = b"".join(tree(a.out_dir).values())
    assert str(tmp_path).encode() not in text and b"2026-" not in text          # no paths, no timestamps
    # another product id is another product (only the id differs)
    c = bim.convert(bim.validate(F.synthetic_ifc4()), tmp_path / "c", product_id="other")
    assert c.manifest_sha256 != a.manifest_sha256 and c.manifest["counts"] == a.manifest["counts"]


def test_validation_is_deterministic():
    a, b = bim.validate(F.synthetic_ifc4()), bim.validate(F.synthetic_ifc4())
    assert a.facts == b.facts and np.array_equal(a.model.positions, b.model.positions)
    assert F.synthetic_ifc4() == F.synthetic_ifc4() and F.synthetic_ifc2x3() == F.synthetic_ifc2x3()


def test_a_failing_conversion_leaves_the_previous_product_intact(tmp_path, monkeypatch, v4):
    out = tmp_path / "product"
    bim.convert(v4, out, product_id="first")
    before = tree(out)
    other = bim.validate(F.ifc_at_lonlat(39.6682, -4.0435))
    assert other.status == "accepted"
    monkeypatch.setattr(tvalidate, "check_tile", lambda t, deep=True, **kw: ["forced finding (test)"])
    with pytest.raises(bim.ConversionFailed) as exc:
        bim.convert(other, out, product_id="second")
    assert exc.value.findings == ["interior.glb: forced finding (test)", "shell.glb: forced finding (test)"]
    assert isinstance(exc.value, bim.BimError)
    assert tree(out) == before                                        # byte for byte what it was
    assert sorted(p.name for p in tmp_path.iterdir()) == ["product"]  # the temporary directory is gone
    # a first conversion that fails leaves nothing at all
    with pytest.raises(bim.ConversionFailed):
        bim.convert(other, tmp_path / "fresh", product_id="second")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["product"]
    monkeypatch.undo()
    assert bim.verify_product(out)["ok"]
    # and without the fault the same call replaces the product as a whole
    p = bim.convert(other, out, product_id="second")
    assert p.manifest["product_id"] == "second" and tree(out) != before
    assert sorted(x.name for x in tmp_path.iterdir()) == ["product"] and bim.verify_product(out)["ok"]
    assert json.loads((out / "bim-manifest.json").read_bytes())["anchor"]["lon"] == pytest.approx(39.6682, abs=1e-8)


def test_a_fault_while_writing_leaves_the_previous_product_intact(tmp_path, monkeypatch, v4):
    out = tmp_path / "product"
    bim.convert(v4, out, product_id="first")
    before = tree(out)

    def broken(path, data):
        raise OSError("disk full (test)")
    monkeypatch.setattr(P.durable, "publish", broken)
    with pytest.raises(OSError):
        bim.convert(v4, out, product_id="second")
    assert tree(out) == before and sorted(p.name for p in tmp_path.iterdir()) == ["product"]


def test_convert_refuses_what_it_must_not_touch(tmp_path, v4):
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "keep.txt").write_text("not a product")
    with pytest.raises(bim.BimError, match="not a BIM product directory"):
        bim.convert(v4, foreign, product_id="p")
    assert tree(foreign) == {"keep.txt": b"not a product"}
    for bad in ("", "a/b", "../x", "a b", "x" * 129, None, ".hidden"):
        with pytest.raises(bim.BimError):
            bim.convert(v4, tmp_path / "p", product_id=bad)
    rejected = bim.validate(F.synthetic_ifc4(n_buildings=2))
    quarantined = bim.validate(b"")
    for v in (rejected, quarantined, None, bim.Validation("accepted", [], "0" * 64, 1, {}, None)):
        with pytest.raises(bim.BimError):
            bim.convert(v, tmp_path / "p", product_id="p")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["foreign"]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert bim.verify_product(bim.convert(v4, empty, product_id="p").out_dir)["ok"]       # an empty directory is fine


# ---------------------------------------------------------------------------------------------------------------------
# privacy of the product
# ---------------------------------------------------------------------------------------------------------------------
def test_no_name_label_author_or_identifier_reaches_the_product(product, v4):
    source = F.synthetic_ifc4()
    for marker in F.MARKERS:
        assert marker.encode() in source                         # each one really is planted in the upload
    blob = b"".join(tree(product.out_dir).values())
    text = blob.decode("latin-1")
    for marker in F.MARKERS:
        assert marker not in text, marker
    assert "PRIVATE" not in text and "MARKER" not in text
    for secret in (v4.facts["project_global_id"], v4.facts["building_global_id"], v4.facts["building_name"],
                   v4.facts["originating_system"], "Level 0", "Synthetic site", "synthetic-test-fixture.ifc",
                   "Pset_WallCommon", "fixture generator"):
        assert secret not in text, secret
    assert "originating_system" not in text and "building_name" not in text and "global_id" not in text
    # the same holds for what convert() returns
    returned = json.dumps([product.manifest, product.files, product.validation_report])
    assert not any(marker in returned for marker in F.MARKERS)
    # per-element metadata is exactly four columns, and strings are only IFC type names and the class
    for name in ("shell.glb", "interior.glb"):
        t = glb.decode((product.out_dir / name).read_bytes())
        assert set(t.table) == {"element_index", "ifc_type", "storey_index", "element_class"}
        assert all(x.startswith("IFC") and x.isalnum() for x in t.table["ifc_type"])
        props = t.doc["extensions"]["EXT_structural_metadata"]["schema"]["classes"]["element"]["properties"]
        assert set(props) == set(t.table)


def test_markers_planted_in_other_fields_do_not_reach_the_product_either(tmp_path):
    secret = "ZZ-SECRET-OWNER-NAME-ZZ"
    v = bim.validate(F.synthetic_ifc4(author=secret, organisation=secret + "-ORG", element_name=secret + "-ELEMENT"))
    assert v.status == "accepted" and secret not in json.dumps(v.facts)      # facts carry no author / element name
    p = bim.convert(v, tmp_path / "p", product_id="p")
    assert secret.encode() not in b"".join(tree(p.out_dir).values())


# ---------------------------------------------------------------------------------------------------------------------
# verify_product
# ---------------------------------------------------------------------------------------------------------------------
@pytest.fixture()
def copy(tmp_path, v4):
    return bim.convert(v4, tmp_path / "product", product_id="synthetic-product-1").out_dir


def problems(out) -> list:
    r = bim.verify_product(out)
    assert r["ok"] is (not r["problems"])
    return r["problems"]


def test_verify_detects_a_tampered_tile(copy):
    assert problems(copy) == []
    data = bytearray((copy / "shell.glb").read_bytes())
    data[-5] ^= 0x01                                             # one bit of the index buffer
    (copy / "shell.glb").write_bytes(bytes(data))
    assert "shell.glb: size or SHA-256 differs from the manifest" in problems(copy)


def test_verify_detects_a_tampered_tileset_a_missing_and_a_stray_file(copy):
    doc = json.loads((copy / "tileset.json").read_bytes())
    doc["root"]["children"][0]["boundingVolume"]["region"][5] += 500.0        # a child taller than its parent
    (copy / "tileset.json").write_text(json.dumps(doc))
    got = problems(copy)
    assert "tileset.json: size or SHA-256 differs from the manifest" in got
    assert any("child's region is not inside its parent's" in p for p in got)
    (copy / "interior.glb").unlink()
    (copy / "notes.txt").write_text("stray")
    got = problems(copy)
    assert "interior.glb: missing" in got and "notes.txt: file is not in the manifest" in got
    assert any("interior.glb" in p and "does not exist" in p for p in got)


def test_verify_detects_a_missing_or_broken_manifest(copy, tmp_path):
    (copy / "bim-manifest.json").write_text("{not json")
    assert problems(copy) and "bim-manifest.json" in problems(copy)[0]
    (copy / "bim-manifest.json").unlink()
    assert "bim-manifest.json" in problems(copy)[0]
    assert problems(tmp_path / "does-not-exist")
    (copy / "bim-manifest.json").write_text(json.dumps({"format": "x", "profile": "y", "files": {}}))
    assert problems(copy)


def test_verify_runs_the_validator_even_when_the_hashes_were_recomputed(copy, v4):
    """Someone who rewrites a tile AND its manifest entry still does not get interior content past the check: the
    shell file must hold shell elements only, in the BIM tile format, inside its bounding region."""
    def rewrite(name: str, data: bytes):
        (copy / name).write_bytes(data)
        m = json.loads((copy / "bim-manifest.json").read_bytes())
        m["files"][name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        (copy / "bim-manifest.json").write_text(json.dumps(m))

    original = (copy / "shell.glb").read_bytes()
    rewrite("shell.glb", (copy / "interior.glb").read_bytes())           # the interior file under the shell's name
    got = problems(copy)
    assert any("an element of another class is in the shell tile" in p for p in got)
    assert not any("SHA-256" in p for p in got)
    # a tile moved out of its bounding region
    t = glb.decode(original)
    rows = [{"index": int(i), "ifc_type": y, "storey_index": int(s), "class": c} for i, y, s, c in zip(
        t.table["element_index"], t.table["ifc_type"], t.table["storey_index"], t.table["element_class"])]
    moved = P.encode_glb(t.positions + np.float32(300.0), t.feature_ids, t.indices, rows, t.extras)
    rewrite("shell.glb", moved)
    assert any("lie outside the tile's bounding region" in p for p in problems(copy))
    # a tile with a free-text column
    doc_len = struct.unpack_from("<I", original, 12)[0]
    assert b'"element_class"' in original[20:20 + doc_len]
    renamed = original.replace(b'"element_class"', b'"element_label"')
    rewrite("shell.glb", renamed)
    assert any("carries only element_index, ifc_type, storey_index, element_class" in p for p in problems(copy))
    # truncated
    rewrite("shell.glb", original[:-4])
    assert any(p.startswith("shell.glb: glb:") for p in problems(copy))
    rewrite("shell.glb", original)
    assert problems(copy) == []


def test_encode_glb_round_trips_through_the_project_reader_and_refuses_empty_meshes(v4):
    m = v4.model
    part = P._split(m, "shell")
    data = P.encode_glb(part[0], part[1], part[2], part[3], {"k": 1})
    t = glb.decode(data)
    assert len(data) % 4 == 0 and t.count == 11 and t.extras == {"k": 1, "format": "pe-bim-ifc-tileset/1"}
    assert np.array_equal(t.positions, part[0]) and np.array_equal(t.indices, part[2])
    assert np.array_equal(t.feature_ids, part[1].astype(np.float32)) and int(t.indices.max()) == len(part[0]) - 1
    assert data == P.encode_glb(part[0], part[1], part[2], part[3], {"k": 1})
    with pytest.raises(bim.BimError):
        P.encode_glb(np.zeros((0, 3)), [], [], [], {})
    assert P._split(m, "nothing") is None
