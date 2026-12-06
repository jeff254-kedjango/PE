"""Validation of M6 tile output. `validate` checks a published output against its manifest; `inspect` checks any
directory of tiles that has no manifest (interrupted or legacy output), read-only. A finding is a line of text; one
finding makes the command exit 1. Nothing is ever repaired or deleted here.

Always (every file is read once):
  manifest <-> files: every listed tile exists with the recorded size and SHA-256, nothing unlisted is present, no
  zero-byte tileset; tileset JSON is 3D Tiles 1.1 with valid regions, parent regions enclosing children, geometric
  error not increasing downwards, relative content URIs that resolve; every tile is a well-formed GLB whose
  counts agree with the manifest.
  The county tileset is followed into its external subtree tilesets; every tileset file is one the manifest records.
With --deep (decodes every tile):
  geometry — finite positions inside the tile's bounding region, indices in range, no degenerate triangle, NO
  TRIANGLE WINDING AGAINST ITS FACE ORIENTATION (checked from the geometry: no directed edge used twice, roofs
  counter-clockwise from above, walls vertical — tiles store no normals), and per building a closed outward-facing
  prism (divergence theorem: the faces enclose roof area x height) of the height its metadata states; metadata —
  identity, height and evidence rules; every candidate in exactly one LEAF tile, no wsp_id twice, and an inner tile
  shows only buildings its leaves have; vertical datum — every prism's foot at drawn_base_m + geoid_undulation_m −
  skirt (ellipsoidal; orthometric used as ellipsoidal, or N applied twice, is named as such), and with --geoid every
  building's N equal to the recorded EGM2008 model at the building.
With --inventory RUN (implies the per-building pass):
  accounting — per county, the candidates in the tiles plus those reported as not drawn are exactly the candidates of
  the M4 run (within the build's bbox), each drawn from its representative source footprint.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from . import (BUILDER_VERSION, EVIDENCE_STATUSES, FORMAT, HEIGHT_NOMINAL, HEIGHT_SOURCE_REPORTED, IDENTITY_CANDIDATE,
               IDENTITY_WSP, NO_ELEVATION, Tiles3DError, durable, geodesy, geoid, glb, inventory, mesh, tileset)
from .identity import WSP_ID_RE

DEGENERATE_ALTITUDE_M = 1e-9      # a stored triangle of no area: it has no orientation at all
SLIVER_ALTITUDE_M = 1e-3            # below this a triangle is invisible and its facing is rounding noise
GEOID_TOL_M = 0.05               # a stored N may differ from the model at the building's vertex centroid by this much
LEVEL_TOL_M = 0.05                # a vertex within this of its building's top / foot height is a roof / foot vertex
UNIT_NORMAL_TOL = 1e-3
ROOF_COS, WALL_COS = 0.999, 0.03  # a normal is "up" above ROOF_COS and "horizontal" below WALL_COS (cos to local up)
PRISM_REL_TOL = 0.02              # enclosed volume vs roof area x height
HEIGHT_TOL_M = 0.05


def check_tile(t: glb.Tile, deep: bool = True, nominal_height_m=None, max_source_height_m=None, skirt_m=None,
               identity_scope=None, transform=None, model=None, region=None) -> list:
    """Findings of one decoded tile (empty list = sound). `transform` (absolute, 4x4) and `region` enable the
    position-inside-bounding-volume check; the parameters enable the height checks; `model` (geoid.Geoid) checks
    each building's stored geoid undulation against the model at the building's position.

    Heights (format /4): positions, transforms and regions are WGS 84 ELLIPSOIDAL; `drawn_base_m` is orthometric and
    the foot of a prism must be at drawn_base_m + geoid_undulation_m − skirt — the separation applied exactly once.

    Orientation is checked WITHOUT normals (format /3 stores none), from the geometry alone:
      * no directed edge is used by two triangles (two faces that share an edge run it in opposite directions);
      * a roof triangle — all three vertices at the top of their building — is counter-clockwise seen from above;
      * every other triangle is a wall: vertices at the foot and at the roof, and vertical;
      * per building the faces enclose roof area x height (divergence theorem): closed, and facing outwards.
    """
    f = list(t.issues)
    pos, tri = t.positions, t.indices
    n_vert, count = len(pos), t.count
    if count < 1 or n_vert < 3 or len(tri) < 1:
        return f + ["tile has no feature or no triangle"]
    if len(t.feature_ids) != n_vert or (t.normals is not None and len(t.normals) != n_vert):
        return f + ["vertex attribute lengths differ"]
    if int(tri.max()) >= n_vert:
        return f + ["an index points past the vertex array"]
    pa = t.doc["accessors"][t.doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    if not (np.array_equal(pos.min(axis=0), np.asarray(pa["min"], dtype=np.float32))
            and np.array_equal(pos.max(axis=0), np.asarray(pa["max"], dtype=np.float32))):
        f.append("POSITION accessor min/max are not the bounds of the data")
    if not deep:
        return f
    if not np.isfinite(pos).all():
        return f + ["non-finite position"]
    fid = t.feature_ids
    fi = fid.astype(np.int64)
    if np.any(fid != fi) or fi.min() < 0 or fi.max() >= count:
        return f + ["feature ids are not integers in [0, featureCount)"]
    if np.any(np.diff(fi) < 0):
        f.append("vertices are not grouped by feature (feature ids decrease along the vertex array)")
    used = np.bincount(fi, minlength=count)
    if np.any(used == 0):
        f.append(f"{int((used == 0).sum())} feature(s) of the property table have no geometry")
    tf = fi[tri]
    if np.any((tf[:, 0] != tf[:, 1]) | (tf[:, 0] != tf[:, 2])):
        f.append("a triangle joins vertices of different features")

    # local up at every vertex, in the tile's glTF axes (exact when the transform is known, else the frame's up)
    p64 = pos.astype(np.float64)
    if transform is not None:
        m = np.asarray(transform, dtype=np.float64)
        enu = np.stack([p64[:, 0], -p64[:, 2], p64[:, 1]], axis=1)
        ecef = enu @ m[:3, :3].T + m[:3, 3]
        lon, lat, h = geodesy.ecef_to_geodetic(ecef)
        lo, la = np.radians(lon), np.radians(lat)
        up_ecef = np.stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)], axis=1)
        up_enu = up_ecef @ m[:3, :3]
        up = np.stack([up_enu[:, 0], up_enu[:, 2], -up_enu[:, 1]], axis=1)
        if region is not None:
            tol = 1e-7
            out = ((np.radians(lon) < region[0] - tol) | (np.radians(lon) > region[2] + tol)
                   | (np.radians(lat) < region[1] - tol) | (np.radians(lat) > region[3] + tol)
                   | (h < region[4] - 0.05) | (h > region[5] + 0.05))
            if out.any():
                f.append(f"{int(out.sum())} vertex/vertices lie outside the tile's bounding region")
    else:
        h = p64[:, 1]
        up = np.tile(np.array([0.0, 1.0, 0.0]), (n_vert, 1))

    tfeat = tf[:, 0]
    foot = np.full(count, np.inf)
    np.minimum.at(foot, fi, h)
    top = np.full(count, -np.inf)
    np.maximum.at(top, fi, h)
    height = top - foot
    at_top = h >= top[fi] - LEVEL_TOL_M
    at_foot = h <= foot[fi] + LEVEL_TOL_M
    if np.any(~at_top & ~at_foot):
        f.append(f"{int(np.sum(~at_top & ~at_foot))} vertex/vertices are neither at the foot nor at the roof of their "
                 f"building")

    # ---- orientation, from the geometry alone ----------------------------------------------------------------------
    g, altitude = mesh.triangle_measures(pos, tri)               # g = geometric normal x 2 area (counter-clockwise rule)
    degenerate = altitude <= DEGENERATE_ALTITUDE_M
    if degenerate.any():
        f.append(f"{int(degenerate.sum())} degenerate triangle(s)")
    g_up = (g * up[tri[:, 0]]).sum(axis=1)
    n_top = at_top[tri].sum(axis=1)
    is_roof = n_top == 3
    floor = (at_foot[tri].sum(axis=1) == 3) & ~is_roof
    if floor.any():
        f.append(f"{int(floor.sum())} triangle(s) lie in the foot plane (a prism has no floor face)")
    against = set(mesh.directed_edge_conflicts(tri).tolist())    # a face turned over runs a shared edge the wrong way
    # a roof seen from below. A sliver (thinner than SLIVER_ALTITUDE_M: ear clipping emits one where a bridge to a hole
    # runs along collinear vertices) has no meaningful sign after float32 rounding; the edge rule above still covers it
    against.update(np.nonzero(is_roof & (altitude > SLIVER_ALTITUDE_M) & (g_up <= 0.0))[0].tolist())
    against.difference_update(np.nonzero(degenerate)[0].tolist())
    if against:
        f.append(f"{len(against)} triangle(s) wind against their face orientation")
    wall = ~is_roof & ~floor & ~degenerate & (altitude > SLIVER_ALTITUDE_M)
    glen = np.linalg.norm(g, axis=1)
    tilted = wall & (np.abs(g_up) > WALL_COS * glen)
    if tilted.any():
        f.append(f"{int(tilted.sum())} wall triangle(s) are not vertical")
    if t.normals is not None:                                    # stored normals (formats /1, /2): they must agree
        nrm = t.normals.astype(np.float64)
        if not np.isfinite(nrm).all() or np.any(np.abs(np.linalg.norm(nrm, axis=1) - 1.0) > UNIT_NORMAL_TOL):
            f.append("a stored normal is not a finite unit vector")
        else:
            facing = (g * (nrm[tri[:, 0]] + nrm[tri[:, 1]] + nrm[tri[:, 2]])).sum(axis=1)
            if np.any(~degenerate & (altitude > 1e-4) & (facing <= 0.0)):
                f.append(f"{int(np.sum(~degenerate & (altitude > 1e-4) & (facing <= 0.0)))} triangle(s) wind against "
                         f"their stored normal")

    # per building: the faces must enclose roof_area x height (closed walls, all facing out, roof covering the walls)
    a, b, c = p64[tri[:, 0]], p64[tri[:, 1]], p64[tri[:, 2]]
    first_low = np.full(count, -1, dtype=np.int64)               # a wall-foot vertex of each feature
    low = np.nonzero(at_foot)[0]
    first_low[fi[low][::-1]] = low[::-1]
    ok_feat = first_low >= 0
    c0 = p64[np.where(ok_feat, first_low, 0)]
    flux = np.bincount(tfeat, weights=(((a + b + c) / 3.0 - c0[tfeat]) * g).sum(axis=1) / 2.0,
                       minlength=count)                          # = 3 x enclosed volume
    roof_area = np.bincount(tfeat[is_roof], weights=glen[is_roof] / 2.0, minlength=count)
    want = 3.0 * roof_area * height
    bad = ok_feat & (used > 0) & (np.abs(flux - want) > PRISM_REL_TOL * want + 3.0 * height * 0.5)
    if bad.any() or np.any(roof_area[used > 0] <= 0):
        f.append(f"{int(bad.sum() + np.sum(roof_area[used > 0] <= 0))} building(s) are not a closed outward-facing "
                 f"prism (first feature index {int(np.nonzero(bad | ((roof_area <= 0) & (used > 0)))[0][0])})")
    # the foot is measured in the tile frame; with the transform it is an ellipsoidal height
    where = None
    if transform is not None:
        where = (np.bincount(fi, weights=lon, minlength=count) / np.maximum(used, 1),
                 np.bincount(fi, weights=lat, minlength=count) / np.maximum(used, 1))
    f.extend(_check_table(t, height, nominal_height_m, max_source_height_m, skirt_m, identity_scope,
                          foot if transform is not None else None, model, where))
    return f


def _check_table(t, mesh_height, nominal, max_source, skirt, identity_scope, mesh_foot=None, model=None,
                 where=None) -> list:
    f, tab, count = [], t.table, t.count
    cand = tab["candidate_id"]
    wsp = tab.get("wsp_id") or [""] * count
    kind, ref = tab["identity_kind"], t.refs()               # no stored building_ref: the candidate reference
    n_bad_id = sum(1 for k in range(count) if not inventory.CANDIDATE_ID_RE.match(cand[k]))
    if n_bad_id:
        f.append(f"{n_bad_id} malformed candidate_id value(s)")
    wrong = 0
    for k in range(count):
        if wsp[k]:
            if not WSP_ID_RE.match(wsp[k]) or kind[k] != IDENTITY_WSP or ref[k] != wsp[k]:
                wrong += 1
        elif kind[k] != IDENTITY_CANDIDATE or ref[k] != cand[k]:
            wrong += 1
    if wrong:
        f.append(f"{wrong} building(s) break the identity rule (building_ref / identity_kind / wsp_id disagree, or a "
                 f"wsp_id is malformed)")
    if identity_scope == "none" and any(wsp):
        f.append("the output declares identity_scope none but a tile carries wsp_id values")
    if len(set(cand)) != count:
        f.append("a candidate_id appears twice in the tile")
    hk = tab["height_kind"]
    hm = np.asarray(tab["height_m"], dtype=np.float64)
    unknown = [k for k in set(hk) if k not in (HEIGHT_NOMINAL, HEIGHT_SOURCE_REPORTED)]
    if unknown:
        f.append(f"unknown height_kind value(s): {sorted(unknown)}")
    nominal_rows = np.array([k == HEIGHT_NOMINAL for k in hk])
    if nominal is not None and np.any(np.abs(hm[nominal_rows] - nominal) > 1e-6):
        f.append("a nominal_height_unknown building does not have the nominal drawing height")
    if not np.all(np.isfinite(hm)) or np.any(hm <= 0) or (max_source is not None and np.any(hm > max_source + 1e-6)):
        f.append("a height_m value is not in (0, max_source_height_m]")
    if skirt is not None and np.any(np.abs(mesh_height - (hm + skirt)) > HEIGHT_TOL_M):
        f.append(f"{int(np.sum(np.abs(mesh_height - (hm + skirt)) > HEIGHT_TOL_M))} building(s) are not drawn at "
                 f"height_m (+ skirt)")
    # elevation: the prism is drawn from drawn_base_m exactly once (minus the skirt); a known base IS the drawn base;
    # an unknown one is the noData value, never a number that could be read as an elevation
    drawn = np.asarray(tab["drawn_base_m"], dtype=np.float64)
    known = np.asarray(tab.get("base_elevation_m", np.full(count, NO_ELEVATION)), dtype=np.float64)
    is_known = known != NO_ELEVATION
    if not np.all(np.isfinite(drawn)) or not np.all(np.isfinite(known)):
        f.append("a base elevation is not a finite number")
    elif np.any(np.abs(drawn[is_known] - known[is_known]) > 1e-3):
        f.append(f"{int(np.sum(np.abs(drawn[is_known] - known[is_known]) > 1e-3))} building(s) with a known surface "
                 f"elevation are not drawn from it")
    # vertical datum (format /4): scene heights are ellipsoidal, h = H + N, N stored per building
    n_geoid = tab.get("geoid_undulation_m")
    if n_geoid is None:
        f.append("the tile has no geoid_undulation_m: its heights are not stated as ellipsoidal (h = H + N)")
        n_geoid = np.zeros(count)
    n_geoid = np.asarray(n_geoid, dtype=np.float64)
    if not np.all(np.isfinite(n_geoid)) or np.any(n_geoid < geoid.PLAUSIBLE_M[0]) or np.any(n_geoid > geoid.PLAUSIBLE_M[1]):
        f.append("a geoid_undulation_m value is not a plausible EGM2008 geoid height")
    elif model is not None and where is not None:
        try:
            expect = model.undulation(where[0], where[1])
            off = np.abs(expect - n_geoid) > GEOID_TOL_M
            if off.any():
                f.append(f"{int(off.sum())} building(s) carry a geoid_undulation_m that differs from the {geoid.MODEL} "
                         f"model at the building by more than {GEOID_TOL_M} m")
        except Tiles3DError as exc:
            f.append(f"geoid: {exc}")
    if skirt is not None and mesh_foot is not None:
        stand = np.abs(mesh_foot - (drawn + n_geoid - skirt)) > HEIGHT_TOL_M
        if np.any(stand):
            twice = np.abs(mesh_foot - (drawn + 2 * n_geoid - skirt)) <= HEIGHT_TOL_M
            none = np.abs(mesh_foot - (drawn - skirt)) <= HEIGHT_TOL_M
            how = (" (the geoid undulation is applied twice)" if np.any(stand & twice) else
                   " (no geoid undulation is applied: orthometric used as ellipsoidal)" if np.any(stand & none) else "")
            f.append(f"{int(stand.sum())} building(s) do not stand at drawn_base_m + geoid_undulation_m (- skirt): "
                     f"the base elevation and the geoid separation are not each applied exactly once{how}")
    if "levels" in tab and np.any(np.asarray(tab["levels"]) < -1):
        f.append("a levels value is below the noData value")
    if any(s not in EVIDENCE_STATUSES for s in set(tab["evidence_status"])):
        f.append("unknown evidence_status value")
    if any(not s for s in tab["canonical_source"]) or any(not s for s in tab["canonical_footprint_id"]):
        f.append("a building has no canonical source or footprint reference")
    if np.any(np.asarray(tab["n_sources"]) < 1):
        f.append("a building has n_sources < 1")
    return f


def _check_region(r, where, f) -> bool:
    ok = (isinstance(r, list) and len(r) == 6 and all(isinstance(v, (int, float)) and v == v for v in r)
          and -np.pi <= r[0] <= r[2] <= np.pi and -np.pi / 2 <= r[1] <= r[3] <= np.pi / 2 and r[4] <= r[5])
    if not ok:
        f.append(f"{where}: invalid bounding region")
    return ok


def check_tileset_tree(doc: dict, where: str, base: Path, f: list, follow: bool = False, files: dict | None = None,
                       parent: dict | None = None, parent_abs=None) -> dict:
    """Structural 3D Tiles 1.1 checks of one tileset JSON.
    -> {content uri: (absolute transform, region, tile has no children)} of its tile content.

    `follow`: a tile whose content is another tileset JSON (an external tileset: a county's subtree file) is read
    and checked as part of the same tree — its root against the referring tile (`parent`), its transforms composed
    with the referring tile's (`parent_abs`); `files[uri]` then records each external file met. Without `follow` an
    external tileset is reported like any content."""
    out = {}
    try:
        if doc["asset"]["version"] != "1.1":
            f.append(f"{where}: asset.version is {doc['asset'].get('version')!r}, not '1.1'")
        if not isinstance(doc.get("geometricError"), (int, float)) or doc["geometricError"] < 0:
            f.append(f"{where}: missing or negative top-level geometricError")
        root = doc["root"]
        if root.get("refine") not in ("ADD", "REPLACE"):
            f.append(f"{where}: the root tile has no valid refine")
        if root.get("geometricError", 0) > doc.get("geometricError", 0) + 1e-6:
            f.append(f"{where}: root geometricError exceeds the tileset's")
        for tile, up, abs_m in tileset.walk(root, parent, parent_abs):
            bv = tile.get("boundingVolume", {})
            if "region" not in bv or not _check_region(bv["region"], where, f):
                f.append(f"{where}: a tile has no valid region bounding volume")
                continue
            ge = tile.get("geometricError")
            if not isinstance(ge, (int, float)) or ge < 0:
                f.append(f"{where}: a tile has no valid geometricError")
            if up is not None:
                if isinstance(ge, (int, float)) and ge > up.get("geometricError", 0) + 1e-6:
                    f.append(f"{where}: geometricError increases from parent to child")
                pr = up.get("boundingVolume", {}).get("region")
                if pr and not geodesy.region_contains(pr, bv["region"]):
                    f.append(f"{where}: a child's region is not inside its parent's")
                if "refine" in tile and tile["refine"] not in ("ADD", "REPLACE"):
                    f.append(f"{where}: invalid refine")
            if "transform" in tile:
                tr = tile["transform"]
                if not (isinstance(tr, list) and len(tr) == 16 and [tr[3], tr[7], tr[11], tr[15]] == [0, 0, 0, 1]):
                    f.append(f"{where}: a tile transform is not an affine 4x4 matrix")
            content = tile.get("content")
            if content is not None:
                uri = content.get("uri", "")
                if not uri or uri.startswith(("/", "\\")) or ".." in uri.split("/") or "://" in uri:
                    f.append(f"{where}: content uri {uri!r} is not a plain relative path")
                    continue
                target = base / uri
                external = follow and uri.endswith(".json")
                if uri in out or (external and files is not None and uri in files):
                    f.append(f"{where}: content {uri} is referenced twice")
                if not target.is_file():
                    f.append(f"{where}: content {uri} does not exist")
                elif target.stat().st_size == 0:
                    f.append(f"{where}: content {uri} is a zero-byte file")
                elif external:
                    if tile.get("children"):
                        f.append(f"{where}: a tile whose content is a tileset has children")
                    if files is not None:
                        files[uri] = durable.sha256_file(target)
                    sub = _load_json(target, f, f"{where} -> {uri}")
                    if sub is not None:
                        if sub.get("root", {}).get("geometricError", 0) > (ge or 0) + 1e-6:
                            f.append(f"{where}: external tileset {uri} has a larger geometricError than the tile "
                                     f"that refers to it")
                        out.update(check_tileset_tree(sub, f"{where} -> {uri}", base, f, True, files, tile, abs_m))
                    continue
                out[uri] = (abs_m, bv["region"], not tile.get("children"))
    except (KeyError, TypeError, AttributeError) as exc:
        f.append(f"{where}: not a 3D Tiles tileset ({type(exc).__name__}: {exc})")
    return out


def _load_json(path: Path, f: list, label: str):
    if not path.is_file():
        f.append(f"{label}: missing")
        return None
    raw = path.read_bytes()
    if not raw:
        f.append(f"{label}: zero-byte file")
        return None
    try:
        return json.loads(raw)
    except ValueError as exc:
        f.append(f"{label}: not JSON ({exc})")
        return None


class _Seen:
    """Identifiers met in the LEAF tiles of this output (every building is in exactly one leaf), and the candidates
    the inner tiles show (each must be a building some leaf has)."""
    def __init__(self):
        self.candidates: set = set()
        self.inner: set = set()
        self.wsp: set = set()
        self.dup_candidates = self.dup_wsp = 0
        self.wsp_rows = self.candidate_rows = 0

    def add(self, t: glb.Tile, leaf: bool = True):
        if not leaf:
            self.inner.update(t.table["candidate_id"])
            return
        for c in t.table["candidate_id"]:
            if c in self.candidates:
                self.dup_candidates += 1
            self.candidates.add(c)
        for w in t.table.get("wsp_id") or []:
            if w:
                self.wsp_rows += 1
                if w in self.wsp:
                    self.dup_wsp += 1
                self.wsp.add(w)
        self.candidate_rows += sum(1 for k in t.table["identity_kind"] if k == IDENTITY_CANDIDATE)


def validate(out_dir: Path, deep: bool = False, inventory_run: Path | None = None, log=print,
             geoid_dir: Path | None = None):
    """-> (summary dict, findings list). `geoid_dir`: the geoid model the build used — its SHA-256 must be the one
    the manifest records, and (with --deep) every building's geoid undulation is checked against it."""
    out_dir = Path(out_dir)
    f: list = []
    manifest = _load_json(out_dir / "tileset-manifest.json", f, "tileset-manifest.json")
    summary = {"format": None, "processing_run_id": None, "identity_scope": None, "buildings": 0, "tiles": 0,
               "bytes": 0, "wsp_id_rows": None, "candidate_rows": None, "no_surface_elevation_rows": None, "deep": bool(deep or inventory_run),
               "inventory_checked": bool(inventory_run), "builder_version": None, "findings": 0}
    if manifest is None:
        f.append("no manifest: the output was never completed (use `inspect` to look at what is there)")
        summary["findings"] = len(f)
        return summary, f
    deep = bool(deep or inventory_run)
    try:
        params = manifest["parameters"]
        scope = manifest["identity"]["scope"]
        summary.update(format=manifest["format"], processing_run_id=manifest["input"]["processing_run_id"],
                       identity_scope=scope, builder_version=manifest.get("builder_version"))
        if manifest["format"] != FORMAT:
            f.append(f"manifest format is {manifest['format']!r}, not {FORMAT!r}")
        vertical = manifest.get("vertical") or {}
        if vertical.get("relation") != geoid.RELATION or not (vertical.get("geoid") or {}).get("sha256"):
            f.append("the manifest does not state its vertical reference (h = H + N, the geoid model and its hash)")
        model = None
        if geoid_dir is not None:
            model = geoid.load(Path(geoid_dir))
            if model.meta["sha256"] != (vertical.get("geoid") or {}).get("sha256"):
                f.append(f"the geoid model in {geoid_dir} is not the one the manifest records")
                model = None
        summary["geoid_checked"] = model is not None
        root_doc = _load_json(out_dir / "tileset.json", f, "tileset.json")
        if root_doc is not None:
            if durable.sha256_file(out_dir / "tileset.json") != manifest["tileset_sha256"]:
                f.append("tileset.json: SHA-256 differs from the manifest")
            refs = check_tileset_tree(root_doc, "tileset.json", out_dir, f)
            want = {f"{c}/tileset.json" for c, v in manifest["counties"].items() if v["tiles"]}
            if set(refs) != want:
                f.append(f"tileset.json references {sorted(refs)} but the manifest has counties {sorted(want)}")
        seen = _Seen()
        for county, cm in sorted(manifest["counties"].items()):
            cdir = out_dir / county
            listed = {t["uri"]: t for t in cm["tiles"]}
            placed = {}
            if cm["tiles"]:
                doc = _load_json(cdir / "tileset.json", f, f"{county}/tileset.json")
                if doc is not None:
                    if durable.sha256_file(cdir / "tileset.json") != cm["tileset_sha256"]:
                        f.append(f"{county}/tileset.json: SHA-256 differs from the manifest")
                    if doc.get("root", {}).get("refine") != manifest["tiling"]["refine"]:
                        f.append(f"{county}/tileset.json: the root tile does not refine by "
                                 f"{manifest['tiling']['refine']}")
                    files: dict = {}
                    placed = check_tileset_tree(doc, f"{county}/tileset.json", cdir, f, True, files)
                    if set(placed) != set(listed):
                        f.append(f"{county}/tileset.json: references {len(placed)} tiles, the manifest lists "
                                 f"{len(listed)} ({len(set(placed) ^ set(listed))} differ)")
                    wrong_leaf = sum(1 for u, v in placed.items() if u in listed and v[2] != listed[u]["leaf"])
                    if wrong_leaf:
                        f.append(f"{county}/tileset.json: {wrong_leaf} tile(s) are a leaf in the tileset and an inner "
                                 f"tile in the manifest, or the reverse")
                    recorded = {t["uri"]: t["sha256"] for t in cm.get("tilesets", [])}
                    if files != recorded:
                        f.append(f"{county}: the subtree tilesets referenced ({len(files)}) are not the ones the "
                                 f"manifest records ({len(recorded)}), or a SHA-256 differs")
                    for stray in sorted(p.name for p in cdir.glob("*.json") if p.name != "tileset.json" and p.name not in recorded):
                        f.append(f"{county}/{stray}: file is not in the manifest")
            on_disk = {f"tiles/{p.name}" for p in (cdir / "tiles").iterdir()} if (cdir / "tiles").is_dir() else set()
            for extra in sorted(on_disk - set(listed)):
                f.append(f"{county}/{extra}: file is not in the manifest")
            n_build = n_unknown = 0
            for uri, rec in sorted(listed.items()):
                label = f"{county}/{uri}"
                path = cdir / uri
                if not path.is_file():
                    f.append(f"{label}: missing")
                    continue
                data = path.read_bytes()
                summary["tiles"] += 1
                summary["bytes"] += len(data)
                if len(data) != rec["bytes"] or hashlib.sha256(data).hexdigest() != rec["sha256"]:
                    f.append(f"{label}: size or SHA-256 differs from the manifest")
                    continue
                try:
                    t = glb.decode(data)
                except Tiles3DError as exc:
                    f.append(f"{label}: {exc}")
                    continue
                leaf = bool(rec.get("leaf", True))
                n_build += t.count if leaf else 0
                if deep and leaf and "base_elevation_m" in t.table:
                    n_unknown += int(np.sum(np.asarray(t.table["base_elevation_m"]) == NO_ELEVATION))
                if (t.count, len(t.positions), len(t.indices)) != (rec["features"], rec["vertices"], rec["triangles"]):
                    f.append(f"{label}: feature/vertex/triangle counts differ from the manifest")
                ex = t.extras
                if (ex.get("format"), ex.get("county"), ex.get("processing_run_id"), ex.get("identity_scope")) != (
                        FORMAT, county, summary["processing_run_id"], scope):
                    f.append(f"{label}: asset.extras do not name this output (format/county/run/identity scope)")
                tr, reg, _is_leaf = placed.get(uri, (None, None, None))
                for msg in check_tile(t, deep, params["nominal_height_m"], params["max_source_height_m"],
                                      params["skirt_m"], scope, tr, model if deep else None, reg):
                    f.append(f"{label}: {msg}")
                if deep:
                    seen.add(t, leaf)
                if not leaf and t.count > params["parent_keep"]:
                    f.append(f"{label}: an inner tile shows more than parent_keep buildings")
            summary["buildings"] += n_build
            if n_build != cm["buildings"]:
                f.append(f"{county}: leaf tiles hold {n_build} buildings, the manifest says {cm['buildings']}")
            if deep:
                summary["no_surface_elevation_rows"] = (summary.get("no_surface_elevation_rows") or 0) + n_unknown
                if n_unknown != cm.get("no_surface"):
                    f.append(f"{county}: {n_unknown} building(s) carry no surface elevation in the tiles, the manifest "
                             f"says {cm.get('no_surface')}")
            if max((t["features"] for t in cm["tiles"]), default=0) > params["max_per_tile"]:
                f.append(f"{county}: a tile exceeds max_per_tile")
        tot = manifest["totals"]
        if (tot["buildings"], tot["tiles"], tot["bytes"]) != (summary["buildings"], summary["tiles"], summary["bytes"]):
            f.append(f"manifest totals {tot['buildings']}/{tot['tiles']}/{tot['bytes']} differ from the files "
                     f"{summary['buildings']}/{summary['tiles']}/{summary['bytes']} (buildings/tiles/bytes)")
        if deep:
            summary["wsp_id_rows"], summary["candidate_rows"] = seen.wsp_rows, seen.candidate_rows
            if seen.dup_candidates:
                f.append(f"{seen.dup_candidates} candidate(s) are drawn more than once in the output")
            orphans = seen.inner - seen.candidates
            if orphans:
                f.append(f"{len(orphans)} building(s) shown by an inner tile are in no leaf tile")
            if seen.dup_wsp:
                f.append(f"{seen.dup_wsp} wsp_id value(s) are carried by more than one building")
            # 14 §16: what the manifest says was left out because its identity ended is in no tile, under no name
            ended = {e[0]: e[1] for e in (manifest["identity"].get("ended") or {}).get("entries", [])}
            drawn_ended = (seen.candidates | seen.inner) & set(ended)
            if drawn_ended:
                f.append(f"{len(drawn_ended)} candidate(s) the manifest lists as ended identities are drawn "
                         f"(e.g. {sorted(drawn_ended)[0]})")
            wsp_ended = seen.wsp & set(ended.values())
            if wsp_ended:
                f.append(f"{len(wsp_ended)} wsp_id value(s) of ended identities are carried by a drawn building "
                         f"(e.g. {sorted(wsp_ended)[0]})")
            listed_ended = sorted(c for cm in manifest["counties"].values() for c in cm.get("ended_not_drawn", []))
            if set(listed_ended) - set(ended) or len(listed_ended) != len(set(listed_ended)):
                f.append("a county's ended_not_drawn names a candidate the manifest's identity.ended does not list, "
                         "or names one twice")
        if inventory_run is not None:
            _check_inventory(out_dir, manifest, Path(inventory_run), f)
    except (KeyError, TypeError) as exc:
        f.append(f"tileset-manifest.json: not a {FORMAT} manifest ({type(exc).__name__}: {exc})")
    summary["findings"] = len(f)
    return summary, f


def _check_inventory(out_dir: Path, manifest: dict, run_dir: Path, f: list) -> None:
    """Every candidate of the M4 run (within the build's bbox) is drawn exactly once or reported as not drawn, from
    its representative footprint; nothing else is in the tiles."""
    try:
        run = inventory.read_run(run_dir)
    except Tiles3DError as exc:
        f.append(f"inventory: {exc}")
        return
    if (run.processing_run_id, run.manifest_sha256) != (manifest["input"]["processing_run_id"],
                                                         manifest["input"]["run_manifest_sha256"]):
        f.append("inventory: the given M4 run is not the run this output was built from")
        return
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        con = inventory.connect(Path(tmp), "1GB", 2)
        try:
            for county, cm in sorted(manifest["counties"].items()):
                expect = inventory.candidate_refs(con, run, county, manifest["parameters"].get("bbox"))
                drawn = {}
                for rec in cm["tiles"]:
                    if not rec.get("leaf", True):
                        continue                                  # an inner tile repeats buildings of its leaves
                    try:
                        t = glb.decode((out_dir / county / rec["uri"]).read_bytes())
                    except (OSError, Tiles3DError):
                        continue                                  # already a finding
                    tab = t.table
                    for k in range(t.count):
                        drawn[tab["candidate_id"][k]] = (tab["canonical_footprint_id"][k], tab["canonical_source"][k])
                skipped = {c for c, _reason in cm.get("not_extruded", [])}
                # candidates left out because their identity ended (14 §16): accounted for by name, and only when
                # the manifest's identity record lists them — the list cannot be used to drop a candidate quietly
                listed_ended = {e[0] for e in (manifest["identity"].get("ended") or {}).get("entries", [])}
                left_out = set(cm.get("ended_not_drawn", []))
                if left_out - listed_ended or left_out - set(expect):
                    f.append(f"inventory: {county}: ended_not_drawn names {len((left_out - listed_ended) | (left_out - set(expect)))} "
                             f"candidate(s) that the manifest's identity.ended does not list or that are not candidates "
                             f"of the run in this county")
                if (listed_ended & set(expect)) - left_out:
                    f.append(f"inventory: {county}: {len((listed_ended & set(expect)) - left_out)} candidate(s) listed "
                             f"in identity.ended are missing from the county's ended_not_drawn")
                skipped |= left_out & listed_ended
                missing = set(expect) - set(drawn) - skipped
                foreign = set(drawn) - set(expect)
                both = set(drawn) & skipped
                differ = sum(1 for c, v in drawn.items() if c in expect and expect[c] != v)
                if missing:
                    f.append(f"inventory: {county}: {len(missing)} candidate(s) of the run are neither drawn nor "
                             f"reported (e.g. {sorted(missing)[0]})")
                if foreign:
                    f.append(f"inventory: {county}: {len(foreign)} drawn building(s) are not candidates of the run")
                if both:
                    f.append(f"inventory: {county}: {len(both)} candidate(s) are both drawn and reported as not drawn")
                if differ:
                    f.append(f"inventory: {county}: {differ} building(s) are not drawn from their representative "
                             f"source footprint")
                if len(expect) != cm["buildings"] + len(skipped):
                    f.append(f"inventory: {county}: the run has {len(expect)} candidates; the manifest accounts for "
                             f"{cm['buildings']} drawn + {len(skipped)} not drawn")
        finally:
            con.close()


def inspect(directory: Path, deep: bool = False, log=print):
    """Read-only look at a directory of tiles WITHOUT a manifest (interrupted or legacy output): every *.glb and
    every tileset.json below it. -> (summary, findings)."""
    directory = Path(directory)
    f: list = []
    summary = {"directory": str(directory), "manifest_present": (directory / "tileset-manifest.json").is_file(),
               "tilesets": 0, "tiles": 0, "tiles_sound": 0, "bytes": 0, "buildings": 0, "triangles": 0,
               "wsp_id_rows": 0, "candidate_rows": 0, "deep": deep, "formats": {}, "findings": 0}
    placed = {}
    for ts in sorted(directory.rglob("tileset.json")):
        rel = ts.relative_to(directory)
        summary["tilesets"] += 1
        doc = _load_json(ts, f, str(rel))
        if doc is not None:
            for uri, v in check_tileset_tree(doc, str(rel), ts.parent, f, follow=ts.parent != directory).items():
                placed[(ts.parent / uri).resolve()] = v
    seen = _Seen()
    for path in sorted(directory.rglob("*.glb")):
        rel = path.relative_to(directory)
        data = path.read_bytes()
        summary["tiles"] += 1
        summary["bytes"] += len(data)
        if not data:
            f.append(f"{rel}: zero-byte file")
            continue
        try:
            t = glb.decode(data)
        except Tiles3DError as exc:
            f.append(f"{rel}: {exc}")
            continue
        fmt = str(t.extras.get("format"))
        summary["formats"][fmt] = summary["formats"].get(fmt, 0) + 1
        tr, reg, leaf = placed.get(path.resolve(), (None, None, True))
        found = check_tile(t, deep, transform=tr, region=reg)
        for msg in found:
            f.append(f"{rel}: {msg}")
        summary["tiles_sound"] += 0 if found else 1
        summary["buildings"] += t.count if leaf else 0           # an inner tile repeats buildings of its leaves
        summary["triangles"] += len(t.indices)
        seen.add(t, leaf)
    summary["wsp_id_rows"], summary["candidate_rows"] = seen.wsp_rows, seen.candidate_rows
    if seen.dup_candidates:
        f.append(f"{seen.dup_candidates} candidate(s) appear in more than one tile")
    summary["findings"] = len(f)
    summary["builder_version_of_this_validator"] = BUILDER_VERSION
    return summary, f
