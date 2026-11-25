"""ARTIFICIAL fixtures for the M4 inventory tests: a miniature raw acquisition directory (Google CSV,
Microsoft GeoJSON-lines, an OSM PBF, boundaries, manifest) and reference samples.

Every geometry here is invented to produce a known outcome. Nothing in this module describes a real
building, and nothing it writes may be presented as validation evidence.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import struct
import zlib
from pathlib import Path

M_PER_DEG_LAT = 110_574.0
M_PER_DEG_LON = 111_320.0     # the fixture sits within 5° of the equator; exact metres are not asserted from this

# fixture "counties": small squares placed inside the real tiles' footprints
COUNTY_BOX = {"nairobi": (36.80, -1.30, 36.82, -1.28), "nakuru": (36.57, -0.80, 36.59, -0.78),
              "mombasa": (39.65, -4.06, 39.67, -4.04)}
ISO = {"nairobi": "KE-30", "nakuru": "KE-31", "mombasa": "KE-28"}
PCODE = {"nairobi": "KE047", "nakuru": "KE032", "mombasa": "KE001"}
ORIGIN = {"nairobi": (36.805, -1.295), "nakuru": (36.575, -0.795), "mombasa": (39.655, -4.055)}


def rect(county: str, x: float, y: float, w: float, h: float) -> list[tuple[float, float]]:
    """Closed ring of a w×h metre rectangle whose lower-left corner is (x, y) metres from the county origin."""
    lon0, lat0 = ORIGIN[county]
    pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
    return [(round(lon0 + px / M_PER_DEG_LON, 9), round(lat0 + py / M_PER_DEG_LAT, 9)) for px, py in pts]


def wkt(ring) -> str:
    return "POLYGON((" + ", ".join(f"{x} {y}" for x, y in ring) + "))"


def geojson_poly(ring) -> dict:
    return {"type": "Polygon", "coordinates": [[[x, y] for x, y in ring]]}


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ---- minimal OSM PBF writer ---------------------------------------------------------------------
def _vi(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _zz(n: int) -> int:
    return (n << 1) ^ (n >> 63)


def _f(num: int, data: bytes) -> bytes:
    return _vi(num << 3 | 2) + _vi(len(data)) + data


def _fv(num: int, val: int) -> bytes:
    return _vi(num << 3) + _vi(val)


def _packed(vals, signed=False) -> bytes:
    return b"".join(_vi(_zz(v) if signed else v) for v in vals)


def _delta(vals):
    prev, out = 0, []
    for v in vals:
        out.append(v - prev)
        prev = v
    return out


def _blob(kind: bytes, payload: bytes) -> bytes:
    blob = _fv(2, len(payload)) + _f(3, zlib.compress(payload))
    head = _f(1, kind) + _fv(3, len(blob))
    return struct.pack(">I", len(head)) + head + blob


def write_pbf(path: Path, nodes: dict, ways: list, relations: list, timestamp: int = 1795478400,
              base_url: str = "https://example.invalid/fixture-updates") -> None:
    """nodes {id: (lon, lat)}; ways [(id, tags, [node ids])]; relations [(id, tags, [(way id, role)])]."""
    strings = [b""]

    def sid(s: str) -> int:
        b = s.encode()
        if b not in strings:
            strings.append(b)
        return strings.index(b)

    ids = sorted(nodes)
    dense = _f(1, _packed(_delta(ids), True)) \
        + _f(8, _packed(_delta([round(nodes[i][1] * 1e7) for i in ids]), True)) \
        + _f(9, _packed(_delta([round(nodes[i][0] * 1e7) for i in ids]), True))
    groups = [_f(2, dense)]
    wmsgs = b""
    for wid, tags, refs in ways:
        wmsgs += _f(3, _fv(1, wid) + _f(2, _packed([sid(k) for k in tags])) + _f(3, _packed([sid(v) for v in tags.values()]))
                    + _f(8, _packed(_delta(refs), True)))
    groups.append(wmsgs)
    rmsgs = b""
    for rid, tags, members in relations:
        rmsgs += _f(4, _fv(1, rid) + _f(2, _packed([sid(k) for k in tags])) + _f(3, _packed([sid(v) for v in tags.values()]))
                    + _f(8, _packed([sid(role) for _, role in members])) + _f(9, _packed(_delta([m for m, _ in members]), True))
                    + _f(10, _packed([1 for _ in members])))
    groups.append(rmsgs)
    table = _f(1, b"".join(_f(1, s) for s in strings))
    block = table + b"".join(_f(2, g) for g in groups if g)
    bbox = _fv(1, _zz(int(33e9))) + _fv(2, _zz(int(42e9))) + _fv(3, _zz(int(5e9))) + _fv(4, _zz(int(-5e9)))
    header = _f(1, bbox) + _f(4, b"OsmSchema-V0.6") + _f(4, b"DenseNodes") + _f(16, b"pe-m4-test-fixture") \
        + _fv(32, timestamp) + _f(34, base_url.encode())
    path.write_bytes(_blob(b"OSMHeader", header) + _blob(b"OSMData", block))


# ---- the raw directory --------------------------------------------------------------------------
def build_raw(root: Path) -> dict:
    """Write the fixture acquisition under `root`; returns what the tests need to know about it."""
    for d in ("boundaries", "google/buildings/tile=183", "google/buildings/tile=185", "openstreetmap",
              "microsoft/buildings/quadkey=300110102", "microsoft/buildings/quadkey=300111202"):
        (root / d).mkdir(parents=True, exist_ok=True)

    def box_ring(b):
        w, s, e, n = b
        return [[w, s], [e, s], [e, n], [w, n], [w, s]]
    feats = [{"type": "Feature", "properties": {"shapeName": k.capitalize(), "shapeISO": ISO[k], "shapeID": f"FIXTURE-{k}",
                                                "shapeGroup": "KEN", "shapeType": "ADM1"},
              "geometry": {"type": "Polygon", "coordinates": [box_ring(b)]}} for k, b in COUNTY_BOX.items()]
    feats.append({"type": "Feature", "properties": {"shapeName": "Elsewhere", "shapeISO": "KE-01", "shapeID": "FIXTURE-x",
                                                    "shapeGroup": "KEN", "shapeType": "ADM1"},
                  "geometry": {"type": "Polygon", "coordinates": [box_ring((35.0, 1.0, 35.1, 1.1))]}})
    (root / "boundaries/geoboundaries-kenya-adm1.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": feats}))
    (root / "boundaries/geoboundaries-kenya-adm1-metadata.json").write_text(json.dumps(
        {"boundaryID": "KEN-ADM1-FIXTURE", "boundaryType": "ADM1", "boundaryLicense": "fixture", "buildDate": "fixture"}))
    # cross-check boundary (OCHA COD-AB shaped): Nairobi extends 0.005° further east than the baseline
    xb = dict(COUNTY_BOX)
    xb["nairobi"] = (36.80, -1.30, 36.825, -1.28)
    xcheck = root.parent / (root.name + "-crosscheck.geojson")
    xcheck.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"adm1_name": k.capitalize(), "adm1_pcode": PCODE[k]},
         "geometry": {"type": "Polygon", "coordinates": [box_ring(b)]}} for k, b in xb.items()]}))

    N = "nairobi"
    g = {   # name: (plus code, confidence, ring)
        "GA": ("6GCRPR00+A0AA", 0.92, rect(N, 0, 0, 10, 10)),
        "GB": ("6GCRPR00+SAME", 0.80, rect(N, 100, 0, 20, 10)),
        "GC": ("6GCRPR00+SAME", 0.70, rect(N, 200, 0, 30, 10)),          # same plus code as GB: not a unique id
        "GF": ("6GCRPR00+F0FF", 0.75, rect(N, 500, 0, 10, 10)),
        "GG": ("6GCRPR00+G0GG", 0.85, rect(N, 600, 0, 20, 10)),
        "G_tiny": ("6GCRPR00+T0TT", 0.66, rect(N, 700, 0, 1, 1)),
        "G_xonly": ("6GCRPR00+X0XX", 0.71, [(36.8230, -1.2900), (36.8231, -1.2900), (36.8231, -1.2899), (36.8230, -1.2899),
                                             (36.8230, -1.2900)]),
        "G_near": ("6GCRPR00+N0NN", 0.71, [(36.8300, -1.2900), (36.8301, -1.2900), (36.8301, -1.2899), (36.8300, -1.2899),
                                            (36.8300, -1.2900)]),
        "G_nakuru": ("6GFRPR00+K0KK", 0.9, rect("nakuru", 0, 0, 10, 10)),
    }
    bow = rect(N, 800, 0, 10, 10)
    bowtie = [bow[0], bow[2], bow[1], bow[3], bow[0]]      # self-intersecting ring
    rows_183 = [(n, pc, conf, wkt(r)) for n, (pc, conf, r) in g.items()]
    rows_183.append(("G_bowtie", "6GCRPR00+B0BB", 0.69, wkt(bowtie)))
    rows_183.append(("GA_dup", "6GCRPR00+A0AA", 0.92, wkt(g["GA"][2])))                       # exact duplicate row
    rows_183.append(("G_badwkt", "6GCRPR00+BAD0", 0.70, "POLYGON((36.805 -1.295, 36.806"))    # unparseable
    rows_183.append(("G_line", "6GCRPR00+LINE", 0.70, "LINESTRING(36.805 -1.295, 36.806 -1.294)"))
    rows_183.append(("G_far", "6GCVPR00+FAR0", 0.70, "POLYGON((37.5 -1.0, 37.5001 -1.0, 37.5001 -0.9999, 37.5 -0.9999, 37.5 -1.0))"))

    def write_google(path: Path, rws):
        with gzip.open(path, "wt", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["latitude", "longitude", "area_in_meters", "confidence", "geometry", "full_plus_code"])
            for _, pc, conf, text in rws:
                nums = [float(t) for t in text.replace("POLYGON((", "").replace("LINESTRING(", "").replace(")", "")
                        .replace(",", " ").split()[:2]]
                w.writerow([f"{nums[1]:.8f}", f"{nums[0]:.8f}", "100.0", conf, text, pc])
    write_google(root / "google/buildings/tile=183/183_buildings.csv.gz", rows_183)
    rows_185 = [("G_mombasa", "6G5XPR00+M0MM", 0.9, wkt(rect("mombasa", 0, 0, 10, 10)))]
    write_google(root / "google/buildings/tile=185/185_buildings.csv.gz", rows_185)

    def tile_feat(tid, s, n):
        return {"type": "Feature", "properties": {"tile_id": tid, "tile_url": f"https://example.invalid/{tid}_buildings.csv.gz",
                                                  "size_mb": 0.1},
                "geometry": {"type": "Polygon", "coordinates": [box_ring((34.5, s, 40.0, n))]}}
    (root / "google/tiles.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": [
        tile_feat("183", -3.5, 0.0), tile_feat("185", -8.78, -3.5), tile_feat("179", 0.0, 4.17)]}))
    (root / "google/score_thresholds_s2_level_4.csv").write_text(
        "s2_token,geometry,confidence_threshold_80%_precision,confidence_threshold_85%_precision,"
        "confidence_threshold_90%_precision,building_count_80%_precision,building_count_85%_precision,"
        "building_count_90%_precision,building_count,num_samples\n"
        f'183,"POLYGON ((0 0, 1 0, 1 1, 0 0))",0.70,0.75,0.80,1,1,1,{len(rows_183)},10\n'
        f'185,"POLYGON ((0 0, 1 0, 1 1, 0 0))",0.70,0.75,0.80,1,1,1,{len(rows_185)},10\n')

    def feat(ring, height=None):
        return json.dumps({"type": "Feature", "properties": {"height": height, "confidence": None}, "geometry": geojson_poly(ring)})
    m = {"MA": rect(N, 0.5, 0, 10, 10), "MB": rect(N, 104, 0, 20, 10), "MC1": rect(N, 200, 0, 10, 10),
         "MC2": rect(N, 218, 0, 10, 10), "ME": rect(N, 400, 0, 10, 10), "MG": rect(N, 602.5, 0, 20, 10),
         "M_straddle": [(36.81995, -1.2900), (36.82005, -1.2900), (36.82005, -1.2899), (36.81995, -1.2899), (36.81995, -1.2900)],
         "M_nakuru": rect("nakuru", 0, 0, 10, 10)}
    lines_102 = [feat(r) for r in m.values()] + [
        "this line is not JSON",
        json.dumps({"type": "Feature", "properties": {"height": None, "confidence": None},
                    "geometry": {"type": "Point", "coordinates": [36.805, -1.295]}}),
        feat([(37.6, -1.0), (37.6001, -1.0), (37.6001, -0.9999), (37.6, -0.9999), (37.6, -1.0)])]     # far outside
    ms102 = root / "microsoft/buildings/quadkey=300110102/part-00174-fixture.c000.csv.gz"
    with gzip.open(ms102, "wt") as fh:
        fh.write("\n".join(lines_102) + "\n")
    ms202 = root / "microsoft/buildings/quadkey=300111202/part-00124-fixture.c000.csv.gz"
    with gzip.open(ms202, "wt") as fh:
        fh.write(feat(rect("mombasa", 0, 0, 10, 10)) + "\n")
    (root / "microsoft/LICENSE").write_text("fixture licence text\n")
    url = "https://example.invalid/2026-11-12/global-buildings.geojsonl/RegionName={r}/quadkey={q}/{f}"
    (root / "microsoft/dataset-links-2026-11-12.csv").write_text(
        "Location,QuadKey,Url,Size,UploadDate\n"
        f"Kenya,300110102,{url.format(r='Kenya', q='300110102', f=ms102.name)},1KB,2026-11-12\n"
        f"Kenya,300111202,{url.format(r='Kenya', q='300111202', f=ms202.name)},1KB,2026-11-12\n"
        f"Africa,300111202,{url.format(r='Africa', q='300111202', f='part-00001-other.c000.csv.gz')},653B,2026-11-12\n")

    # OSM
    nodes, ways, rels, nid = {}, [], [], [1000]

    def add_way(wid, ring, tags, closed=True, drop_last_node=False):
        refs = []
        for (x, y) in ring[:-1]:
            nid[0] += 1
            nodes[nid[0]] = (x, y)
            refs.append(nid[0])
        if closed:
            refs.append(refs[0])
        if drop_last_node:
            del nodes[refs[-2]]
        ways.append((wid, tags, refs))
    b = {"building": "yes"}
    add_way(11, rect(N, 0, 0, 10, 10), {"building": "house", "building:levels": "2"})      # OA
    add_way(12, rect(N, 300, 0, 10, 10), b)                                                # OD1
    add_way(13, rect(N, 300.5, 0, 10, 10), b)                                              # OD2 (duplicate of OD1)
    add_way(14, rect(N, 509, 0, 10, 10), b)                                                # OF
    add_way(15, rect(N, 605, 0, 20, 10), b)                                                # OG
    add_way(16, rect(N, 1000, 0, 10, 10), b, closed=False)                                 # unclosed
    add_way(17, rect(N, 1100, 0, 10, 10), b, drop_last_node=True)                          # references a missing node
    add_way(18, [(37.7, -1.0), (37.7001, -1.0), (37.7001, -0.9999), (37.7, -0.9999), (37.7, -1.0)], b)   # far outside
    add_way(19, rect(N, 1200, 0, 10, 10), {"building": "no"})                              # not a building record
    add_way(21, rect(N, 900, 0, 20, 20), {})                                               # relation outer
    add_way(22, rect(N, 905, 5, 5, 5), {})                                                 # relation inner
    rels.append((31, {"type": "multipolygon", "building": "yes"}, [(21, "outer"), (22, "inner")]))
    rels.append((32, {"type": "site", "building": "yes"}, [(11, "")]))                     # unsupported relation type
    pbf = root / "openstreetmap/kenya-latest.osm.pbf"
    write_pbf(pbf, nodes, ways, rels)
    (root / "openstreetmap/kenya-latest.osm.pbf.md5").write_text(f"{hashlib.md5(pbf.read_bytes()).hexdigest()}  kenya-latest.osm.pbf\n")

    files = []
    for source, tile, p, counties in (("microsoft", "300110102", ms102, ["nairobi", "nakuru"]),
                                      ("microsoft", "300111202", ms202, ["mombasa"]),
                                      ("google", "183", root / "google/buildings/tile=183/183_buildings.csv.gz", ["nairobi", "nakuru"]),
                                      ("google", "185", root / "google/buildings/tile=185/185_buildings.csv.gz", ["mombasa"])):
        rel = str(p.relative_to(root))
        src_url = (url.format(r="Kenya", q=tile, f=p.name) if source == "microsoft"
                   else f"https://example.invalid/v3/polygons_s2_level_4_gzip/{tile}_buildings.csv.gz")
        files.append({"source": source, "tile_id": tile, "counties_intersected": counties, "source_url": src_url, "path": rel,
                      "exists": True, "bytes": p.stat().st_size, "sha256": _sha(p), "gzip_integrity": "PASS"})
    (root / "m4-acquisition-manifest.json").write_text(json.dumps({
        "manifest_version": 1, "generated_utc": "2026-01-01T00:00:00+00:00", "coverage_target": ["Nairobi", "Nakuru", "Mombasa"],
        "sources": {"microsoft": "fixture", "google": "fixture"}, "files": files}, indent=2))
    return {"crosscheck": xcheck, "google_rows": {"183": len(rows_183), "185": len(rows_185)},
            "ms_lines": {"300110102": len(lines_102), "300111202": 1}, "google": g, "microsoft": m}


# ---- reference sample (contract pe-m4-reference-sample/1) -------------------------------------
def write_reference(ref_dir: Path, cells: list[dict], buildings: list[dict], evidence_class: str = "artificial_test_fixture",
                    manifest_overrides: dict | None = None) -> Path:
    """cells: dicts with the contract's columns; buildings: {'id', 'h3_r9', 'ring'}."""
    ref_dir.mkdir(parents=True, exist_ok=True)
    cols = ("h3_r9", "county", "stratum", "review_status", "reviewer_a", "reviewer_b", "disagreements", "adjudicator")
    with open(ref_dir / "cells.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for c in cells:
            w.writerow({"review_status": "complete", "reviewer_a": "fixture-reviewer-1", "reviewer_b": "fixture-reviewer-2",
                        "disagreements": "0", "adjudicator": "", **c})
    (ref_dir / "buildings.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"reference_building_id": b["id"], "h3_r9": b["h3_r9"], "resolution": "agreed"},
         "geometry": geojson_poly(b["ring"])} for b in buildings]}))
    man = {"contract": "pe-m4-reference-sample/1", "dataset_id": "ARTIFICIAL-FIXTURE-not-real-evidence",
           "evidence_class": evidence_class, "created_utc": "2026-01-01T00:00:00Z",
           "reference_source": {"kind": "artificial", "description": "invented geometry for calculation tests"},
           "files": {"cells": {"path": "cells.csv", "sha256": _sha(ref_dir / "cells.csv")},
                     "buildings": {"path": "buildings.geojson", "sha256": _sha(ref_dir / "buildings.geojson")}}}
    man.update(manifest_overrides or {})
    (ref_dir / "reference-manifest.json").write_text(json.dumps(man, indent=2))
    return ref_dir
