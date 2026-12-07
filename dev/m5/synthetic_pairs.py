"""M5.2 WS1.b — a SYNTHETIC, independently labelled set of building-footprint pairs for validating the identity
matcher's behaviour.

    python3 dev/m5/synthetic_pairs.py --out DIR [--pairs-per-profile 600] [--seed 5201]

WHAT THIS IS
  A deterministic generator of pairs (A, B) of footprint observations with a ground-truth label, in three profiles
  (dense urban, dense irregular, peri-urban / rural). It emulates conditions the platform is expected to meet:
  shared walls and narrow gaps, small and large and irregular footprints, several source systems with different
  positional error and generalisation, releases, duplicates, changed footprints, splits, merges, demolition and
  replacement, multipart and invalid geometry, missing attributes, and coordinates delivered in several CRSs.

WHAT THIS IS NOT
  It is NOT real data and its error models are ASSUMPTIONS (stated in SOURCES and PROFILES below), not measurements
  of any provider. Results on it are synthetic validation results: they say how the software behaves under these
  stated conditions — never how accurate matching is on real buildings. Operational matching quality needs an
  approved, independently labelled real-world reference sample (owner decisions D-2 / D-3) and stays NOT VERIFIED.

HOW THE GROUND TRUTH IS ESTABLISHED — independently of the matcher
  The generator first invents the WORLD: true buildings, each with an identity, and what happens to them (an
  extension, a split, a merge, a demolition and replacement). An observation is a drawing of one or more true
  buildings by a simulated source. The label of a pair follows from WHICH TRUE BUILDINGS the two observations depict
  — a fact of the construction, fixed before any geometry is perturbed:
      same            both depict the same single true building (also after an extension: the identity persists)
      different       they depict different true buildings with no lineage between them (also a replacement: a new
                      structure on the site of a demolished one is a new identity)
      partial         the depicted sets overlap without being equal (one outline over two buildings; one part of a
                      building), or the buildings are linked by a split or a merge — a relation only a person can settle
      not_comparable  one side is not a usable footprint (empty, no CRS, a point or a line, zero area)
  No overlap, distance or score is computed to assign a label, and this module imports nothing of the matcher
  (no twin package, no database): it is standard-library Python only. Coordinates in other CRSs are produced by this
  module's own projection formulas, not by the database that is being evaluated.

OUTPUT (all deterministic for a given seed and parameters)
  pairs.jsonl      one pair per line: ids, profile, scenario, truth, the two EWKT geometries, sources, releases,
                   heights and confidences (or null), condition tags, the true-building ids each side depicts
  manifest.json    generator name and version, seed, parameters, counts per profile / scenario / truth / condition,
                   CRS use, and the SHA-256 of pairs.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random  # nosec B311  # a seeded, reproducible fixture generator — nothing here is a secret
import sys
from pathlib import Path

GENERATOR = "pe-m5-2-synthetic-pairs"
VERSION = "1.0.0"
DEFAULT_SEED = 5201
METRIC_SRID = 32737                      # WGS 84 / UTM zone 37S — the platform's metric CRS (ADR-0002)

# ---- projections (own formulas: Krüger series to n³, Karney 2011; WGS 84) -------------------------------------------
_A, _F, _K0 = 6378137.0, 1 / 298.257223563, 0.9996
_N = _F / (2 - _F)
_AA = _A / (1 + _N) * (1 + _N ** 2 / 4 + _N ** 4 / 64)
_ALPHA = (_N / 2 - 2 * _N ** 2 / 3 + 5 * _N ** 3 / 16, 13 * _N ** 2 / 48 - 3 * _N ** 3 / 5, 61 * _N ** 3 / 240)
_BETA = (_N / 2 - 2 * _N ** 2 / 3 + 37 * _N ** 3 / 96, _N ** 2 / 48 + _N ** 3 / 15, 17 * _N ** 3 / 480)
_DELTA = (2 * _N - 2 * _N ** 2 / 3 - 2 * _N ** 3, 7 * _N ** 2 / 3 - 8 * _N ** 3 / 5, 56 * _N ** 3 / 15)
_UTM_CM = {32737: 39.0, 32736: 33.0}     # central meridians of the two southern UTM zones that cover the pilot counties


def utm_forward(lon: float, lat: float, srid: int) -> tuple[float, float]:
    phi, lam = math.radians(lat), math.radians(lon - _UTM_CM[srid])
    c = 2 * math.sqrt(_N) / (1 + _N)
    t = math.sinh(math.atanh(math.sin(phi)) - c * math.atanh(c * math.sin(phi)))
    xi, eta = math.atan2(t, math.cos(lam)), math.atanh(math.sin(lam) / math.sqrt(1 + t * t))
    x, y = eta, xi
    for j, a in enumerate(_ALPHA, start=1):
        y += a * math.sin(2 * j * xi) * math.cosh(2 * j * eta)
        x += a * math.cos(2 * j * xi) * math.sinh(2 * j * eta)
    return 500000.0 + _K0 * _AA * x, 10000000.0 + _K0 * _AA * y          # southern hemisphere: false northing 10 000 km


def utm_inverse(e: float, n: float, srid: int) -> tuple[float, float]:
    xi, eta = (n - 10000000.0) / (_K0 * _AA), (e - 500000.0) / (_K0 * _AA)
    xi1, eta1 = xi, eta
    for j, b in enumerate(_BETA, start=1):
        xi1 -= b * math.sin(2 * j * xi) * math.cosh(2 * j * eta)
        eta1 -= b * math.cos(2 * j * xi) * math.sinh(2 * j * eta)
    chi = math.asin(math.sin(xi1) / math.cosh(eta1))
    phi = chi + sum(d * math.sin(2 * j * chi) for j, d in enumerate(_DELTA, start=1))
    return _UTM_CM[srid] + math.degrees(math.atan2(math.sinh(eta1), math.cos(xi1))), math.degrees(phi)


def to_srid(x: float, y: float, srid: int) -> tuple[float, float]:
    """A point of EPSG:32737 in another CRS: 4326 (lon/lat), 3857 (Web Mercator) or 32736 (UTM 36S)."""
    if srid == METRIC_SRID:
        return x, y
    lon, lat = utm_inverse(x, y, METRIC_SRID)
    if srid == 4326:
        return lon, lat
    if srid == 3857:
        return _A * math.radians(lon), _A * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    if srid == 32736:
        return utm_forward(lon, lat, 32736)
    raise ValueError(srid)


# ---- polygons: a list of rings, a ring a list of (x, y) WITHOUT the closing point -----------------------------------
def rect(x0, y0, x1, y1):
    return [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]


def area_centroid(ring):
    a = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        k = x0 * y1 - x1 * y0
        a += k
        cx += (x0 + x1) * k
        cy += (y0 + y1) * k
    if abs(a) < 1e-12:
        n = len(ring)
        return 0.0, (sum(p[0] for p in ring) / n, sum(p[1] for p in ring) / n)
    return a / 2, (cx / (3 * a), cy / (3 * a))


def bbox(ring):
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    return min(xs), min(ys), max(xs), max(ys)


def transform(poly, fn):
    return [[fn(x, y) for x, y in ring] for ring in poly]


def rotate(poly, deg, about):
    c, s, (ox, oy) = math.cos(math.radians(deg)), math.sin(math.radians(deg)), about
    return transform(poly, lambda x, y: (ox + (x - ox) * c - (y - oy) * s, oy + (x - ox) * s + (y - oy) * c))


def union_outline(a, b):
    """The outline of two axis-aligned rectangles that touch along a vertical line (b to the right of a)."""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    pts = [(ax0, ay0), (ax1, ay0)]
    if by0 != ay0:
        pts.append((bx0, by0))
    pts += [(bx1, by0), (bx1, by1)]
    if by1 != ay1:
        pts += [(bx0, by1), (ax1, ay1)]
    pts.append((ax0, ay1))
    out = []
    for p in pts:                                           # drop repeated points (equal depths)
        if not out or (abs(out[-1][0] - p[0]) > 1e-9 or abs(out[-1][1] - p[1]) > 1e-9):
            out.append(p)
    return [out]


# ---- the assumed observation models (ASSUMPTIONS, not measurements of any provider) --------------------------------
# offset_m: std. dev. per axis of the systematic shift of a source's drawing at one site (georeferencing);
# vertex_m: std. dev. per axis of each vertex; rot_deg / scale: std. dev. of a rotation / an isotropic scale about
# the centroid; regularise: probability the drawing is the building's oriented bounding rectangle (ML regularisation);
# simplify: probability one vertex is dropped (manual generalisation); height: probability a height is reported;
# confidence: range of a reported detection confidence, or None when the source reports none.
SOURCES = {
    "survey_ref": {"offset_m": 0.10, "vertex_m": 0.05, "rot_deg": 0.0, "scale": 0.000, "regularise": 0.00, "simplify": 0.00,
                   "height": 0.90, "confidence": None, "what": "field / cadastral survey: decimetre accuracy, true shape"},
    "sat_ml_a": {"offset_m": 1.00, "vertex_m": 0.45, "rot_deg": 1.5, "scale": 0.030, "regularise": 0.35, "simplify": 0.00,
                 "height": 0.00, "confidence": (0.65, 0.95), "what": "ML footprints from sub-metre imagery, with a confidence"},
    "sat_ml_b": {"offset_m": 2.00, "vertex_m": 0.70, "rot_deg": 2.5, "scale": 0.060, "regularise": 0.55, "simplify": 0.00,
                 "height": 0.40, "confidence": None, "what": "ML footprints, coarser georeferencing, regularised, some heights"},
    "osm_like": {"offset_m": 0.80, "vertex_m": 0.50, "rot_deg": 1.0, "scale": 0.020, "regularise": 0.05, "simplify": 0.30,
                 "height": 0.10, "confidence": None, "what": "volunteered manual digitising: generalised outlines"},
}
CROSS_SOURCE_PAIRS = [("sat_ml_a", "sat_ml_b"), ("sat_ml_a", "osm_like"), ("sat_ml_b", "osm_like"), ("survey_ref", "sat_ml_a"),
                      ("survey_ref", "sat_ml_b"), ("survey_ref", "osm_like")]

# origin: lon, lat of the profile's area; error: multiplier of every source's positional error there; sizes in metres;
# gap: range of the distance between neighbours; large: probability of a large structure; crs: how often a side of a
# pair is delivered in another CRS than EPSG:32737 (4326, 3857, 32736).
PROFILES = {
    "dense_urban": {"origin": (36.8219, -1.2864), "error": 1.0, "side": (8.0, 30.0), "gap": (0.0, 3.0), "large": 0.10,
                    "shapes": {"rect": 0.55, "L": 0.25, "T": 0.10, "courtyard": 0.10}, "storeys": (1, 12), "crs_other": 0.30,
                    "what": "regular blocks, shared walls and narrow passages, multi-storey, some large footprints (Nairobi CBD-like)"},
    "dense_irregular": {"origin": (36.7870, -1.3133), "error": 1.25, "side": (3.0, 9.0), "gap": (0.0, 1.5), "large": 0.02,
                        "shapes": {"rect": 0.35, "irregular": 0.50, "L": 0.15}, "storeys": (1, 2), "crs_other": 0.30,
                        "what": "small, irregular, closely packed, randomly oriented structures (informal-settlement-like)"},
    "periurban_rural": {"origin": (36.0700, -0.3030), "error": 1.6, "side": (6.0, 18.0), "gap": (4.0, 60.0), "large": 0.18,
                        "shapes": {"rect": 0.50, "L": 0.20, "U": 0.10, "irregular": 0.10, "courtyard": 0.10}, "storeys": (1, 3),
                        "crs_other": 0.40,
                        "what": "sparse homesteads, farm buildings and large sheds; poorer georeferencing; 3° from the "
                                "central meridian and next to the UTM 36S / 37S boundary (Nakuru-like)"},
}

# pairs per 600 of a profile, by scenario (scaled to --pairs-per-profile; the remainder goes to same_cross_source)
SCENARIOS = {
    #                               urban  irregular  rural
    "same_cross_source":            (140,     140,     170),
    "same_within_source_duplicate": (30,       35,      25),
    "same_new_release":             (50,       45,      55),
    "same_changed_footprint":       (30,       25,      35),
    "same_difficult_geometry":      (40,       40,      40),
    "different_shared_wall":        (90,      100,      30),
    "different_near_neighbour":     (50,       70,      60),
    "different_far":                (30,       25,      55),
    "different_replacement":        (30,       25,      30),
    "different_inside_larger":      (10,       10,      15),
    "partial_one_outline_two_buildings": (40,  40,      30),
    "partial_part_of_building":     (20,       15,      20),
    "partial_merge_event":          (10,        8,      10),
    "partial_split_event":          (10,        7,      10),
    "not_comparable":               (20,       15,      15),
}
OTHER_CRS = (4326, 3857, 32736)


class World:
    """One profile's generator state: a seeded RNG, the next free site and the next building id."""

    def __init__(self, profile: str, seed: int):
        self.profile, self.p = profile, PROFILES[profile]
        self.rng = random.Random(f"{GENERATOR}/{VERSION}/{seed}/{profile}")   # nosec B311  # seeded on purpose — the same seed must give the same fixture
        self.origin = utm_forward(*self.p["origin"], METRIC_SRID)
        self.site_no = 0
        self.building_no = 0

    # -- the world ---------------------------------------------------------------------------------------------------
    def building_id(self) -> str:
        self.building_no += 1
        return f"{self.profile}:b{self.building_no:06d}"

    def dims(self, large=None):
        r, (lo, hi) = self.rng, self.p["side"]
        if large is None:
            large = r.random() < self.p["large"]
        if large:
            return r.uniform(30, 120), r.uniform(20, 60), True
        return r.uniform(lo, hi), r.uniform(lo, hi), False

    def shape(self, w, h, kind=None):
        """A footprint of about w × h with its lower-left corner at the origin of the site frame."""
        r = self.rng
        if kind is None:
            kinds, weights = zip(*self.p["shapes"].items())
            kind = r.choices(kinds, weights)[0]
        if min(w, h) < 4.5 and kind in ("L", "T", "U", "courtyard"):
            kind = "rect"                                    # too small for a notch that a drawing could show
        if kind == "rect":
            return rect(0, 0, w, h), kind
        if kind == "L":
            a, b = w * r.uniform(0.35, 0.65), h * r.uniform(0.35, 0.65)
            return [[(0, 0), (w, 0), (w, b), (a, b), (a, h), (0, h)]], kind
        if kind == "T":
            a, b = w * r.uniform(0.25, 0.4), h * r.uniform(0.35, 0.6)
            return [[(0, 0), (w, 0), (w, b), (w - a, b), (w - a, h), (a, h), (a, b), (0, b)]], kind
        if kind == "U":
            a, b = w * r.uniform(0.25, 0.35), h * r.uniform(0.4, 0.65)
            return [[(0, 0), (w, 0), (w, h), (w - a, h), (w - a, h - b), (a, h - b), (a, h), (0, h)]], kind
        if kind == "courtyard":
            m = min(w, h) * r.uniform(0.22, 0.32)
            return [[(0, 0), (w, 0), (w, h), (0, h)], [(m, m), (m, h - m), (w - m, h - m), (w - m, m)]], kind
        n = r.randint(5, 8)                                  # irregular: a convex-ish polygon around the centre
        cx, cy = w / 2, h / 2
        angles = sorted(r.uniform(0, 2 * math.pi) for _ in range(n))
        ring = [(cx + (w / 2) * r.uniform(0.7, 1.0) * math.cos(t), cy + (h / 2) * r.uniform(0.7, 1.0) * math.sin(t)) for t in angles]
        return [ring], "irregular"

    def height(self):
        lo, hi = self.p["storeys"]
        return 3.0 * self.rng.randint(lo, hi) + self.rng.uniform(0.0, 1.0)

    # -- an observation: one source's drawing of a true outline ------------------------------------------------------
    def offset(self, source: str):
        s = SOURCES[source]["offset_m"] * self.p["error"]
        return self.rng.gauss(0, s), self.rng.gauss(0, s)

    def observe(self, poly, source: str, shift=None, allow_regularise=True):
        r, m, k = self.rng, SOURCES[source], self.p["error"]
        outer = list(poly[0])
        holes = [list(h) for h in poly[1:]]
        tags = []
        if allow_regularise and r.random() < m["regularise"]:
            x0, y0, x1, y1 = bbox(outer)
            outer, holes = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], []
            tags.append("regularised")
        elif len(outer) > 4 and r.random() < m["simplify"]:
            outer.pop(r.randrange(len(outer)))
            tags.append("simplified")
        if holes and r.random() < 0.5:
            holes = []                                       # many sources do not draw courtyards
            tags.append("hole_dropped")
        out = [outer] + holes
        _, c = area_centroid(outer)
        scale = 1 + r.gauss(0, m["scale"])
        out = transform(out, lambda x, y: (c[0] + (x - c[0]) * scale, c[1] + (y - c[1]) * scale))
        out = rotate(out, r.gauss(0, m["rot_deg"]), c)
        sv = m["vertex_m"] * k
        out = [[(x + r.gauss(0, sv), y + r.gauss(0, sv)) for x, y in ring] for ring in out]
        dx, dy = shift if shift is not None else self.offset(source)
        return transform(out, lambda x, y: (x + dx, y + dy)), tags

    def attributes(self, source: str, true_height: float):
        r, m = self.rng, SOURCES[source]
        h = round(true_height + r.gauss(0, 0.8), 2) if r.random() < m["height"] else None
        c = round(r.uniform(*m["confidence"]), 3) if m["confidence"] else None
        return h, c

    # -- placing a site in the world and writing geometry ------------------------------------------------------------
    def site(self):
        """Angle and position of the next site: sites lie on a lattice so that pairs never interfere."""
        self.site_no += 1
        cols = 40
        spacing = 400.0
        angle = self.rng.uniform(0, 360) if self.profile != "dense_urban" else self.rng.choice((0, 0, 17, 17, 90, 62))
        return angle, (self.origin[0] + (self.site_no % cols) * spacing, self.origin[1] + (self.site_no // cols) * spacing)

    def ewkt(self, poly, angle, at, srid=METRIC_SRID, multi=None) -> str:
        def ring_text(ring):
            pts = [to_srid(x + at[0], y + at[1], srid) for x, y in rotate([ring], angle, (0.0, 0.0))[0]]
            nd = 9 if srid == 4326 else 3
            pts.append(pts[0])
            return "(" + ", ".join(f"{x:.{nd}f} {y:.{nd}f}" for x, y in pts) + ")"
        if multi is not None:
            return f"SRID={srid};MULTIPOLYGON(" + ", ".join("(" + ", ".join(ring_text(r) for r in part) + ")" for part in multi) + ")"
        return f"SRID={srid};POLYGON(" + ", ".join(ring_text(r) for r in poly) + ")"

    def pick_srid(self) -> int:
        return self.rng.choice(OTHER_CRS) if self.rng.random() < self.p["crs_other"] else METRIC_SRID


# ---- scenarios: each returns the two drawings in the SITE frame and the true buildings each depicts -----------------
def _neighbours(w: World, gap_range=None, same_depth=None):
    """Two true buildings side by side: X at the origin, Y to its right after a gap."""
    r = w.rng
    wx, hx, large = w.dims()
    wy, hy, _ = w.dims(large=False)
    if same_depth is None:
        same_depth = r.random() < 0.5
    if same_depth:
        hy = hx
    lo, hi = gap_range if gap_range is not None else w.p["gap"]
    gap = r.uniform(lo, hi)
    x = rect(0, 0, wx, hx)
    y0 = 0.0 if same_depth else r.uniform(0, max(0.0, hx - hy)) if hy < hx else 0.0
    y = rect(wx + gap, y0, wx + gap + wy, y0 + hy)
    return x, y, gap, large


def _sources(w: World, cross=True):
    r = w.rng
    if cross:
        a, b = r.choice(CROSS_SOURCE_PAIRS)
        return (a, b) if r.random() < 0.5 else (b, a)
    s = r.choice(("sat_ml_a", "sat_ml_b", "osm_like"))
    return s, s


def sc_same_cross_source(w):
    wd, h, large = w.dims()
    poly, kind = w.shape(wd, h)
    sa, sb = _sources(w)
    (a, ta), (b, tb) = w.observe(poly, sa), w.observe(poly, sb)
    bid = w.building_id()
    return {"a": a, "b": b, "a_ids": [bid], "b_ids": [bid], "sources": (sa, sb), "releases": ("r1", "r1"), "relation": "identical_building",
            "tags": [f"shape:{kind}"] + (["large"] if large else []) + ta + tb, "heights_of": (bid, bid)}


def sc_same_within_source_duplicate(w):
    wd, h, large = w.dims()
    poly, kind = w.shape(wd, h)
    s, _ = _sources(w, cross=False)
    shift = w.offset(s)                                      # one source, one georeferencing: the same systematic shift
    (a, ta), (b, tb) = w.observe(poly, s, shift), w.observe(poly, s, (shift[0] + w.rng.gauss(0, 0.15), shift[1] + w.rng.gauss(0, 0.15)))
    bid = w.building_id()
    return {"a": a, "b": b, "a_ids": [bid], "b_ids": [bid], "sources": (s, s), "releases": ("r1", "r1"),
            "relation": "duplicate_record_in_one_source", "tags": [f"shape:{kind}", "within_source"] + ta + tb, "heights_of": (bid, bid)}


def sc_same_new_release(w):
    wd, h, large = w.dims()
    poly, kind = w.shape(wd, h)
    s, _ = _sources(w, cross=False)
    (a, ta), (b, tb) = w.observe(poly, s), w.observe(poly, s)        # a new release: re-detected, a new georeferencing draw
    bid = w.building_id()
    return {"a": a, "b": b, "a_ids": [bid], "b_ids": [bid], "sources": (s, s), "releases": ("r1", "r2"), "relation": "same_building_new_release",
            "tags": [f"shape:{kind}", "temporal_update"] + (["large"] if large else []) + ta + tb, "heights_of": (bid, bid)}


def sc_same_changed_footprint(w):
    """The building was EXTENDED between two releases: the same identity, a larger footprint."""
    r = w.rng
    wd, h, large = w.dims()
    annex_w = wd * r.uniform(0.2, 0.6)
    annex_h = h * r.uniform(0.5, 1.0)
    before = rect(0, 0, wd, h)
    after = union_outline((0, 0, wd, h), (wd, 0, wd + annex_w, annex_h))
    sa, sb = _sources(w, cross=r.random() < 0.5)
    (a, ta), (b, tb) = w.observe(before, sa), w.observe(after, sb, allow_regularise=False)
    bid = w.building_id()
    return {"a": a, "b": b, "a_ids": [bid], "b_ids": [bid], "sources": (sa, sb), "releases": ("r1", "r2"), "relation": "same_building_extended",
            "tags": ["changed_footprint", "temporal_update", f"area_added:{annex_w * annex_h / (wd * h):.2f}"] + ta + tb, "heights_of": (bid, bid)}


def sc_same_difficult_geometry(w):
    """The same building, one side delivered as difficult geometry: multipart, self-intersecting, with a spike, with
    repeated vertices or with a courtyard only one source draws."""
    r = w.rng
    wd, h, large = w.dims()
    kind = r.choice(("multipart", "bowtie", "spike", "repeated_vertices", "courtyard"))
    poly = w.shape(wd, h, "courtyard")[0] if kind == "courtyard" else rect(0, 0, wd, h)
    sa, sb = _sources(w)
    (a, ta), (b, tb) = w.observe(poly, sa, allow_regularise=False), w.observe(poly, sb)
    out = {"a_ids": None, "sources": (sa, sb), "releases": ("r1", "r1"), "relation": "identical_building", "b": b}
    multi = None
    if kind == "multipart":                                  # drawn as two parts that meet along a line
        f = r.uniform(0.35, 0.65)
        shift = w.offset(sa)
        p1, _ = w.observe(rect(0, 0, wd * f, h), sa, shift, allow_regularise=False)
        p2, _ = w.observe(rect(wd * f, 0, wd, h), sa, shift, allow_regularise=False)
        multi, a = [p1, p2], p1
    elif kind == "bowtie":                                   # two vertices in the wrong order: a self-intersecting ring
        ring = list(a[0])
        ring[1], ring[2] = ring[2], ring[1]
        a = [ring]
    elif kind == "spike":                                    # a zero-width spike out of one edge
        ring = list(a[0])
        (x0, y0), (x1, y1) = ring[0], ring[1]
        mx, my = (x0 + x1) / 2, (y0 + y1) / 2
        ring[1:1] = [(mx, my), (mx + r.uniform(-0.2, 0.2), my - r.uniform(2, 6)), (mx, my)]
        a = [ring]
    elif kind == "repeated_vertices":
        ring = []
        for p in a[0]:
            ring += [p, p]
        a = [ring]
    bid = w.building_id()
    out.update(a=a, a_multi=multi, a_ids=[bid], b_ids=[bid], heights_of=(bid, bid),
               tags=["difficult_geometry", f"geometry:{kind}"] + (["multipart"] if multi else []) + (["invalid_ring"] if kind in ("bowtie", "spike") else []) + ta + tb)
    return out


def sc_different_shared_wall(w):
    x, y, gap, large = _neighbours(w, gap_range=(0.0, 0.0))
    sa, sb = _sources(w)
    (a, ta), (b, tb) = w.observe(x, sa), w.observe(y, sb)
    ia, ib = w.building_id(), w.building_id()
    return {"a": a, "b": b, "a_ids": [ia], "b_ids": [ib], "sources": (sa, sb), "releases": ("r1", "r1"), "relation": "neighbours",
            "tags": ["shared_wall", "hard_negative", "gap:0.00"] + ta + tb, "heights_of": (ia, ib)}


def sc_different_near_neighbour(w):
    lo, hi = w.p["gap"]
    x, y, gap, large = _neighbours(w, gap_range=(max(0.2, lo), max(0.5, min(hi, 3.0 if w.profile != "periurban_rural" else 8.0))))
    sa, sb = _sources(w)
    (a, ta), (b, tb) = w.observe(x, sa), w.observe(y, sb)
    ia, ib = w.building_id(), w.building_id()
    return {"a": a, "b": b, "a_ids": [ia], "b_ids": [ib], "sources": (sa, sb), "releases": ("r1", "r1"), "relation": "neighbours",
            "tags": ["near_neighbour", "hard_negative", f"gap:{gap:.2f}"] + ta + tb, "heights_of": (ia, ib)}


def sc_different_far(w):
    lo, hi = w.p["gap"]
    x, y, gap, large = _neighbours(w, gap_range=(max(12.0, hi), max(25.0, 2 * hi)))
    sa, sb = _sources(w)
    (a, ta), (b, tb) = w.observe(x, sa), w.observe(y, sb)
    ia, ib = w.building_id(), w.building_id()
    return {"a": a, "b": b, "a_ids": [ia], "b_ids": [ib], "sources": (sa, sb), "releases": ("r1", "r1"), "relation": "unrelated",
            "tags": ["far", f"gap:{gap:.2f}"] + ta + tb, "heights_of": (ia, ib)}


def sc_different_replacement(w):
    """X was demolished and ANOTHER structure built on the site: a new identity (lineage: demolished, replaced_by)."""
    r = w.rng
    wd, h, large = w.dims()
    old = rect(0, 0, wd, h)
    nw, nh = wd * r.uniform(0.6, 1.5), h * r.uniform(0.6, 1.5)
    dx, dy = r.uniform(-0.3, 0.3) * wd, r.uniform(-0.3, 0.3) * h
    new, kind = w.shape(nw, nh)
    new = rotate(transform(new, lambda x, y: (x + dx, y + dy)), r.uniform(-12, 12), (dx + nw / 2, dy + nh / 2))
    sa, sb = _sources(w, cross=r.random() < 0.5)
    (a, ta), (b, tb) = w.observe(old, sa), w.observe(new, sb)
    ia, ib = w.building_id(), w.building_id()
    return {"a": a, "b": b, "a_ids": [ia], "b_ids": [ib], "sources": (sa, sb), "releases": ("r1", "r2"), "relation": "demolished_and_replaced",
            "tags": ["replacement", "temporal_update", "hard_negative", f"shape:{kind}"] + ta + tb, "heights_of": (ia, ib)}


def sc_different_inside_larger(w):
    """A small separate structure standing in the courtyard of — or tight against — a much larger one."""
    r = w.rng
    wd, h, _ = w.dims(large=True)
    big, _ = w.shape(wd, h, "courtyard")
    hx0, hy0 = big[1][0]
    hx1, hy1 = big[1][2]
    sw, sh = min(r.uniform(2.5, 6), (hx1 - hx0) * 0.8), min(r.uniform(2.5, 6), (hy1 - hy0) * 0.8)
    sx, sy = r.uniform(hx0, hx1 - sw), r.uniform(hy0, hy1 - sh)
    small = rect(sx, sy, sx + sw, sy + sh)
    sa, sb = _sources(w)
    (a, ta), (b, tb) = w.observe(big, sa), w.observe(small, sb)      # a source that drops the courtyard covers the small one
    ia, ib = w.building_id(), w.building_id()
    return {"a": a, "b": b, "a_ids": [ia], "b_ids": [ib], "sources": (sa, sb), "releases": ("r1", "r1"), "relation": "small_structure_within_larger_outline",
            "tags": ["inside_larger", "hard_negative", "large"] + ta + tb, "heights_of": (ia, ib)}


def sc_partial_one_outline_two_buildings(w):
    """One source draws two adjoining buildings as ONE outline; the other draws one of them."""
    x, y, gap, large = _neighbours(w, gap_range=(0.0, 0.0))
    block = union_outline(bbox(x[0]), bbox(y[0]))
    sa, sb = _sources(w)
    which = w.rng.random() < 0.5
    (a, ta), (b, tb) = w.observe(block, sa, allow_regularise=False), w.observe(x if which else y, sb)
    ia, ib = w.building_id(), w.building_id()
    return {"a": a, "b": b, "a_ids": [ia, ib], "b_ids": [ia if which else ib], "sources": (sa, sb), "releases": ("r1", "r1"),
            "relation": "one_to_many", "tags": ["one_to_many", "shared_wall"] + ta + tb, "heights_of": (ia, ia if which else ib)}


def sc_partial_part_of_building(w):
    """One source drew only a PART of the building (a wing, a roof section) as a footprint of its own."""
    r = w.rng
    wd, h, large = w.dims()
    f = r.uniform(0.3, 0.6)
    whole, part = rect(0, 0, wd, h), rect(0, 0, wd * f, h)
    sa, sb = _sources(w)
    (a, ta), (b, tb) = w.observe(part, sa), w.observe(whole, sb)
    bid = w.building_id()
    return {"a": a, "b": b, "a_ids": [f"{bid}#part"], "b_ids": [bid], "sources": (sa, sb), "releases": ("r1", "r1"), "relation": "many_to_one",
            "tags": ["many_to_one", f"part_fraction:{f:.2f}"] + ta + tb, "heights_of": (bid, bid)}


def sc_partial_merge_event(w):
    """X and Y were physically joined into ONE new structure W: an old record of X against the record of W."""
    x, y, gap, large = _neighbours(w, gap_range=(0.0, 1.0), same_depth=True)
    bx, by = bbox(x[0]), bbox(y[0])
    merged = rect(bx[0], bx[1], by[2], bx[3])
    sa, sb = _sources(w, cross=w.rng.random() < 0.5)
    (a, ta), (b, tb) = w.observe(x, sa), w.observe(merged, sb)
    ia, ib, iw = w.building_id(), w.building_id(), w.building_id()
    return {"a": a, "b": b, "a_ids": [ia], "b_ids": [iw], "sources": (sa, sb), "releases": ("r1", "r2"), "relation": f"merge:{ia}+{ib}->{iw}",
            "tags": ["merge_event", "temporal_update"] + ta + tb, "heights_of": (ia, iw)}


def sc_partial_split_event(w):
    """X was divided into two separate structures: the old record of X against the record of one of them."""
    r = w.rng
    wd, h, large = w.dims()
    f = r.uniform(0.35, 0.65)
    whole, child = rect(0, 0, wd, h), rect(0, 0, wd * f - 0.15, h)
    sa, sb = _sources(w, cross=r.random() < 0.5)
    (a, ta), (b, tb) = w.observe(whole, sa), w.observe(child, sb)
    ia, c1, c2 = w.building_id(), w.building_id(), w.building_id()
    return {"a": a, "b": b, "a_ids": [ia], "b_ids": [c1], "sources": (sa, sb), "releases": ("r1", "r2"), "relation": f"split:{ia}->{c1}+{c2}",
            "tags": ["split_event", "temporal_update"] + ta + tb, "heights_of": (ia, c1)}


def sc_not_comparable(w):
    """One side is not a usable footprint. (What the record depicts is still a building: the truth is about the DATA.)"""
    r = w.rng
    wd, h, large = w.dims()
    poly = rect(0, 0, wd, h)
    sa, sb = _sources(w)
    (a, ta), (b, tb) = w.observe(poly, sa), w.observe(poly, sb)
    bid = w.building_id()
    return {"a": a, "b": b, "a_ids": [bid], "b_ids": [bid], "sources": (sa, sb), "releases": ("r1", "r1"), "relation": "unusable_geometry",
            "tags": ["unusable_geometry"], "heights_of": (bid, bid),
            "unusable": r.choice(("empty", "unknown_srid", "point", "line", "zero_area"))}


BUILDERS = {name: globals()["sc_" + name] for name in SCENARIOS}
TRUTH = {name: name.split("_")[0] if not name.startswith("not_") else "not_comparable" for name in SCENARIOS}


def generate(pairs_per_profile: int = 600, seed: int = DEFAULT_SEED) -> list[dict]:
    pairs = []
    for col, profile in enumerate(PROFILES):
        w = World(profile, seed)
        plan = []
        for name, weights in SCENARIOS.items():
            plan += [name] * round(weights[col] * pairs_per_profile / 600)
        plan += ["same_cross_source"] * max(0, pairs_per_profile - len(plan))
        plan = plan[:pairs_per_profile]
        w.rng.shuffle(plan)
        heights: dict[str, float] = {}
        for n, name in enumerate(plan, start=1):
            s = BUILDERS[name](w)
            angle, at = w.site()
            srid_a, srid_b = w.pick_srid(), w.pick_srid()
            a_wkt = w.ewkt(s["a"], angle, at, srid_a, multi=s.get("a_multi"))
            b_wkt = w.ewkt(s["b"], angle, at, srid_b)
            tags = list(s["tags"])
            if "unusable" in s:
                kind = s["unusable"]
                x, y = to_srid(at[0], at[1], srid_a)
                a_wkt = {"empty": f"SRID={srid_a};POLYGON EMPTY",
                         "unknown_srid": a_wkt.replace(f"SRID={srid_a};", "SRID=0;"),
                         "point": f"SRID={srid_a};POINT({x:.6f} {y:.6f})",
                         "line": f"SRID={srid_a};LINESTRING({x:.6f} {y:.6f}, {x + 1e-4:.6f} {y + 1e-4:.6f})",
                         "zero_area": f"SRID={srid_a};POLYGON(({x:.6f} {y:.6f}, {x + 1e-4:.6f} {y:.6f}, {x + 2e-4:.6f} {y:.6f}, {x:.6f} {y:.6f}))"}[kind]
                tags.append(f"unusable:{kind}")
            for srid in {srid_a, srid_b} - {METRIC_SRID}:
                tags.append(f"crs:{srid}")
            if srid_a != srid_b:
                tags.append("mixed_crs")
            ha_id, hb_id = s["heights_of"]
            for bid in (ha_id, hb_id):
                heights.setdefault(bid, w.height())
            (ha, ca), (hb, cb) = w.attributes(s["sources"][0], heights[ha_id]), w.attributes(s["sources"][1], heights[hb_id])
            if ha is None or hb is None:
                tags.append("height_missing")
            if ca is None and cb is None:
                tags.append("confidence_missing")
            pairs.append({
                "pair_id": f"{profile}:{n:05d}", "profile": profile, "scenario": name, "truth": TRUTH[name], "relation": s["relation"],
                "a_true_buildings": s["a_ids"], "b_true_buildings": s["b_ids"],
                "a_source": s["sources"][0], "b_source": s["sources"][1], "a_release": s["releases"][0], "b_release": s["releases"][1],
                "a_srid": 0 if "unknown_srid" in a_wkt[:8] or a_wkt.startswith("SRID=0;") else srid_a, "b_srid": srid_b,
                "a_height_m": ha, "b_height_m": hb, "a_confidence": ca, "b_confidence": cb,
                "conditions": sorted(set(tags)), "a_ewkt": a_wkt, "b_ewkt": b_wkt})
    return pairs


def check_labels(pairs: list[dict]) -> None:
    """The label is a function of the depicted true buildings and their recorded relation — verified here against the
    construction, without looking at any geometry."""
    for p in pairs:
        a, b = set(p["a_true_buildings"]), set(p["b_true_buildings"])
        base_a, base_b = {x.split("#")[0] for x in a}, {x.split("#")[0] for x in b}
        lineage = p["relation"].split(":")[0] in ("merge", "split")
        if p["truth"] == "not_comparable":
            want = "not_comparable"
        elif a == b and len(a) == 1:
            want = "same"
        elif (base_a & base_b) or lineage:
            want = "partial"
        else:
            want = "different"
        if want != p["truth"]:
            raise AssertionError(f"{p['pair_id']}: scenario {p['scenario']} is labelled {p['truth']}, its true buildings say {want}")


def serialise(pairs: list[dict]) -> bytes:
    return ("\n".join(json.dumps(p, sort_keys=True, separators=(",", ":"), ensure_ascii=False) for p in pairs) + "\n").encode("utf-8")


def manifest(pairs: list[dict], data: bytes, pairs_per_profile: int, seed: int) -> dict:
    def count(key):
        out: dict = {}
        for p in pairs:
            for v in (p[key] if isinstance(p[key], list) else [p[key]]):
                out[v] = out.get(v, 0) + 1
        return dict(sorted(out.items()))
    by_profile: dict = {}
    for p in pairs:
        d = by_profile.setdefault(p["profile"], {"pairs": 0, "by_truth": {}, "by_scenario": {}})
        d["pairs"] += 1
        d["by_truth"][p["truth"]] = d["by_truth"].get(p["truth"], 0) + 1
        d["by_scenario"][p["scenario"]] = d["by_scenario"].get(p["scenario"], 0) + 1
    conditions = count("conditions")
    return {
        "generator": GENERATOR, "version": VERSION, "seed": seed, "pairs_per_profile": pairs_per_profile,
        "label": "SYNTHETIC — invented buildings and ASSUMED error models; not real data, not a measurement of any provider",
        "ground_truth": "by construction: the label follows from which invented true buildings each observation depicts "
                        "(same set of one / overlapping sets or a split-merge lineage / disjoint); no geometry is compared and "
                        "nothing of the matcher is used (see the module docstring)",
        "pairs": len(pairs), "sha256_pairs_jsonl": hashlib.sha256(data).hexdigest(), "bytes_pairs_jsonl": len(data),
        "by_profile": by_profile, "by_truth": count("truth"), "by_scenario": count("scenario"),
        "by_condition": {k: v for k, v in conditions.items() if ":" not in k or k.startswith(("crs:", "geometry:", "unusable:", "shape:"))},
        "source_pairs": count("a_source"), "crs": {"metric": METRIC_SRID, "a_srid": count("a_srid"), "b_srid": count("b_srid"),
                                                   "transformation": "this module's own Krüger-series UTM and Web-Mercator formulas"},
        "profiles": {k: {x: v[x] for x in ("what", "origin", "error", "side", "gap", "large", "shapes", "storeys", "crs_other")}
                     for k, v in PROFILES.items()},
        "sources": SOURCES, "scenario_weights_per_600": {k: dict(zip(PROFILES, v)) for k, v in SCENARIOS.items()},
        "python": sys.version.split()[0],
    }


def write(out: Path, pairs_per_profile: int = 600, seed: int = DEFAULT_SEED) -> dict:
    pairs = generate(pairs_per_profile, seed)
    check_labels(pairs)
    data = serialise(pairs)
    out.mkdir(parents=True, exist_ok=True)
    (out / "pairs.jsonl").write_bytes(data)
    m = manifest(pairs, data, pairs_per_profile, seed)
    (out / "manifest.json").write_text(json.dumps(m, indent=1, sort_keys=True) + "\n")
    return m


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--pairs-per-profile", type=int, default=600)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    a = ap.parse_args(argv)
    if a.pairs_per_profile < 60:
        raise SystemExit("--pairs-per-profile is at least 60 (every scenario must occur)")
    m = write(a.out, a.pairs_per_profile, a.seed)
    print(json.dumps({k: m[k] for k in ("generator", "version", "seed", "pairs", "sha256_pairs_jsonl", "by_truth")}, indent=1))
    print(json.dumps({k: v["by_truth"] for k, v in m["by_profile"].items()}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
