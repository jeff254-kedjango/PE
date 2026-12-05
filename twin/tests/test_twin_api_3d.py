"""M6 — delivery of the 3D content by the twin API (twin/api/tiles3d.py) and the identity round trip:
a building picked in a tile resolves through the EXISTING lookup by permanent identity, and a candidate never does.
Tiles are built from the artificial WS1 run; grids and terrain are artificial."""
from __future__ import annotations

import hashlib
import json
import random

import pytest

from PE.twin.api import config as api_config
from PE.twin.api import tiles3d as api_tiles
from PE.twin.db import ConfigurationError
from PE.twin.tiles3d import builder, glb, identity, validate

from . import tiles3d_support as S
from .api_support import Api, api, keys, mint  # noqa: F401
from .operations_support import ops, ws1_runs, ws1_template  # noqa: F401
from .test_identity_registry_ops import register
from .test_twin_api import err


@pytest.fixture(scope="module")
def content(ws1_runs, tmp_path_factory):  # noqa: F811
    base = tmp_path_factory.mktemp("m6-api")
    grids = S.write_grids(base / "elevation")
    geoid_dir = S.write_geoid(base / "geoid")
    out = base / "tiles"
    # tiny tiles and tiny subtree files: the fixture has tens of buildings; the tree must have depth and be cut into
    # external subtree tilesets, as a real county's is (format /3)
    builder.build(ws1_runs["a"], out, grids, workers=1, max_per_tile=6, parent_keep=3, subtree_max_tiles=3,
                  geoid_dir=geoid_dir, log=lambda *_: None)
    return {"base": base, "grids": grids, "geoid": geoid_dir, "tiles": out,
            "terrain": S.write_terrain(base / "terrain", geoid_dir=geoid_dir),
            "manifest": S.manifest(out)}


@pytest.fixture
def api3d(ops, keys, content):  # noqa: F811
    a = Api(ops, keys, env={"TWIN_TILES3D_ROOT": str(content["tiles"]), "TWIN_TERRAIN_ROOT": str(content["terrain"])})
    yield a
    a.close()


def _a_tile(content):
    county, cm = next((c, m) for c, m in sorted(content["manifest"]["counties"].items()) if m["tiles"])
    return county, cm["tiles"][0]


def test_3d_content_needs_a_weespas_session(api3d, content):
    county, rec = _a_tile(content)
    for path in ("/v1/3d", "/v1/3d/tiles/tileset.json", f"/v1/3d/tiles/{county}/tileset.json",
                 f"/v1/3d/tiles/{county}/{rec['uri']}", "/v1/3d/terrain/15/19733/16500.png"):
        r = api3d.client.get(path)
        assert err(r) == (401, "unauthenticated") and r.headers["WWW-Authenticate"] == "Bearer", path
    wrong_scope = {"Authorization": "Bearer " + mint(api3d.keys, scope="something_else")}
    assert api3d.client.get("/v1/3d/tiles/tileset.json", headers=wrong_scope).status_code in (401, 403)


def test_any_signed_in_user_reads_the_scene_description_tilesets_and_tiles(api3d, content):
    county, rec = _a_tile(content)
    user = api3d.user()                                                            # not a reviewer
    info = api3d.client.get("/v1/3d", headers=user).json()
    b, t = info["buildings"], info["terrain"]
    assert b["available"] and b["tileset"] == "/v1/3d/tiles/tileset.json" and b["identity_scope"] == "none"
    assert b["buildings"] == content["manifest"]["totals"]["buildings"] and b["counties"][county]["tiles"] >= 1
    assert b["distribution"].startswith("internal_engineering_only") and b["height"]["nominal_height_m"] == 3.0
    assert t["available"] and t["encoding"] == "terrarium" and t["tile_size"] == 256 and "not bare earth" in t["surface"]
    assert "height unknown" in info["note"] and "not bare earth" in info["note"]
    r = api3d.client.get("/v1/3d/tiles/tileset.json", headers=user)
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert r.json()["asset"]["version"] == "1.1"
    assert hashlib.sha256(r.content).hexdigest() == content["manifest"]["tileset_sha256"]
    r = api3d.client.get(f"/v1/3d/tiles/{county}/tileset.json", headers=user)
    assert r.status_code == 200 and r.json()["root"]["refine"] == "REPLACE"
    r = api3d.client.get(f"/v1/3d/tiles/{county}/{rec['uri']}", headers=user)
    assert r.status_code == 200 and r.headers["content-type"] == "model/gltf-binary"
    assert hashlib.sha256(r.content).hexdigest() == rec["sha256"] and glb.decode(r.content).count == rec["features"]
    # (the test client accepts gzip: a tile large enough is sent compressed, with the weak form of the same ETag)
    assert r.headers["cache-control"] == "no-store" and r.headers["etag"] in (f'"{rec["sha256"]}"', f'W/"{rec["sha256"]}"')
    assert r.headers["x-content-type-options"] == "nosniff"
    again = api3d.client.get(f"/v1/3d/tiles/{county}/{rec['uri']}", headers={**user, "If-None-Match": r.headers["etag"]})
    assert again.status_code == 304 and again.content == b""


def test_subtree_tilesets_are_served_beside_the_county_tileset_and_nothing_else_with_that_shape(api3d, content):
    """Format /3: a county's tree is cut into external tilesets `<county>/subtree-<path>.json`; each is served as the
    manifest records it, to a signed-in user only, and an address of that shape that the manifest does not list is
    not found (the file system is never consulted for a name the manifest does not hold)."""
    user = api3d.user()
    listed = [(c, t) for c, cm in sorted(content["manifest"]["counties"].items()) for t in cm.get("tilesets", [])]
    assert listed, "the fixture output must be cut into subtree tilesets"
    for county, rec in listed:
        url = f"/v1/3d/tiles/{county}/{rec['uri']}"
        r = api3d.client.get(url, headers=user)
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/json"), url
        assert hashlib.sha256(r.content).hexdigest() == rec["sha256"] and r.headers["cache-control"] == "no-store"
        doc = r.json()
        assert doc["asset"]["version"] == "1.1" and doc["root"]["refine"] == "REPLACE"
        assert err(api3d.client.get(url)) == (401, "unauthenticated")
        # its tiles are addressed beside the county tileset, and are there
        tile = doc["root"]["content"]["uri"]
        assert tile.startswith("tiles/") and api3d.client.get(f"/v1/3d/tiles/{county}/{tile}", headers=user).status_code == 200
    county = listed[0][0]
    for missing in ("subtree-r3333333.json", "subtree-r.json"):
        r = api3d.client.get(f"/v1/3d/tiles/{county}/{missing}", headers=user)
        assert r.status_code == 404 or f"{missing}" in {t["uri"] for _c, t in listed}, missing
    for bad in ("subtree-r0%2F..%2Ftileset.json", "subtree-r4.json", "subtree-x.json", "SUBTREE-r0.json", "subtree-r0.json.bak",
                "subtrees/subtree-r0.json", "tiles/subtree-r0.json"):
        r = api3d.client.get(f"/v1/3d/tiles/{county}/{bad}", headers=user)
        assert r.status_code in (404, 422), (bad, r.status_code)


def test_tiles_are_compressed_for_a_client_that_accepts_it_and_identical_once_decoded(api3d, content):
    """05 P-07: a tile is ~1 kB per building; over the LC link it has to travel compressed."""
    import gzip as gz
    county, cm = next((c, m) for c, m in sorted(content["manifest"]["counties"].items()) if m["tiles"])
    rec = max(cm["tiles"], key=lambda t: t["bytes"])
    assert rec["bytes"] >= 2048
    url, user = f"/v1/3d/tiles/{county}/{rec['uri']}", api3d.user()
    with api3d.client.stream("GET", url, headers={**user, "Accept-Encoding": "gzip"}) as r:      # the bytes on the wire
        wire = b"".join(r.iter_raw())
        assert r.status_code == 200 and r.headers["content-encoding"] == "gzip" and r.headers["vary"] == "Accept-Encoding"
        assert r.headers["etag"] == f'W/"{rec["sha256"]}"' and r.headers["content-type"] == "model/gltf-binary"
        assert r.headers["cache-control"] == "no-store"
    assert len(wire) < rec["bytes"] and hashlib.sha256(gz.decompress(wire)).hexdigest() == rec["sha256"]
    again = api3d.client.get(url, headers={**user, "Accept-Encoding": "gzip"})                # the cached body
    assert hashlib.sha256(again.content).hexdigest() == rec["sha256"]
    for refuse in ("identity", "gzip;q=0", "br"):                                             # … and plain otherwise
        with api3d.client.stream("GET", url, headers={**user, "Accept-Encoding": refuse}) as r:
            wire = b"".join(r.iter_raw())
            assert "content-encoding" not in r.headers and r.headers["etag"] == f'"{rec["sha256"]}"', refuse
        assert hashlib.sha256(wire).hexdigest() == rec["sha256"]
    not_modified = api3d.client.get(url, headers={**user, "If-None-Match": f'W/"{rec["sha256"]}"'})
    assert not_modified.status_code == 304 and not_modified.content == b""
    # no session, no bytes — compressed or not
    assert err(api3d.client.get(url, headers={"Accept-Encoding": "gzip"})) == (401, "unauthenticated")


def test_a_client_that_asks_for_the_wire_form_gets_fewer_bytes_and_exactly_the_same_tile(api3d, content):
    """05 P-07 (14 §14): the wire form (tiles3d/wire.py) is the same tile rearranged for gzip. It is sent only to a
    client that names it in Accept and accepts gzip; what it decodes to is the file of the manifest, byte for byte."""
    import gzip as gz
    from PE.twin.tiles3d import wire
    county, cm = next((c, m) for c, m in sorted(content["manifest"]["counties"].items()) if m["tiles"])
    rec = max(cm["tiles"], key=lambda t: t["bytes"])
    url, user = f"/v1/3d/tiles/{county}/{rec['uri']}", api3d.user()
    ask = {**user, "Accept-Encoding": "gzip", "Accept": f"{wire.MEDIA_TYPE}, model/gltf-binary;q=0.9"}
    with api3d.client.stream("GET", url, headers=ask) as r:                                   # the bytes on the wire
        sent = b"".join(r.iter_raw())
        assert r.status_code == 200 and r.headers["content-type"] == wire.MEDIA_TYPE
        assert r.headers["content-encoding"] == "gzip" and r.headers["vary"] == "Accept, Accept-Encoding"
        assert r.headers["etag"] == f'W/"{rec["sha256"]}"' and r.headers["cache-control"] == "no-store"
    body = gz.decompress(sent)
    assert len(body) == rec["bytes"] and hashlib.sha256(body).hexdigest() != rec["sha256"]     # rearranged …
    assert hashlib.sha256(wire.decode(body)).hexdigest() == rec["sha256"]                     # … and exactly reversible
    with api3d.client.stream("GET", url, headers={**user, "Accept-Encoding": "gzip"}) as r:
        plain = b"".join(r.iter_raw())
        assert r.headers["content-type"] == "model/gltf-binary" and r.headers["vary"] == "Accept-Encoding"
    assert len(sent) < len(plain)
    assert api3d.client.get(url, headers=ask).content == body                                 # the cached body
    # every tile of the output, not only the largest (those under the compression floor are sent as they are)
    for c, m in sorted(content["manifest"]["counties"].items()):
        for t in m["tiles"]:
            r = api3d.client.get(f"/v1/3d/tiles/{c}/{t['uri']}", headers=ask)
            got = wire.decode(r.content) if r.headers["content-type"] == wire.MEDIA_TYPE else r.content
            assert r.status_code == 200 and hashlib.sha256(got).hexdigest() == t["sha256"], t["uri"]
    # not asked for, refused, or without gzip: the GLB itself, as before
    for headers in ({"Accept": "*/*"}, {"Accept": "model/gltf-binary"}, {"Accept": f"{wire.MEDIA_TYPE};q=0"},
                    {"Accept": f"{wire.MEDIA_TYPE};q=x"}, {"Accept": wire.MEDIA_TYPE, "Accept-Encoding": "identity"}):
        r = api3d.client.get(url, headers={**user, "Accept-Encoding": "gzip", **headers})
        assert r.headers["content-type"] == "model/gltf-binary" and hashlib.sha256(r.content).hexdigest() == rec["sha256"], headers
    # a tileset is never rearranged, and no session still means no bytes
    r = api3d.client.get(f"/v1/3d/tiles/{county}/tileset.json", headers=ask)
    assert r.headers["content-type"].startswith("application/json") and r.json()["asset"]["version"] == "1.1"
    assert err(api3d.client.get(url, headers={"Accept": wire.MEDIA_TYPE, "Accept-Encoding": "gzip"})) == (401, "unauthenticated")
    assert api3d.client.get(url, headers={**ask, "If-None-Match": f'W/"{rec["sha256"]}"'}).status_code == 304


def test_a_file_without_a_wire_form_is_sent_as_it_is(tmp_path):
    cache = api_tiles._Compressed()
    p = tmp_path / "not-a-tile.glb"
    p.write_bytes(b"glTF" + bytes(4096))
    assert cache.get("x", p, wire_form=True) is None and not cache.items
    import gzip as gz
    assert gz.decompress(cache.get("x", p)) == p.read_bytes()


def test_the_scene_description_carries_the_root_tileset(api3d, content):
    """05 P-07 (14 §14): the root tileset travels with the scene description — one round trip less before the first
    tile request. It is the document the tileset URL serves, not a second source of truth."""
    user = api3d.user()
    b = api3d.client.get("/v1/3d", headers=user).json()["buildings"]
    served = api3d.client.get(b["tileset"].replace("/v1/3d", "/v1/3d", 1), headers=user)
    assert b["tileset_document"] == served.json() == json.loads((content["tiles"] / "tileset.json").read_text())
    assert b["tileset_document"]["asset"]["version"] == "1.1"


def test_the_compressed_tile_cache_is_bounded(tmp_path):
    cache = api_tiles._Compressed(budget_bytes=1500)
    files = []
    for k in range(4):
        p = tmp_path / f"{k}.bin"
        p.write_bytes(random.Random(k).randbytes(1000))                             # 1 kB that does not compress
        files.append(p)
    bodies = [cache.get(str(k), p) for k, p in enumerate(files)]
    assert all(len(b) > 900 for b in bodies) and cache.used <= 1500 and len(cache.items) == 1
    assert "0" not in cache.items and "3" in cache.items                           # least recently used went first
    import gzip as gz
    assert gz.decompress(cache.get("0", files[0])) == files[0].read_bytes()         # asked again: compressed again


def test_terrain_tiles_are_served_only_where_they_exist(api3d, content):
    listing = json.loads((content["terrain"] / "terrain-tiles.json").read_text())
    t = listing[0]
    r = api3d.client.get(f"/v1/3d/terrain/{t['z']}/{t['x']}/{t['y']}.png", headers=api3d.user())
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert hashlib.sha256(r.content).hexdigest() == t["sha256"] and r.headers["cache-control"] == "no-store"
    for path in ("/v1/3d/terrain/15/1/1.png", "/v1/3d/terrain/30/1/1.png", "/v1/3d/terrain/2/9/0.png",
                 "/v1/3d/terrain/-1/0/0.png"):
        assert err(api3d.client.get(path, headers=api3d.user())) == (404, "not_found"), path
    assert api3d.client.get("/v1/3d/terrain/a/b/c.png", headers=api3d.user()).status_code == 422


@pytest.mark.parametrize("path", [
    "tileset-manifest.json", "build-report.json", "_work/parameters.json", "_work/nairobi.journal.jsonl",
    "../tileset-manifest.json", "nairobi/../tileset-manifest.json", "nairobi/tiles/../../tileset-manifest.json",
    "%2e%2e/tileset-manifest.json", "nairobi/tiles/%2e%2e/%2e%2e/tileset.json", "/etc/passwd", "nairobi/tiles/",
    "nairobi/tiles/r.glb.bak", "nairobi/tiles/zzz.glb", "nairobi/tiles/r9.glb", "NAIROBI/tileset.json", "nairobi",
    "nairobi/tiles/r%00.glb",
])
def test_only_files_named_in_the_manifest_are_ever_served(api3d, path):
    r = api3d.client.get("/v1/3d/tiles/" + path, headers=api3d.staff())
    assert r.status_code in (404, 422) and "error" in r.json(), (path, r.status_code)
    assert b"builder_version" not in r.content and b"root:" not in r.content


def test_a_listed_tile_that_vanished_from_disk_is_an_error_not_an_empty_answer(ops, keys, content, tmp_path):  # noqa: F811
    out = S.copy_output(content["tiles"], tmp_path / "tiles")
    county, rec = _a_tile(content)
    a = Api(ops, keys, env={"TWIN_TILES3D_ROOT": str(out)})
    try:
        (out / county / rec["uri"]).unlink()
        assert err(a.client.get(f"/v1/3d/tiles/{county}/{rec['uri']}", headers=a.user())) == (503, "content_unavailable")
    finally:
        a.close()


def test_without_configured_roots_the_3d_routes_answer_404(api):  # noqa: F811
    info = api.client.get("/v1/3d", headers=api.user()).json()
    assert info["buildings"] == {"available": False} and info["terrain"] == {"available": False}
    assert err(api.client.get("/v1/3d/tiles/tileset.json", headers=api.user())) == (404, "not_found")
    assert err(api.client.get("/v1/3d/terrain/12/2466/2062.png", headers=api.user())) == (404, "not_found")


def test_configuration_refuses_roots_that_are_not_m6_outputs_and_uncleared_content_in_production(content, keys, tmp_path):
    env = {"TWIN_ENV": "development", "TWIN_JWT_PUBLIC_KEY_PATH": str(keys["public_path"]), "TWIN_JWT_SCOPE": "x"}
    with pytest.raises(ConfigurationError, match="TWIN_TILES3D_ROOT does not name a complete M6 tile output"):
        api_config.load({**env, "TWIN_TILES3D_ROOT": str(tmp_path)})
    with pytest.raises(ConfigurationError, match="TWIN_TERRAIN_ROOT does not name an M6 terrain output"):
        api_config.load({**env, "TWIN_TERRAIN_ROOT": str(tmp_path)})
    assert api_config.load({**env, "TWIN_TILES3D_ROOT": str(content["tiles"])}).tiles3d_root == str(content["tiles"])
    # D-4: the footprints' distribution is not cleared — a production instance does not serve them
    with pytest.raises(ConfigurationError, match="distribution of the source footprints is not cleared"):
        api_tiles._load_tiles(str(content["tiles"]), production=True)
    assert api_tiles._load_tiles(str(content["tiles"]), production=False).info["available"]
    # ... nor an output whose identities are test identities, whatever its distribution says
    out = S.copy_output(content["tiles"], tmp_path / "t")
    m = S.manifest(out)
    m["distribution"] = "cleared (ARTIFICIAL test value)"
    m["identity"]["scope"] = "test"
    (out / "tileset-manifest.json").write_text(json.dumps(m))
    with pytest.raises(ConfigurationError, match="TEST identities"):
        api_tiles._load_tiles(str(out), production=True)


def test_the_scene_description_states_the_elevation_rules_and_the_vertical_reference(api3d, content):
    """M6-E03 at the API: what an unknown surface elevation looks like in the tiles, how many buildings have none,
    and what the heights are measured from."""
    e = api3d.client.get("/v1/3d", headers=api3d.user()).json()["buildings"]["elevation"]
    assert e["no_data"] == -9999.0
    assert e["buildings_without_surface_elevation"] == content["manifest"]["elevation"]["buildings_without_surface_elevation"] == 0
    assert "WGS 84 ellipsoidal" in e["vertical_reference"] and "h = H + N" in e["vertical_reference"]
    assert "EGM2008 orthometric" in e["vertical_reference"]                        # what the source values are


def test_the_scene_description_says_scene_heights_are_ellipsoidal_and_terrain_agrees(api3d, content):
    """14 §13: buildings and terrain are both WGS 84 ellipsoidal, converted with the same EGM2008 model — and the
    scene description says so, with the model's hash."""
    info = api3d.client.get("/v1/3d", headers=api3d.user()).json()
    v, t = info["buildings"]["vertical"], info["terrain"]
    assert v["relation"] == "h = H + N" and v["scene_heights"].startswith("WGS 84 ellipsoidal")
    assert "EGM2008 orthometric" in v["source_heights"] and v["geoid_model"] == "EGM2008"
    assert t["vertical_datum"].startswith("WGS 84 ellipsoidal") and t["geoid_sha256"] == v["geoid_sha256"]


def test_orthometric_terrain_or_terrain_of_another_geoid_model_is_not_served(ops, keys, content, tmp_path):  # noqa: F811
    """Orthometric terrain (pe-m6-terrain/1) under ellipsoidal buildings would put them 12 – 30 m apart; terrain
    converted with another geoid model would not meet the buildings either. Both are refused at start-up."""
    with pytest.raises(ConfigurationError, match="convert it with"):
        api_tiles._load_terrain(str(content["terrain"].with_name(content["terrain"].name + "-orthometric")))
    other_geoid = S.write_geoid(tmp_path / "other", n=lambda lo, la: S.synthetic_n(lo, la) + 0.5)
    other = S.write_terrain(tmp_path / "terrain", geoid_dir=other_geoid)
    with pytest.raises(ConfigurationError, match="different geoid models"):
        Api(ops, keys, env={"TWIN_TILES3D_ROOT": str(content["tiles"]), "TWIN_TERRAIN_ROOT": str(other)})


def test_an_output_of_another_format_version_is_not_served(content, tmp_path):
    """/1 tiles wrote an unknown surface elevation as 0; /2 tiles refine additively and store normals; /1 – /3 use
    orthometric heights as ellipsoidal (12 – 30 m too high): an output of any of them is refused, not read as /4."""
    out = S.copy_output(content["tiles"], tmp_path / "t")
    m = S.manifest(out)
    assert m["format"] == "pe-m6-lod1-tileset/4"
    for old in ("pe-m6-lod1-tileset/3", "pe-m6-lod1-tileset/2", "pe-m6-lod1-tileset/1"):
        m["format"] = old
        (out / "tileset-manifest.json").write_text(json.dumps(m))
        with pytest.raises(ConfigurationError, match="rebuild it with the current builder"):
            api_tiles._load_tiles(str(out), production=False)


def test_the_openapi_contract_documents_the_3d_paths(api3d):
    paths = api3d.client.get("/openapi.json").json()["paths"]
    for path in ("/v1/3d", "/v1/3d/tiles/{path}", "/v1/3d/terrain/{z}/{x}/{y}.png"):
        op = paths[path]["get"]
        assert op["summary"] and op.get("security") and {"401", "403", "404", "422", "503"} <= set(op["responses"]), path


def test_a_picked_building_resolves_through_the_existing_lookup_and_a_candidate_never_does(ops, keys, content, tmp_path):  # noqa: F811
    """The M6 selection flow at the API: tile metadata -> building_ref -> /v1/assets/{wsp_id} (the lookup the 2D
    client already uses). Identities come from the registry of THIS disposable database: scope 'test'."""
    register(ops)
    eng = ops.db.api()
    try:
        with eng.connect() as conn:
            doc, stats = identity.export_from_registry(conn, ops.rid, "test", "disposable test registry")
            conn.rollback()
    finally:
        eng.dispose()
    assert stats["pairs"] == len(doc["entries"]) >= 1 and doc["scope"] == "test"
    map_path = tmp_path / "identity-map.json"
    map_path.write_text(json.dumps(doc))
    out = tmp_path / "tiles"
    builder.build(ops.runs["a"], out, content["grids"], workers=1, identity_map=map_path, geoid_dir=content["geoid"],
                  max_per_tile=6,
                  parent_keep=3, log=lambda *_: None)
    summary, findings = validate.validate(out, deep=True, inventory_run=ops.runs["a"])
    assert findings == [] and summary["wsp_id_rows"] == stats["pairs"] and summary["identity_scope"] == "test"
    a = Api(ops, keys, env={"TWIN_TILES3D_ROOT": str(out)})
    try:
        user = a.user()
        assert a.client.get("/v1/3d", headers=user).json()["buildings"]["identity_scope"] == "test"
        admitted = candidates = 0
        for county, rec, _t in S.all_tiles(out, leaves_only=True):                 # each building once
            t = glb.decode(a.client.get(f"/v1/3d/tiles/{county}/{rec['uri']}", headers=user).content)
            refs = t.refs()                                                        # building_ref where stored, else candidate_id
            for k in range(t.count):
                ref, kind = refs[k], t.table["identity_kind"][k]
                r = a.client.get(f"/v1/assets/{ref}", headers=user)
                if kind == "wsp_id":
                    admitted += 1
                    body = r.json()
                    assert r.status_code == 200 and body["wsp_id"] == ref == t.table["wsp_id"][k]
                    assert body["identity"]["permanent"] is True and body["kind"] == "building"
                else:
                    candidates += 1
                    assert ref == t.table["candidate_id"][k] and ref.startswith("m4cand:")
                    assert err(r) == (422, "invalid_input")                        # a candidate is not an identity
        assert admitted == stats["pairs"] and candidates >= 1
    finally:
        a.close()
