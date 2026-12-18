"""M12 — BIM / IFC ingestion: validation of an upload (twin/bim): outcome classes, every reason code, units,
georeferencing math, tessellation, exterior-shell classification. Pure — no database. Every IFC file here is a
SYNTHETIC TEST FIXTURE (tests/m12_bim_fixtures.py); nothing is evidence about a real building.
"""
from __future__ import annotations

import hashlib
import json
import math

import numpy as np
import pytest

from PE.twin import bim
from PE.twin.bim import georef, ifc
from PE.twin.tiles3d import geodesy

from . import m12_bim_fixtures as F

VARIANTS = F.invalid_variants()


@pytest.fixture(scope="module")
def v4():
    return bim.validate(F.synthetic_ifc4(), filename="synthetic.ifc")


@pytest.fixture(scope="module")
def v2x3():
    return bim.validate(F.synthetic_ifc2x3())


def mut(data: bytes, old: bytes, new: bytes, count: int = 1) -> bytes:
    assert old in data, old
    return data.replace(old, new, count)


def codes(v) -> list:
    return [r["code"] for r in v.reasons]


def rejected(data: bytes, code: str, **kw):
    v = bim.validate(data, **kw)
    assert v.status == "rejected" and v.model is None, (v.status, v.reasons)
    assert code in codes(v), v.reasons
    return v


def accepted(data: bytes):
    v = bim.validate(data)
    assert v.status == "accepted", v.reasons
    return v


def enu(model, k=None) -> np.ndarray:
    """(east, north, up) metres at the anchor of a model's vertices (of element k)."""
    p = model.positions.astype(np.float64)
    p = p if k is None else p[model.feature == k]
    return np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1)


def bbox(model, k=None):
    e = enu(model, k)
    return e.min(axis=0), e.max(axis=0)


def volumes(model) -> np.ndarray:
    """Signed enclosed volume per element (positive = faces wound outwards)."""
    p, t = model.positions.astype(np.float64), model.triangles
    v = np.einsum("ij,ij->i", p[t[:, 0]], np.cross(p[t[:, 1]], p[t[:, 2]])) / 6.0
    return np.bincount(model.feature[t[:, 0]], weights=v, minlength=len(model.elements))


def counts(model, k) -> tuple:
    return int(np.sum(model.feature == k)), int(np.sum(model.feature[model.triangles[:, 0]] == k))


def with_extra(extra, schema="IFC2X3", **kw):
    """The site-referenced metre fixture (an exact east-north-up frame) plus `extra(writer)`."""
    kw.setdefault("georef_method", "site")
    kw.setdefault("unit_prefix", None)
    return F.build(schema, extra=extra, **kw)


# ---------------------------------------------------------------------------------------------------------------------
# outcome classes and reason codes
# ---------------------------------------------------------------------------------------------------------------------
def test_valid_ifc4_is_accepted_with_facts(v4):
    assert (v4.status, v4.reasons) == ("accepted", [])
    data = F.synthetic_ifc4()
    assert v4.sha256 == hashlib.sha256(data).hexdigest() and v4.bytes == len(data)
    f = v4.facts
    assert f["schema"] == "IFC4" and F.SYNTHETIC_NOTE in f["file_description"]
    assert f["originating_system"].startswith("PE synthetic fixture generator") and len(f["originating_system"]) <= 80
    assert len(f["project_global_id"]) == 22 and len(f["building_global_id"]) == 22
    assert f["building_name"] == F.BUILDING_NAME_MARKER
    assert f["length_unit"] == {"name": "METRE", "prefix": None, "to_metres": 1.0}
    assert f["georeferencing"] == {"method": "map_conversion", "crs": "EPSG:32737", "eastings": 257000.0,
                                   "northings": 9857000.0, "orthogonal_height": 1700.0, "rotation_deg": 0.0,
                                   "scale": 1.0}
    assert f["anchor"]["height_reference"] == "ifc_declared_unverified" and f["anchor"]["height_m"] == 1700.0
    assert abs(f["anchor"]["lon"] - 36.8162) < 1e-4 and abs(f["anchor"]["lat"] + 1.29282) < 1e-4
    assert [(s["name"], s["elevation_m"]) for s in f["storeys"]] == [("Level 0", 0.0), ("Level 1", 3.0)]
    assert f["element_counts"] == {"IFCBUILDINGELEMENTPROXY": 1, "IFCFURNISHINGELEMENT": 1, "IFCROOF": 1,
                                   "IFCSLAB": 3, "IFCSPACE": 1, "IFCWALL": 6, "IFCWALLSTANDARDCASE": 4}
    assert (f["exterior_elements"], f["interior_elements"], f["unsupported"]) == (11, 6, [])
    assert f["vertex_count"] == len(v4.model.positions) and f["triangle_count"] == len(v4.model.triangles)
    w, s, e, n = f["footprint_lonlat_bbox"]
    assert w <= f["anchor"]["lon"] + 1e-9 and s <= f["anchor"]["lat"] + 1e-9 and 0 < e - w < 2e-4 and 0 < n - s < 2e-4
    assert f["height_range_m"] == pytest.approx([-0.3, 8.2], abs=1e-4)
    json.dumps(f)                                                   # JSON-serialisable


def test_valid_ifc2x3_millimetres_site_reference_is_accepted(v2x3):
    assert (v2x3.status, v2x3.reasons) == ("accepted", [])
    f = v2x3.facts
    assert f["schema"] == "IFC2X3"
    assert f["length_unit"] == {"name": "METRE", "prefix": "MILLI", "to_metres": 0.001}
    g = f["georeferencing"]
    assert g["method"] == "site_reference" and g["ref_elevation"] == pytest.approx(1700.0)
    assert g["ref_latitude"] == pytest.approx(-1.2921, abs=1e-9) and g["ref_longitude"] == pytest.approx(36.8219, abs=1e-9)
    assert g["true_north_deg"] == pytest.approx(0.0)
    assert (f["anchor"]["lon"], f["anchor"]["lat"]) == (g["ref_longitude"], g["ref_latitude"])
    assert f["height_range_m"] == pytest.approx([-0.3, 6.4], abs=1e-4)
    json.dumps(f)


def test_every_reason_code_has_a_synthetic_invalid_file():
    # bim.internal_error has no file: it is the safety net around the IFC layer (tested below with a fault injected)
    assert set(VARIANTS) == set(bim.REASON_CODES) - {"bim.internal_error"}
    assert set(bim.QUARANTINE_CODES) | set(bim.REJECT_CODES) == set(bim.REASON_CODES)
    assert not set(bim.QUARANTINE_CODES) & set(bim.REJECT_CODES)
    assert all(c.startswith("bim.") for c in bim.REASON_CODES)


@pytest.mark.parametrize("code", sorted(VARIANTS))
def test_reason_code_and_outcome_class(code):
    x = VARIANTS[code]
    v = bim.validate(x["content"], **x["kwargs"])
    assert v.status == x["status"] == ("quarantined" if code in bim.QUARANTINE_CODES else "rejected")
    assert codes(v) and set(codes(v)) == {code}, v.reasons
    assert v.model is None
    assert v.sha256 == hashlib.sha256(x["content"]).hexdigest() and v.bytes == len(x["content"])
    for r in v.reasons:
        assert set(r) <= {"code", "message", "entity"} and len(r["message"]) > 30      # says what to change
    json.dumps({"reasons": v.reasons, "facts": v.facts})
    with pytest.raises(bim.BimError):                                # nothing but an accepted file is converted
        bim.convert(v, "/nonexistent/never-written", product_id="p")


def test_an_unforeseen_fault_in_the_ifc_layer_quarantines_instead_of_raising(monkeypatch):
    def boom(step, schema):
        raise IndexError("unforeseen structure (test)")
    monkeypatch.setattr(ifc, "analyse", boom)
    v = bim.validate(F.synthetic_ifc4())
    assert (v.status, codes(v), v.model) == ("quarantined", ["bim.internal_error"], None)
    assert "IndexError" in v.reasons[0]["message"] and v.facts["schema"] == "IFC4"


def test_quarantine_never_reaches_the_parser_facts():
    for code in sorted(set(bim.QUARANTINE_CODES) - {"bim.internal_error"}):
        v = bim.validate(VARIANTS[code]["content"], **VARIANTS[code]["kwargs"])
        assert v.facts == {} and v.status == "quarantined"


@pytest.mark.parametrize("content,kwargs,code", [
    (b"<?xml version='1.0'?><ifc:ifcXML/>", {}, "bim.unsupported_container"),
    (b"\x1f\x8b\x08\x00" + b"\x00" * 30, {}, "bim.unsupported_container"),
    (F.synthetic_ifc4(), {"filename": "model.ifcXML"}, "bim.unsupported_container"),
    (F.synthetic_ifc4(), {"filename": "model.zip"}, "bim.unsupported_container"),
    (F.synthetic_ifc4(), {"filename": "model.step"}, "bim.not_step"),
    (F.synthetic_ifc4(), {"declared_sha256": "not a digest"}, "bim.sha256_mismatch"),
    (b"ISO-10303-21;\nHEADER;\n\xff\xfe", {}, "bim.binary_content"),
    (b"ISO-10303-21;\nHEADER;\x07\n", {}, "bim.binary_content"),
    (b"glTF\x02\x00\x00\x00", {}, "bim.binary_content"),
    (b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n", {}, "bim.parse_error"),
    (F.synthetic_ifc4(), {"max_bytes": len(F.synthetic_ifc4()) - 1}, "bim.too_large"),
])
def test_quarantine_cases(content, kwargs, code):
    v = bim.validate(content, **kwargs)
    assert (v.status, codes(v)) == ("quarantined", [code])


def test_declared_digest_filename_and_bom_are_accepted_when_right():
    data = F.synthetic_ifc4()
    sha = hashlib.sha256(data).hexdigest()
    assert bim.validate(data, declared_sha256=sha.upper(), filename="Model.IFC", max_bytes=len(data)).status == "accepted"
    assert bim.validate(bytearray(b"\xef\xbb\xbf" + data)).status == "accepted"
    with pytest.raises(TypeError):
        bim.validate(data.decode("ascii"))


def test_describe_profile_is_machine_readable_and_matches_the_code():
    p = bim.describe_profile()
    json.dumps(p)
    assert p["profile"] == bim.PROFILE_ID == "pe-bim-ifc-profile/1"
    assert p["schemas"] == ["IFC2X3", "IFC4"] and p["limits"]["max_bytes_default"] == bim.MAX_BYTES == 32 * 1024 * 1024
    assert p["converter"]["name"] and p["converter"]["version"]
    assert sorted(p["outcomes"]["quarantined"] + p["outcomes"]["rejected"]) == sorted(bim.REASON_CODES)
    assert [o["method"] for o in p["georeferencing"]["options"]] == ["map_conversion", "site_reference"]
    assert p["georeferencing"]["options"][0]["crs"] == ["EPSG:32736", "EPSG:32737"]
    assert set(p["geometry"]["items"]) == {"IfcExtrudedAreaSolid", "IfcFacetedBrep", "IfcTriangulatedFaceSet",
                                           "IfcPolygonalFaceSet", "IfcMappedItem"}
    assert {x.upper() for x in p["geometry"]["items"]} == set(ifc.GEOMETRY_ITEMS)
    assert p["elements"]["converted"] == list(ifc.ELEMENT_TYPES)


# ---------------------------------------------------------------------------------------------------------------------
# structure, identity, units
# ---------------------------------------------------------------------------------------------------------------------
def test_several_structural_reasons_are_reported_together():
    v = bim.validate(F.synthetic_ifc4(n_buildings=0, georef_method=None))
    assert v.status == "rejected" and set(codes(v)) == {"bim.no_building", "bim.georeferencing_missing"}


def test_two_projects_and_bad_project_identity():
    data = F.synthetic_ifc4()
    line = next(l for l in data.split(b"\n") if b"=IFCPROJECT(" in l)
    two = mut(data, line, line + b"\n#800000=" + line.split(b"=", 1)[1])
    assert "2 IfcProject" in rejected(two, "bim.no_project").reasons[0]["message"]
    gid = line.split(b"'")[1]
    rejected(mut(data, gid, b"short"), "bim.identity_invalid")


def test_duplicate_element_global_ids_are_rejected():
    def extra(w):
        w.element("IFCWALL", [w.extrusion(w.rect_profile(1.0, 1.0), 1.0)], storey=0, gid="'0aaaaaaaaaaaaaaaaaaaaa'")
        w.element("IFCWALL", [w.extrusion(w.rect_profile(1.0, 1.0), 1.0)], storey=0, gid="'0aaaaaaaaaaaaaaaaaaaaa'")
    v = rejected(with_extra(extra), "bim.identity_invalid")
    assert "same GlobalId" in v.reasons[0]["message"] and v.reasons[0]["entity"].endswith("IFCWALL")


def test_dangling_references_name_the_entity():
    v = bim.validate(VARIANTS["bim.dangling_reference"]["content"])
    assert v.reasons[0]["entity"].endswith("IFCLOCALPLACEMENT") and v.facts["schema"] == "IFC4"


@pytest.mark.parametrize("prefix,factor", [(None, 1.0), ("MILLI", 1e-3), ("CENTI", 1e-2), ("DECI", 1e-1)])
def test_length_unit_prefixes_give_the_same_geometry(prefix, factor, v2x3):
    v = accepted(F.synthetic_ifc2x3(unit_prefix=prefix))
    assert v.facts["length_unit"]["to_metres"] == factor
    assert v.model.positions.shape == v2x3.model.positions.shape
    assert np.allclose(v.model.positions, v2x3.model.positions, atol=2e-5)
    assert np.array_equal(v.model.triangles, v2x3.model.triangles)
    assert v.facts["height_range_m"] == pytest.approx(v2x3.facts["height_range_m"], abs=1e-4)
    assert [s["elevation_m"] for s in v.facts["storeys"]] == pytest.approx([0.0, 3.0])
    assert v.facts["georeferencing"]["ref_elevation"] == pytest.approx(1700.0)


def test_unsupported_units():
    data = F.synthetic_ifc4()
    rejected(mut(data, b"IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.)", b"IFCSIUNIT(*,.LENGTHUNIT.,.KILO.,.METRE.)"),
             "bim.units_unsupported")
    v = rejected(F.synthetic_ifc4(length_unit="FOOT"), "bim.units_unsupported")
    assert "FOOT" in v.reasons[0]["message"] and "metres or millimetres" in v.reasons[0]["message"]
    rejected(mut(data, b"IFCSIUNIT(*,.PLANEANGLEUNIT.,$,.RADIAN.)", b"IFCSIUNIT(*,.PLANEANGLEUNIT.,.MILLI.,.RADIAN.)"),
             "bim.units_unsupported")
    # a "degree" that is not pi/180
    rejected(mut(F.synthetic_ifc2x3(), b"IFCPLANEANGLEMEASURE(0.017453292519943295)", b"IFCPLANEANGLEMEASURE(0.0175)"),
             "bim.units_unsupported")
    # no unit assignment at all
    line = next(l for l in data.split(b"\n") if b"=IFCPROJECT(" in l)
    rejected(mut(data, line, line[: line.rindex(b",")] + b",$);"), "bim.units_missing")


# ---------------------------------------------------------------------------------------------------------------------
# georeferencing
# ---------------------------------------------------------------------------------------------------------------------
def _meridian_arc(lat_deg: float, n: int = 20000) -> float:
    """Meridian distance from the equator, by Simpson integration of the meridional radius (independent of the
    Krüger series)."""
    phi = np.linspace(0.0, math.radians(lat_deg), n + 1)
    m = geodesy.A * (1 - geodesy.E2) / (1 - geodesy.E2 * np.sin(phi) ** 2) ** 1.5
    h = phi[1] - phi[0]
    return float(h / 3 * (m[0] + m[-1] + 4 * m[1:-1:2].sum() + 2 * m[2:-1:2].sum()))


def _snyder_forward(lon, lat, lon0):
    """Transverse Mercator by the classical truncated series (Snyder 1987, eqs. 8-9, 8-10, 3-21) — another formula
    family than the code under test; good to a few millimetres inside a UTM zone."""
    a, e2 = geodesy.A, geodesy.E2
    ep2 = e2 / (1 - e2)
    phi, lam = math.radians(lat), math.radians(lon - lon0)
    N = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    T, C, A = math.tan(phi) ** 2, ep2 * math.cos(phi) ** 2, lam * math.cos(phi)
    M = a * ((1 - e2 / 4 - 3 * e2 ** 2 / 64 - 5 * e2 ** 3 / 256) * phi
             - (3 * e2 / 8 + 3 * e2 ** 2 / 32 + 45 * e2 ** 3 / 1024) * math.sin(2 * phi)
             + (15 * e2 ** 2 / 256 + 45 * e2 ** 3 / 1024) * math.sin(4 * phi)
             - (35 * e2 ** 3 / 3072) * math.sin(6 * phi))
    x = 0.9996 * N * (A + (1 - T + C) * A ** 3 / 6 + (5 - 18 * T + T ** 2 + 72 * C - 58 * ep2) * A ** 5 / 120)
    y = 0.9996 * (M + N * math.tan(phi) * (A ** 2 / 2 + (5 - T + 9 * C + 4 * C ** 2) * A ** 4 / 24
                                          + (61 - 58 * T + T ** 2 + 600 * C - 330 * ep2) * A ** 6 / 720))
    return 500000.0 + x, 10000000.0 + y


def test_utm_control_points_on_the_central_meridian_and_equator():
    for crs, lon0 in (("EPSG:32737", 39.0), ("EPSG:32736", 33.0)):
        e, n = georef.utm_south_forward(lon0, 0.0, crs)
        assert (float(e), float(n)) == (500000.0, 10000000.0)             # false easting / false northing
        lon, lat = georef.utm_south_inverse(500000.0, 10000000.0, crs)
        assert (float(lon), float(lat)) == (lon0, 0.0)
        for lat_deg in (-4.5, -1.2921, 3.0, 5.0):
            e, n = georef.utm_south_forward(lon0, lat_deg, crs)
            assert abs(float(e) - 500000.0) < 1e-9
            assert abs(float(n) - (10000000.0 + 0.9996 * _meridian_arc(lat_deg))) < 1e-4     # 0.1 mm
        # along the equator the northing stays at the false northing and the easting grows eastwards
        e, n = georef.utm_south_forward(lon0 + 2.0, 0.0, crs)
        assert abs(float(n) - 10000000.0) < 1e-9 and 722000 < float(e) < 723000


def test_utm_agrees_with_an_independent_series_off_the_meridian():
    for lon, lat in ((36.8219, -1.2921), (39.6682, -4.0435), (36.0800, -0.3031), (34.7680, -0.0917), (41.0, 3.5),
                     (37.5, -4.9), (40.9, 2.0)):
        for crs, lon0 in (("EPSG:32737", 39.0), ("EPSG:32736", 33.0)):
            if abs(lon - lon0) > 3.0:
                continue
            e, n = georef.utm_south_forward(lon, lat, crs)
            se, sn = _snyder_forward(lon, lat, lon0)
            assert abs(float(e) - se) < 0.005 and abs(float(n) - sn) < 0.005, (lon, lat, crs)


def test_utm_round_trip_is_below_a_millimetre_over_kenya():
    lon, lat = np.meshgrid(np.linspace(33.5, 42.0, 35), np.linspace(-5.0, 5.5, 43))
    for crs, lon0 in (("EPSG:32737", 39.0), ("EPSG:32736", 33.0)):
        e, n = georef.utm_south_forward(lon, lat, crs)
        lon2, lat2 = georef.utm_south_inverse(e, n, crs)
        e2, n2 = georef.utm_south_forward(lon2, lat2, crs)
        assert float(np.max(np.hypot(e2 - e, n2 - n))) < 1e-6           # metres in the plane
        ground = np.hypot((lon2 - lon) * 111320.0 * np.cos(np.radians(lat)), (lat2 - lat) * 110574.0)
        assert float(ground.max()) < 1e-4                                 # 0.1 mm on the ground


def test_the_nairobi_fixture_origin_inverts_to_nairobi():
    lon, lat = georef.utm_south_inverse(F.NAIROBI_E, F.NAIROBI_N, "EPSG:32737")
    assert abs(float(lon) - 36.8162) < 1e-4 and abs(float(lat) + 1.29282) < 1e-4
    se, sn = _snyder_forward(float(lon), float(lat), 39.0)
    assert abs(se - F.NAIROBI_E) < 0.005 and abs(sn - F.NAIROBI_N) < 0.005


def test_compound_angles():
    assert georef.compound_angle([-1, -17, -31, -560000]) == pytest.approx(-(1 + 17 / 60 + 31.56 / 3600))
    assert georef.compound_angle([36, 49, 18]) == pytest.approx(36 + 49 / 60 + 18 / 3600)
    for bad in ([1, -2, 3], [1, 2], [1, 60, 0], [1, 0, 60], [1.5, 0, 0], None, "x", [True, 0, 0], [1, 2, 3, 4, 5]):
        assert georef.compound_angle(bad) is None
    for deg in (-1.2921, 36.8219, 0.0, -4.999999, 41.123456789):
        assert georef.compound_angle(georef.to_compound_angle(deg)) == pytest.approx(deg, abs=1e-9)


@pytest.mark.parametrize("lon,lat", [(36.8219, -1.2921), (39.6682, -4.0435), (34.7680, -0.0917), (35.9, 0.5),
                                     (36.0, 3.1)])
def test_ifc_at_lonlat_is_accepted_and_anchored_there(lon, lat):
    v = accepted(F.ifc_at_lonlat(lon, lat))
    assert abs(v.facts["anchor"]["lon"] - lon) < 1e-8 and abs(v.facts["anchor"]["lat"] - lat) < 1e-8
    assert v.facts["georeferencing"]["crs"] == ("EPSG:32737" if lon >= 36.0 else "EPSG:32736")
    w, s, e, n = v.facts["footprint_lonlat_bbox"]
    assert abs(w - lon) < 2e-5 and abs(s - lat) < 2e-5 and 5e-5 < e - w < 1.5e-4 and 4e-5 < n - s < 1.2e-4


def test_site_reference_frame_is_east_north_up_with_y_north(v2x3):
    lo, hi = bbox(v2x3.model)
    assert lo == pytest.approx([0.0, 0.0, -0.3], abs=1e-4) and hi == pytest.approx([10.0, 8.0, 6.4], abs=1e-4)
    w, s, e, n = v2x3.facts["footprint_lonlat_bbox"]
    lon, lat = v2x3.facts["anchor"]["lon"], v2x3.facts["anchor"]["lat"]
    assert (w, s) == pytest.approx((lon, lat), abs=1e-8)
    assert (e - lon) * 111320.0 * math.cos(math.radians(lat)) == pytest.approx(10.0, abs=0.02)   # 10 m to the east
    assert (n - lat) * 110574.0 == pytest.approx(8.0, abs=0.02)                                 # 8 m to the north


@pytest.mark.parametrize("true_north,expect_lo,expect_hi,deg", [
    ((0.0, 1.0), (0.0, 0.0), (10.0, 8.0), 0.0),
    ((1.0, 0.0), (-8.0, 0.0), (0.0, 10.0), -90.0),          # north along model +X: +Y points west
    ((-1.0, 0.0), (0.0, -10.0), (8.0, 0.0), 90.0),          # north along model -X: +X points south
    ((0.0, -2.0), (-10.0, -8.0), (0.0, 0.0), 180.0),        # not normalised; the model is turned half round
])
def test_true_north_rotates_the_model(true_north, expect_lo, expect_hi, deg):
    v = accepted(F.synthetic_ifc2x3(true_north=true_north))
    lo, hi = bbox(v.model)
    assert lo[:2] == pytest.approx(expect_lo, abs=1e-4) and hi[:2] == pytest.approx(expect_hi, abs=1e-4)
    assert (lo[2], hi[2]) == pytest.approx((-0.3, 6.4), abs=1e-4)
    assert abs(abs(v.facts["georeferencing"]["true_north_deg"]) - abs(deg)) < 1e-9
    if abs(deg) == 90.0:
        assert v.facts["georeferencing"]["true_north_deg"] == pytest.approx(deg)
    assert volumes(v.model) == pytest.approx(volumes(accepted(F.synthetic_ifc2x3()).model), rel=1e-4)   # no mirror


def test_true_north_diagonal():
    v = accepted(F.synthetic_ifc2x3(true_north=(1.0, 1.0)))
    # model +X (10 m) points north-east: it ends 7.07 m east and 7.07 m north of the origin
    corners = enu(v.model)
    far = corners[np.argmax(corners[:, 0] + corners[:, 1])]
    assert v.facts["georeferencing"]["true_north_deg"] == pytest.approx(-45.0)
    assert np.any(np.all(np.abs(corners[:, :2] - [10 / math.sqrt(2), 10 / math.sqrt(2)]) < 1e-3, axis=1)), far


def test_map_conversion_places_vertices_through_the_projection(v4):
    """Every vertex is taken through the inverse projection: back in the grid, the model is the 10 x 8 rectangle at
    Eastings / Northings — and it is NOT exactly that in the east-north-up frame (grid convergence, scale)."""
    m = v4.model
    stored = enu(m)
    lon, lat, h = geodesy.ecef_to_geodetic(georef.frame_to_ecef(stored, m.frame))
    e, n = georef.utm_south_forward(lon, lat, "EPSG:32737")
    assert (e.min(), e.max()) == pytest.approx((257000.0, 257010.0), abs=1e-3)
    assert (n.min(), n.max()) == pytest.approx((9857000.0, 9857008.0), abs=1e-3)
    assert (h.min(), h.max()) == pytest.approx((1699.7, 1708.2), abs=1e-3)
    lo, hi = bbox(m)
    assert hi[:2] == pytest.approx([10.0, 8.0], abs=0.03)       # nearly: grid convergence and scale are millimetres


def test_map_conversion_rotation_and_origin():
    v = accepted(F.synthetic_ifc4(rotation_deg=90.0, orthogonal_height=12.5))
    assert v.facts["georeferencing"]["rotation_deg"] == pytest.approx(90.0)
    assert v.facts["anchor"]["height_m"] == 12.5
    lon, lat, h = geodesy.ecef_to_geodetic(georef.frame_to_ecef(enu(v.model), v.model.frame))
    e, n = georef.utm_south_forward(lon, lat, "EPSG:32737")
    # model +X is grid north, model +Y is grid west
    assert (e.min(), e.max()) == pytest.approx((257000.0 - 8.0, 257000.0), abs=1e-3)
    assert (n.min(), n.max()) == pytest.approx((9857000.0, 9857010.0), abs=1e-3)
    assert (h.min(), h.max()) == pytest.approx((12.2, 20.7), abs=1e-3)


def test_map_conversion_scale_and_zone_36():
    v = accepted(F.synthetic_ifc4(scale=0.9996))
    assert v.facts["georeferencing"]["scale"] == 0.9996
    lon, lat, _h = geodesy.ecef_to_geodetic(georef.frame_to_ecef(enu(v.model), v.model.frame))
    e, n = georef.utm_south_forward(lon, lat, "EPSG:32737")
    assert e.max() - e.min() == pytest.approx(9.996, abs=1e-3) and n.max() - n.min() == pytest.approx(7.9968, abs=1e-3)
    v = accepted(F.synthetic_ifc4(easting=700000.0, northing=9990000.0, zone=36))        # Kisumu side
    assert v.facts["georeferencing"]["crs"] == "EPSG:32736"
    assert 34.7 < v.facts["anchor"]["lon"] < 34.9 and -0.1 < v.facts["anchor"]["lat"] < -0.08


@pytest.mark.parametrize("kw,needle", [
    ({"scale": 0.001}, "Scale"),
    ({"scale": 1.5}, "Scale"),
    ({"unit_prefix": "MILLI"}, "METRE"),
    ({"easting": 2570000.0}, "UTM coordinates"),
    ({"northing": 57000.0}, "outside Kenya"),                 # ~ 90 S: a valid UTM northing, not in Kenya
    ({"easting": 257000.0, "northing": 9857000.0, "zone": 36}, "outside Kenya"),     # wrong zone: lon ~30.8
])
def test_invalid_map_conversions(kw, needle):
    v = rejected(F.synthetic_ifc4(**kw), "bim.georeferencing_invalid")
    assert needle in v.reasons[0]["message"] and codes(v) == ["bim.georeferencing_invalid"]


def test_invalid_map_conversion_details():
    data = F.synthetic_ifc4()
    line = next(l for l in data.split(b"\n") if b"=IFCMAPCONVERSION(" in l)
    rejected(mut(data, line, line.replace(b",1.0,0.0,$);", b",0.0,0.0,$);")), "bim.georeferencing_invalid")
    rejected(mut(data, line, line.replace(b",1.0,0.0,$);", b",1.0,$,$);")), "bim.georeferencing_invalid")
    rejected(mut(data, line, line.replace(b",257000.0,", b",'257000',")), "bim.georeferencing_invalid")
    assert accepted(mut(data, line, line.replace(b",1.0,0.0,$);", b",$,$,$);"))).facts["georeferencing"][
        "rotation_deg"] == 0.0
    # a second, different map conversion
    rejected(mut(data, line, line + b"\n#800001=" + line.split(b"=", 1)[1].replace(b"257000.0", b"257100.0")),
             "bim.georeferencing_invalid")
    # a map unit that is not metres
    crs = next(l for l in data.split(b"\n") if b"=IFCPROJECTEDCRS(" in l)
    bad = mut(data, crs, crs.replace(b"'37S',$);", b"'37S',#800002);") +b"")
    bad = mut(bad, b"ENDSEC;\nEND-ISO", b"#800002=IFCSIUNIT(*,.LENGTHUNIT.,.KILO.,.METRE.);\nENDSEC;\nEND-ISO")
    rejected(bad, "bim.georeferencing_invalid")


@pytest.mark.parametrize("name", ["EPSG:21037", "EPSG:4326", "EPSG:32637", "Arc 1960 / UTM zone 37S", "32737", ""])
def test_other_crs_are_refused_not_guessed(name):
    v = rejected(F.synthetic_ifc4(crs_name=name), "bim.crs_unsupported")
    assert "EPSG:32737" in v.reasons[0]["message"] and "datum" in v.reasons[0]["message"]


def test_crs_name_is_read_leniently_only_in_spelling():
    assert accepted(F.synthetic_ifc4(crs_name="epsg: 32737")).facts["georeferencing"]["crs"] == "EPSG:32737"


@pytest.mark.parametrize("lat,lon", [(52.52, 13.405), (-1.2921, -36.8219), (36.8219, -1.2921), (-6.0, 39.0),
                                     (0.0, 33.0)])
def test_positions_outside_kenya_are_refused(lat, lon):
    v = rejected(F.synthetic_ifc2x3(lat=lat, lon=lon), "bim.georeferencing_invalid")
    assert "Kenyan counties" in v.reasons[0]["message"]


def test_site_reference_details():
    data = F.synthetic_ifc2x3()
    site = next(l for l in data.split(b"\n") if b"=IFCSITE(" in l)
    v = rejected(mut(data, site, site.replace(b",1700000.0,$,$);", b",$,$,$);")), "bim.georeferencing_invalid")
    assert "RefElevation" in v.reasons[0]["message"]
    rejected(mut(data, site, site.replace(b"(-1,-17,-31,-560000)", b"(-1,17,31,560000)")), "bim.georeferencing_invalid")
    rejected(mut(data, site, site.replace(b"(-1,-17,-31,-560000)", b"-1.2921")), "bim.georeferencing_invalid")
    rejected(mut(data, site, site.replace(b"(-1,-17,-31,-560000)", b"$")), "bim.georeferencing_invalid")
    # three-part angles are read too
    v = accepted(mut(data, site, site.replace(b"(-1,-17,-31,-560000)", b"(-1,-17,-31)")))
    assert v.facts["georeferencing"]["ref_latitude"] == pytest.approx(-(1 + 17 / 60 + 31 / 3600))
    # IFC2X3 has no IfcMapConversion: one found in such a file is not used
    v = bim.validate(F.build("IFC2X3", georef_method="map"))
    assert codes(v) == ["bim.georeferencing_missing"]
    # an IFC4 file without a map conversion falls back to the site reference
    assert accepted(F.build("IFC4", georef_method="site")).facts["georeferencing"]["method"] == "site_reference"


def test_world_coordinate_system_and_true_north_must_be_plain():
    data = F.synthetic_ifc2x3()
    ctx = next(l for l in data.split(b"\n") if b"=IFCGEOMETRICREPRESENTATIONCONTEXT(" in l)
    wcs = ctx.split(b",")[4]
    moved = mut(data, ctx, ctx.replace(wcs, b"#800003"))
    moved = mut(moved, b"ENDSEC;\nEND-ISO", b"#800004=IFCCARTESIANPOINT((5000.,0.,0.));\n"
                                              b"#800003=IFCAXIS2PLACEMENT3D(#800004,$,$);\nENDSEC;\nEND-ISO")
    assert "WorldCoordinateSystem" in rejected(moved, "bim.georeferencing_invalid").reasons[0]["message"]
    rejected(F.synthetic_ifc2x3(true_north=(0.0, 0.0, 1.0)), "bim.georeferencing_invalid")


# ---------------------------------------------------------------------------------------------------------------------
# geometry
# ---------------------------------------------------------------------------------------------------------------------
IFC4_VOLUMES = [6.0, 6.0, 4.56, 4.56, 6.0, 6.0, 4.56, 4.56, 2.28, 2.88, 24.0, 16.0, 14.592, 1.0, 100.016,
                80.0 * 2.0 / 3.0, 0.8]
IFC2X3_VOLUMES = IFC4_VOLUMES[:15] + [16.0]


def test_extrusion_brep_and_face_set_volumes_match_the_analytic_values(v2x3, v4):
    # site reference: an exact metric frame
    assert volumes(v2x3.model) == pytest.approx(IFC2X3_VOLUMES, rel=1e-4)
    # map conversion: model metres are grid metres. 243 km from the central meridian the grid is 1.00033 x the
    # ellipsoid, and at the declared height of 1700 m the scene is (1 + h / R) = 1.00027 x the ellipsoid
    k = 0.9996 * (1 + (257000.0 - 500000.0) ** 2 / (2 * 6.37e6 ** 2))
    lift = 1 + 1700.0 / 6.37e6
    assert volumes(v4.model) == pytest.approx(np.array(IFC4_VOLUMES) * (lift / k) ** 2, rel=1e-4)
    assert np.all(volumes(v4.model) > 0)                                 # every solid is wound outwards


def test_element_bounding_boxes_follow_profiles_and_placement_chains(v2x3):
    m = v2x3.model
    expect = {
        0: ((0.0, 0.0, 0.0), (10.0, 0.2, 3.0)),          # south wall: profile position
        1: ((0.0, 7.8, 0.0), (10.0, 8.0, 3.0)),          # north wall: element placement
        2: ((0.0, 0.2, 0.0), (0.2, 7.8, 3.0)),           # west wall: polyline profile
        3: ((9.8, 0.2, 0.0), (10.0, 7.8, 3.0)),          # east wall: rotated placement
        4: ((0.0, 0.0, 3.0), (10.0, 0.2, 6.0)),          # the same on the upper storey (placement relative to it)
        7: ((9.8, 0.2, 3.0), (10.0, 7.8, 6.0)),
        8: ((4.95, 0.2, 0.0), (5.05, 7.8, 3.0)),         # internal wall
        10: ((0.0, 0.0, -0.3), (10.0, 8.0, 0.0)),        # base slab
        11: ((0.0, 0.0, 6.0), (10.0, 8.0, 6.2)),         # roof slab, extruded downwards from 6.2
        12: ((0.2, 0.2, 2.8), (9.8, 7.8, 3.0)),          # floor slab
        13: ((2.0, 2.0, 0.0), (3.0, 3.0, 1.0)),          # faceted BREP
        14: ((0.2, 0.2, 0.0), (4.9, 7.8, 2.8)),          # space
        15: ((0.0, 0.0, 6.2), (10.0, 8.0, 6.4)),         # roof (BREP in the IFC2X3 fixture)
    }
    for k, (lo, hi) in expect.items():
        got_lo, got_hi = bbox(m, k)
        assert got_lo == pytest.approx(lo, abs=1e-4) and got_hi == pytest.approx(hi, abs=1e-4), k


def test_vertex_and_triangle_counts(v4):
    m = v4.model
    types = [e["ifc_type"] for e in m.elements]
    assert counts(m, 0) == (8, 12)                                       # extruded rectangle
    assert counts(m, 2) == (8, 12)                                       # extruded polyline
    assert counts(m, 3) == (8, 12)                                       # extruded indexed poly curve
    assert types[13] == "IFCBUILDINGELEMENTPROXY" and counts(m, 13) == (8, 12)       # IfcFacetedBrep box
    assert types[15] == "IFCROOF" and counts(m, 15) == (5, 6)                         # IfcTriangulatedFaceSet pyramid
    assert types[16] == "IFCFURNISHINGELEMENT" and counts(m, 16) == (8, 12)          # IfcPolygonalFaceSet box
    assert np.all(np.diff(m.feature) >= 0) and len(m.feature) == len(m.positions) == v4.facts["vertex_count"]
    lo, hi = bbox(m, 15)
    assert hi[2] - lo[2] == pytest.approx(2.0, abs=1e-4)


def test_faces_with_inner_loops_brep_polygonal_and_profile_voids():
    def extra(w):
        w.element("IFCCOLUMN", [w.tube_brep()], storey=0, origin=(20.0, 0.0, 0.0), external=True)
        if w.schema == "IFC4":
            w.element("IFCCOLUMN", [w.polygonal(*F.tube())], storey=0, origin=(30.0, 0.0, 0.0), external=True)
            hole = [[(1.0, 1.0), (3.0, 1.0), (3.0, 3.0), (1.0, 3.0)]]
            w.element("IFCCOLUMN", [w.extrusion(w.poly_profile([(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)],
                                                               holes=hole, indexed=True), 1.0)],
                      storey=0, origin=(40.0, 0.0, 0.0), external=True)
    for schema, n in (("IFC2X3", 16), ("IFC4", 17)):
        v = accepted(with_extra(extra, schema))
        m = v.model
        assert volumes(m)[n:] == pytest.approx([12.0] * (len(m.elements) - n), rel=1e-4)
        assert counts(m, n) == (16, 32)
        if schema == "IFC4":
            assert len(m.elements) == n + 3 and counts(m, n + 1) == (16, 32) and counts(m, n + 2) == (16, 32)
            assert bbox(m, n + 2)[0] == pytest.approx([40.0, 0.0, 0.0], abs=1e-4)


def test_an_inward_facing_brep_is_turned_over_and_an_open_one_refused():
    pts, faces = F.box(0.0, 0.0, 0.0, 1.0, 2.0, 3.0)

    def inward(w):
        w.element("IFCCOLUMN", [w.brep(pts, [[loop[::-1] for loop in f] for f in faces])], storey=0, external=True)

    def by_orientation_flag(w):                      # the same, said with Orientation = .F. on each bound
        w.element("IFCCOLUMN", [w.brep(pts, faces)], storey=0, external=True)

    def open_shell(w):
        w.element("IFCCOLUMN", [w.brep(pts, faces[:-1])], storey=0, external=True)

    def mixed(w):
        w.element("IFCCOLUMN", [w.brep(pts, [faces[0], [faces[1][0][::-1]]] + faces[2:])], storey=0, external=True)

    assert volumes(accepted(with_extra(inward)).model)[-1] == pytest.approx(6.0, rel=1e-5)
    data = with_extra(by_orientation_flag)
    parts = data.rsplit(b"IFCFACEOUTERBOUND(", 6)             # the six bounds of the box added last
    flipped = parts[0] + b"".join(b"IFCFACEBOUND(" + p.replace(b",.T.);", b",.F.);", 1) for p in parts[1:])
    assert flipped.count(b",.F.);") == 6
    assert volumes(accepted(flipped).model)[-1] == pytest.approx(6.0, rel=1e-5)
    for bad in (open_shell, mixed):
        v = rejected(with_extra(bad), "bim.geometry_invalid")
        assert "closed" in v.reasons[0]["message"] and v.reasons[0]["entity"].endswith("IFCCOLUMN")


def test_mapped_items_translation_and_rotation():
    def extra(w):
        rep = w.add(f"IFCSHAPEREPRESENTATION({w.body_context},'Body','Brep',({w.box_brep(0.0, 0.0, 0.0, 1.0, 2.0, 3.0)}))")
        source = w.add(f"IFCREPRESENTATIONMAP({w.axis3((0.5, 0.0, 0.0))},{rep})")
        move = w.add(f"IFCCARTESIANTRANSFORMATIONOPERATOR3D($,$,{w.point(20.0, 0.0, 0.0)},$,$)")
        turn = w.add(f"IFCCARTESIANTRANSFORMATIONOPERATOR3D({w.direction(0.0, 1.0, 0.0)},{w.direction(-1.0, 0.0, 0.0)},"
                     f"{w.point(20.0, 0.0, 0.0)},1.,{w.direction(0.0, 0.0, 1.0)})")
        for op in (move, turn):
            item = w.add(f"IFCMAPPEDITEM({source},{op})")
            w.element("IFCCOLUMN", [item], storey=1, external=True, rep_type="MappedRepresentation")
    m = accepted(with_extra(extra)).model
    assert bbox(m, 16)[0] == pytest.approx([20.5, 0.0, 3.0], abs=1e-4) and bbox(m, 16)[1] == pytest.approx([21.5, 2.0, 6.0], abs=1e-4)
    # rotated a quarter turn about z: x -> y, y -> -x
    assert bbox(m, 17)[0] == pytest.approx([18.0, 0.5, 3.0], abs=1e-4) and bbox(m, 17)[1] == pytest.approx([20.0, 1.5, 6.0], abs=1e-4)
    assert volumes(m)[16:] == pytest.approx([6.0, 6.0], rel=1e-4)


def _wall(item_of, **kw):
    def extra(w):
        w.element("IFCWALL", [item_of(w)], storey=0, external=True, **kw)
    return extra


UNSUPPORTED = {
    "boolean clipping": lambda w: w.add(f"IFCBOOLEANCLIPPINGRESULT(.DIFFERENCE.,{w.extrusion(w.rect_profile(1., 1.), 1.)},"
                                        f"{w.add(f'IFCHALFSPACESOLID({w.add(f_plane(w))},.F.)')})"),
    "swept disk": lambda w: w.add(f"IFCSWEPTDISKSOLID({w.polyline([(0., 0., 0.), (1., 0., 0.)])},{w.L(0.05)},$,$,$)"),
    "circle profile": lambda w: w.add(f"IFCEXTRUDEDAREASOLID({w.add(f'IFCCIRCLEPROFILEDEF(.AREA.,$,{w.axis2d()},{w.L(0.3)})')},"
                                      f"{w.axis3()},{w.direction(0., 0., 1.)},{w.L(3.0)})"),
    "advanced brep": lambda w: w.add(f"IFCADVANCEDBREP({w.add('IFCCLOSEDSHELL(())')})"),
    "scaled mapped item": lambda w: w.add(
        "IFCMAPPEDITEM(" + w.add(f"IFCREPRESENTATIONMAP({w.axis3()},"
                                 + w.add(f"IFCSHAPEREPRESENTATION({w.body_context},'Body','Brep',({w.box_brep(0., 0., 0., 1., 1., 1.)}))")
                                 + ")")
        + "," + w.add(f"IFCCARTESIANTRANSFORMATIONOPERATOR3D($,$,{w.point(0., 0., 0.)},2.,$)") + ")"),
    "curve profile type": lambda w: w.add(f"IFCEXTRUDEDAREASOLID("
                                          f"{w.add(f'IFCARBITRARYCLOSEDPROFILEDEF(.CURVE.,$,{w.polyline([(0., 0.), (1., 0.), (1., 1.)])})')},"
                                          f"{w.axis3()},{w.direction(0., 0., 1.)},{w.L(3.0)})"),
}


def f_plane(w):
    return f"IFCPLANE({w.axis3((0.0, 0.0, 0.5))})"


@pytest.mark.parametrize("name", sorted(UNSUPPORTED))
def test_geometry_outside_the_profile_is_refused_by_name(name):
    v = rejected(with_extra(_wall(UNSUPPORTED[name]), "IFC4"), "bim.geometry_unsupported")
    assert codes(v) == ["bim.geometry_unsupported"]
    r = v.reasons[0]
    assert r["entity"].endswith("IFCWALL") and "supported" in r["message"]
    assert v.facts["unsupported"] == [{"entity": r["entity"], "code": "bim.geometry_unsupported"}]


def test_arc_segments_and_pn_index_are_refused():
    def arc(w):
        item = w.extrusion(w.poly_profile([(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)], indexed=True), 1.0)
        w.element("IFCWALL", [item], storey=0, external=True)
    data = with_extra(arc, "IFC4")
    last = data.rindex(b"IFCLINEINDEX((1,2))")
    v = rejected(data[:last] + b"IFCARCINDEX((1,2,3)),IFCLINEINDEX((3,4))" + data[last + len(b"IFCLINEINDEX((1,2)),IFCLINEINDEX((2,3)),IFCLINEINDEX((3,4))"):],
                 "bim.geometry_unsupported")
    assert "IFCARCINDEX" in v.reasons[0]["message"]
    good = F.synthetic_ifc4()
    line = next(l for l in good.split(b"\n") if b"=IFCTRIANGULATEDFACESET(" in l)
    rejected(mut(good, line, line.replace(b",$);", b",(1,2,3,4,5));")), "bim.geometry_unsupported")
    line = next(l for l in good.split(b"\n") if b"=IFCPOLYGONALFACESET(" in l)
    rejected(mut(good, line, line.replace(b",$);", b",(1,2,3,4,5,6,7,8));")), "bim.geometry_unsupported")
    # an indexed poly curve without Segments is the polyline through all its points
    def plain(w):
        w.element("IFCWALL", [w.extrusion(w.add(f"IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$,"
                                                f"{w.indexed_curve([(0.0, 0.0), (2.0, 0.0), (2.0, 1.0)], segments=False)})"),
                                          3.0)], storey=0, external=True)
    assert volumes(accepted(with_extra(plain, "IFC4")).model)[-1] == pytest.approx(3.0, rel=1e-4)


INVALID = {
    "zero depth": lambda w: w.extrusion(w.rect_profile(1.0, 1.0), 0.0),
    "negative dimension": lambda w: w.extrusion(w.rect_profile(-1.0, 1.0), 1.0),
    "direction in the profile plane": lambda w: w.extrusion(w.rect_profile(1.0, 1.0), 1.0, direction=(1.0, 0.0, 0.0)),
    # a polyline whose last point is not its first
    "open profile": lambda w: w.extrusion(w.add("IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$," + w.add(
        "IFCPOLYLINE((" + ",".join([w.point(0.0, 0.0), w.point(1.0, 0.0), w.point(1.0, 1.0)]) + "))") + ")"), 1.0),
    "self-intersecting profile": lambda w: w.extrusion(w.poly_profile([(0., 0.), (2., 2.), (2., 0.), (0., 2.)]), 1.0),
    "collinear profile": lambda w: w.extrusion(w.poly_profile([(0., 0.), (1., 0.), (2., 0.)]), 1.0),
    "non-planar face": lambda w: w.brep([(0., 0., 0.), (1., 0., 0.), (1., 1., 0.5), (0., 1., 0.), (0., 0., 1.), (1., 0., 1.),
                                         (1., 1., 1.), (0., 1., 1.)], F.box(0, 0, 0, 1, 1, 1)[1]),
    "index out of range": lambda w: w.triangulated(F.PYRAMID_POINTS, [(0, 1, 7)]),
    "degenerate triangle": lambda w: w.triangulated(F.PYRAMID_POINTS, F.PYRAMID_TRIANGLES + [(0, 1, 1)]),
    "collinear triangle": lambda w: w.triangulated([(0., 0., 0.), (1., 0., 0.), (2., 0., 0.), (0., 1., 0.)], [(0, 1, 2), (0, 1, 3)]),
    "degenerate face": lambda w: w.polygonal([(0., 0., 0.), (1., 0., 0.), (2., 0., 0.)], [[[0, 1, 2]]]),
}


@pytest.mark.parametrize("name", sorted(INVALID))
def test_invalid_geometry_is_refused(name):
    data = with_extra(_wall(INVALID[name]), "IFC4")
    v = rejected(data, "bim.geometry_invalid")
    assert codes(v) == ["bim.geometry_invalid"] and v.reasons[0]["entity"].endswith("IFCWALL")


def test_non_finite_and_non_numeric_coordinates_cannot_enter():
    data = F.synthetic_ifc4()
    line = next(l for l in data.split(b"\n") if b"=IFCCARTESIANPOINT((2.0,2.0,0.0))" in l)
    for bad in (b"((2.0,'2.0',0.0))", b"((2.0,$,0.0))", b"((2.0,.NAN.,0.0))", b"((2.0,1.0E999,0.0))", b"((2.0))"):
        v = bim.validate(mut(data, line, line.replace(b"((2.0,2.0,0.0))", bad)))
        assert v.status == "rejected" and "bim.geometry_invalid" in codes(v), (bad, v.reasons)
    assert bim.validate(mut(data, line, line.replace(b"((2.0,2.0,0.0))", b"((2.0,NAN,0.0))"))).status == "quarantined"


def test_model_extent_and_distance_limits():
    def far(w):
        w.element("IFCWALL", [w.extrusion(w.rect_profile(1.0, 1.0), 1.0)], storey=0, origin=(2500.0, 0.0, 0.0),
                  external=True)
    v = rejected(with_extra(far), "bim.geometry_invalid")
    assert "2000 m" in v.reasons[0]["message"]
    # a compact model drawn in map coordinates, far from its declared origin
    data = F.synthetic_ifc2x3(unit_prefix=None)
    site_lp = next(l for l in data.split(b"\n") if b"=IFCLOCALPLACEMENT($," in l)
    origin = b"#" + site_lp.split(b"#")[2].rstrip(b");")
    axis = next(l for l in data.split(b"\n") if l.startswith(origin + b"=IFCAXIS2PLACEMENT3D("))
    point = b"#" + axis.split(b"#")[2].split(b",")[0]
    pline = next(l for l in data.split(b"\n") if l.startswith(point + b"=IFCCARTESIANPOINT("))
    v = rejected(mut(data, pline, point + b"=IFCCARTESIANPOINT((257000.0,9857000.0,0.0));"), "bim.geometry_invalid")
    assert "model origin" in v.reasons[0]["message"]


def test_placement_cycles_and_grid_placements_are_refused():
    data = F.synthetic_ifc4()
    lines = [l for l in data.split(b"\n") if b"=IFCLOCALPLACEMENT(#" in l]
    last = lines[-1]
    own = last.split(b"=")[0]
    rel = last.split(b"(")[1].split(b",")[0]
    v = rejected(mut(data, last, last.replace(b"(" + rel + b",", b"(" + own + b",")), "bim.geometry_invalid")
    assert "cyclic" in v.reasons[0]["message"]
    v = rejected(mut(data, last, own + b"=IFCGRIDPLACEMENT($,$);"), "bim.geometry_unsupported")
    assert "IFCGRIDPLACEMENT" in v.reasons[0]["message"]


def test_all_or_nothing_one_bad_element_rejects_the_file_and_is_named():
    v = bim.validate(VARIANTS["bim.geometry_unsupported"]["content"])
    assert v.status == "rejected" and v.model is None and len(v.reasons) == 1
    assert v.reasons[0]["entity"].endswith("IFCWALL") and "IFCBOOLEANCLIPPINGRESULT" in v.reasons[0]["message"]
    assert v.facts["unsupported"] == [{"entity": v.reasons[0]["entity"], "code": "bim.geometry_unsupported"}]
    assert "anchor" not in v.facts and "triangle_count" not in v.facts          # nothing was converted
    # the other 17 elements were fine and are still not delivered
    assert sum(v.facts["element_counts"].values()) == 17


def test_listed_problem_elements_are_capped_at_fifty():
    def many(w):
        for k in range(60):
            w.element("IFCWALL", [w.add(f"IFCSWEPTDISKSOLID($,{w.L(0.1)},$,$,$)")], storey=0, external=True)
    v = rejected(with_extra(many, "IFC4"), "bim.geometry_unsupported")
    assert len(v.reasons) == 51 and len(v.facts["unsupported"]) == 50
    assert "10 further element(s)" in v.reasons[-1]["message"] and "entity" not in v.reasons[-1]
    assert len({r["entity"] for r in v.reasons[:50]}) == 50


def test_openings_site_geometry_unknown_types_and_representations():
    def opening(w):
        wall = w.element("IFCWALL", [w.extrusion(w.rect_profile(1.0, 1.0), 1.0)], storey=0, external=True)
        hole = w.element("IFCOPENINGELEMENT", [w.extrusion(w.rect_profile(0.5, 0.5), 1.0)], storey=None)
        w.add(f"IFCRELVOIDSELEMENT({w.gid()},{w.owner_history},$,$,{wall},{hole})")
    v = rejected(with_extra(opening), "bim.geometry_unsupported")
    assert len(v.reasons) == 2 and all("not subtracted" in r["message"] for r in v.reasons)

    def terminal(w):
        w.element("IFCFLOWTERMINAL", [w.extrusion(w.rect_profile(1.0, 1.0), 1.0)], storey=0)
    assert "IFCFLOWTERMINAL" in rejected(with_extra(terminal), "bim.geometry_unsupported").reasons[0]["message"]

    data = F.synthetic_ifc2x3()
    site = next(l for l in data.split(b"\n") if b"=IFCSITE(" in l)
    shape = next(l for l in data.split(b"\n") if b"=IFCPRODUCTDEFINITIONSHAPE(" in l).split(b"=")[0]
    parts = site.split(b",")
    parts[6] = shape
    v = rejected(mut(data, site, b",".join(parts)), "bim.geometry_unsupported")
    assert "IFCSITE" in v.reasons[0]["message"]

    def axis_and_body(w):
        body = w.add(f"IFCSHAPEREPRESENTATION({w.body_context},'Body','SweptSolid',({w.extrusion(w.rect_profile(1., 1.), 1.)}))")
        axis = w.add(f"IFCSHAPEREPRESENTATION({w.body_context},'Axis','Curve2D',({w.polyline([(0., 0.), (1., 0.)])}))")
        w.element("IFCWALL", [], storey=0, external=True, shape=w.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,({axis},{body}))"))
    assert volumes(accepted(with_extra(axis_and_body)).model)[-1] == pytest.approx(1.0, rel=1e-4)

    def axis_only(w):
        w.element("IFCWALL", [w.polyline([(0.0, 0.0), (1.0, 0.0)])], storey=0, external=True, rep_id="Axis")
    assert "no 'Body'" in rejected(with_extra(axis_only), "bim.geometry_unsupported").reasons[0]["message"]

    def annotation(w):
        w.element("IFCWALL", [w.extrusion(w.rect_profile(1.0, 1.0), 1.0)], storey=0, external=True, rep_id="Annotation")
    rejected(with_extra(annotation), "bim.geometry_unsupported")


# ---------------------------------------------------------------------------------------------------------------------
# exterior shell (privacy: unknown is interior)
# ---------------------------------------------------------------------------------------------------------------------
def test_shell_and_interior_classes_of_the_fixture(v4):
    got = [(e["ifc_type"], e["storey_index"], e["class"]) for e in v4.model.elements]
    assert got == (
        [("IFCWALLSTANDARDCASE", 0, "shell")] * 4 + [("IFCWALL", 1, "shell")] * 4
        + [("IFCWALL", 0, "interior"),                 # IsExternal FALSE
           ("IFCWALL", 1, "interior"),                 # no property set: unknown -> interior
           ("IFCSLAB", 0, "shell"),                    # BASESLAB
           ("IFCSLAB", 1, "shell"),                    # ROOF
           ("IFCSLAB", 1, "interior"),                 # FLOOR with IsExternal FALSE
           ("IFCBUILDINGELEMENTPROXY", 0, "interior"),
           ("IFCSPACE", 0, "interior"),
           ("IFCROOF", 1, "shell"),
           ("IFCFURNISHINGELEMENT", 1, "interior")])
    assert [e["index"] for e in v4.model.elements] == list(range(17))
    assert all(set(e) == {"index", "ifc_type", "storey_index", "class"} for e in v4.model.elements)


def test_exterior_is_never_assumed():
    def extra(w):
        box = lambda: [w.extrusion(w.rect_profile(1.0, 1.0), 1.0)]
        w.element("IFCDOOR", box(), storey=0, external=True, pset="Pset_DoorCommon")           # 16: not a shell type
        w.element("IFCWINDOW", box(), storey=0, external=True, pset="Pset_WindowCommon")       # 17
        w.element("IFCBUILDINGELEMENTPROXY", box(), storey=0, external=True)                    # 18
        w.element("IFCWALL", box(), storey=0, external=True, pset="MyCompany_Custom")          # 19: not a Pset_*Common
        both = w.element("IFCWALL", box(), storey=0, external=True)                             # 20: contradictory
        w.is_external(both, False)
        w.element("IFCSLAB", box(), storey=0, predefined="FLOOR")                               # 21: unknown
        w.element("IFCSLAB", box(), storey=0, predefined="LANDING", external=True, pset="Pset_SlabCommon")   # 22: shell
        w.element("IFCCOLUMN", box(), storey=None, external=True, pset="Pset_ColumnCommon")     # 23: shell, no storey
        w.element("IFCBEAM", box(), storey=1, external=True, pset="Pset_BeamCommon")            # 24: shell
        w.element("IFCCURTAINWALL", box(), storey=1, external=True, pset="Pset_CurtainWallCommon")   # 25: shell
        odd = w.element("IFCWALL", box(), storey=0)                                             # 26: not a boolean
        p = w.add("IFCPROPERTYSINGLEVALUE('IsExternal',$,IFCLABEL('T'),$)")
        ps = w.add(f"IFCPROPERTYSET({w.gid()},{w.owner_history},'Pset_WallCommon',$,({p}))")
        w.add(f"IFCRELDEFINESBYPROPERTIES({w.gid()},{w.owner_history},$,$,({odd}),{ps})")
        w.element("IFCSLAB", box(), storey=0, predefined="ROOF", external=False, pset="Pset_SlabCommon")   # 27: a roof
    m = accepted(with_extra(extra)).model
    assert [e["class"] for e in m.elements[16:]] == ["interior"] * 6 + ["shell"] * 4 + ["interior", "shell"]
    assert m.elements[23]["storey_index"] == -1 and m.elements[24]["storey_index"] == 1


def test_a_model_without_any_exterior_element_is_refused_with_advice():
    v = rejected(F.synthetic_ifc4(with_shell=False), "bim.no_exterior_shell")
    assert "IsExternal" in v.reasons[0]["message"] and v.facts["exterior_elements"] == 0
    assert v.facts["interior_elements"] == 14
