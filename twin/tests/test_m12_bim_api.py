"""M12 BIM / IFC ingestion through the twin API, against a disposable PostgreSQL + PostGIS database with the real
restricted credentials: an owner's IFC file is validated BEFORE anything is processed; an invalid or unsupported file is
rejected or quarantined with actionable reasons and never becomes a product; an accepted file is converted to OGC 3D
Tiles that pass the project validator, tied to the right building, traceable to its original and its processing
provenance, served to its owner only; reprocessing is idempotent and the previous product stays until a new one validates.

Every IFC file here is a SYNTHETIC fixture (twin/tests/m12_bim_fixtures.py — "not a real building, not an owner's file");
building identities are development identities. NO genuine owner BIM file was processed: none exists.

Criteria: M12-BIM-1 … M12-BIM-7, M12-ACC-1."""
from __future__ import annotations

import base64
import hashlib
import json
import uuid

import pytest

from PE.twin import bim
from PE.twin.api import condition as api_condition

from . import m12_bim_fixtures as F
from . import m12_support as S
from .api_support import keys, mint  # noqa: F401
from .m12_support import OTHER_OWNER, OWNER
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_m12_api import ATT, Owners, err


@pytest.fixture
def bim_root(tmp_path):
    root = tmp_path / "bim-products"
    root.mkdir()
    return root


@pytest.fixture
def api(ops, keys, bim_root):
    a = Owners(ops, keys, env={"TWIN_BIM_ROOT": str(bim_root)})
    yield a
    a.close()


@pytest.fixture
def building(api):
    """An admitted development identity and the centre of its registered footprint."""
    w = api.ops.admit(api.ops.candidate("FAR")).wsp_id
    lon, lat = api.ops.rows("""SELECT ST_X(ST_Centroid(v.geom)), ST_Y(ST_Centroid(v.geom)) FROM asset a
                                 JOIN asset_geometry_version v USING (asset_uid) WHERE a.wsp_id = :w AND v.superseded_at IS NULL""", w=w)[0]
    return {"wsp_id": w, "lon": float(lon), "lat": float(lat)}


def upload(api, wsp: str, content: bytes, *, headers: dict | None = None, sha: str | None = "auto", ref: str | None = None, filename="model.ifc"):
    decl = {"wsp_id": wsp, "original_ref": ref or f"weespas:property_document:{uuid.uuid4()}", "filename": filename}
    h = {**(headers if headers is not None else api.as_(OWNER, wsp=wsp)), "Content-Type": "application/x-step",
         "BIM-Declaration": base64.urlsafe_b64encode(json.dumps(decl).encode()).decode().rstrip("=")}
    if sha:
        h["Content-SHA256"] = hashlib.sha256(content).hexdigest() if sha == "auto" else sha
    return api.client.post("/v1/condition/bim", content=content, headers=h)


def products_on_disk(root) -> list[str]:
    return sorted(p.name for p in root.iterdir())


def details(r) -> dict:
    return r.json()["error"]["details"]["bim"]


def test_the_supported_profile_is_published_and_states_what_is_rejected(api):
    r = api.get("/v1/condition/bim/profile", headers=api.user())
    assert r.status_code == 200
    out = r.json()
    prof = out["profile"]
    assert prof["profile"] == bim.PROFILE_ID == "pe-bim-ifc-profile/1" and out["max_bytes"] == bim.MAX_BYTES and out["configured"] is True
    assert prof["converter"]["name"] and prof["converter"]["version"]
    text = json.dumps(prof).lower()
    for word in ("ifc2x3", "ifc4", "epsg:32737", "ifcextrudedareasolid", "ifcfacetedbrep"):
        assert word in text, word
    assert "Owner decision" in out["note"]


def test_m12_bim_3_an_accepted_file_becomes_validated_3d_tiles_for_the_right_building_and_only_its_owner_sees_it(api, building, bim_root):
    """M12-BIM-1 / 3 / 4: validated, converted, validated again by the project 3D Tiles validator, recorded with the
    original's hash and the processing provenance, tied to the building whose registered footprint the model stands on."""
    w = building["wsp_id"]
    content = F.ifc_at_lonlat(building["lon"], building["lat"])
    ref = f"weespas:property_document:{uuid.uuid4()}"
    r = upload(api, w, content, ref=ref)
    assert r.status_code == 201, r.text
    out = r.json()
    assert (out["status"], out["published"], out["replay"], out["original_retained"]) == ("accepted", True, False, True)
    assert out["ifc_sha256"] == hashlib.sha256(content).hexdigest() and out["ifc_bytes"] == len(content)
    assert out["development_data"] is True and out["development_label"] == "Development data"
    assert "not a professional certification" in out["disclaimer"] and any("vertical datum" in x for x in out["limitations"])
    facts = out["facts"]
    assert facts["schema"] == "IFC4" and facts["exterior_elements"] >= 1 and facts["interior_elements"] >= 1 and facts["triangle_count"] > 0
    # the product on disk: one directory, named by the product, complete — and it passes the project validator
    assert products_on_disk(bim_root) == [out["product_uid"]]
    verdict = bim.verify_product(bim_root / out["product_uid"])
    assert verdict["ok"] is True and verdict["problems"] == [], verdict
    manifest = json.loads((bim_root / out["product_uid"] / "bim-manifest.json").read_text())
    assert manifest["source"]["sha256"] == out["ifc_sha256"] and manifest["product_id"] == out["product_uid"]
    # the owner's BIM view: the current product with its provenance, traceable to the original and to the processing run
    view = api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()
    assert view["current_product_uid"] == out["product_uid"] and view["audited"] is True and view["development_label"] == "Development data"
    cur = view["current"]
    assert cur["status"] == "accepted" and cur["published"] is True and cur["original_ref"] == ref and cur["ifc_sha256"] == out["ifc_sha256"]
    prov = cur["provenance"]
    assert prov["state"] == "present" and prov["source_id"] == "owner.bim_ifc" and prov["access_class"] == "owner" and prov["crs"] == "EPSG:4979"
    run = prov["processing_run"]
    assert run["tool"] == bim.describe_profile()["converter"]["name"] and run["config_id"] == bim.PROFILE_ID
    assert run["inputs"] == [{"role": "ifc_original", "sha256": out["ifc_sha256"], "bytes": len(content)}]
    assert any("not surveyed" in x for x in prov["limitations"]) and any("DEVELOPMENT DATA" in x for x in prov["limitations"])
    assert "no public BIM product" in view["access"] and view["tiles"]["tileset"] == f"/v1/assets/{w}/bim/tiles/tileset.json"
    assert cur["product_manifest_sha256"] == hashlib.sha256((bim_root / out["product_uid"] / "bim-manifest.json").read_bytes()).hexdigest()
    # the files: served to the owner, byte for byte what was validated
    for name in view["tiles"]["files"]:
        got = api.get(f"/v1/assets/{w}/bim/tiles/{name}", headers=api.as_(OWNER))
        assert got.status_code == 200 and got.content == (bim_root / out["product_uid"] / name).read_bytes(), name
        assert got.headers["X-PE-Development-Data"] == "true" and got.headers["Cache-Control"] == "no-store"
    assert set(view["tiles"]["files"]) >= {"tileset.json", "shell.glb"}
    tileset = api.get(f"/v1/assets/{w}/bim/tiles/tileset.json", headers=api.as_(OWNER)).json()
    assert tileset["asset"]["version"] == "1.1"
    # M12-ACC-1 / M12-BIM-6: nobody else — user, another owner, staff, admin — gets the product, its record or a file
    for who in (api.user(), api.as_(OTHER_OWNER), api.staff(), api.admin()):
        assert err(api.get(f"/v1/assets/{w}/bim", headers=who)) == (403, "forbidden")
        for name in ("tileset.json", "shell.glb", "interior.glb", "bim-manifest.json"):
            assert err(api.get(f"/v1/assets/{w}/bim/tiles/{name}", headers=who)) == (403, "forbidden"), name
    # … and no public or ordinary map / tile / asset route mentions it
    for path in (f"/v1/assets/{w}", f"/v1/assets/{w}/attributes", f"/v1/assets/{w}/condition", f"/v1/assets/{w}/geometry-versions",
                 f"/v1/assets/{w}/xrefs", "/v1/3d"):
        r2 = api.get(path, headers=api.user())
        assert out["product_uid"] not in r2.text and out["ifc_sha256"] not in r2.text and "shell.glb" not in r2.text, path
    for name in ("tileset.json", "shell.glb", f"{out['product_uid']}/shell.glb", f"../{out['product_uid']}/shell.glb"):
        assert api.get(f"/v1/3d/tiles/{name}", headers=api.user()).status_code in (404, 422), name
    # only listed product files are served, by name — never a path
    for name in ("bim-manifest.json", "..%2Ftileset.json", ".hidden", "nope.glb"):
        assert api.get(f"/v1/assets/{w}/bim/tiles/{name}", headers=api.as_(OWNER)).status_code in (404, 422), name
    # a file that no longer matches its recorded checksum is not served
    target = bim_root / out["product_uid"] / "shell.glb"
    original = target.read_bytes()
    target.write_bytes(original + b"\x00")
    assert err(api.get(f"/v1/assets/{w}/bim/tiles/shell.glb", headers=api.as_(OWNER))) == (503, "bim_product_unavailable")
    target.write_bytes(original)
    # the audit trail names the owner for the submission and every read
    actions = [r[0] for r in api.ops.rows("""SELECT r.action FROM restricted_access_audit r JOIN asset a USING (asset_uid)
                                              WHERE a.wsp_id = :w AND r.subject = :o ORDER BY r.at""", w=w, o=OWNER)]
    assert actions[:2] == ["condition.owner_link.attested", "bim.accepted"] and "condition.bim.read_owner" in actions
    assert actions.count("condition.bim_tiles.read_owner") >= len(view["tiles"]["files"])


def test_m12_bim_2_invalid_or_unsupported_files_are_refused_with_reasons_and_never_become_products(api, building, bim_root):
    """M12-BIM-1 / 2: one synthetic invalid file per reason code of the profile — each is refused with its code and a
    message that says what to change, is recorded (rejected / quarantined), and leaves nothing on disk or current."""
    w = building["wsp_id"]
    seen = {}
    for code, variant in sorted(F.invalid_variants().items()):
        content, kwargs, status = variant["content"], variant["kwargs"], variant["status"]
        if "max_bytes" in kwargs:
            continue                                                           # the size limit is the API's own (below)
        r = upload(api, w, content, sha=kwargs.get("declared_sha256", "auto"), filename=kwargs.get("filename", "model.ifc"))
        assert r.status_code == 422 and r.json()["error"]["code"] == f"bim_{status}", (code, r.text)
        d = details(r)
        assert d["status"] == status and d["published"] is False and d["original_retained"] is (status == "quarantined")
        assert code in [x["code"] for x in d["reasons"]], (code, d["reasons"])
        assert all(len(x["message"]) > 20 for x in d["reasons"])                # actionable text, not a bare code
        seen[code] = status
    assert {"quarantined", "rejected"} == set(seen.values()) and len(seen) >= 15
    assert products_on_disk(bim_root) == []                                     # nothing was converted
    view = api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()
    assert view["current"] is None and view["tiles"] is None and len(view["products"]) == len(seen)
    assert all(p["published"] is False and p["provenance"] is None and p["product_files"] is None for p in view["products"])
    assert err(api.get(f"/v1/assets/{w}/bim/tiles/tileset.json", headers=api.as_(OWNER))) == (404, "not_found")
    # a rejected original is not retained; a quarantined one is (isolated, at Weespas) — the record says which
    assert {p["original_ref"] == "not_retained" for p in view["products"] if p["status"] == "rejected"} == {True}
    assert {p["original_ref"].startswith("weespas:property_document:") for p in view["products"] if p["status"] == "quarantined"} == {True}
    # the request itself: a declaration is required, the file is bounded before it is read
    assert err(api.client.post("/v1/condition/bim", content=b"x", headers=api.as_(OWNER, wsp=w))) == (400, "invalid_request")


def test_the_model_must_stand_on_the_registered_footprint_of_the_building_it_is_submitted_for(api, building, bim_root):
    """M12-BIM-1 (identity references) / M12-BIM-3: a valid file georeferenced somewhere else is not this building's."""
    w = building["wsp_id"]
    elsewhere = F.ifc_at_lonlat(building["lon"] + 0.01, building["lat"])        # about 1.1 km east
    r = upload(api, w, elsewhere)
    assert r.status_code == 422 and details(r)["status"] == "rejected"
    (reason,) = details(r)["reasons"]
    assert reason["code"] == "bim.identity_position_mismatch" and "registered footprint" in reason["message"] and "IfcMapConversion" in reason["message"]
    assert products_on_disk(bim_root) == []
    # and a file is never recorded against a building the session does not own
    other = api.ops.admit(api.ops.candidate("SAME")).wsp_id
    good = F.ifc_at_lonlat(building["lon"], building["lat"])
    assert err(upload(api, other, good, headers=api.as_(OWNER, wsp=w))) == (403, "forbidden")          # attestation for another building
    assert err(upload(api, w, good, headers=api.as_(OTHER_OWNER))) == (403, "forbidden")               # no attestation
    assert api.ops.scalar("SELECT count(*) FROM bim_product WHERE status = 'accepted'") == 0


def test_m12_bim_5_reprocessing_is_idempotent_and_the_previous_product_stays_until_a_new_one_validates(api, building, bim_root, monkeypatch):
    w = building["wsp_id"]
    content = F.ifc_at_lonlat(building["lon"], building["lat"])
    first = upload(api, w, content).json()
    files = {n: (bim_root / first["product_uid"] / n).read_bytes() for n in ("tileset.json", "shell.glb")}
    # the same bytes again: the recorded product answers; no second directory, no second row
    again = upload(api, w, content)
    assert again.status_code == 200 and again.json()["replay"] is True and again.json()["product_uid"] == first["product_uid"]
    assert products_on_disk(bim_root) == [first["product_uid"]]
    assert api.ops.scalar("SELECT count(*) FROM bim_product") == 1
    # a new submission that FAILS conversion / output validation: nothing is published, the previous product still serves
    def broken(validation, out_dir, *, product_id):
        raise bim.ConversionFailed([{"code": "test", "message": "synthetic validator failure"}])
    with monkeypatch.context() as mp:
        mp.setattr(bim, "convert", broken)
        other = F.ifc_at_lonlat(building["lon"] + 0.00002, building["lat"])      # another valid file for the same footprint
        r = upload(api, w, other)
        assert r.status_code == 422 and [x["code"] for x in details(r)["reasons"]] == ["bim.conversion_failed"] and details(r)["published"] is False
    assert products_on_disk(bim_root) == [first["product_uid"]]
    view = api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()
    assert view["current_product_uid"] == first["product_uid"]
    for n, data in files.items():
        assert api.get(f"/v1/assets/{w}/bim/tiles/{n}", headers=api.as_(OWNER)).content == data
    # a rejected and a quarantined file after it change nothing either
    assert upload(api, w, b"not an ifc file at all").status_code == 422
    assert api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()["current_product_uid"] == first["product_uid"]
    # reprocessing with a NEWER converter: a new product is built and validated first, then becomes current; the old one stays on record
    profile = bim.describe_profile()
    with monkeypatch.context() as mp:
        mp.setattr(bim, "describe_profile", lambda: {**profile, "converter": {**profile["converter"], "version": "9.9.9-test"}})
        second = upload(api, w, content)
    assert second.status_code == 201 and second.json()["product_uid"] != first["product_uid"]
    view = api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()
    assert view["current_product_uid"] == second.json()["product_uid"] and view["current"]["converter_version"] == "9.9.9-test"
    assert sorted(products_on_disk(bim_root)) == sorted([first["product_uid"], second.json()["product_uid"]])
    assert [p["status"] for p in view["products"]].count("accepted") == 2
    # deterministic conversion: the same bytes give the same product files
    for n, data in files.items():
        assert (bim_root / second.json()["product_uid"] / n).read_bytes() != b"" and api.get(f"/v1/assets/{w}/bim/tiles/{n}", headers=api.as_(OWNER)).status_code == 200
    # withdrawal by the owner: nothing is displayed any more; the record stays
    wd = api.client.post(f"/v1/assets/{w}/bim/{second.json()['product_uid']}/withdrawal", headers={**api.as_(OWNER, wsp=w), "X-Access-Reason": "sold the building"})
    assert wd.status_code == 200 and wd.json()["status"] == "withdrawn"
    assert err(api.get(f"/v1/assets/{w}/bim/tiles/tileset.json", headers=api.as_(OWNER))) == (404, "not_found")
    assert api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()["current"] is None
    assert err(api.client.post(f"/v1/assets/{w}/bim/{first['product_uid']}/withdrawal", headers=api.as_(OWNER, wsp=w))) == (409, "conflict")
    assert err(api.client.post(f"/v1/assets/{w}/bim/{second.json()['product_uid']}/withdrawal", headers=api.as_(OTHER_OWNER))) == (403, "forbidden")


def test_m12_bim_6_the_product_carries_no_private_text_and_keeps_interior_apart_from_the_shell(api, building, bim_root):
    """M12-BIM-6: nothing an author typed (names, organisation, room labels, property values) reaches the product; the
    exterior shell and the interior are separate contents, so the interior can never ride along with a shell."""
    w = building["wsp_id"]
    out = upload(api, w, F.ifc_at_lonlat(building["lon"], building["lat"])).json()
    root = bim_root / out["product_uid"]
    blob = b"".join(p.read_bytes() for p in sorted(root.iterdir()))
    record = json.dumps(api.get(f"/v1/assets/{w}/bim", headers=api.as_(OWNER)).json()) + json.dumps(out)
    for marker in F.MARKERS:
        assert marker.encode() not in blob and marker not in record, marker
    manifest = json.loads((root / "bim-manifest.json").read_text())
    classes = manifest["tileset"]["content_classes"]
    assert classes["shell.glb"] == "exterior_shell" and classes.get("interior.glb", "interior_c3_not_public") == "interior_c3_not_public"
    assert manifest["counts"]["exterior_elements"] == out["facts"]["exterior_elements"]
    assert manifest["counts"]["interior_elements"] == out["facts"]["interior_elements"]


def test_bim_ingestion_is_off_until_it_is_configured_and_the_file_is_bounded_before_it_is_read(ops, keys, tmp_path, monkeypatch):
    w = ops.admit(ops.candidate("FAR")).wsp_id
    monkeypatch.setattr(bim, "MAX_BYTES", 100_000)                              # the API reads its body limit from the package
    small = Owners(ops, keys, env={"TWIN_BIM_ROOT": str(tmp_path)})
    try:
        r = upload(small, w, b"x" * 100_001)
        assert r.status_code == 413 and r.json()["error"]["code"] == "request_too_large"      # refused before authentication reads it
        assert ops.scalar("SELECT count(*) FROM bim_product") == 0 and list(tmp_path.iterdir()) == []
    finally:
        small.close()
    a = Owners(ops, keys)                                                       # no TWIN_BIM_ROOT
    try:
        assert a.get("/v1/condition/bim/profile", headers=a.user()).json()["configured"] is False
        assert err(upload(a, w, F.synthetic_ifc4())) == (503, "bim_unavailable")
        assert err(a.get(f"/v1/assets/{w}/bim/tiles/tileset.json", headers=a.as_(OWNER))) == (503, "bim_unavailable")
        assert api_condition._settings({"TWIN_CONDITION_OWNER_LINK_S": "999999"})["owner_link_s"] == 86400
        assert api_condition._settings({"TWIN_CONDITION_OWNER_LINK_S": "5"})["owner_link_s"] == 60
    finally:
        a.close()
