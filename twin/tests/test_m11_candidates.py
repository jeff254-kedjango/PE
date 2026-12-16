"""M11 — the candidate-geometry input over a complete M6 tile output (twin/urban/candidates.py).

The output under test is built by the REAL M6 builder from the ARTIFICIAL M4 fixture run (tests/inventory_fixture.py
through the real M4 pipeline) with artificial elevation grids and a synthetic geoid — every footprint, height and
elevation is a TEST-ONLY fixture; none describes a real building. What is shown: the tile reader agrees with the
manifest (counts per tile, per county, height kinds), recovers the footprints the M4 run holds (within the stated
float32 / 5 mm drawing operations), selects tiles through the hierarchy without missing a building, keeps the
candidate_id as identity, reads source-reported vs nominal heights, and refuses a file that differs from the manifest.
No database."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import shutil

import pyarrow.parquet as pq
import pytest

from PE.twin.inventory import pipeline
from PE.twin.inventory.config import RunConfig
from PE.twin.tiles3d import builder, wkb
from PE.twin.urban import analysis as A
from PE.twin.urban import candidates as K
from PE.twin.urban import contract as C
from PE.twin.urban import geometry as G

from . import inventory_fixture as F
from . import tiles3d_support as TS

N = "nairobi"
Y = 1550                                                     # a band inside the fixture county, away from its other cases
AT = dt.datetime(2026, 12, 16, 9, 0, tzinfo=dt.timezone.utc)


def m11_extra() -> dict:
    """TEST-ONLY OSM records: a building with a plain source height, a neighbour without one, a second height."""
    def osm(add_way, new_node, ways, rels):
        add_way(9101, F.rect(N, 0, Y, 10, 10), {"building": "yes", "height": "20"})
        add_way(9102, F.rect(N, 30, Y, 10, 10), {"building": "yes"})
        add_way(9103, F.rect(N, 0, Y + 30, 12, 8), {"building": "yes", "height": "9"})
    return {"osm": osm}


def build_m6_fixture(base) -> dict:
    """ARTIFICIAL M4 fixture run → real M6 build (tiny tiles, so the tree has depth and external subtrees)."""
    info = F.build_raw(base / "raw", m11_extra())
    run_dir = pipeline.Run(RunConfig(raw_root=base / "raw", out_root=base / "m4", crosscheck_boundary=info["crosscheck"],
                                     memory_limit="1GB", threads=2)).execute()
    grids = TS.write_grids(base / "elevation")
    geoid = TS.write_geoid(base / "geoid")
    out = base / "tiles"
    builder.build(run_dir, out, grids, workers=1, max_per_tile=6, parent_keep=3, subtree_max_tiles=3,
                  geoid_dir=geoid, log=lambda *_: None)
    return {"run": run_dir, "tiles": out, "grids": grids, "geoid": geoid,
            "terrain": TS.write_terrain(base / "terrain", geoid_dir=geoid)}


@pytest.fixture(scope="module")
def m6(tmp_path_factory):
    return build_m6_fixture(tmp_path_factory.mktemp("m11-m6"))


def _cid(run_dir, way: str) -> str:
    import duckdb
    con = duckdb.connect()
    try:
        rows = con.execute(f"""SELECT m.candidate_id FROM read_parquet('{run_dir}/inventory/candidate_members/*.parquet') m
                               JOIN read_parquet('{run_dir}/inventory/source_footprints/source=osm/*.parquet') f
                                 USING (footprint_id) WHERE f.source_native_id = '{way}'""").fetchall()
    finally:
        con.close()
    assert len(rows) == 1, (way, rows)
    return rows[0][0]


def _m4_geometry(run_dir) -> dict:
    out = {}
    for county in F.COUNTY_BOX:
        p = run_dir / f"inventory/building_candidates/county={county}.parquet"
        if p.is_file():
            for r in pq.read_table(p, columns=["candidate_id", "geometry"]).to_pylist():
                out[r["candidate_id"]] = wkb.polygons(r["geometry"])
    return out


# ---- the reader against the manifest -------------------------------------------------------------------------------
def test_reader_counts_equal_the_manifest_per_tile_per_county_and_height_kind(m6):
    src = K.CandidateTiles(m6["tiles"])
    assert src.synthetic is True                                     # ARTIFICIAL grids: labelled test-only
    seen_tiles = []
    census = src.census(on_tile=lambda c, u, t, m: seen_tiles.append((c, u, t.count)))
    man = TS.manifest(m6["tiles"])
    leaves = {(c, t["uri"]): t["features"] for c, cm in man["counties"].items() for t in cm["tiles"] if t["leaf"]}
    assert {(c, u): n for c, u, n in seen_tiles} == leaves             # every leaf read once, count = manifest's
    assert census["candidates"] == man["totals"]["buildings"] == census["distinct_building_refs_all"]
    assert census["leaf_tiles"] == man["totals"]["leaf_tiles"]
    for county, c in census["counties"].items():
        assert c["equals_manifest"], (county, c)
    hk = census["height_kind"]
    assert hk[K.HEIGHT_SOURCE_REPORTED] >= 2 and sum(hk.values()) == census["candidates"]
    assert census["counties"][N]["source_height_m_stats"]["max"] == 20.0
    inv = src.inventory()
    assert inv[N]["county_code"] == "KE-30" and inv[N]["candidates"] == man["counties"][N]["buildings"]


def test_footprints_recovered_from_the_mesh_match_the_m4_candidate_geometry(m6):
    src = K.CandidateTiles(m6["tiles"])
    m4 = _m4_geometry(m6["run"])
    got = {}
    for county, uri, abs_m in src.leaf_tiles(None):
        t = src.read_tile(county, uri)
        fps = K.footprints(t, abs_m)
        assert set(fps) == set(range(t.count)), uri                        # every building of the tile has a footprint
        for k, polys in fps.items():
            got[t.table["candidate_id"][k]] = polys
    assert len(got) == TS.manifest(m6["tiles"])["totals"]["buildings"]
    assert set(got) <= set(m4)
    for cid, polys in got.items():
        want = m4[cid]
        frame = G.LocalFrame(*want[0][0][0][:2])
        assert len(polys) == len(want), cid
        def west(p):
            return min(float(v[0]) for v in p[0])
        for gp, wp in zip(sorted(polys, key=west), sorted(want, key=west)):
            assert len(gp) == len(wp), cid                                  # holes preserved
            g_xy, w_xy = frame.polygon_xy(gp), frame.polygon_xy([[tuple(v[:2]) for v in r] for r in wp])
            assert G.polygon_area(g_xy) == pytest.approx(G.polygon_area(w_xy), rel=2e-3, abs=0.05), cid
            for ring in g_xy:                                               # every drawn vertex is an M4 vertex (≤ 1 cm)
                for v in ring:
                    assert min(((v[0] - x) ** 2 + (v[1] - y) ** 2) ** 0.5 for r in w_xy for x, y in r) < 0.01, cid


def test_bbox_selection_follows_the_hierarchy_and_misses_no_building(m6):
    src = K.CandidateTiles(m6["tiles"])
    tall = _cid(m6["run"], "way/9101")
    lon0, lat0 = F.ORIGIN[N]
    bbox = (lon0 - 1 / F.M_PER_DEG_LON, lat0 + (Y - 1) / F.M_PER_DEG_LAT, lon0 + 12 / F.M_PER_DEG_LON,
            lat0 + (Y + 12) / F.M_PER_DEG_LAT)
    chosen = src.leaf_tiles(bbox)
    every = src.leaf_tiles(None)
    assert 0 < len(chosen) < len(every)
    recs, stats = src.buildings_in_bbox(bbox)
    assert tall in {r["id"] for r in recs} and stats["leaf_tiles_read"] == len(chosen)
    # brute force over EVERY leaf: the same set of buildings meets the bbox
    brute = set()
    for county, uri, abs_m in every:
        t = src.read_tile(county, uri)
        for k, polys in K.footprints(t, abs_m).items():
            if any(G.ring_intersects_rect(p[0], bbox) for p in polys):
                brute.add(t.table["candidate_id"][k])
    assert brute == {r["id"] for r in recs}
    with pytest.raises(K.TooMany):
        src.buildings_in_bbox(F.COUNTY_BOX[N], limit=1)                     # refused, never truncated
    near, _ = src.buildings_near(*G.LocalFrame(lon0, lat0).to_lonlat(5, Y + 5), 3.0)
    assert [r["id"] for r in near] == [tall]                                # the point lies inside it


def test_candidate_identity_and_heights_are_read_as_what_they_are(m6):
    src = K.CandidateTiles(m6["tiles"])
    tall, plain, second = (_cid(m6["run"], f"way/{w}") for w in (9101, 9102, 9103))
    recs = {r["id"]: r for r in src.buildings_in_bbox(F.COUNTY_BOX[N], limit=None)[0]}
    t = recs[tall]
    assert t["id_kind"] == "candidate_id" and t["building_ref"] == tall and not t["id"].startswith("wsp:")
    assert t["identity"]["admitted"] is False and t["identity"]["synthetic"] is True
    assert t["height"]["value_m"] == 20.0 and t["height"]["sigma_m"] is None
    assert t["height"]["height_kind"] == "source_reported" and "unverified" in t["height"]["source"]
    assert recs[second]["height"]["value_m"] == 9.0
    p = recs[plain]
    assert p["height"] is None and p["height_kind_in_tile"] == K.HEIGHT_NOMINAL and "never used" in p["height_note"]
    assert t["surface"]["surface_kind"] == "dsm_not_dtm" and t["surface"]["used_as_ground"] is False
    assert t["surface"]["dsm_elevation_m"] > 1000                          # the artificial plane (≈ 1500 m)
    prov = src.provenance()
    assert prov["tileset_manifest_sha256"] == hashlib.sha256((m6["tiles"] / "tileset-manifest.json").read_bytes()).hexdigest()
    assert prov["build_report"]["matches_manifest"] and prov["m4_execution_id"] and "D-4" in prov["d4_note"]
    assert prov["evidence_class"] == "artificial_test_fixture"


def test_products_over_candidates_are_per_building_and_never_globally_blocked(m6):
    src = K.CandidateTiles(m6["tiles"])
    tall, plain = _cid(m6["run"], "way/9101"), _cid(m6["run"], "way/9102")
    lon0, lat0 = F.ORIGIN[N]
    bbox = (lon0 - 5 / F.M_PER_DEG_LON, lat0 + (Y - 5) / F.M_PER_DEG_LAT, lon0 + 45 / F.M_PER_DEG_LON,
            lat0 + (Y + 45) / F.M_PER_DEG_LAT)
    recs, _ = src.buildings_in_bbox(bbox)
    sh = A.shadows(recs, AT)
    by = {f["id"]: f for f in sh["features"]}
    assert by[tall]["shadow_length_m"] > 0 and by[tall]["quality_by_input"]["height"] == C.INDICATIVE
    assert by[tall]["quality"] == C.NOT_VERIFIED and C.SYNTHETIC_REASON in by[tall]["quality_reasons"]
    assert by[plain]["quality"] == C.DATA_BLOCKED and by[plain]["shadow_parts"] is None
    assert by[plain]["quality_by_input"]["height"] == C.DATA_BLOCKED and by[plain]["id_kind"] == "candidate_id"
    assert sh["quality"] == C.NOT_VERIFIED and not sh["value_withheld"]
    sep = A.separation(recs, max_distance_m=25)
    pair = next(p for p in sep["pairs"] if {p["a"], p["b"]} == {tall, plain})
    assert pair["quality"] == C.NOT_VERIFIED and pair["resolution_m"] == 1.0 and pair["distance_m"] == pytest.approx(20, abs=1)
    assert pair["quality_by_input"] == {"identity": C.NOT_VERIFIED, "positional": C.INDICATIVE}


def test_a_real_data_candidate_is_labelled_not_admitted_never_discarded(m6):
    """The labelling path of a non-synthetic output, exercised on the fixture by STATING synthetic=False (a test of
    the label logic only — the data stay test-only)."""
    src = K.CandidateTiles(m6["tiles"], synthetic=False)
    tall = _cid(m6["run"], "way/9101")
    recs = {r["id"]: r for r in src.buildings_in_bbox(F.COUNTY_BOX[N])[0]}
    f = A.shadows([recs[tall]], AT)["features"][0]
    assert f["quality"] == C.NOT_VERIFIED and C.NOT_ADMITTED_REASON in f["quality_reasons"]
    assert f["quality_by_input"] == {"identity": C.NOT_VERIFIED, "height": C.INDICATIVE, "terrain": C.INDICATIVE,
                                     "solar": C.VERIFIED}


def test_a_file_that_differs_from_the_manifest_is_refused(m6, tmp_path):
    out = shutil.copytree(m6["tiles"], tmp_path / "copy")
    man = TS.manifest(out)
    county, rec = next((c, t) for c, cm in sorted(man["counties"].items()) for t in cm["tiles"] if t["leaf"])
    p = out / county / rec["uri"]
    data = bytearray(p.read_bytes())
    data[-5] ^= 0xFF
    p.write_bytes(bytes(data))
    src = K.CandidateTiles(out)
    with pytest.raises(K.SourceError, match="differs from its manifest"):
        src.read_tile(county, rec["uri"])
    # a manifest that the build report does not name is refused at open
    mp = out / "tileset-manifest.json"
    doc = json.loads(mp.read_text())
    doc["totals"]["buildings"] += 1
    mp.write_text(json.dumps(doc))
    with pytest.raises(K.SourceError, match="build-report.json names another manifest"):
        K.CandidateTiles(out)
