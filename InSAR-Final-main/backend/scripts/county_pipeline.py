"""County-scale acquisition and processing orchestration (M7 §4.1): drives the EXISTING chain — HyP3
ordering, clip, reproject, MintPy, pre-join gates, join, dataset generations — per county stack and
tile, resumably, with a dry run. No pipeline, scoring or validation logic lives here.

    cd InSAR-Final-main/backend
    python -m scripts.county_pipeline init --frame-plan PLAN_DIR \
        --county-boundaries ADM1.zip::geoBoundaries-KEN-ADM1.geojson --county nairobi --run-dir RUN_DIR
    python -m scripts.county_pipeline status --run-dir RUN_DIR
    python -m scripts.county_pipeline run    --run-dir RUN_DIR --dry-run            # the commands, nothing run
    python -m scripts.county_pipeline run    --run-dir RUN_DIR [--tile T …] [--max-tiles N]
    python -m scripts.county_pipeline join   --run-dir RUN_DIR                      # one CANDIDATE generation

How a county is partitioned (scripts/counties.py)
  county → STACKS (flight direction, relative orbit — from the frame plan's `required` stacks)
         → TILES  (a fixed grid; only tiles that meet the county outline). A tile is an AOI-shaped unit:
           one raster work directory (data/hyp3_work/<tile>/, …_clipped/, …_4326/), one MintPy run
           directory per stack (data/mintpy/<tile>_<DIRECTION>_<path>/) and one partition of the
           analytical store (parquet/<table>/aoi=<tile>/) — the existing layout, with more partitions.

Per tile, in order (each step is the documented `python -m scripts.<module>` entry point):
    acquire:<stack>   scripts.hyp3_pipeline submit --aoi <tile> --track <track> --start … --end … --watch -y
                      (the catalogue window is the frame plan's; full-frame products are shared: a pair
                      already on disk for a sibling tile is linked, not re-ordered —
                      hyp3_pipeline._link_existing_products). Ordering is slice-aware: one job per
                      along-track slice the tile needs and epoch pair; the step is `done` only when
                      every planned slice is on disk (a failed HyP3 job fails the step; `retry` and
                      `run` order only what is missing).
    clip · reproject  once per tile (both are orbit-agnostic). `clip` mosaics the slices of an epoch
                      pair of a tile on a slice seam and refuses a pair with a missing slice.
    mintpy:<stack> · verify:<stack>   per stack of the tile (the ≥ 24-epoch gate is in `verify`)
Then, for every tile whose steps are done: `join` builds ONE candidate generation holding all of them
(scripts.join_insar.join_many) — validated, never activated here. Activation stays the operator's
`python -m scripts.datasets activate <id>`.

Resumability: RUN_DIR/run.json records the state of every step (pending · done · failed · unsupported).
It is rewritten atomically after each step; `run` continues at the first step that is not done, and a
failed step stops its tile only. Every wrapped script is idempotent on work already on disk.

What does NOT execute, stated in the run itself
  * A stack whose epochs need more than one along-track scene (frame plan: Nakuru ascending 130) is
    ordered per slice (scripts/hyp3_pipeline.plan_slice_pairs) and its stack record says so
    (`scenes_needed_per_epoch`, `ordering`). Until 2026-12-05 such a stack was `unsupported`; a run
    file written then keeps those steps (they are still reported and never executed) — plan a new run.
    Verified with synthetic scenes, a HyP3 stand-in and synthetic rasters only.
  * Real county acquisition and processing were NOT RUN — DEFERRED BY OWNER. In the locked test
    environment the orchestration is exercised with a stubbed tool runner (tests/test_county_pipeline.py).

Exit status: 0 done, 1 refused / a step failed, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from scripts import counties as C
from scripts import frame_plan as FP
from scripts import hyp3_pipeline as HP

RUN_FORMAT = "pe-insar-county-run/1"
RUN_FILE = "run.json"
STATES = ("pending", "done", "failed", "unsupported")
# A stack serves a tile when at least this share of the tile's area inside the county lies inside the
# stack's footprint (frame plan). Below it the tile is still listed, with its fraction — never hidden.
TILE_COVER = FP.FULL_COVER
SINGLE_SLICE_ORDERING = "one HyP3 job per epoch pair (slice-aware job key)"
MULTI_SLICE_ORDERING = ("this stack needs {n} along-track scenes per epoch (frame plan): one HyP3 job per slice a "
                        "tile needs and epoch pair; the slices of a tile on a seam are mosaicked at the clip stage "
                        "(scripts/mosaic_slices.py). Synthetic-verified only")


class Refused(RuntimeError):
    """The request cannot be carried out (nothing was changed)."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_date(text: str) -> bool:
    try:
        datetime.strptime(text, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _write_atomic(path: Path, doc: dict) -> None:
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    data = (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode()
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def load_run(run_dir: Path) -> dict:
    try:
        doc = json.loads((Path(run_dir) / RUN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Refused(f"no readable county run in {run_dir}: {e}") from e
    if not isinstance(doc, dict) or doc.get("format") != RUN_FORMAT:
        raise Refused(f"{run_dir} does not hold a {RUN_FORMAT} run")
    return doc


def save_run(run_dir: Path, doc: dict) -> None:
    doc["updated_utc"] = _now()
    _write_atomic(Path(run_dir) / RUN_FILE, doc)


# ---- init: the plan of the run ----------------------------------------------------------------------

def build_run(plan: dict, county_spec: str, county_codes: list[str], *, max_tiles: Optional[int] = None) -> dict:
    """The run document for the given counties: stacks from the frame plan's `required` candidate
    stacks, tiles from the county outline, and each tile's ordered steps (all `pending`, or
    `unsupported` with the reason)."""
    from shapely import wkt as _wkt
    from shapely.geometry import box
    by_county = {c["county"]: c for c in plan["counties"]}
    for code in county_codes:
        if code not in by_county:
            raise Refused(f"frame plan {plan['plan_id']} has no county {code!r}")
    try:
        fc, src = FP.read_boundary(county_spec)
        geoms = FP.county_geometries(fc, [C.by_code(c) for c in county_codes])
    except FP.Refused as e:
        raise Refused(str(e)) from e
    stacks, tiles = {}, {}
    for code in county_codes:
        county, cgeom = C.by_code(code), geoms[code][0]
        tracks = {t["stack_id"]: t for t in by_county[code]["tracks"]}
        required = sorted((s for s in by_county[code]["candidate_stacks"] if s["role"] == "required"),
                          key=lambda s: (s["track_id"].split("/")[0], s["selection_order"]))
        if not required:
            raise Refused(f"{code}: the frame plan lists no required stack")
        footprints = {}
        for s in required:
            t = tracks[s["stack_id"]]
            n = int(t["county_coverage"]["scenes_needed_per_regular_epoch"])
            footprints[s["stack_id"]] = _wkt.loads(t["county_coverage"]["stack_footprint_wkt"])
            stacks[s["stack_id"]] = {
                "stack_id": s["stack_id"], "county": code, "track": t["track_id"],
                "flight_direction": t["flight_direction"], "relative_orbit": t["relative_orbit"],
                "epochs": t["temporal"]["epochs"], "first": t["temporal"]["first"], "last": t["temporal"]["last"],
                "gaps_over_36_days": t["temporal"]["gaps_over_36_days"],
                "scenes_needed_per_epoch": n,
                "ordering": SINGLE_SLICE_ORDERING if n == 1 else MULTI_SLICE_ORDERING.format(n=n),
                "orderable": True, "not_orderable_reason": None}
        n_tiles = 0
        for tile in C.all_tiles(county):
            _, row, col = C.parse_tile(tile)
            cell = box(*C.tile_bbox(county, row, col))
            inside = cell.intersection(cgeom)
            if inside.is_empty or inside.area <= 0:
                continue                                   # a grid cell outside the county outline
            if max_tiles is not None and n_tiles >= max_tiles:
                break
            n_tiles += 1
            chosen, partial = {}, {}
            for direction in ("ASCENDING", "DESCENDING"):
                best = None
                for s in required:
                    if stacks[s["stack_id"]]["flight_direction"] != direction:
                        continue
                    frac = inside.intersection(footprints[s["stack_id"]]).area / inside.area
                    if frac >= TILE_COVER:
                        best = (s["stack_id"], frac)
                        break                                  # the first required stack that holds the tile
                    if frac > 0 and (best is None or frac > best[1]):
                        best = (s["stack_id"], frac)
                if best is not None:
                    chosen[direction] = best[0]
                    if best[1] < TILE_COVER:
                        partial[best[0]] = round(best[1], 6)
            tile_stacks = [chosen[d] for d in ("ASCENDING", "DESCENDING") if d in chosen]
            steps = []
            for sid in tile_stacks:
                ok = stacks[sid]["orderable"]
                steps.append({"step": f"acquire:{sid}", "state": "pending" if ok else "unsupported",
                              "reason": None if ok else stacks[sid]["not_orderable_reason"]})
            usable = [sid for sid in tile_stacks if stacks[sid]["orderable"]]
            if usable:
                steps += [{"step": "clip", "state": "pending", "reason": None},
                          {"step": "reproject", "state": "pending", "reason": None}]
                for sid in usable:
                    steps += [{"step": f"mintpy:{sid}", "state": "pending", "reason": None},
                              {"step": f"verify:{sid}", "state": "pending", "reason": None}]
            tiles[tile] = {"tile": tile, "county": code, "bbox": [round(v, 7) for v in cell.bounds],
                           "area_inside_county_fraction": round(inside.area / cell.area, 6),
                           "ascending_stack": chosen.get("ASCENDING"), "descending_stack": chosen.get("DESCENDING"),
                           "partial_stack_coverage": partial, "steps": steps, "join": None}
    window = plan.get("window")
    if (not isinstance(window, list) or len(window) != 2
            or any(not isinstance(d, str) or not _is_date(d) for d in window) or window[0] > window[1]):
        raise Refused(f"frame plan {plan['plan_id']} has no usable catalogue window ({window!r}): the stacks' epochs "
                      "cannot be ordered for the period the plan describes")
    return {"format": RUN_FORMAT, "created_utc": _now(), "frame_plan_id": plan["plan_id"],
            "window": list(window),
            "county_boundaries": {**src, "path": Path(src["path"]).name},
            "counties": list(county_codes), "tile_side_m": C.TILE_SIDE_M,
            "tile_side_status": "provisional (scripts/counties.py)",
            "stacks": stacks, "tiles": tiles, "generations": [],
            "notes": ["nothing is ordered, processed or activated by `init`",
                      "real county acquisition and processing: NOT RUN — DEFERRED BY OWNER"]}


def init_run(run_dir: Path, plan_dir: Path, county_spec: str, county_codes: list[str], *,
             max_tiles: Optional[int] = None) -> dict:
    run_dir = Path(run_dir)
    if (run_dir / RUN_FILE).exists():
        raise Refused(f"{run_dir} already holds a run: a run is resumed, never re-initialised")
    try:
        plan = FP.load_plan(plan_dir)
    except FP.Refused as e:
        raise Refused(str(e)) from e
    doc = build_run(plan, county_spec, county_codes, max_tiles=max_tiles)
    run_dir.mkdir(parents=True, exist_ok=True)
    save_run(run_dir, doc)
    return doc


# ---- run: steps -------------------------------------------------------------------------------------

def step_command(doc: dict, tile: str, step: str) -> tuple[list[str], dict]:
    """(`python -m …` arguments, extra environment) of one step of one tile."""
    name, _, sid = step.partition(":")
    track = doc["stacks"][sid]["track"] if sid else ""
    if name == "acquire":
        # the catalogue window of the frame plan: the stack's epochs, gaps and freshness were stated for it
        # (a run file from before 2026-12-05 has none and orders hyp3_pipeline's default window)
        window = doc.get("window")
        span = ["--start", window[0], "--end", window[1]] if window else []
        return ["-m", "scripts.hyp3_pipeline", "submit", "--aoi", tile, "--track", track, *span, "--watch", "-y"], {}
    if name in ("clip", "reproject"):
        return HP.stage_command(name, tile)
    if name in ("mintpy", "verify"):
        return HP.stage_command(name, tile, track)
    raise ValueError(f"unknown step {step!r}")


def run_steps(run_dir: Path, *, tiles: Optional[list[str]] = None, max_tiles: Optional[int] = None,
              dry_run: bool = False, runner=None, log=print) -> dict:
    """Run every pending step of the selected tiles, in order, saving the state after each.
    A failed or unsupported step ends ITS tile (the next tile proceeds). `dry_run` prints the
    commands and changes nothing. `runner(args, env) -> exit code` is injectable (tests)."""
    doc = load_run(run_dir)
    selected = list(tiles) if tiles else sorted(doc["tiles"])
    unknown = [t for t in selected if t not in doc["tiles"]]
    if unknown:
        raise Refused(f"not tiles of this run: {unknown}")
    summary = {"tiles": 0, "steps_run": 0, "steps_failed": 0, "tiles_complete": 0, "tiles_stopped": {}}
    for tile in selected[:max_tiles] if max_tiles else selected:
        unit = doc["tiles"][tile]
        summary["tiles"] += 1
        for st in unit["steps"]:
            if st["state"] == "done":
                continue
            args, env = step_command(doc, tile, st["step"])
            cmd = " ".join([*(f"{k}={v}" for k, v in env.items()), "python", *args])
            if st["state"] == "unsupported":
                log(f"  {tile} [{st['step']}] UNSUPPORTED: {st['reason']}")
                summary["tiles_stopped"][tile] = f"{st['step']}: unsupported"
                continue                                       # the tile's other stack may still proceed
            if dry_run:
                log(f"  {tile} [{st['step']}] {cmd}  (dry run: not executed)")
                continue
            log(f"  {tile} [{st['step']}] {cmd}")
            st["started_utc"] = _now()
            try:
                code = (runner or HP._run_module)(args, env)
            except OSError as e:
                code, st["reason"] = -1, f"could not be started: {type(e).__name__}: {e}"
            summary["steps_run"] += 1
            if code != 0:
                st["state"] = "failed"
                st["reason"] = st.get("reason") or f"exit {code}"
                st["finished_utc"] = _now()
                save_run(run_dir, doc)
                summary["steps_failed"] += 1
                summary["tiles_stopped"][tile] = f"{st['step']}: {st['reason']}"
                break
            st["state"], st["reason"], st["finished_utc"] = "done", None, _now()
            save_run(run_dir, doc)
        if not dry_run and tile_ready(unit):
            summary["tiles_complete"] += 1
    return summary


def tile_ready(unit: dict) -> bool:
    """A tile can be joined when it has at least one verified stack and no step is pending or failed."""
    verified = [s for s in unit["steps"] if s["step"].startswith("verify:") and s["state"] == "done"]
    return bool(verified) and all(s["state"] in ("done", "unsupported") for s in unit["steps"])


def retry_failed(run_dir: Path, tiles: Optional[list[str]] = None) -> int:
    """Put failed steps back to `pending` (after the operator fixed the cause). Returns how many."""
    doc = load_run(run_dir)
    n = 0
    for tile, unit in doc["tiles"].items():
        if tiles and tile not in tiles:
            continue
        for st in unit["steps"]:
            if st["state"] == "failed":
                st["state"], st["reason"] = "pending", None
                n += 1
    if n:
        save_run(run_dir, doc)
    return n


# ---- join: one candidate generation for the ready tiles ------------------------------------------------

def join_ready(run_dir: Path, *, data_dir: Optional[Path] = None, joiner=None, log=print) -> dict:
    """Join every ready, not yet joined tile into ONE candidate generation (scripts.join_insar.
    join_many). The tile's main track is its ascending stack where that was verified, else its
    descending one. The candidate is validated and left a CANDIDATE: nothing is activated."""
    doc = load_run(run_dir)
    units = []
    for tile in sorted(doc["tiles"]):
        unit = doc["tiles"][tile]
        if not tile_ready(unit) or (unit.get("join") or {}).get("state") == "joined":
            continue
        verified = [s["step"].split(":", 1)[1] for s in unit["steps"]
                    if s["step"].startswith("verify:") and s["state"] == "done"]
        main = unit["ascending_stack"] if unit["ascending_stack"] in verified else verified[0]
        units.append((tile, doc["stacks"][main]["track"]))
    if not units:
        return {"state": "nothing_to_join", "joined": [], "failed": {}, "generation_id": None}
    if joiner is None:
        from scripts import join_insar
        joiner = join_insar.join_many
    res = joiner(units, data_dir=data_dir, producer={"county_run": doc["frame_plan_id"]}, log=log)
    for tile, _track in units:
        if tile in res["joined"]:
            doc["tiles"][tile]["join"] = {"state": "joined", "generation_id": res["generation_id"],
                                          "status": res["statuses"].get(tile)}
        else:
            doc["tiles"][tile]["join"] = {"state": "failed", "generation_id": res["generation_id"],
                                          "reason": res["failed"].get(tile) or res["failed"].get("*")}
    doc["generations"].append({"generation_id": res["generation_id"], "state": res["state"], "at": _now(),
                               "tiles": res["joined"], "activated": False,
                               "activate_with": f"python -m scripts.datasets activate {res['generation_id']}"
                               if res["state"] == "candidate" else None})
    save_run(run_dir, doc)
    return res


def status(run_dir: Path) -> dict:
    doc = load_run(run_dir)
    counts = {s: 0 for s in STATES}
    for unit in doc["tiles"].values():
        for st in unit["steps"]:
            counts[st["state"]] += 1
    return {"frame_plan_id": doc["frame_plan_id"], "counties": doc["counties"],
            "window": doc.get("window"),
            "stacks": {sid: {"track": s["track"], "epochs": s["epochs"], "orderable": s["orderable"],
                             "not_orderable_reason": s["not_orderable_reason"],
                             "scenes_needed_per_epoch": s.get("scenes_needed_per_epoch"),
                             "ordering": s.get("ordering"),
                             "tiles": sum(1 for u in doc["tiles"].values()
                                          if sid in (u["ascending_stack"], u["descending_stack"]))}
                       for sid, s in sorted(doc["stacks"].items())},
            "tiles": len(doc["tiles"]), "steps": counts,
            "tiles_ready_to_join": sum(1 for u in doc["tiles"].values()
                                       if tile_ready(u) and (u.get("join") or {}).get("state") != "joined"),
            "tiles_joined": sum(1 for u in doc["tiles"].values() if (u.get("join") or {}).get("state") == "joined"),
            "tiles_without_descending_stack": sum(1 for u in doc["tiles"].values() if not u["descending_stack"]),
            "tiles_with_partial_stack_coverage": sum(1 for u in doc["tiles"].values() if u["partial_stack_coverage"]),
            "generations": doc["generations"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scripts.county_pipeline", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="plan a county run from a frame plan (nothing is ordered)")
    i.add_argument("--frame-plan", required=True, type=Path, help="a plan directory of scripts.frame_plan")
    i.add_argument("--county-boundaries", required=True, help="GeoJSON path or ARCHIVE.zip::member (ADM1)")
    i.add_argument("--county", action="append", required=True, choices=[c.code for c in C.COUNTIES])
    i.add_argument("--max-tiles", type=int, help="only the first N tiles per county (a pilot)")
    i.add_argument("--run-dir", required=True, type=Path)
    for name, hlp in (("status", "state of every stack and step"), ("run", "run the pending steps"),
                      ("join", "join the ready tiles into one candidate generation"),
                      ("retry", "set failed steps back to pending")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--run-dir", required=True, type=Path)
        if name in ("run", "retry"):
            p.add_argument("--tile", action="append")
        if name == "run":
            p.add_argument("--max-tiles", type=int)
            p.add_argument("--dry-run", action="store_true", help="print the commands, run nothing")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "init":
            doc = init_run(a.run_dir, a.frame_plan, a.county_boundaries, a.county, max_tiles=a.max_tiles)
            print(json.dumps(status(a.run_dir), indent=1))
            return 0 if doc["tiles"] else 1
        if a.cmd == "status":
            print(json.dumps(status(a.run_dir), indent=1))
            return 0
        if a.cmd == "run":
            s = run_steps(a.run_dir, tiles=a.tile, max_tiles=a.max_tiles, dry_run=a.dry_run)
            print(json.dumps({**s, "dry_run": a.dry_run}, indent=1))
            return 1 if s["steps_failed"] else 0
        if a.cmd == "retry":
            print(json.dumps({"steps_reset": retry_failed(a.run_dir, a.tile)}))
            return 0
        res = join_ready(a.run_dir)
        print(json.dumps(res, indent=1))
        return 0 if res["state"] in ("candidate", "nothing_to_join") else 1
    except (Refused, FP.Refused) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
