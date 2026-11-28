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


MEMBER_TYPE = {"node": 0, "way": 1, "relation": 2}


def write_pbf(path: Path, nodes: dict, ways: list, relations: list, timestamp: int = 1795478400,
              base_url: str = "https://example.invalid/fixture-updates") -> None:
    """nodes {id: (lon, lat)}; ways [(id, tags, [node ids])]; relations [(id, tags, [(way id, role)] or
    [(member id, role, 'node' | 'way' | 'relation')])]."""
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
                    + _f(8, _packed([sid(m[1]) for m in members])) + _f(9, _packed(_delta([m[0] for m in members]), True))
                    + _f(10, _packed([MEMBER_TYPE[m[2] if len(m) > 2 else "way"] for m in members])))
    groups.append(rmsgs)
    table = _f(1, b"".join(_f(1, s) for s in strings))
    block = table + b"".join(_f(2, g) for g in groups if g)
    bbox = _fv(1, _zz(int(33e9))) + _fv(2, _zz(int(42e9))) + _fv(3, _zz(int(5e9))) + _fv(4, _zz(int(-5e9)))
    header = _f(1, bbox) + _f(4, b"OsmSchema-V0.6") + _f(4, b"DenseNodes") + _f(16, b"pe-m4-test-fixture") \
        + _fv(32, timestamp) + _f(34, base_url.encode())
    path.write_bytes(_blob(b"OSMHeader", header) + _blob(b"OSMData", block))


# ---- the raw directory --------------------------------------------------------------------------
def build_raw(root: Path, extra: dict | None = None) -> dict:
    """Write the fixture acquisition under `root`; returns what the tests need to know about it.

    `extra` (remediation_extra()) appends records to the same files; without it the files are exactly
    the baseline fixture."""
    extra = extra or {}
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
    rows_183 += extra.get("google_183", [])

    def write_google(path: Path, rws):
        with gzip.open(path, "wt", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["latitude", "longitude", "area_in_meters", "confidence", "geometry", "full_plus_code"])
            for r in rws:
                _, pc, conf, text = r[:4]
                nums = [float(t) for t in text.replace("POLYGON((", "").replace("LINESTRING(", "").replace(")", "")
                        .replace(",", " ").split()[:2]]
                w.writerow([f"{nums[1]:.8f}", f"{nums[0]:.8f}", r[4] if len(r) > 4 else "100.0", conf, text, pc])
    write_google(root / "google/buildings/tile=183/183_buildings.csv.gz", rows_183)
    rows_185 = [("G_mombasa", "6G5XPR00+M0MM", 0.9, wkt(rect("mombasa", 0, 0, 10, 10)))] + extra.get("google_185", [])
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

    feat = ms_feature
    m = {"MA": rect(N, 0.5, 0, 10, 10), "MB": rect(N, 104, 0, 20, 10), "MC1": rect(N, 200, 0, 10, 10),
         "MC2": rect(N, 218, 0, 10, 10), "ME": rect(N, 400, 0, 10, 10), "MG": rect(N, 602.5, 0, 20, 10),
         "M_straddle": [(36.81995, -1.2900), (36.82005, -1.2900), (36.82005, -1.2899), (36.81995, -1.2899), (36.81995, -1.2900)],
         "M_nakuru": rect("nakuru", 0, 0, 10, 10)}
    lines_102 = [feat(r) for r in m.values()] + [
        "this line is not JSON",
        json.dumps({"type": "Feature", "properties": {"height": None, "confidence": None},
                    "geometry": {"type": "Point", "coordinates": [36.805, -1.295]}}),
        feat([(37.6, -1.0), (37.6001, -1.0), (37.6001, -0.9999), (37.6, -0.9999), (37.6, -1.0)])]     # far outside
    lines_102 += extra.get("ms_102", [])
    ms102 = root / "microsoft/buildings/quadkey=300110102/part-00174-fixture.c000.csv.gz"
    with gzip.open(ms102, "wt") as fh:
        fh.write("\n".join(lines_102) + "\n")
    ms202 = root / "microsoft/buildings/quadkey=300111202/part-00124-fixture.c000.csv.gz"
    with gzip.open(ms202, "wt") as fh:
        fh.write("\n".join([feat(rect("mombasa", 0, 0, 10, 10))] + extra.get("ms_202", [])) + "\n")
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
    if "osm" in extra:
        def new_node(x, y):
            nid[0] += 1
            nodes[nid[0]] = (x, y)
            return nid[0]
        extra["osm"](add_way, new_node, ways, rels)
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
            "ms_lines": {"300110102": len(lines_102), "300111202": 1 + len(extra.get("ms_202", []))}, "google": g, "microsoft": m,
            "osm_ways": ways, "osm_relations": rels, "osm_nodes": nodes,
            "paths": {"google_183": "google/buildings/tile=183/183_buildings.csv.gz",
                      "google_185": "google/buildings/tile=185/185_buildings.csv.gz",
                      "ms_102": str(ms102.relative_to(root)), "ms_202": str(ms202.relative_to(root))}}


def ms_feature(ring, height=None, confidence=None) -> str:
    return json.dumps({"type": "Feature", "properties": {"height": height, "confidence": confidence},
                       "geometry": geojson_poly(ring)})


# ---- M4 remediation R1 cases (appended to the baseline files by build_raw(extra=…)) ------------------
# Every case sits in Nairobi, away from the baseline cases (y = 0 m): A at y = 300, B (OSM) at y = 600,
# C (quality) at y = 1000–1100, E (shared origin) at y = 1300. All geometry is invented.
def remediation_extra() -> dict:
    N = "nairobi"

    def sq(x, y, w=10, h=10):
        return rect(N, x, y, w, h)
    g183 = [
        # A1 — one full plus code, two different geometries: two footprints
        ("A1a", "6GCRPR00+PCDG", 0.80, wkt(sq(0, 300))),
        ("A1b", "6GCRPR00+PCDG", 0.80, wkt(sq(40, 300))),
        # A2 — same geometry and plus code, conflicting confidence; plus a byte-identical copy of the first row
        ("A2a", "6GCRPR00+CONF", 0.81, wkt(sq(80, 300))),
        ("A2b", "6GCRPR00+CONF", 0.93, wkt(sq(80, 300))),
        ("A2a_copy", "6GCRPR00+CONF", 0.81, wkt(sq(80, 300))),
        # A3 — same geometry and plus code, conflicting provider area
        ("A3a", "6GCRPR00+AREA", 0.88, wkt(sq(120, 300)), "100.0"),
        ("A3b", "6GCRPR00+AREA", 0.88, wkt(sq(120, 300)), "101.5"),
        # A4 — exact duplicate across two files (the same row is in tile 185)
        ("A4", "6GCRPR00+XFIL", 0.90, wkt(sq(160, 300))),
        # C1 — two overlapping candidates (IoU 0.6, centroids 4 m apart → separate candidates) over two adjacent
        #      reference buildings: NOT a duplicate pair
        ("C1a", "6GCRPR00+QOVA", 0.90, wkt(sq(0, 1000, 16, 10))),
        ("C1b", "6GCRPR00+QOVB", 0.90, wkt(sq(4, 1000, 16, 10))),
        # C2 — two candidates competing for ONE reference building (IoU 0.818 each): a genuine duplicate pair
        ("C2c", "6GCRPR00+QDPC", 0.90, wkt(sq(600, 1000, 20, 10))),
        ("C2d", "6GCRPR00+QDPD", 0.90, wkt(sq(604, 1000, 20, 10))),
        # C3 — two isolated candidates for the even-count median (reference offsets 1 m and 3 m)
        ("C3e", "6GCRPR00+QMDE", 0.90, wkt(sq(1200, 1000))),
        ("C3f", "6GCRPR00+QMDF", 0.90, wkt(sq(1200, 1100))),
        # E — Google footprints with a near-identical (E1) and a merely similar (E2) Microsoft footprint
        ("E1", "6GCRPR00+SOR1", 0.90, wkt(sq(0, 1300))),
        ("E2", "6GCRPR00+SOR2", 0.90, wkt(sq(200, 1300))),
    ]
    g185 = [("A4_in_185", "6GCRPR00+XFIL", 0.90, wkt(sq(160, 300)))]
    f = ms_feature
    ms102 = [
        "",                                                     # a blank line: numbered, not a record
        f(sq(200, 300), height=3.0), f(sq(200, 300), height=6.5),            # M1 — conflicting height
        f(sq(240, 300), confidence=0.7), f(sq(240, 300), confidence=0.9),    # M2 — conflicting confidence
        f(sq(280, 300)), f(sq(280, 300)),                                    # M3 — exact duplicate within the file
        f(sq(320, 300)),                                                     # M4 — exact duplicate across files …
        f(sq(0.05, 1300)),                                                   # E1' — 5 cm from E1: near-identical
        f(sq(201, 1300)),                                                    # E2' — 1 m from E2: similar, not near-identical
    ]
    ms202 = [f(sq(320, 300))]                                                # … M4 in the second file

    def osm(add_way, new_node, ways, rels):
        mp = {"type": "multipolygon", "building": "yes"}
        # B2 — two outer rings, one inner ring inside the first
        add_way(421, sq(100, 600, 20, 20), {})
        add_way(422, sq(130, 600, 20, 20), {})
        add_way(423, sq(105, 605, 5, 5), {})
        rels.append((42, mp, [(421, "outer"), (422, "outer"), (423, "inner")]))
        # B3 — one outer ring, two inner rings
        add_way(431, sq(200, 600, 30, 20), {})
        add_way(432, sq(203, 603, 5, 5), {})
        add_way(433, sq(215, 605, 5, 5), {})
        rels.append((43, mp, [(431, "outer"), (432, "inner"), (433, "inner")]))
        # B4 — the outer ring split over two open ways sharing their end nodes, plus one inner ring
        c = sq(300, 600, 20, 20)
        n = [new_node(*c[i]) for i in range(4)]
        ways.append((441, {}, [n[0], n[1], n[2]]))
        ways.append((442, {}, [n[2], n[3], n[0]]))
        add_way(443, sq(305, 605, 5, 5), {})
        rels.append((44, mp, [(442, "outer"), (441, "outer"), (443, "inner")]))
        # B5 — a member way references a node missing from the extract
        add_way(451, sq(400, 600, 20, 20), {}, drop_last_node=True)
        add_way(452, sq(405, 605, 5, 5), {})
        rels.append((45, mp, [(451, "outer"), (452, "inner")]))
        # B6 — a member way that is not in the extract at all
        add_way(461, sq(500, 600, 20, 20), {})
        rels.append((46, mp, [(461, "outer"), (99999, "inner")]))
        # B7 — an unsupported role, and an empty role
        add_way(471, sq(600, 600, 20, 20), {})
        add_way(472, sq(605, 605, 5, 5), {})
        rels.append((47, mp, [(471, "outer"), (472, "outline")]))
        add_way(481, sq(700, 600, 20, 20), {})
        add_way(482, sq(705, 605, 5, 5), {})
        rels.append((48, mp, [(481, "outer"), (482, "")]))
        # B8 — a node member (only ways can form rings)
        add_way(491, sq(800, 600, 20, 20), {})
        rels.append((49, mp, [(491, "outer"), (new_node(*sq(810, 610)[0]), "label", "node")]))
        # B9 — an inner ring outside every outer ring
        add_way(501, sq(900, 600, 20, 20), {})
        add_way(502, sq(930, 600, 5, 5), {})
        rels.append((50, mp, [(501, "outer"), (502, "inner")]))
        # B10 — a ring nested in another but tagged 'outer' (an even-odd assembly that ignores roles makes a hole)
        add_way(511, sq(1000, 600, 20, 20), {})
        add_way(512, sq(1005, 605, 5, 5), {})
        rels.append((51, mp, [(511, "outer"), (512, "outer")]))
        # B11 — an outer way that never closes
        add_way(521, sq(1100, 600, 20, 20), {}, closed=False)
        rels.append((52, mp, [(521, "outer")]))

    return {"google_183": g183, "google_185": g185, "ms_102": ms102, "ms_202": ms202, "osm": osm}


# ---- M4 remediation R2 OSM ring-topology cases (build_raw(extra=r2_extra())) --------------------------
# Nairobi, y = 1500 m, one case every 100 m. All geometry is invented. R2_OSM_EXPECTED gives, per relation,
# the expected assembly status and — for a relation that must be built — (polygons, holes, area in m²).
R2_OSM_EXPECTED = {
    60: ("built", (2, 1, 40 * 40 - 20 * 20 + 6 * 6)),             # an island inside a hole
    61: ("built", (2, 2, 60 * 60 - 40 * 40 + 20 * 20 - 6 * 6)),   # an island with its own hole, inside a hole
    62: ("osm_relation_outer_rings_overlap", None),               # two outer rings overlapping by half
    63: ("osm_relation_inner_rings_overlap", None),               # two inner rings overlapping
    64: ("osm_relation_inner_ring_outside_outer", None),          # an inner ring crossing its outer ring
    65: ("osm_relation_inner_rings_overlap", None),               # an inner ring nested in another inner ring
    66: ("osm_relation_outer_rings_overlap", None),               # the same outer ring twice (two ways, equal geometry)
    67: ("osm_relation_geometry_invalid", None),                  # an inner ring that coincides with the outer ring
    68: ("osm_relation_geometry_invalid", None),                  # a self-intersecting (bow-tie) outer ring
    69: ("osm_relation_geometry_invalid", None),                  # an inner ring running along the outer ring's edge
    70: ("osm_relation_no_outer_member", None),                   # inner members only
    71: ("built", (2, 2, 30 * 30 - 5 * 5 + 20 * 20 - 4 * 4)),     # two outers (one split over three ways), a hole in each
    72: ("built", (2, 1, 40 * 40 - 20 * 20 + 6 * 6)),             # relation 60 again, members listed in another order
    73: ("osm_relation_outer_rings_overlap", None),               # an 'island' that is not in a hole (nested outer)
    # R2 hardening — boundary contact is not overlap (relative overlap test)
    74: ("built", (1, 2, 40 * 40 - 2 * 10 * 10)),                 # two inner rings touching at ONE vertex: valid
    75: ("osm_relation_geometry_invalid", None),                  # two inner rings sharing an EDGE: invalid, not 'overlap'
    76: ("built", (2, 1, 40 * 40 - 20 * 20 + 8 * 8 / 2)),         # an island touching its hole's edge at one point
}


def r2_extra() -> dict:
    N = "nairobi"
    Y = 1500

    def sq(x, y, w, h=None):
        return rect(N, x, Y + y, w, w if h is None else h)

    def osm(add_way, new_node, ways, rels):
        mp = {"type": "multipolygon", "building": "yes"}
        add_way(601, sq(0, 0, 40), {})
        add_way(602, sq(10, 10, 20), {})
        add_way(603, sq(17, 17, 6), {})
        rels.append((60, mp, [(601, "outer"), (602, "inner"), (603, "outer")]))
        add_way(611, sq(100, 0, 60), {})
        add_way(612, sq(110, 10, 40), {})
        add_way(613, sq(120, 20, 20), {})
        add_way(614, sq(127, 27, 6), {})
        rels.append((61, mp, [(611, "outer"), (612, "inner"), (613, "outer"), (614, "inner")]))
        add_way(621, sq(200, 0, 20), {})
        add_way(622, sq(210, 0, 20), {})
        rels.append((62, mp, [(621, "outer"), (622, "outer")]))
        add_way(631, sq(300, 0, 40), {})
        add_way(632, sq(305, 5, 10), {})
        add_way(633, sq(310, 10, 10), {})
        rels.append((63, mp, [(631, "outer"), (632, "inner"), (633, "inner")]))
        add_way(641, sq(400, 0, 20), {})
        add_way(642, sq(415, 5, 10), {})
        rels.append((64, mp, [(641, "outer"), (642, "inner")]))
        add_way(651, sq(500, 0, 40), {})
        add_way(652, sq(505, 5, 30), {})
        add_way(653, sq(515, 15, 10), {})
        rels.append((65, mp, [(651, "outer"), (652, "inner"), (653, "inner")]))
        add_way(661, sq(600, 0, 20), {})
        add_way(662, sq(600, 0, 20), {})
        rels.append((66, mp, [(661, "outer"), (662, "outer")]))
        add_way(671, sq(700, 0, 20), {})
        add_way(672, sq(700, 0, 20), {})
        rels.append((67, mp, [(671, "outer"), (672, "inner")]))
        c = sq(800, 0, 20)
        add_way(681, [c[0], c[2], c[1], c[3], c[0]], {})
        rels.append((68, mp, [(681, "outer")]))
        add_way(691, sq(900, 0, 20), {})
        add_way(692, sq(900, 5, 5), {})
        rels.append((69, mp, [(691, "outer"), (692, "inner")]))
        add_way(701, sq(1000, 0, 20), {})
        rels.append((70, mp, [(701, "inner")]))
        c = sq(1100, 0, 30)
        n = [new_node(*c[i]) for i in range(4)]
        ways.append((711, {}, [n[0], n[1]]))
        ways.append((712, {}, [n[1], n[2], n[3]]))
        ways.append((713, {}, [n[3], n[0]]))
        add_way(714, sq(1105, 5, 5), {})
        add_way(715, sq(1140, 0, 20), {})
        add_way(716, sq(1145, 5, 4), {})
        rels.append((71, mp, [(713, "outer"), (714, "inner"), (711, "outer"), (715, "outer"), (716, "inner"), (712, "outer")]))
        add_way(721, sq(1200, 0, 40), {})
        add_way(722, sq(1210, 10, 20), {})
        add_way(723, sq(1217, 17, 6), {})
        rels.append((72, mp, [(723, "outer"), (722, "inner"), (721, "outer")]))
        add_way(731, sq(1300, 0, 40), {})
        add_way(732, sq(1317, 17, 6), {})
        rels.append((73, mp, [(731, "outer"), (732, "outer")]))
        # R2 hardening: rings that only touch
        add_way(741, sq(1400, 0, 40), {})
        add_way(742, sq(1405, 5, 10), {})
        add_way(743, sq(1415, 15, 10), {})                       # its lower-left corner is 742's upper-right corner
        rels.append((74, mp, [(741, "outer"), (742, "inner"), (743, "inner")]))
        add_way(751, sq(1450, 0, 40), {})
        add_way(752, sq(1455, 5, 10), {})
        add_way(753, sq(1465, 5, 10), {})                        # shares the edge x = 1465 m with 752
        rels.append((75, mp, [(751, "outer"), (752, "inner"), (753, "inner")]))
        add_way(761, sq(1500, 0, 40), {})
        add_way(762, sq(1510, 10, 20), {})
        add_way(763, diamond(N, 1520, Y + 10, 4), {})            # lowest vertex (1520, 10) lies on 762's lower edge
        rels.append((76, mp, [(761, "outer"), (762, "inner"), (763, "outer")]))

    return {"osm": osm}


def diamond(county: str, x: float, y: float, r: float) -> list[tuple[float, float]]:
    """Closed ring of a square standing on its corner (x, y) metres from the county origin, diagonals 2r."""
    lon0, lat0 = ORIGIN[county]
    pts = [(x, y), (x + r, y + r), (x, y + 2 * r), (x - r, y + r), (x, y)]
    return [(round(lon0 + px / M_PER_DEG_LON, 9), round(lat0 + py / M_PER_DEG_LAT, 9)) for px, py in pts]


# ---- M4 R2 hardening: footprint-normalisation cases (build_raw(extra=r2h_normalisation_extra()), run with a COARSE
# coordinate grid, R2H_GRID_DEG ≈ 1.1 m, so that normalisation visibly moves vertices; y = 1600 m) ---------------
R2H_GRID_DEG = 1e-5
R2H_NORM_EXPECTED = {
    80: "built",                                          # 20 × 20 with a 5 × 5 hole: snapping moves area, independently
    81: "osm_relation_normalisation_changes_topology",    # a 0.4 m hole collapses
    82: "osm_relation_normalisation_changes_topology",    # two outers 0.3 m apart are merged
    83: "osm_relation_normalisation_changes_topology",    # a 20 × 0.3 m sliver collapses to nothing
    84: "osm_relation_normalisation_changes_topology",    # a hole 0.3 m from its shell is snapped onto it
}


def r2h_normalisation_extra() -> dict:
    N = "nairobi"
    Y = 1600

    def sq(x, y, w, h=None):
        return rect(N, x, Y + y, w, w if h is None else h)

    def osm(add_way, new_node, ways, rels):
        mp = {"type": "multipolygon", "building": "yes"}
        add_way(801, sq(0, 0, 20), {})
        add_way(802, sq(5, 5, 5), {})
        rels.append((80, mp, [(801, "outer"), (802, "inner")]))
        add_way(811, sq(100, 0, 20), {})
        add_way(812, sq(108, 8, 0.4), {})
        rels.append((81, mp, [(811, "outer"), (812, "inner")]))
        add_way(821, sq(200, 0, 20), {})
        add_way(822, sq(220.3, 0, 20), {})
        rels.append((82, mp, [(821, "outer"), (822, "outer")]))
        add_way(831, sq(300, 0, 20, 0.3), {})
        rels.append((83, mp, [(831, "outer")]))
        # the shell's west edge on a grid line (445.28 m = 0.004° east of the origin, which is itself on the grid), the
        # hole's west edge 0.3 m east of it — less than half a grid cell, so both snap to the same line
        add_way(841, sq(445.28, 0, 20), {})
        add_way(842, sq(445.58, 5, 5), {})
        rels.append((84, mp, [(841, "outer"), (842, "inner")]))

    return {"osm": osm}


# ---- M4 R2 hardening: OSM tolerance, touching-ring and sliver-overlap cases (build_raw(extra=r3_extra())) ----
# Nairobi. Thin, small and touching cases at y = −300 m (inside the county); the four sliver cases need rings of
# more than 350 m and sit north of the county box, inside the prefilter margin (they are refused at assembly, so
# the extent never matters). All geometry is invented. R3_OSM_EXPECTED: status and, if built, (polygons, holes, m²).
R3_OSM_EXPECTED = {
    80: ("built", (1, 0, 100 * 0.4)),                              # a thin single outer ring: 100 m × 0.4 m
    81: ("built", (1, 1, 120 * 1.0 - 100 * 0.2)),                  # a thin outer ring with a thin hole
    82: ("built", (1, 1, 2.5 * 2.5 - 0.5 * 0.5)),                  # a tiny outer ring with a tiny hole
    83: ("built", (1, 2, 40 * 40 - 2 * 10 * 10)),                  # two inner rings touching at ONE POINT
    84: ("osm_relation_geometry_invalid", None),                   # two inner rings sharing an EDGE: they touch, they do not overlap
    85: ("built", (2, 1, 40 * 40 - 20 * 20 + 50)),                 # an island touching its hole at one point
    86: ("osm_relation_geometry_invalid", None),                   # inner rings sharing a 1 × 1 grid-unit sliver (< 1e-9 of the smaller)
    87: ("osm_relation_inner_rings_overlap", None),                # … a 2 × 2 grid-unit sliver (> 1e-9 of the smaller)
    88: ("osm_relation_geometry_invalid", None),                   # outer rings sharing a 1 × 1 grid-unit sliver
    89: ("osm_relation_outer_rings_overlap", None),                # … a 2 × 2 grid-unit sliver
}
R3_SLIVER_SIDE_M = 380.0          # 1 grid unit² ≈ 1.23e-4 m² is 8.5e-10 of a 380 m square, 2 × 2 units 3.4e-9


def r3_extra() -> dict:
    N = "nairobi"
    Y = -300
    lon0, lat0 = ORIGIN[N]

    def sq(x, y, w, h=None):
        return rect(N, x, Y + y, w, w if h is None else h)

    def pt(x, y):
        return (round(lon0 + x / M_PER_DEG_LON, 9), round(lat0 + (Y + y) / M_PER_DEG_LAT, 9))

    def units(x_m, y_m):
        """The 1e-7° grid point nearest to (x_m, y_m) metres from the origin, in integer grid units."""
        return round((lon0 + x_m / M_PER_DEG_LON) * 1e7), round((lat0 + y_m / M_PER_DEG_LAT) * 1e7)

    def box(u0, v0, du, dv):
        """A closed ring given in grid units (so that overlaps of exactly k units can be written)."""
        pts = [(u0, v0), (u0 + du, v0), (u0 + du, v0 + dv), (u0, v0 + dv), (u0, v0)]
        return [(u / 1e7, v / 1e7) for u, v in pts]

    def osm(add_way, new_node, ways, rels):
        mp = {"type": "multipolygon", "building": "yes"}
        add_way(801, sq(0, 0, 100, 0.4), {})
        rels.append((80, mp, [(801, "outer")]))
        add_way(811, sq(200, 0, 120, 1.0), {})
        add_way(812, sq(210, 0.4, 100, 0.2), {})
        rels.append((81, mp, [(811, "outer"), (812, "inner")]))
        add_way(821, sq(400, 0, 2.5), {})
        add_way(822, sq(401, 1, 0.5), {})
        rels.append((82, mp, [(821, "outer"), (822, "inner")]))
        add_way(831, sq(500, 0, 40), {})
        add_way(832, sq(505, 5, 10), {})
        add_way(833, sq(515, 15, 10), {})
        rels.append((83, mp, [(831, "outer"), (832, "inner"), (833, "inner")]))
        add_way(841, sq(600, 0, 40), {})
        add_way(842, sq(605, 5, 10), {})
        add_way(843, sq(615, 5, 10), {})
        rels.append((84, mp, [(841, "outer"), (842, "inner"), (843, "inner")]))
        add_way(851, sq(700, 0, 40), {})
        add_way(852, sq(710, 10, 20), {})
        add_way(853, [pt(720, 10), pt(725, 15), pt(720, 20), pt(715, 15), pt(720, 10)], {})   # a diamond on the hole's edge
        rels.append((85, mp, [(851, "outer"), (852, "inner"), (853, "outer")]))
        side = round(R3_SLIVER_SIDE_M / M_PER_DEG_LAT * 1e7)                                   # ≈ 380 m in grid units
        for rid, x_m, y_m, k, inner in ((86, 0, 1700, 1, True), (87, 900, 1700, 2, True),
                                        (88, 1800, 1700, 1, False), (89, 0, 2550, 2, False)):
            u, v = units(x_m, y_m)
            a = box(u + 200, v + 200, side, side)
            b = box(u + 200 + side - k, v + 200 + side - k, side, side)                        # shares a k × k unit corner with a
            add_way(rid * 10 + 2, a, {})
            add_way(rid * 10 + 3, b, {})
            if inner:
                add_way(rid * 10 + 1, box(u, v, 2 * side + 400, 2 * side + 400), {})
                rels.append((rid, mp, [(rid * 10 + 1, "outer"), (rid * 10 + 2, "inner"), (rid * 10 + 3, "inner")]))
            else:
                rels.append((rid, mp, [(rid * 10 + 2, "outer"), (rid * 10 + 3, "outer")]))

    return {"osm": osm}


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
