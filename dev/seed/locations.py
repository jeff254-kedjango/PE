"""The GEOGRAPHIC development location source (twin virtualenv: numpy + PE.twin.tiles3d) — DEVELOPMENT ONLY.

What it does. It places each seeded shop at an INTERIOR POINT of a GENUINE M4 building-candidate footprint, inside
the GENUINE ADM1 boundary of the shop's county, and writes a placement PLAN (JSON) that the Commerce phase sends
through the normal shop-location API (PATCH /shops/{id}/location — validation and location_status apply as for any
owner) and records in ``dev_shop_placements`` (a simulated placement — never a building link).

Inputs (all read-only):
  * the M6 LoD1 tileset of M4 run m4run-315a9a014dfc261d (~/.local/share/pe-m6-tiles/...) — the surviving copy of the
    complete M4 candidate geometry (4 563 860 candidates). Only an ALLOWLISTED tileset is accepted (ALLOWLIST: the
    manifest's sha256 as recorded in its build-report.json, the processing run, the format, identity scope 'none').
    Only LEAF tiles are read (a leaf holds every building of its area; inner tiles repeat the largest), one tile at a
    time (bounded memory); a candidate is keyed by its building_ref (= candidate_id: identity scope none — NO wsp_id
    exists, and none is ever made from it).
  * the twin database (read-only transactions only): the accepted M3 ADM1 boundaries (geoBoundaries,
    ``m3.geoboundaries_ken_adm1``: Mombasa KE-28, Nairobi KE-30, Nakuru KE-31) loaded with ``python -m
    PE.twin.ingest_m3``. Every containment test is PostGIS ``ST_Contains`` on those geometries; the first point of a
    candidate is PostGIS ``ST_PointOnSurface`` of its footprint.

Derivation caveat (recorded in the plan and in placement_method): a footprint here is the M4 representative footprint
AS STORED IN THE TILE — vertex positions rounded to float32 in the tile-local east-north-up frame, vertices closer
than 5 mm (or 4 float32 steps) merged and near-collinear vertices dropped (twin/tiles3d/mesh.py). It is converted back
to WGS 84 through the tile's absolute transform (twin/tiles3d/geodesy.py). Millimetre-level differences from the
inventory geometry are expected; the point is verified against THIS footprint.

Selection (deterministic, reproducible): per county, every eligible candidate (representative point inside the ADM1
county; footprint area ≥ ``min_area_m2``) gets the rank sha256(seed | candidate_id); the lowest ranks are taken in
order. County shares follow the counties' CANDIDATE INVENTORY COVERAGE (eligible candidates per county) unless
--county-weights overrides them. Every ``share_every``-th shop of a county shares a candidate that already holds a
shop (``share_groups``: alternately a building of ANOTHER business — several businesses in one building — and the
building of the shop before it), at a DISTINCT, independently verified interior point. EVERY point is verified:
inside its footprint, at least EDGE_CLEARANCE_M from its boundary, AND inside its county, with the whole footprint
inside the county (PostGIS); a candidate whose footprint is invalid or whose point fails is rejected (counted) and the
next one is taken. The verified point of the
plan is THE point of the shop: the Commerce phase sends exactly it through the shop-location API and writes exactly it
to ``dev_shop_placements`` — a footprint centroid is never substituted.

Refusals: production environment; the source not explicitly configured (PE_DEMO_SEED_LOCATION_SOURCE=m6-tiles and
PE_DEMO_SEED_M6_TILESET); a tileset not on the allowlist; the test-fixture source requested at the same time; a twin
without the accepted ADM1 boundaries of the three counties.
"""
from __future__ import annotations

import hashlib
import heapq
import json
import os
import time
from pathlib import Path

from PE.dev.seed import NAMESPACE_VERSION, safety
from PE.dev.seed.config import COUNTIES, ConfigError

SOURCE_NAME = "m6-tiles"
PLAN_FORMAT = "pe-dev-seed-location-plan/2"       # /2 (2026-12-17): the twin's footprint reader, edge clearance, multi-business buildings
# The tilesets this source accepts (build-report.json manifest_sha256 of the M6 full build of 2026-12-04).
ALLOWLIST = {
    "ddeffce9771add7ffff4f13ec457ec3d6c9983169e6bbef376642cd27c9d0ecd": {
        "processing_run_id": "m4run-315a9a014dfc261d", "format": "pe-m6-lod1-tileset/4", "identity_scope": "none"},
}
COUNTY_CODES = {"nairobi": "KE-30", "mombasa": "KE-28", "nakuru": "KE-31"}
BOUNDARY_SOURCE = "m3.geoboundaries_ken_adm1"
PLACEMENT_METHOD = "m6-lod1-footprint-interior-point/float32+5mm-simplified"
DERIVATION_CAVEAT = ("footprint = the M4 representative footprint as stored in the M6 LoD1 leaf tile: float32 "
                     "tile-local ENU positions, vertices within 5 mm (or 4 float32 steps) merged and near-collinear "
                     "vertices dropped (twin/tiles3d/mesh.py), converted to WGS 84 through the tile's absolute "
                     "transform (twin/tiles3d/geodesy.py); the point is verified inside THIS footprint and inside the "
                     "genuine ADM1 county (PostGIS ST_Contains), at least 5 cm from the footprint's boundary. A "
                     "simulated development placement: the placement itself is not a building identity, not a wsp_id "
                     "and not a reference result — a seeded shop is linked only by the reference workflow, to the "
                     "DEVELOPMENT identity the twin issued for the candidate (twin/identity/development.py).")
DEFAULT_SEED = "pe-dev-seed-locations/v1"
DEFAULT_MIN_AREA_M2 = 20.0
DEFAULT_SHARE_EVERY = 10
# A shop point keeps this distance from its footprint's boundary: the development identity of the candidate carries the
# footprint after the M4 normalisation (coordinates on a 1e-7 degree grid, ~1.1 cm), and the SAME point must lie inside
# that geometry too (the reference workflow links a point inside exactly one building — never a near one).
EDGE_CLEARANCE_M = 0.05


# ----------------------------- configuration and refusals -----------------------------

def configured(env=os.environ) -> bool:
    return (env.get("PE_DEMO_SEED_LOCATION_SOURCE") or "").strip() == SOURCE_NAME


def check_config(env=os.environ) -> dict:
    """The explicit, allowlisted configuration — or Refused. Reads the manifest file only (no numpy)."""
    safety.refuse_production(env)
    source = (env.get("PE_DEMO_SEED_LOCATION_SOURCE") or "").strip()
    if source != SOURCE_NAME:
        raise safety.Refused(f"the geographic location source is used only when explicitly configured: "
                             f"PE_DEMO_SEED_LOCATION_SOURCE={SOURCE_NAME} (got {source or 'nothing'})")
    if (env.get("PE_DEMO_SEED_TEST_FIXTURE_LOCATIONS") or "") == "1":
        raise safety.Refused("the test-fixture location source and the m6-tiles source exclude each other")
    raw = (env.get("PE_DEMO_SEED_M6_TILESET") or "").strip()
    if not raw:
        raise safety.Refused("PE_DEMO_SEED_M6_TILESET (the M6 tileset directory) is required by the m6-tiles source")
    root = Path(raw).expanduser().resolve()
    manifest = root / "tileset-manifest.json"
    if not manifest.is_file():
        raise safety.Refused(f"{root}: no tileset-manifest.json — not an M6 tileset")
    sha = hashlib.sha256(manifest.read_bytes()).hexdigest()
    allowed = ALLOWLIST.get(sha)
    if allowed is None:
        raise safety.Refused(f"{root}: tileset manifest sha256 {sha[:16]}… is not on the location-source allowlist")
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    if doc.get("format") != allowed["format"] or doc.get("input", {}).get("processing_run_id") != \
            allowed["processing_run_id"] or doc.get("identity", {}).get("scope") != allowed["identity_scope"]:
        raise safety.Refused(f"{root}: the manifest does not describe the allowlisted build")
    limit = (env.get("PE_DEMO_SEED_M6_MAX_LEAF_TILES") or "").strip()
    return {"root": str(root), "manifest_sha256": sha, "processing_run_id": allowed["processing_run_id"],
            "format": allowed["format"], "manifest": doc,
            "max_leaf_tiles": int(limit) if limit else None,
            "seed": (env.get("PE_DEMO_SEED_LOCATION_SEED") or DEFAULT_SEED).strip(),
            "min_area_m2": float(env.get("PE_DEMO_SEED_LOCATION_MIN_AREA_M2") or DEFAULT_MIN_AREA_M2),
            "share_every": int(env.get("PE_DEMO_SEED_LOCATION_SHARE_EVERY") or DEFAULT_SHARE_EVERY)}


def plan_key(cfg: dict, targets: dict, weights_spec, twin_spec) -> str:
    doc = {"ns": NAMESPACE_VERSION, "fmt": PLAN_FORMAT, "sha": cfg["manifest_sha256"], "targets": targets,
           "weights": weights_spec, "seed": cfg["seed"], "min_area": cfg["min_area_m2"],
           "share": cfg["share_every"], "limit": cfg["max_leaf_tiles"],
           "twin": [twin_spec.host, twin_spec.port, twin_spec.database]}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:16]


def plan_path(state_dir: str, key: str) -> Path:
    return Path(state_dir) / "locations" / f"plan-{key}.json"


def load_plan(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("format") != PLAN_FORMAT or data.get("tileset", {}).get("manifest_sha256") not in ALLOWLIST:
        raise safety.Refused(f"{path}: not a location plan of an allowlisted tileset")
    if data.get("status") != "complete":
        raise safety.Refused(f"{path}: the location plan is not complete ({data.get('status')})")
    return data


# ----------------------------- the twin: genuine ADM1 counties (read-only) -----------------------------

COUNTY_SQL = """
SELECT DISTINCT ON (u.code) u.code, u.name, v.boundary_uid::text, v.version, v.legal_status, p.source_id,
       ST_IsValid(v.geom), ST_Area(v.geom::geography) / 1e6
  FROM admin_boundary_version v
  JOIN admin_unit u ON u.admin_unit_uid = v.admin_unit_uid
  JOIN provenance p ON p.provenance_uid = v.provenance_uid
 WHERE u.level = 'county' AND u.code = ANY(:codes) AND p.source_id = :src AND v.legal_status <> 'test_fixture'
 ORDER BY u.code, v.version DESC
"""


def counties(r: safety.ReadOnly) -> dict:
    from sqlalchemy import text
    rows = r.conn.execute(text(COUNTY_SQL), {"codes": list(COUNTY_CODES.values()), "src": BOUNDARY_SOURCE}).all()
    by_code = {row[0]: row for row in rows}
    out = {}
    for county, code in COUNTY_CODES.items():
        row = by_code.get(code)
        if row is None:
            raise safety.Refused(f"the target twin holds no accepted ADM1 boundary ({BOUNDARY_SOURCE}) of {county} "
                                 f"({code}): load the M3 bundle into the DISPOSABLE twin with python -m "
                                 "PE.twin.ingest_m3 <bundle> first")
        if not row[6]:
            raise safety.Refused(f"the ADM1 boundary of {county} is not a valid geometry")
        out[county] = {"code": code, "name": row[1], "boundary_uid": row[2], "version": row[3],
                       "legal_status": row[4], "source_id": row[5], "area_km2": round(float(row[7]), 1)}
    return out


_GEOM = "(SELECT geom FROM admin_boundary_version WHERE boundary_uid = CAST(:b AS uuid))"
ENVELOPE_INSIDE_SQL = f"SELECT ST_Contains({_GEOM}, ST_MakeEnvelope(:w, :s, :e, :n, 4326))"  # nosec B608 — constants
ENVELOPE_DISJOINT_SQL = f"SELECT NOT ST_Intersects({_GEOM}, ST_MakeEnvelope(:w, :s, :e, :n, 4326))"  # nosec B608
POINTS_INSIDE_SQL = (f"SELECT p.i FROM unnest(CAST(:x AS float8[]), CAST(:y AS float8[])) WITH ORDINALITY "  # nosec B608
                     f"AS p(x, y, i) WHERE ST_Contains({_GEOM}, ST_SetSRID(ST_MakePoint(p.x, p.y), 4326))")
# Per shop point: the footprint is valid, the point is inside it and inside the county (all PostGIS, read-only).
VERIFY_SQL = (f"SELECT p.i, ST_IsValid(f.g), ST_Contains(f.g, pt.g), ST_Contains({_GEOM}, pt.g), "  # nosec B608
              "ST_IsValid(f.g) AND ST_Distance(ST_Boundary(f.g)::geography, pt.g::geography) >= :clear, "
              f"ST_IsValid(f.g) AND ST_Contains({_GEOM}, f.g) "
              "FROM unnest(CAST(:w AS text[]), CAST(:x AS float8[]), CAST(:y AS float8[])) WITH ORDINALITY "
              "AS p(w, x, y, i) CROSS JOIN LATERAL (SELECT ST_GeomFromText(p.w, 4326) AS g) f "
              "CROSS JOIN LATERAL (SELECT ST_SetSRID(ST_MakePoint(p.x, p.y), 4326) AS g) pt ORDER BY p.i")
POINT_ON_SURFACE_SQL = ("SELECT p.i, ST_X(s.g), ST_Y(s.g) FROM unnest(CAST(:w AS text[])) WITH ORDINALITY AS p(w, i) "
                        "CROSS JOIN LATERAL (SELECT ST_PointOnSurface(ST_GeomFromText(p.w, 4326)) AS g) s ORDER BY p.i")


def verify_points(r: safety.ReadOnly, boundary_uid: str, items: list, *, clearance: bool = False) -> list:
    """items: [(footprint WKT, lng, lat)] → [(valid footprint, inside footprint, inside county)] — with
    ``clearance`` two more values: the point is at least EDGE_CLEARANCE_M from the footprint's boundary, and the
    WHOLE footprint lies inside the county (a footprint that straddles the ADM1 boundary is outside the processing
    extent of the development identity pathway's M4 run and would get no identity)."""
    from sqlalchemy import text
    out = []
    for lo in range(0, len(items), 500):
        part = items[lo:lo + 500]
        rows = r.conn.execute(text(VERIFY_SQL), {"b": boundary_uid, "w": [p[0] for p in part], "clear": EDGE_CLEARANCE_M,
                                                 "x": [float(p[1]) for p in part], "y": [float(p[2]) for p in part]}).all()
        out.extend(((bool(row[1]), bool(row[2]), bool(row[3]), bool(row[4]), bool(row[5])) if clearance
                    else (bool(row[1]), bool(row[2]), bool(row[3]))) for row in rows)
    return out


def share_groups(gs: list, share: int, business_of) -> list:
    """The shops of one county, grouped per candidate slot (one group = one building). Every ``share``-th shop joins
    an EXISTING group instead of opening one — alternately the most recent building that holds no shop of its own
    business (several BUSINESSES in one building) and the building of the shop before it (several shops in one
    building, usually of one business); until a county has its first multi-business building the first rule is tried
    on every turn. Deterministic; a county whose earlier shops are all of one business falls back to the second."""
    groups: list = []
    shared = 0
    several = False                                 # does a building with shops of several businesses exist yet?
    for j, g in enumerate(gs):
        if share and j % share == share - 1 and groups:
            target = None
            if shared % 2 == 0 or not several:
                b = business_of(g)
                target = next((grp for grp in reversed(groups) if all(business_of(x) != b for x in grp)), None)
            if target is not None:
                several = True
            (target if target is not None else groups[-1]).append(g)
            shared += 1
        else:
            groups.append([g])
    return groups


# ----------------------------- the tiles (numpy) -----------------------------

def _leaf_tiles(root: Path, county: str, limit=None) -> list:
    """[(uri, absolute 4x4 transform)] of the county's LEAF tiles, in uri order (the tree's external subtrees followed;
    the structural checks of twin/tiles3d/validate.py run on the way)."""
    from PE.twin.tiles3d import validate
    base = root / county
    doc = json.loads((base / "tileset.json").read_text(encoding="utf-8"))
    findings: list = []
    tree = validate.check_tileset_tree(doc, county, base, findings, follow=True, files=None)
    if findings:
        raise safety.Refused(f"{county}: the tileset tree has findings: {'; '.join(findings[:3])}")
    leaves = sorted((uri, abs_m) for uri, (abs_m, _region, leaf) in tree.items() if leaf and uri.endswith(".glb"))
    return leaves[:limit] if limit else leaves


def _enu(positions):
    """glTF axes (x = east, y = up, z = -north) → (east, north, up), float64."""
    import numpy as np
    p = np.asarray(positions, dtype=np.float64)
    return np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1)


def _to_lonlat(abs_m, enu):
    import numpy as np
    from PE.twin.tiles3d import geodesy
    m = np.asarray(abs_m, dtype=np.float64)
    ecef = enu @ m[:3, :3].T + m[:3, 3]
    lon, lat, _h = geodesy.ecef_to_geodetic(ecef)
    return lon, lat


def _tile_features(t, abs_m):
    """Per feature of a decoded tile: roof area (m²), the centroid of its largest roof triangle (lon, lat)."""
    import numpy as np
    idx = t.indices.astype(np.int64)
    fid = t.feature_ids.astype(np.int64)
    roof = (idx % 2 == 1).all(axis=1)
    ri = idx[roof]
    enu = _enu(t.positions)
    a, b, c = enu[ri[:, 0]], enu[ri[:, 1]], enu[ri[:, 2]]
    area = 0.5 * np.abs((b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1]))
    tf = fid[ri[:, 0]]
    total = np.bincount(tf, weights=area, minlength=t.count)
    order = np.lexsort((-area, tf))
    first = np.ones(len(order), dtype=bool)
    first[1:] = tf[order][1:] != tf[order][:-1]
    best = order[first]
    cent = np.zeros((t.count, 3))
    cent[tf[best]] = (a[best] + b[best] + c[best]) / 3.0
    lon, lat = _to_lonlat(abs_m, cent)
    return total, lon, lat


def footprint(t, abs_m, f: int):
    """The footprint of feature ``f`` as stored in the tile: (MULTIPOLYGON WKT in WGS 84, [(lon, lat) of roof
    triangle centroids, largest first], area m²). The rings come from the TWIN'S OWN reader of the M6 output
    (twin/urban/candidates.footprints: the wall edges a_foot → b_foot, exterior first, holes assigned) — the same
    function, and so the same doubles, the development identity pathway registers (twin/identity/development.py)."""
    import numpy as np
    from PE.twin.urban import candidates as CT
    polys = CT.footprints(t, np.asarray(abs_m, dtype=np.float64), only={int(f)}).get(int(f))
    if not polys:
        raise ValueError("no footprint ring")
    wkt = "MULTIPOLYGON(" + ", ".join(
        "(" + ", ".join("(" + ", ".join(f"{x!r} {y!r}" for x, y in ring) + ")" for ring in poly) + ")"
        for poly in polys) + ")"
    idx = t.indices.astype(np.int64)
    fid = t.feature_ids.astype(np.int64)
    mine = idx[fid[idx[:, 0]] == f]
    enu = _enu(t.positions)
    roof = mine[(mine % 2 == 1).all(axis=1)]
    a, b, c = enu[roof[:, 0]], enu[roof[:, 1]], enu[roof[:, 2]]
    area = 0.5 * np.abs((b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (c[:, 0] - a[:, 0]) * (b[:, 1] - a[:, 1]))
    order = np.argsort(-area, kind="stable")
    cent = (a[order] + b[order] + c[order]) / 3.0
    lon, lat = _to_lonlat(abs_m, cent)
    return wkt, list(zip(lon.tolist(), lat.tolist())), float(area.sum())


def _rank(seed: str, cid: str) -> int:
    return int.from_bytes(hashlib.sha256(f"{seed}|{cid}".encode()).digest()[:8], "big")


def _rss_mb() -> float:
    try:
        import resource
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
    except Exception:
        return -1.0


# ----------------------------- prepare: scan → coverage → selection → verified points → plan -----------------------

def prepare(env, cfg: dict, targets, weights_override, path: Path, log=print) -> dict:
    """Build and write the placement plan. Every database read is a read-only transaction on the twin."""
    import numpy as np
    from PE.dev.seed.plan import Layout
    from PE.twin.tiles3d import glb
    from sqlalchemy import text

    safety.install_network_guard()
    spec = safety.parse_target("twin", env.twin_url)
    root = Path(cfg["root"])
    started = time.monotonic()
    shops_needed = targets.shops
    pool_k = int(shops_needed * 1.25) + 50
    coverage, pools, leaf_abs, phase_seconds = {}, {}, {}, {}
    with safety.ReadOnly(spec) as r:
        cty = counties(r)
        twin_uid = r.scalar("SELECT instance_uid::text FROM twin_database_identity")
        t0 = time.monotonic()
        for county in COUNTIES:
            b = cty[county]["boundary_uid"]
            leaves = _leaf_tiles(root, county, cfg["max_leaf_tiles"])
            leaf_abs[county] = dict(leaves)
            total = inside = eligible = small = envelope_inside = envelope_out = 0
            heap: list = []
            members: set = set()
            for uri, abs_m in leaves:
                t = glb.decode((root / county / uri).read_bytes())
                if t.count == 0:
                    continue
                refs = t.refs()
                area, lon, lat = _tile_features(t, abs_m)
                total += t.count
                w, s, e, n = float(lon.min()), float(lat.min()), float(lon.max()), float(lat.max())
                q = {"b": b, "w": w, "s": s, "e": e, "n": n}
                if r.conn.execute(text(ENVELOPE_INSIDE_SQL), q).scalar():
                    ins = np.ones(t.count, dtype=bool)
                    envelope_inside += 1
                elif r.conn.execute(text(ENVELOPE_DISJOINT_SQL), q).scalar():
                    ins = np.zeros(t.count, dtype=bool)
                    envelope_out += 1
                else:
                    hit = r.conn.execute(text(POINTS_INSIDE_SQL), {"b": b, "x": lon.tolist(), "y": lat.tolist()}
                                         ).scalars().all()
                    ins = np.zeros(t.count, dtype=bool)
                    if hit:
                        ins[np.asarray(hit, dtype=np.int64) - 1] = True
                inside += int(ins.sum())
                ok = ins & (area >= cfg["min_area_m2"])
                small += int((ins & ~ok).sum())
                eligible += int(ok.sum())
                for k in np.nonzero(ok)[0].tolist():
                    cid = refs[k]
                    rk = _rank(cfg["seed"], cid)
                    if len(heap) >= pool_k and -heap[0][0] <= rk:
                        continue
                    if cid in members:
                        continue
                    heapq.heappush(heap, (-rk, cid, uri, k))
                    members.add(cid)
                    if len(heap) > pool_k:
                        members.discard(heapq.heappop(heap)[1])
            manifest_count = cfg["manifest"]["counties"][county]["candidates_in_county"]
            coverage[county] = {
                "code": cty[county]["code"], "leaf_tiles_read": len(leaves),
                "candidates_in_leaf_tiles": total, "candidates_in_tileset_manifest": manifest_count,
                "leaf_scan_complete": cfg["max_leaf_tiles"] is None,
                "duplicates_across_leaves": (total - manifest_count) if cfg["max_leaf_tiles"] is None else None,
                "representative_point_inside_adm1_county": inside,
                "outside_adm1_county": total - inside,
                "below_min_area": small, "eligible": eligible,
                "tiles_envelope_inside_county": envelope_inside, "tiles_envelope_outside_county": envelope_out}
            pools[county] = sorted(((-negr, cid, uri, k) for negr, cid, uri, k in heap))
            log(f"locations: {county}: {coverage[county]} (rss {_rss_mb()} MB)")
        phase_seconds["scan"] = round(time.monotonic() - t0, 1)

        # weights: candidate inventory coverage (eligible candidates per county), unless explicitly overridden
        if weights_override:
            weights, basis = dict(weights_override), "explicit (--county-weights)"
        else:
            weights = {c: coverage[c]["eligible"] for c in COUNTIES}
            basis = ("m6-coverage: eligible genuine M4 candidates inside each genuine ADM1 county "
                     "(candidate inventory coverage — not a census of admitted buildings)")
        if sum(weights.values()) <= 0:
            raise ConfigError("no eligible candidate in any county")
        layout = Layout.build(targets, weights=weights, county_basis=basis, listings_possible=True)
        by_county: dict = {c: [] for c in COUNTIES}
        for g in range(layout.shops):
            by_county[layout.shop_county(g)].append(g)

        # slots, points, verification
        t0 = time.monotonic()
        shops_out: dict = {}
        verification = {c: {"candidates_considered": 0, "candidates_selected": 0, "points_created": 0,
                            "rejected_invalid_footprint": 0, "rejected_outside_footprint": 0,
                            "rejected_outside_county": 0, "rejected_footprint_straddles_county": 0,
                            "rejected_too_close_to_edge": 0,
                            "rejected_unreadable": 0, "candidates_shared": 0,
                            "candidates_shared_by_several_businesses": 0,
                            "shops_planned": len(by_county[c])} for c in COUNTIES}
        share = max(cfg["share_every"], 0)
        for county in COUNTIES:
            gs = by_county[county]
            if not gs:
                continue
            groups = share_groups(gs, share, lambda g: layout.shop_of(g)[0])   # one group of shops per candidate
            pool = pools[county]
            if len(pool) < len(groups):
                raise ConfigError(f"{county}: {len(pool)} eligible candidates for {len(groups)} placements")
            b = cty[county]["boundary_uid"]
            v = verification[county]
            pi = 0
            pending = list(range(len(groups)))
            while pending:
                batch = []
                while pending and pi < len(pool) and len(batch) < 200:
                    batch.append((pending.pop(0), pool[pi]))
                    pi += 1
                if not batch:
                    raise ConfigError(f"{county}: ran out of eligible candidates ({len(pool)} considered)")
                # decode each tile once per batch
                by_tile: dict = {}
                for gi, (_rk, cid, uri, k) in batch:
                    by_tile.setdefault(uri, []).append((gi, cid, k))
                abs_by_uri = leaf_abs[county]
                feats = {}
                for uri, items in by_tile.items():
                    t = glb.decode((root / county / uri).read_bytes())
                    for gi, cid, k in items:
                        try:
                            if t.refs()[k] != cid:
                                raise ValueError("candidate moved")
                            feats[gi] = (cid, uri) + footprint(t, abs_by_uri[uri], k)
                        except Exception:
                            feats[gi] = None
                v["candidates_considered"] += len(batch)
                ready = [gi for gi, _p in batch if feats.get(gi) is not None]
                for gi, _p in batch:
                    if feats.get(gi) is None:
                        v["rejected_unreadable"] += 1
                        pending.append(gi)
                # the first point of each candidate: ST_PointOnSurface; further shops: distinct roof-triangle centroids
                pos = r.conn.execute(text(POINT_ON_SURFACE_SQL), {"w": [feats[gi][2] for gi in ready]}).all()
                pts_by = {}
                for gi, row in zip(ready, pos):
                    pts = [(float(row[1]), float(row[2]))]
                    for c in feats[gi][3]:
                        if len(pts) >= len(groups[gi]):
                            break
                        if all(abs(c[0] - p[0]) > 1e-9 or abs(c[1] - p[1]) > 1e-9 for p in pts):
                            pts.append(c)
                    pts_by[gi] = pts
                items, owners = [], []
                for gi in ready:
                    if len(pts_by[gi]) < len(groups[gi]):
                        v["rejected_outside_footprint"] += 1      # not enough distinct interior points
                        pending.append(gi)
                        continue
                    for p in pts_by[gi]:
                        items.append((feats[gi][2], p[0], p[1]))
                        owners.append(gi)
                res = verify_points(r, b, items, clearance=True)
                bad = set()
                for gi, (valid, in_fp, in_cty, clear, within) in zip(owners, res):
                    if gi in bad:
                        continue
                    if not valid:
                        v["rejected_invalid_footprint"] += 1
                    elif not in_fp:
                        v["rejected_outside_footprint"] += 1
                    elif not in_cty:
                        v["rejected_outside_county"] += 1
                    elif not within:
                        v["rejected_footprint_straddles_county"] += 1
                    elif not clear:
                        v["rejected_too_close_to_edge"] += 1
                    else:
                        continue
                    bad.add(gi)
                for gi in bad:
                    pending.append(gi)
                for gi in sorted(set(owners) - bad):
                    cid, uri, wkt, _cents, area = feats[gi]
                    v["candidates_selected"] += 1
                    businesses = len({layout.shop_of(g)[0] for g in groups[gi]})
                    if len(groups[gi]) > 1:
                        v["candidates_shared"] += 1
                    if businesses > 1:
                        v["candidates_shared_by_several_businesses"] += 1
                    for g, (lng, lat) in zip(groups[gi], pts_by[gi]):
                        v["points_created"] += 1
                        shops_out[g] = {"g": g, "county": county, "county_code": cty[county]["code"],
                                        "candidate_id": cid, "tile_ref": f"{county}/{uri}", "lat": lat, "lng": lng,
                                        "footprint_area_m2": round(area, 2), "shared_by": len(groups[gi]),
                                        "businesses_in_building": businesses, "footprint_wkt": wkt}
                pending.sort()
        phase_seconds["select_and_verify"] = round(time.monotonic() - t0, 1)
    plan = {"format": PLAN_FORMAT, "status": "complete", "namespace": NAMESPACE_VERSION,
            "source": SOURCE_NAME, "placement_method": PLACEMENT_METHOD, "derivation_caveat": DERIVATION_CAVEAT,
            "label": "simulated_development_placement",
            "tileset": {"root": cfg["root"], "manifest_sha256": cfg["manifest_sha256"],
                        "processing_run_id": cfg["processing_run_id"], "format": cfg["format"],
                        "distribution": cfg["manifest"].get("distribution")},
            "twin": {"instance_uid": twin_uid, "database": spec.database, "boundary_source": BOUNDARY_SOURCE,
                     "counties": cty},
            "parameters": {"seed": cfg["seed"], "min_area_m2": cfg["min_area_m2"], "share_every": cfg["share_every"],
                           "edge_clearance_m": EDGE_CLEARANCE_M,
                           "max_leaf_tiles": cfg["max_leaf_tiles"], "pool_per_county": pool_k},
            "targets": targets.as_dict(), "weights": weights, "county_basis": basis,
            "coverage": coverage, "verification": verification,
            "shops": [shops_out[g] for g in sorted(shops_out)],
            "seconds": round(time.monotonic() - started, 1), "phase_seconds": phase_seconds,
            "max_rss_mb": _rss_mb(), "tripwire": safety.TRIPWIRE.report()}
    if len(plan["shops"]) != layout.shops:
        raise ConfigError(f"placement plan holds {len(plan['shops'])} of {layout.shops} shops")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, sort_keys=True)
    os.replace(tmp, path)
    log(f"locations: plan {path} ({len(plan['shops'])} shops, {round(time.monotonic() - started, 1)} s)")
    return plan
