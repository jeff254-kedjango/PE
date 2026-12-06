"""The build: one accepted M4 run -> per-county GLB tiles, tilesets, manifest. Bounded, resumable, deterministic.

Order of publication (each step durable before the next; durable.py):
    tile file  ->  journal line for that tile  ->  county tileset.json  ->  root tileset.json  ->  manifest
The manifest is written last and is the only sign of a complete build. Until it exists the output is unfinished and
`validate` says so.

Resume (`--resume`). The output's `_work/parameters.json` must be exactly the parameters of this invocation (same
run manifest, elevation grids, identity map, tiling and height parameters, builder version) — otherwise the build
refuses and asks for a new --out. A tile is kept only when its journal line names the same planned content
(`plan_digest`: parameters + the ordered candidate ids of the tile) AND the file on disk has the recorded size and
SHA-256. A journal line alone proves nothing: a missing, truncated, zero-filled or altered file is rebuilt. Files of
another build or format are never adopted.
"""
from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
import resource
import shutil
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from . import (BUILDER_VERSION, COUNTIES, DISTRIBUTION, FORMAT, HEIGHT_SOURCE_REPORTED, LOD, NO_ELEVATION,
               ORTHOMETRIC_DATUM, STANDARD, VERTICAL_REFERENCE, Tiles3DError,
               durable, elevation, geoid, glb, heights, identity, inventory, mesh, quadtree, tileset, validate, wkb)

FALLBACK_RULE = (f"the nearest surface value of the grid within {elevation.NEAREST_REACH_CELLS} cells of the "
                 f"centroid, else 0")
BATCH_BUILDINGS = 20000          # a worker task reads and builds about this many buildings at a time


@dataclass(frozen=True)
class Params:
    processing_run_id: str
    identity_scope: str = "none"
    nominal_height_m: float = 3.0
    max_source_height_m: float = 400.0
    skirt_m: float = 3.0
    max_per_tile: int = 1500         # a leaf tile's buildings (02 §7.2 allows up to 5,000; README "Format /3")
    parent_keep: int = 500           # the largest buildings an inner tile shows for its whole area
    subtree_max_tiles: int = tileset.SUBTREE_MAX_TILES
    error_scale: float = 1.0
    min_tolerance_m: float = mesh.MIN_TOLERANCE_M
    bbox: tuple | None = None        # tuple of (west, south, east, north): only candidates whose centroid is inside


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _peak_rss_mb() -> float:
    """Peak resident memory of THIS process. /proc VmHWM is per address space; getrusage's ru_maxrss survives exec, so
    a spawned worker would report its parent's peak."""
    try:
        with open("/proc/self/status") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return round(int(line.split()[1]) / 1024.0, 1)
    except (OSError, ValueError, IndexError):
        pass
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


class _Inline:
    """workers == 1: the same tasks, run in this process (no pool)."""
    def __init__(self, init, initargs):
        init(*initargs)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def submit(self, fn, *args):
        from concurrent.futures import Future
        fut = Future()
        try:
            fut.set_result(fn(*args))
        except BaseException as exc:          # the caller re-raises it from fut.result(), as a pool would
            if not isinstance(exc, Exception):
                raise
            fut.set_exception(exc)
        return fut


# ---- worker ---------------------------------------------------------------------------------------------------------
_W: dict = {}


def _worker_init(elevation_dir, identity_path, run_id, geoid_dir):
    _W["grids"] = {}
    _W["elevation_dir"] = Path(elevation_dir)
    _W["geoid"] = geoid.load(Path(geoid_dir), verify=False)                     # the parent verified it
    _W["identity"] = identity.load(Path(identity_path) if identity_path else None, run_id)


def _grid(county):
    g = _W["grids"].get(county)
    if g is None:
        g = _W["grids"][county] = elevation.load_grid(_W["elevation_dir"], county, verify=False)   # parent verified
    return g


def build_tile(rows, county: str, path: str, tile_no: int, plan_digest: str, params: Params, grid, idmap,
               tiles_dir: Path, leaf: bool = True, model: "geoid.Geoid | None" = None) -> dict:
    """Mesh, encode, self-validate and durably publish one tile; -> its journal record.

    Heights: `surface` / `base` are EGM2008 ORTHOMETRIC (the grid's values, kept in the metadata as they are); every
    scene position is ELLIPSOIDAL, h = H + N with N at the building's centroid (one N per building, so the prism
    stays level and as tall as its metadata says)."""
    if model is None:
        raise Tiles3DError("a geoid model is required: scene heights are ellipsoidal (h = H + N)")
    n = len(rows)
    lon = np.array([r[3] for r in rows], dtype=np.float64)
    lat = np.array([r[4] for r in rows], dtype=np.float64)
    surface, has_surface = grid.sample(lon, lat)              # NaN where no surface value exists
    # Where the surface elevation is unknown the prism still has to be drawn somewhere: at the nearest surface value
    # of the grid (within elevation.NEAREST_REACH_CELLS cells), else at 0. That is a DRAWING fallback, recorded as
    # such (`drawn_base_m`); the building's `base_elevation_m` stays noData.
    base = np.where(has_surface, surface, 0.0)
    at_zero = np.zeros(n, dtype=bool)
    for k in np.nonzero(~has_surface)[0]:
        value, found = grid.nearest_value(float(lon[k]), float(lat[k]))
        base[k] = value if found else 0.0
        at_zero[k] = not found
    geoms, unreadable = [], {}
    h_m, h_kind, levels, notes = np.zeros(n), [], np.full(n, heights.NO_LEVELS, dtype=np.int16), {}
    for k, r in enumerate(rows):
        try:
            geoms.append(wkb.polygons(r[2]))
        except Tiles3DError:
            geoms.append([])
            unreadable[k] = "unreadable_geometry"
        h, kind, lv, note = heights.decide(r[9], r[10], params.nominal_height_m, params.max_source_height_m)
        h_m[k], levels[k] = h, lv
        h_kind.append(kind)
        if note:
            notes[note] = notes.get(note, 0) + 1
    undulation = model.undulation(lon, lat)                   # N (m) at each building; raises outside the model
    base_h = base + undulation                                # ellipsoidal height of the drawn base (scene position)
    origin = (round(0.5 * (float(lon.min()) + float(lon.max())), 7), round(0.5 * (float(lat.min()) + float(lat.max())), 7),
              round(float(base_h.mean()), 1))                 # the tile frame's origin: an ellipsoidal height too
    m = mesh.build(geoms, base_h - params.skirt_m, base_h + h_m, origin, params.min_tolerance_m)
    not_drawn = [[rows[k][1], unreadable.get(k, reason)] for k, reason in m.not_drawn]
    rec = {"path": path, "tile_no": tile_no, "leaf": bool(leaf), "plan_digest": plan_digest, "planned": n,
           "features": len(m.kept), "not_extruded": not_drawn, "height_notes": notes, "geometry_ops": {
               k: v for k, v in m.stats.items() if k in ("vertices_merged_or_collinear", "holes_dropped",
                                                         "parts_dropped")},
           "tolerance_m": round(m.stats.get("tolerance_m", params.min_tolerance_m), 6)}
    if not m.kept:
        rec.update(empty=True, bytes=0, sha256=None, uri=None, vertices=0, triangles=0, counts={}, levels_asserted=0,
                   no_surface=0)
        return rec
    kept = m.kept
    refs = [idmap.resolve(rows[k][1]) for k in kept]
    table = {
        "identity_kind": [r[1] for r in refs], "wsp_id": [r[2] for r in refs],
        "candidate_id": [rows[k][1] for k in kept], "evidence_status": [rows[k][8] for k in kept],
        "canonical_source": [rows[k][6] for k in kept], "canonical_footprint_id": [rows[k][5] for k in kept],
        "n_sources": np.array([rows[k][7] for k in kept], dtype=np.uint8),
        "height_m": h_m[kept].astype(np.float32), "height_kind": [h_kind[k] for k in kept],
        "levels": levels[kept],
        "base_elevation_m": np.where(has_surface[kept], surface[kept], NO_ELEVATION).astype(np.float32),
        "drawn_base_m": base[kept].astype(np.float32),
        "geoid_undulation_m": undulation[kept].astype(np.float32)}
    if any(r[2] for r in refs):
        table["building_ref"] = [r[0] for r in refs]      # only where it says something candidate_id does not
    extras = {"county": county, "tile": path, "processing_run_id": params.processing_run_id,
              "identity_scope": params.identity_scope}
    data = glb.encode(m.positions, m.feature_ids, m.indices, table, extras)
    # extent of what is drawn: the ring vertices of the kept features, wall foot to roof
    ext = np.concatenate([ring for k in kept for poly in geoms[k] for ring in poly])
    z = [float((base_h[kept] - params.skirt_m).min()), float((base_h[kept] + h_m[kept]).max())]     # ellipsoidal
    transform = mesh.geodesy.enu_to_ecef_matrix(*origin)
    # never publish a tile the validator would refuse
    found = validate.check_tile(glb.decode(data), True, params.nominal_height_m, params.max_source_height_m,
                                params.skirt_m, params.identity_scope, transform, model,
                                mesh.geodesy.region(float(ext[:, 0].min()), float(ext[:, 1].min()),
                                                    float(ext[:, 0].max()), float(ext[:, 1].max()), z[0], z[1]))
    if found:
        raise Tiles3DError(f"{county}/{path}: the built tile fails its own validation: {'; '.join(found[:5])}")
    uri = f"tiles/{path}.glb"
    sha = durable.publish(tiles_dir / f"{path}.glb", data)

    def tally(values):
        out: dict = {}
        for v in values:
            out[v] = out.get(v, 0) + 1
        return dict(sorted(out.items()))

    rec.update(bytes=len(data), sha256=sha, uri=uri, vertices=int(len(m.positions)), triangles=int(len(m.indices)),
               counts={"canonical_source": tally(table["canonical_source"]),
                       "evidence_status": tally(table["evidence_status"]),
                       "height_kind": tally(table["height_kind"]), "identity_kind": tally(table["identity_kind"])},
               levels_asserted=int((levels[kept] >= 0).sum()), no_surface=int((~has_surface[kept]).sum()),
               fallback_base=(None if has_surface[kept].all() else
                              {"rule": FALLBACK_RULE,
                               "drawn_at_nearest_surface_value": int((~has_surface[kept] & ~at_zero[kept]).sum()),
                               "drawn_at_zero": int(at_zero[kept].sum())}),
               extent=[float(ext[:, 0].min()), float(ext[:, 1].min()), float(ext[:, 0].max()), float(ext[:, 1].max())],
               z=z, origin=list(origin), transform=mesh.geodesy.column_major(transform))
    return rec


def _build_batch(staged, county, tiles, params_dict, tiles_dir):
    """Worker task: `tiles` = [(tile_no, path, plan_digest, leaf), …]; -> (records, peak RSS MB)."""
    params = Params(**params_dict)
    if params.bbox is not None:
        params = Params(**dict(params_dict, bbox=tuple(tuple(b) for b in params.bbox)))
    rows = inventory.read_staged(Path(staged), [t[0] for t in tiles])
    out = []
    for tile_no, path, digest, leaf in tiles:
        out.append(build_tile(rows[tile_no], county, path, tile_no, digest, params, _grid(county), _W["identity"],
                              Path(tiles_dir), leaf, _W["geoid"]))
    return out, _peak_rss_mb()


# ---- orchestration --------------------------------------------------------------------------------------------------
def _fingerprint(run, grids, idmap, params: Params, counties, model) -> dict:
    p = asdict(params)
    p["bbox"] = [list(b) for b in params.bbox] if params.bbox else None
    return {"format": FORMAT, "builder_version": BUILDER_VERSION, "counties": list(counties), "params": p,
            "run_manifest_sha256": run.manifest_sha256, "identity_map_sha256": idmap.sha256,
            "elevation": [grids[c].provenance() for c in counties], "geoid": model.provenance()}


def _record_ok(rec: dict, digest: str, county_dir: Path) -> bool:
    """A journal record is trusted only with the same planned content and an intact file behind it."""
    if rec.get("plan_digest") != digest:
        return False
    if rec.get("empty"):
        return True
    path = county_dir / str(rec.get("uri"))
    try:
        return path.is_file() and path.stat().st_size == rec["bytes"] and durable.sha256_file(path) == rec["sha256"]
    except (OSError, KeyError):
        return False


def build(run_dir: Path, out: Path, elevation_dir: Path, counties=COUNTIES, workers: int = 4, resume: bool = False,
          bbox=None, identity_map: Path | None = None, expect_manifest_sha256: str | None = None,
          memory_limit: str = "2GB", log=print, geoid_dir: Path | None = None, **overrides) -> dict:
    t_start = time.time()
    out, elevation_dir = Path(out), Path(elevation_dir)
    counties = tuple(counties)
    if workers < 1:
        raise Tiles3DError("--workers must be at least 1")
    run = inventory.read_run(Path(run_dir), expect_manifest_sha256)
    idmap = identity.load(identity_map, run.processing_run_id)
    params = Params(processing_run_id=run.processing_run_id, identity_scope=idmap.scope,
                    bbox=tuple(tuple(float(v) for v in b) for b in bbox) if bbox else None, **overrides)
    if not (0 < params.parent_keep <= params.max_per_tile) or params.nominal_height_m <= 0 or params.skirt_m < 0:
        raise Tiles3DError("invalid tiling or height parameters")
    grids = {c: elevation.load_grid(elevation_dir, c) for c in counties}          # content hashes verified here
    # h = H + N is applied to ORTHOMETRIC grids only, and only once: a grid that says anything else (ellipsoidal,
    # already converted, unstated) is refused rather than converted
    for c, g in grids.items():
        if g.meta.get("vertical_datum") != ORTHOMETRIC_DATUM:
            raise Tiles3DError(f"elevation grid {c}: vertical datum {g.meta.get('vertical_datum')!r} is not "
                               f"{ORTHOMETRIC_DATUM!r}; the geoid correction is applied to EGM2008 orthometric "
                               f"heights only")
    if geoid_dir is None:
        raise Tiles3DError("--geoid is required: scene heights are WGS 84 ellipsoidal, h = H + N (EGM2008)")
    model = geoid.load(Path(geoid_dir))                                             # its SHA-256 verified here
    fp = _fingerprint(run, grids, idmap, params, counties, model)
    fp_sha = _sha(fp)

    work = out / "_work"
    params_file = work / "parameters.json"
    if out.exists() and any(out.iterdir()):
        if not resume:
            raise Tiles3DError(f"{out} is not empty: give --resume to continue that build, or a new --out "
                               f"(an existing output is never overwritten)")
        if not params_file.is_file():
            raise Tiles3DError(f"{out} has no _work/parameters.json: it is not an output of this builder; it is "
                               f"left untouched — use a new --out")
        if json.loads(params_file.read_text()) != fp:
            raise Tiles3DError(f"{out} was started with different inputs or parameters (run, elevation, identity "
                               f"map, tiling/height parameters or builder version): use a new --out")
    else:
        work.mkdir(parents=True, exist_ok=True)
        durable.publish_json(params_file, fp)
    # an unfinished build has no manifest; a resumed one loses it until it completes again
    (out / "tileset-manifest.json").unlink(missing_ok=True)

    ctx = multiprocessing.get_context("spawn")
    report = {"counties": {}, "workers": workers}
    county_out, peak_worker = {}, 0.0
    initargs = (str(elevation_dir), str(identity_map) if identity_map else None, run.processing_run_id,
                str(geoid_dir))
    executor = (_Inline(_worker_init, initargs) if workers == 1 else
                ProcessPoolExecutor(max_workers=workers, mp_context=ctx, initializer=_worker_init, initargs=initargs))
    with executor as pool:
        for county in counties:
            t0 = time.time()
            cdir = out / county
            tiles_dir = cdir / "tiles"
            tiles_dir.mkdir(parents=True, exist_ok=True)
            stale = durable.remove_stale_temporaries(tiles_dir) + durable.remove_stale_temporaries(cdir)
            con = inventory.connect(work / "duckdb", memory_limit, max(1, min(workers, 4)))
            try:
                idx = inventory.county_index(con, run, county, params.bbox)
                # 14 §16: a candidate whose identity has ended in the registry (a withdrawn incorrect footprint, …)
                # is not planned, staged or drawn — and is accounted for by name in the manifest
                gone = np.array([c in idmap.ended for c in idx["ids"]], dtype=bool)
                ended_here = sorted(str(c) for c in idx["ids"][gone])
                if ended_here:
                    for k in ("ids", "lon", "lat", "area"):
                        idx[k] = idx[k][~gone]
                ids = idx["ids"]
                nodes = quadtree.plan(idx["lon"], idx["lat"], idx["area"], ids, params.max_per_tile,
                                      params.parent_keep)
                digests = {n.path: hashlib.sha256((fp_sha + "\n" + county + "/" + n.path + ("\nleaf\n" if n.leaf else "\ninner\n")
                                                   + "\n".join(ids[n.members])).encode()).hexdigest()
                           for n in nodes}
                journal_path = work / f"{county}.journal.jsonl"
                journal, torn = durable.read_lines(journal_path)
                latest = {r.get("path"): r for r in journal}
                records, todo = {}, []
                for n in nodes:
                    rec = latest.get(n.path)
                    if rec is not None and _record_ok(rec, digests[n.path], cdir):
                        records[n.path] = rec
                    else:
                        todo.append(n)
                kept = len(records)
                if todo:
                    staged = work / f"{county}.staged.parquet"
                    sel = np.concatenate([n.members for n in todo])
                    nos = np.concatenate([np.full(len(n.members), n.tile_no, dtype=np.int32) for n in todo])
                    inventory.stage(con, run, county, ids[sel], nos, staged)
                    batches, cur, size = [], [], 0
                    for n in todo:
                        cur.append((n.tile_no, n.path, digests[n.path], n.leaf))
                        size += len(n.members)
                        if size >= BATCH_BUILDINGS:
                            batches.append(cur)
                            cur, size = [], 0
                    if cur:
                        batches.append(cur)
                    pd = asdict(params)
                    futures = [pool.submit(_build_batch, str(staged), county, b, pd, str(tiles_dir)) for b in batches]
                    for fut in as_completed(futures):
                        recs, rss = fut.result()
                        peak_worker = max(peak_worker, rss)
                        for rec in recs:                       # the file is durable: now, and only now, the journal
                            durable.append_line(journal_path, rec)
                            records[rec["path"]] = rec
                    staged.unlink(missing_ok=True)
            finally:
                con.close()
            # files that no planned tile owns (an earlier interrupted attempt with another plan cannot exist here —
            # the parameters are identical — but a foreign file must never be published by accident)
            planned_files = {f"{n.path}.glb" for n in nodes if not records[n.path].get("empty")}
            foreign = sorted(p.name for p in tiles_dir.iterdir() if p.name not in planned_files)
            if foreign:
                raise Tiles3DError(f"{county}: {len(foreign)} file(s) in {tiles_dir} belong to no planned tile "
                                   f"(e.g. {foreign[0]}); the output is left as it is")
            extras = {"processing_run_id": run.processing_run_id, "identity_scope": idmap.scope}
            doc, placed, subtrees = tileset.county_tileset(county, nodes, records, params.error_scale, extras,
                                                           params.subtree_max_tiles)
            cm = _county_manifest(nodes, records, idx)
            cm["ended_not_drawn"] = ended_here
            cm["candidates_selected"] += len(ended_here)       # selected by county / bbox: the drawn and the left out
            stray = sorted(p.name for p in cdir.glob("subtree-*.json") if p.name not in subtrees)
            if stray:
                raise Tiles3DError(f"{county}: {len(stray)} subtree file(s) in {cdir} belong to no planned subtree "
                                   f"(e.g. {stray[0]}); the output is left as it is")
            cm["tilesets"] = []
            if doc is not None:
                for uri, sub in sorted(subtrees.items()):          # subtrees first: the county tileset refers to them
                    sha = durable.publish_json(cdir / uri, sub)
                    cm["tilesets"].append({"uri": uri, "sha256": sha, "bytes": (cdir / uri).stat().st_size})
                cm["tileset_sha256"] = durable.publish_json(cdir / "tileset.json", doc)
                cm["region"], cm["geometric_error"] = placed["region"], placed["geometric_error"]
            else:
                (cdir / "tileset.json").unlink(missing_ok=True)
                cm["tileset_sha256"], cm["region"], cm["geometric_error"] = None, None, None
            county_out[county] = cm
            secs = round(time.time() - t0, 1)
            report["counties"][county] = {"seconds": secs, "tiles_built": len(todo), "tiles_kept": kept,
                                          "journal_lines_unreadable": torn, "stale_temporaries_removed": stale}
            log(f"{county}: {cm['buildings']} buildings in {len(cm['tiles'])} tiles ({cm['leaf_tiles']} leaves; "
                f"{len(todo)} built, {kept} kept; {len(ended_here)} candidate(s) of ended identities not drawn), "
                f"{cm['bytes'] / 1e6:.1f} MB, {secs} s")

    with_content = {c: {"region": m["region"], "geometric_error": m["geometric_error"]}
                    for c, m in county_out.items() if m["tiles"]}
    if not with_content:
        raise Tiles3DError("nothing to draw: no candidate of the run falls inside the requested counties / bbox")
    root_sha = durable.publish_json(out / "tileset.json", tileset.root_tileset(
        with_content, {"processing_run_id": run.processing_run_id, "identity_scope": idmap.scope}))
    totals = {"buildings": sum(m["buildings"] for m in county_out.values()),
              "tiles": sum(len(m["tiles"]) for m in county_out.values()),
              "leaf_tiles": sum(m["leaf_tiles"] for m in county_out.values()),
              "tileset_files": 1 + sum(1 + len(m["tilesets"]) for m in county_out.values() if m["tiles"]),
              "bytes": sum(m["bytes"] for m in county_out.values()),
              "triangles": sum(m["triangles"] for m in county_out.values()),
              "not_extruded": sum(len(m["not_extruded"]) for m in county_out.values())}
    manifest = {
        "format": FORMAT, "builder_version": BUILDER_VERSION, "standard": STANDARD, "lod": LOD,
        "distribution": DISTRIBUTION, "input": run.describe(), "identity": idmap.describe(),
        "height": {
            "nominal_height_m": params.nominal_height_m,
            "nominal_is": "a fixed drawing height for buildings with no height assertion — not a measurement (02 §7.2); "
                          "shown as 'Height unknown'",
            "source_reported": "the height statement of the candidate's member footprints (OSM height tag, Microsoft "
                               "height property) when they state exactly one plain numeric value in "
                               "(0, max_source_height_m]; unverified",
            "levels": "OSM building:levels when exactly one non-negative integer value exists; never derived from a "
                      "height"},
        "terrain": {"grids": fp["elevation"], "vertical_reference": VERTICAL_REFERENCE},
        "vertical": {"scene_heights": "WGS 84 ellipsoidal height (EPSG:4979), metres",
                     "source_heights": "EGM2008 orthometric height (EPSG:3855), metres — base_elevation_m, "
                                       "drawn_base_m, the elevation grids",
                     "relation": geoid.RELATION, "applied_at": "the building's centroid, one N per building",
                     "property": "geoid_undulation_m (N, per building)", "geoid": fp["geoid"],
                     "approved": "Project Owner, 2026-12-04 (14 §13)"},
        "elevation": {
            "base_elevation_m": "surface elevation at the building's centroid, bilinear in the county grid; "
                                f"{NO_ELEVATION:g} (noData) where no surface value exists — unknown, never zero",
            "no_data": NO_ELEVATION,
            "drawn_base_m": "where the prism is drawn from: base_elevation_m when known, otherwise a drawing fallback "
                            "(" + FALLBACK_RULE + ") that is not an elevation; orthometric like the grid",
            "geoid_undulation_m": "EGM2008 geoid undulation N at the building's centroid; the prism is drawn from "
                                  "drawn_base_m + geoid_undulation_m (ellipsoidal)",
            "buildings_without_surface_elevation": sum(m["no_surface"] for m in county_out.values())},
        "tiling": {"refine": "REPLACE",
                   "rule": "a leaf tile holds every building of its area; an inner tile holds the parent_keep largest "
                           "of its area and is replaced by its children. Every building is in exactly one LEAF; the "
                           "totals count leaves (inner tiles repeat buildings of their subtree)",
                   "max_per_tile": params.max_per_tile, "parent_keep": params.parent_keep,
                   "subtree_max_tiles": params.subtree_max_tiles,
                   "geometric_error": f"inner tile: {params.error_scale:g} x the side of a square of the footprint "
                                      f"area of the largest building the tile leaves out; leaf: 0"},
        "geometry": {"frame": "tile-local east-north-up at the tile origin (through ECEF), stored in glTF axes",
                     "orientation": "counter-clockwise seen from outside; roof + walls, no floor; no stored normals "
                                    "(flat faces; no directed edge is used by two triangles)",
                     "vertices": "two per footprint vertex (wall foot, roof), shared by the roof and the walls",
                     "operations": "positions are rounded to float32 first; vertices closer than the tolerance are "
                                   "merged and near-collinear vertices dropped on those stored values, then the "
                                   "footprint is triangulated — counted per county; the inventory geometry is not "
                                   "changed",
                     "min_tolerance_m": params.min_tolerance_m},
        "parameters": fp["params"], "counties": county_out, "totals": totals,
        "tileset": "tileset.json", "tileset_sha256": root_sha}
    manifest_sha = durable.publish_json(out / "tileset-manifest.json", manifest)
    shutil.rmtree(work / "duckdb", ignore_errors=True)
    report.update(seconds=round(time.time() - t_start, 1), peak_rss_mb_parent=_peak_rss_mb(),
                  peak_rss_mb_largest_worker=peak_worker, manifest_sha256=manifest_sha, totals=totals,
                  finished_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    durable.publish_json(out / "build-report.json", report)
    return {"totals": totals, "report": report}


def _county_manifest(nodes, records, idx) -> dict:
    """Counts are of the LEAVES (every building once); bytes, vertices and triangles are of all the tiles."""
    tiles, counts, notes, ops, not_extruded = [], {}, {}, {}, []
    levels = no_surface = buildings = 0
    for n in nodes:
        r = records[n.path]
        if n.leaf:
            not_extruded.extend(r.get("not_extruded", []))
            for k, v in r.get("height_notes", {}).items():
                notes[k] = notes.get(k, 0) + v
        for k, v in r.get("geometry_ops", {}).items():
            ops[k] = ops.get(k, 0) + v
        if r.get("empty"):
            continue
        tiles.append({**{k: r[k] for k in ("path", "uri", "bytes", "sha256", "features", "vertices", "triangles")},
                      "leaf": bool(n.leaf)})
        if not n.leaf:
            continue
        buildings += r["features"]
        for group, d in r["counts"].items():
            g = counts.setdefault(group, {})
            for k, v in d.items():
                g[k] = g.get(k, 0) + v
        levels += r["levels_asserted"]
        no_surface += r["no_surface"]
    return {"buildings": buildings, "bytes": sum(t["bytes"] for t in tiles),
            "leaf_tiles": sum(1 for t in tiles if t["leaf"]),
            "buildings_repeated_in_inner_tiles": sum(t["features"] for t in tiles if not t["leaf"]),
            "triangles": sum(t["triangles"] for t in tiles), "vertices": sum(t["vertices"] for t in tiles),
            "candidates_in_county": idx["county_candidates"], "candidates_selected": int(len(idx["ids"])),
            "counts": {g: dict(sorted(d.items())) for g, d in sorted(counts.items())},
            "height_notes": dict(sorted(notes.items())), "geometry_operations": dict(sorted(ops.items())),
            "levels_asserted": levels, "no_surface": no_surface,
            "max_buildings_per_tile": max((t["features"] for t in tiles), default=0),
            "not_extruded": sorted(not_extruded), "tiles": tiles}


__all__ = ["Params", "build", "build_tile", "HEIGHT_SOURCE_REPORTED"]
