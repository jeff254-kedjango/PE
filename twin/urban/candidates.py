"""M11 — candidate building geometry read from the LEAF tiles of a complete M6 tile output (read-only).

The M6 output (`pe-m6-lod1-tileset/4`, twin/tiles3d) holds the COMPLETE M4 candidate geometry of its run: every
candidate is drawn in exactly one LEAF tile (an inner tile repeats the largest buildings of its subtree), with one
property-table row per building (EXT_structural_metadata): candidate_id, building_ref, canonical source, evidence
status, height_m + height_kind (`source_reported` | `nominal_height_unknown`), levels, base_elevation_m (the DSM at the
centroid). This module is the M11 input path over that output:

  * spatial selection through the tileset HIERARCHY: the county tileset and its external subtree tilesets are walked
    and only the tiles whose bounding region meets the requested bbox are followed (a leaf's region is the extent of
    what it draws, so no building that meets the bbox is missed);
  * every file read is checked against the manifest (tileset JSON and GLB SHA-256, the leaf flag, the feature count),
    and the manifest itself against the build report — a mismatch refuses the read (SourceError);
  * footprints are recovered from the mesh: the wall triangles (a_foot, b_foot, b_roof) carry each ring edge a→b,
    chained into rings; tile-local ENU (glTF axes x = east, y = up, z = −north) → ECEF through the composed tile
    transform → WGS 84 lon/lat (twin/tiles3d/geodesy.py). The footprint is therefore the M4 representative footprint
    AS DRAWN: positions rounded to float32 in the tile frame, vertices closer than 5 mm merged and near-collinear
    vertices dropped (M6 geometry operations) — not the provider polygon;
  * buildings are de-duplicated by building_ref (a leaf holds each building once; the de-duplication is defensive and
    counted) and streamed tile by tile; nothing is cached but the small tileset JSON files.

Identity: every record's id is the M4 candidate_id — a run-scoped CANDIDATE reference, never a wsp_id, never admitted
(M5). A candidate is usable for geometry: its results are labelled `not_verified` (identity) — it is never discarded
and never read as "no building exists". Heights: a `source_reported` height is used as an unverified source statement
with no σ (indicative); a `nominal_height_unknown` row's height_m is the fixed DRAWING height and is never used.

Distribution: internal engineering use only (owner decision D-4 open: the footprint sources' distribution is not
cleared). Nothing here writes geometry anywhere.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

from PE.twin.tiles3d import FORMAT as TILE_FORMAT
from PE.twin.tiles3d import Tiles3DError, geodesy, glb

from . import geometry as G

SOURCE = "m6_candidates"
COUNTY_CODES = {"mombasa": "KE-28", "nairobi": "KE-30", "nakuru": "KE-31"}
HEIGHT_SOURCE_REPORTED, HEIGHT_NOMINAL = "source_reported", "nominal_height_unknown"
D4_NOTE = ("internal engineering use only — owner decision D-4 is open (the distribution of the Google / Microsoft / "
           "OpenStreetMap footprints is not cleared): no public display, public API, bulk export or redistribution")
FOOTPRINT_NOTE = ("footprint = the M4 representative footprint as drawn in the M6 leaf tile: positions rounded to "
                  "float32 in the tile-local frame, vertices closer than 5 mm merged and near-collinear vertices "
                  "dropped (M6 geometry operations); not the original provider polygon")
IDENTITY_NOTE = ("identity = the M4 candidate_id (a run-scoped candidate reference): NOT a permanent wsp_id and not "
                 "admitted (M5) — usable for geometry, labelled not_verified")
NOMINAL_NOTE = ("height_kind nominal_height_unknown: the tile draws a fixed nominal prism height — a drawing "
                "convention, not a height; never used")
SOURCE_HEIGHT_NOTE = ("source-reported height: the plain numeric height statement of a member footprint (OSM `height` "
                      "tag or Microsoft `height` property) as recorded by the M6 builder — unverified, no σ")
COUNTY_PARTITION_NOTE = ("candidates per county as partitioned by the M4 run (county assignment against the "
                         "geoBoundaries KEN ADM1 baseline, boundaries.geoboundaries_ken_adm1 — the same source as the "
                         "ADR-0012 operational baseline m3.geoboundaries_ken_adm1)")


class SourceError(Exception):
    """The M6 output cannot be read as an M11 input (missing, wrong format, or a file differs from its manifest)."""


class TooMany(Exception):
    def __init__(self, limit: int):
        self.limit = limit
        super().__init__(f"more than {limit} candidate footprints in the area")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _region_meets(region, bbox_rad, tol: float = 1e-9) -> bool:
    w, s, e, n = bbox_rad
    return not (region[2] < w - tol or region[0] > e + tol or region[3] < s - tol or region[1] > n + tol)


def footprints(tile: glb.Tile, abs_m: np.ndarray, only: Optional[set] = None) -> dict:
    """feature index -> list of polygons (each a list of closed lon/lat rings, exterior first) recovered from the
    wall triangles of a decoded tile. `abs_m`: the absolute 4×4 ENU → ECEF transform of the tile content. `only`:
    restrict to these feature indices (the others are not converted)."""
    idx = np.asarray(tile.indices, dtype=np.int64).reshape(-1, 3)
    fid_v = np.asarray(tile.feature_ids).astype(np.int64)
    wall = (idx[:, 0] % 2 == 0) & (idx[:, 1] % 2 == 0)          # (a_foot, b_foot, b_roof): the ring edge a -> b
    a, b = idx[wall, 0], idx[wall, 1]
    if only is not None:
        keep = np.isin(fid_v[a], np.fromiter(only, dtype=np.int64, count=len(only)))
        a, b = a[keep], b[keep]
    if not len(a):
        return {}
    used = np.unique(np.concatenate([a, b]))
    pos = np.asarray(tile.positions, dtype=np.float64)[used]
    enu = np.stack([pos[:, 0], -pos[:, 2], pos[:, 1]], axis=1)   # glTF (x, y, z) = (east, up, -north)
    ecef = enu @ abs_m[:3, :3].T + abs_m[:3, 3]
    lon, lat, _h = geodesy.ecef_to_geodetic(ecef)
    where = {int(v): k for k, v in enumerate(used.tolist())}
    succ = dict(zip(a.tolist(), b.tolist()))
    rings_of: dict = {}
    seen: set = set()
    for start in a.tolist():
        if start in seen:
            continue
        ring, v = [], start
        while v not in seen:
            seen.add(v)
            k = where[v]
            ring.append((float(lon[k]), float(lat[k])))
            v = succ.get(v)
            if v is None:
                raise SourceError("tile mesh: a wall edge chain is not closed (not an M6 prism)")
        if v != start:
            raise SourceError("tile mesh: wall edges do not form simple rings")
        rings_of.setdefault(int(fid_v[start]), []).append(ring)
    out = {}
    for f, rings in rings_of.items():
        exteriors = [r for r in rings if G.ring_area(r) > 0]
        holes = [r for r in rings if G.ring_area(r) <= 0]
        polys = [[r] for r in exteriors]
        for h in holes:
            host = next((p for p in polys if G._in_ring(h[0], p[0])), None)
            if host is None:
                raise SourceError("tile mesh: a hole ring lies in no exterior ring of its building")
            host.append(h)
        out[f] = [[r + [r[0]] for r in p] for p in polys]
    return out


class CandidateTiles:
    """A complete M6 tile output opened for reading. `synthetic`: None = decide from the manifest (identity scope
    `test`, or ARTIFICIAL elevation grids — the test fixtures' marker); True/False = the caller states it."""

    def __init__(self, root, *, synthetic: Optional[bool] = None):
        self.root = Path(root)
        try:
            raw = (self.root / "tileset-manifest.json").read_bytes()
            m = json.loads(raw)
        except (OSError, ValueError) as exc:
            raise SourceError(f"no readable tileset-manifest.json in the M6 output ({type(exc).__name__})") from None
        if m.get("format") != TILE_FORMAT:
            raise SourceError(f"the M6 output is of format {m.get('format')!r}, not {TILE_FORMAT!r}")
        self.manifest, self.manifest_sha256 = m, _sha256(raw)
        self.build_report = None
        rp = self.root / "build-report.json"
        if rp.is_file():
            rb = rp.read_bytes()
            r = json.loads(rb)
            match = r.get("manifest_sha256") == self.manifest_sha256
            self.build_report = {"file_sha256": _sha256(rb), "manifest_sha256": r.get("manifest_sha256"),
                                 "matches_manifest": match, "finished_utc": r.get("finished_utc")}
            if not match:
                raise SourceError("build-report.json names another manifest SHA-256 than the manifest on disk: the "
                                  "output changed after it was built — refused")
        self.tiles, self.tilesets, self.county_tileset = {}, {}, {}
        for county, cm in m["counties"].items():
            self.county_tileset[county] = cm.get("tileset_sha256")
            for t in cm.get("tiles", []):
                self.tiles[(county, t["uri"])] = t
            for ts in cm.get("tilesets", []):
                self.tilesets[(county, ts["uri"])] = ts["sha256"]
        scope = m.get("identity", {}).get("scope")
        artificial = any("ARTIFICIAL" in str(g.get("source", "")) + str(g.get("surface", ""))
                         for g in m.get("terrain", {}).get("grids", []))
        self.synthetic = bool(scope == "test" or artificial) if synthetic is None else bool(synthetic)
        self._json: dict = {}

    # ---- provenance --------------------------------------------------------------------------------------------
    def provenance(self) -> dict:
        m = self.manifest
        inp = m.get("input", {})
        return {"source": SOURCE, "evidence_class": "artificial_test_fixture" if self.synthetic else "real_data_derived",
                "tileset_format": m.get("format"), "tileset_manifest_sha256": self.manifest_sha256,
                "tileset_sha256": m.get("tileset_sha256"), "build_report": self.build_report,
                "m4_execution_id": inp.get("execution_id"), "m4_processing_run_id": inp.get("processing_run_id"),
                "m4_run_manifest_sha256": inp.get("run_manifest_sha256"), "m4_run_schema": inp.get("run_schema"),
                "identity_scope": m.get("identity", {}).get("scope"), "identity_note": IDENTITY_NOTE,
                "footprint_note": FOOTPRINT_NOTE, "distribution": m.get("distribution"), "d4_note": D4_NOTE,
                "nominal_height_m": m.get("height", {}).get("nominal_height_m"),
                "totals": {"candidates": m.get("totals", {}).get("buildings"),
                           "leaf_tiles": m.get("totals", {}).get("leaf_tiles"), "tiles": m.get("totals", {}).get("tiles")}}

    def inventory(self) -> dict:
        """Per-county candidate counts and height kinds as the manifest records them (no tile read)."""
        out = {}
        for county, cm in sorted(self.manifest["counties"].items()):
            hk = cm.get("counts", {}).get("height_kind", {})
            out[county] = {"county_code": COUNTY_CODES.get(county), "candidates": cm.get("buildings"),
                           "leaf_tiles": cm.get("leaf_tiles"), "source_reported_heights": hk.get(HEIGHT_SOURCE_REPORTED, 0),
                           "nominal_height_unknown": hk.get(HEIGHT_NOMINAL, 0),
                           "identity_kind": cm.get("counts", {}).get("identity_kind", {})}
        return out

    # ---- files -------------------------------------------------------------------------------------------------
    def _tileset_json(self, county: str, uri: str) -> dict:
        key = (county, uri)
        doc = self._json.get(key)
        if doc is not None:
            return doc
        want = self.county_tileset.get(county) if uri == "tileset.json" else self.tilesets.get(key)
        if want is None:
            raise SourceError(f"{county}/{uri} is not listed in the manifest")
        data = (self.root / county / uri).read_bytes()
        if _sha256(data) != want:
            raise SourceError(f"{county}/{uri} differs from its manifest SHA-256 — refused")
        doc = json.loads(data)
        self._json[key] = doc
        return doc

    def read_tile(self, county: str, uri: str) -> glb.Tile:
        rec = self.tiles.get((county, uri))
        if rec is None:
            raise SourceError(f"{county}/{uri} is not listed in the manifest")
        data = (self.root / county / uri).read_bytes()
        if len(data) != rec["bytes"] or _sha256(data) != rec["sha256"]:
            raise SourceError(f"{county}/{uri} differs from its manifest size / SHA-256 — refused")
        try:
            t = glb.decode(data)
        except Tiles3DError as exc:
            raise SourceError(f"{county}/{uri}: {exc}") from None
        if t.count != rec["features"]:
            raise SourceError(f"{county}/{uri} holds {t.count} buildings, the manifest says {rec['features']}")
        return t

    def leaf_tiles(self, bbox: Optional[tuple] = None) -> list:
        """[(county, uri, absolute transform)] of the LEAF tiles whose region meets `bbox` (W, S, E, N degrees; None =
        every leaf), found by walking the tileset hierarchy and following only intersecting branches."""
        rad = None if bbox is None else tuple(math.radians(v) for v in bbox)
        out = []
        for county in sorted(self.manifest["counties"]):
            if not self.manifest["counties"][county].get("tiles"):
                continue
            doc = self._tileset_json(county, "tileset.json")
            stack = [(doc["root"], None)]
            while stack:
                tile, parent_abs = stack.pop()
                if rad is not None and not _region_meets(tile["boundingVolume"]["region"], rad):
                    continue
                abs_m = parent_abs
                if "transform" in tile:
                    m = geodesy.from_column_major(tile["transform"])
                    abs_m = m if parent_abs is None else parent_abs @ m
                uri = (tile.get("content") or {}).get("uri")
                if uri and uri.endswith(".json"):
                    stack.append((self._tileset_json(county, uri)["root"], abs_m))
                    continue
                kids = tile.get("children") or []
                if uri and not kids:
                    rec = self.tiles.get((county, uri))
                    if rec is None or not rec.get("leaf"):
                        raise SourceError(f"{county}/{uri}: a childless tile the manifest does not list as a leaf")
                    out.append((county, uri, abs_m))
                for k in reversed(kids):
                    stack.append((k, abs_m))
        return sorted(out, key=lambda r: (r[0], r[1]))

    # ---- buildings ---------------------------------------------------------------------------------------------
    def _record(self, county: str, uri: str, t: glb.Tile, k: int, geom_polys: list) -> dict:
        tab = t.table
        refs = t.refs()
        cid = tab["candidate_id"][k]
        kind = tab["height_kind"][k]
        height = None
        note = None
        if kind == HEIGHT_SOURCE_REPORTED:
            height = {"value_m": round(float(tab["height_m"][k]), 3), "sigma_m": None, "height_kind": "source_reported",
                      "source": SOURCE_HEIGHT_NOTE + f"; canonical footprint source {tab['canonical_source'][k]}"}
        elif kind == HEIGHT_NOMINAL:
            note = NOMINAL_NOTE
        else:
            note = f"unrecognised height_kind {kind!r}: not used"
        base = tab.get("base_elevation_m")
        base_v = None if base is None or float(base[k]) == float(glb.NO_DATA["base_elevation_m"]) else round(float(base[k]), 2)
        lv = tab.get("levels")
        wsp = (tab.get("wsp_id") or [""] * t.count)[k]
        return {"id": cid, "id_kind": "candidate_id", "building_ref": refs[k],
                "geometry": {"type": "MultiPolygon", "coordinates": geom_polys},
                "identity": {"status": "synthetic" if self.synthetic else "not_admitted", "admitted": False,
                             "synthetic": self.synthetic, "identity_kind": tab["identity_kind"][k],
                             "wsp_id_in_tile": wsp or None},
                "height": height, "height_note": note, "height_kind_in_tile": kind,
                "positional": {"rmse_m": None, "basis": None},
                "surface": {"dsm_elevation_m": base_v, "surface_kind": "dsm_not_dtm", "used_as_ground": False},
                "levels": None if lv is None or int(lv[k]) < 0 else int(lv[k]),
                "county": county,
                "provenance": {"source": SOURCE, "county": county, "tile": uri, "tile_sha256": self.tiles[(county, uri)]["sha256"],
                               "canonical_source": tab["canonical_source"][k],
                               "canonical_footprint_id": tab["canonical_footprint_id"][k],
                               "n_sources": int(tab["n_sources"][k]), "evidence_status": tab["evidence_status"][k],
                               "m4_processing_run_id": self.manifest.get("input", {}).get("processing_run_id")}}

    def _select(self, bbox: tuple, keep, limit: Optional[int]) -> tuple:
        seen: dict = {}
        stats = {"leaf_tiles_read": 0, "tiles": [], "candidates_in_tiles_read": 0, "duplicates_dropped": 0}
        for county, uri, abs_m in self.leaf_tiles(bbox):
            t = self.read_tile(county, uri)
            stats["leaf_tiles_read"] += 1
            stats["candidates_in_tiles_read"] += t.count
            stats["tiles"].append({"county": county, "uri": uri, "sha256": self.tiles[(county, uri)]["sha256"],
                                   "features": t.count})
            fps = footprints(t, abs_m)
            refs = t.refs()
            for k in range(t.count):
                polys = fps.get(k)
                if not polys or not keep(polys):
                    continue
                if refs[k] in seen:
                    stats["duplicates_dropped"] += 1
                    continue
                seen[refs[k]] = self._record(county, uri, t, k, polys)
                if limit is not None and len(seen) > limit:
                    raise TooMany(limit)
        out = [seen[r] for r in sorted(seen)]
        stats.update(candidates_selected=len(out),
                     source_reported_heights=sum(1 for b in out if b["height"]),
                     nominal_heights=sum(1 for b in out if b["height_kind_in_tile"] == HEIGHT_NOMINAL))
        return out, stats

    def buildings_in_bbox(self, bbox: tuple, *, limit: Optional[int] = None) -> tuple:
        """Candidates whose footprint meets the bbox (W, S, E, N degrees) -> (records sorted by building_ref, stats).
        Raises TooMany when more than `limit` — never a truncated set."""
        w, s, e, n = bbox
        return self._select(bbox, lambda polys: any(G.ring_intersects_rect(p[0], (w, s, e, n)) for p in polys), limit)

    def buildings_near(self, lon: float, lat: float, radius_m: float, *, limit: Optional[int] = None) -> tuple:
        """Candidates whose footprint lies within `radius_m` of a point (0 inside) -> (records, stats)."""
        frame = G.LocalFrame(lon, lat)
        dlon, dlat = (radius_m * 1.05 + 1) / frame.kx, (radius_m * 1.05 + 1) / frame.ky
        bbox = (lon - dlon, lat - dlat, lon + dlon, lat + dlat)

        def keep(polys):
            return any(G.polygon_point_distance(frame.polygon_xy(p), (0.0, 0.0)) <= radius_m for p in polys)
        return self._select(bbox, keep, limit)

    # ---- the whole output ----------------------------------------------------------------------------------------
    def census(self, on_tile=None) -> dict:
        """Read EVERY leaf tile (streamed, verified against the manifest) and count candidates per county, height kinds,
        identity kinds and duplicate building_refs; `on_tile(county, uri, tile, abs_m)` is called for each. Aggregates
        only."""
        per: dict = {}
        hashes: dict = {}
        for county, uri, abs_m in self.leaf_tiles(None):
            t = self.read_tile(county, uri)
            c = per.setdefault(county, {"leaf_tiles": 0, "candidates": 0, "height_kind": {}, "identity_kind": {},
                                        "source_heights_m": []})
            c["leaf_tiles"] += 1
            c["candidates"] += t.count
            for kind in t.table["height_kind"]:
                c["height_kind"][kind] = c["height_kind"].get(kind, 0) + 1
            for kind in t.table["identity_kind"]:
                c["identity_kind"][kind] = c["identity_kind"].get(kind, 0) + 1
            hk = t.table["height_kind"]
            c["source_heights_m"] += [round(float(t.table["height_m"][k]), 3) for k in range(t.count)
                                      if hk[k] == HEIGHT_SOURCE_REPORTED]
            hashes.setdefault(county, []).append(np.fromiter(
                (int.from_bytes(hashlib.blake2b(r.encode(), digest_size=8).digest(), "little") for r in t.refs()),
                dtype=np.uint64, count=t.count))
            if on_tile is not None:
                on_tile(county, uri, t, abs_m)
        all_h = np.concatenate([np.concatenate(v) for v in hashes.values()]) if hashes else np.zeros(0, np.uint64)
        for county, c in per.items():
            h = np.concatenate(hashes[county])
            c["distinct_building_refs"] = int(len(np.unique(h)))
            hs = sorted(c.pop("source_heights_m"))
            c["source_height_m_stats"] = ({"n": len(hs), "min": hs[0], "median": hs[len(hs) // 2], "max": hs[-1]}
                                          if hs else {"n": 0})
            cm = self.manifest["counties"][county]
            c["manifest"] = {"candidates": cm.get("buildings"), "leaf_tiles": cm.get("leaf_tiles"),
                             "height_kind": cm.get("counts", {}).get("height_kind", {})}
            c["equals_manifest"] = (c["candidates"] == cm.get("buildings") and c["leaf_tiles"] == cm.get("leaf_tiles")
                                    and c["height_kind"] == cm.get("counts", {}).get("height_kind", {}))
        return {"counties": per, "candidates": int(sum(c["candidates"] for c in per.values())),
                "distinct_building_refs_all": int(len(np.unique(all_h))),
                "leaf_tiles": int(sum(c["leaf_tiles"] for c in per.values())),
                "height_kind": _merge(c["height_kind"] for c in per.values()),
                "manifest_totals": self.manifest.get("totals", {})}


def _merge(dicts: Iterable[dict]) -> dict:
    out: dict = {}
    for d in dicts:
        for k, v in d.items():
            out[k] = out.get(k, 0) + v
    return out
