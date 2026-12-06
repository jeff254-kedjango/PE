"""M6 LoD1 building tiles from an M4 inventory run (OGC 3D Tiles 1.1 / glTF 2.0).

  python -m PE.twin.tiles3d build <M4_RUN> --out <OUTPUT> --elevation <ELEVATION> --geoid <GEOID> [--workers 4] [--resume]
                                 [--counties mombasa,nairobi,nakuru] [--bbox W,S,E,N ...] [--identity-map FILE]
                                 [--expect-manifest-sha256 SHA]
  python -m PE.twin.tiles3d validate <OUTPUT> [--deep] [--inventory <M4_RUN>] [--geoid <GEOID>] [--json FILE]
  python -m PE.twin.tiles3d geoid-prepare <us_nga_egm08_25.tif> --out <GEOID>      (the EGM2008 window of the build)
  python -m PE.twin.tiles3d terrain-ellipsoidal <TERRAIN_V1> --out <NEW_TERRAIN> --geoid <GEOID> [--inputs <DSM_DIR>]
  python -m PE.twin.tiles3d inspect <DIRECTORY> [--deep] [--json FILE]      (tiles without a manifest; read-only)
  python -m PE.twin.tiles3d terrain-verify <TERRAIN_DIR> [--inputs <DSM_DIR>] [--json FILE]
  python -m PE.twin.tiles3d identity-map <PROCESSING_RUN_ID> --out FILE     (reads the registry of TWIN_DATABASE_URL)
  python -m PE.twin.tiles3d currency <OUTPUT>                               (reads the registry of TWIN_DATABASE_URL)

build     writes <OUTPUT>/<county>/tiles/*.glb, <county>/tileset.json, tileset.json, tileset-manifest.json and
          build-report.json. It never writes into an output it did not start, and never overwrites one without
          --resume. --bbox (repeatable) limits the build to candidates whose centroid is in one of the boxes (pilots).
identity-map  exports the candidate -> wsp_id pairs the identity registry holds for a run (a SELECT; nothing is
          issued). The scope written is "registry" for a production database (TWIN_ENV=production) and "test" for
          any other: tiles built from a test registry say so and are refused by a production API. Only ACTIVE
          identities are pairs; a candidate whose identity has ended (a withdrawn incorrect footprint, …) is listed
          as `ended` and the build leaves it out.
currency  compares a built output with the registry as it is now (a SELECT): stale when the output draws a
          footprint whose identity has ended since, or lacks one that was reinstated. The API makes the same
          comparison before every building response and does not serve the first kind (14 §16).
validate  checks an output against its manifest; --deep decodes every tile (geometry, winding, metadata);
          --inventory also reconciles every candidate with the M4 run.
Exit status: 0 success / no findings, 1 findings or a failed build, 2 usage.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import COUNTIES, Tiles3DError


def _bbox(text: str):
    try:
        w, s, e, n = (float(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("a bbox is west,south,east,north in degrees") from None
    if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
        raise argparse.ArgumentTypeError("a bbox needs west < east and south < north")
    return (w, s, e, n)


def _counties(text: str):
    names = tuple(c for c in text.split(",") if c)
    bad = [c for c in names if c not in COUNTIES]
    if bad or not names or len(set(names)) != len(names):
        raise argparse.ArgumentTypeError(f"counties are a comma-separated subset of {', '.join(COUNTIES)}")
    return tuple(sorted(names))


def _emit(summary: dict, findings: list, json_path, what: str) -> int:
    print(json.dumps(summary, indent=1))
    for line in findings:
        print(f"FINDING {line}")
    print(f"{what}: {len(findings)} finding(s)")
    if json_path:
        Path(json_path).write_text(json.dumps({"summary": summary, "findings": findings}, indent=1) + "\n")
    return 1 if findings else 0


def _cmd_build(a) -> int:
    from . import builder
    result = builder.build(a.run, a.out, a.elevation, counties=a.counties, workers=a.workers, resume=a.resume,
                           bbox=a.bbox, identity_map=a.identity_map, expect_manifest_sha256=a.expect_manifest_sha256,
                           memory_limit=a.memory_limit, max_per_tile=a.max_per_tile, parent_keep=a.parent_keep,
                           nominal_height_m=a.nominal_height_m, geoid_dir=a.geoid)
    print(json.dumps(result, indent=1))
    return 0


def _cmd_validate(a) -> int:
    from . import validate
    return _emit(*validate.validate(a.out, deep=a.deep, inventory_run=a.inventory, geoid_dir=a.geoid), a.json,
                 "validate")


def _cmd_geoid_prepare(a) -> int:
    from . import geoid
    meta = geoid.prepare(a.source, a.out)
    print(json.dumps({k: meta[k] for k in ("format", "model", "rows", "cols", "west_node", "north_node", "sha256",
                                           "min_m", "max_m")}, indent=1))
    return 0


def _cmd_terrain_ellipsoidal(a) -> int:
    from . import terrain_datum
    print(json.dumps(terrain_datum.convert(a.terrain, a.out, a.geoid, a.inputs), indent=1))
    return 0


def _cmd_inspect(a) -> int:
    from . import validate
    return _emit(*validate.inspect(a.directory, deep=a.deep), a.json, "inspect")


def _cmd_terrain(a) -> int:
    from . import terrain
    return _emit(*terrain.verify(a.terrain, a.inputs), a.json, "terrain-verify")


def _cmd_identity_map(a) -> int:
    import os

    from PE.twin import db as twin_db

    from . import durable, identity
    scope = "registry" if twin_db.is_production(os.environ) else "test"
    engine = twin_db.runtime_engine(os.environ, application_name="twin-tiles3d-identity-map", pool_size=1)
    try:
        with engine.connect() as conn:
            doc, stats = identity.export_from_registry(
                conn, a.processing_run_id, scope, f"identity registry (v_candidate_resolution), scope {scope}")
            conn.rollback()
    finally:
        engine.dispose()
    durable.publish_json(a.out, doc)
    print(json.dumps({"out": str(a.out), "scope": scope, **stats}, indent=1))
    return 0


def _cmd_currency(a) -> int:
    """Exit 0: the output agrees with the registry. Exit 1: it is stale (what differs is printed)."""
    import os

    from PE.twin import db as twin_db

    from . import identity
    try:
        manifest = json.loads((a.out / "tileset-manifest.json").read_text())
    except (OSError, ValueError) as exc:
        raise Tiles3DError(f"{a.out}: no readable tileset-manifest.json ({type(exc).__name__})") from None
    engine = twin_db.runtime_engine(os.environ, application_name="twin-tiles3d-currency", pool_size=1)
    try:
        with engine.connect() as conn:
            cur = conn.connection.cursor()
            cur.execute("SET TRANSACTION READ ONLY")
            state = identity.registry_currency(cur, manifest)
            conn.rollback()
    finally:
        engine.dispose()
    print(json.dumps({"out": str(a.out), **state}, indent=1))
    return 0 if state["status"] == "current" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.tiles3d", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("build", help="build tiles from an M4 run")
    p.add_argument("run", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--elevation", type=Path, required=True, help="directory of <county>.npy/.json elevation grids")
    p.add_argument("--geoid", type=Path, required=True,
                   help="EGM2008 geoid window (geoid-prepare): scene heights are h = H + N")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--counties", type=_counties, default=COUNTIES)
    p.add_argument("--bbox", type=_bbox, action="append")
    p.add_argument("--identity-map", type=Path)
    p.add_argument("--expect-manifest-sha256")
    p.add_argument("--memory-limit", default="2GB", help="DuckDB memory limit of the planning/staging step")
    p.add_argument("--max-per-tile", type=int, default=1500)
    p.add_argument("--parent-keep", type=int, default=500)
    p.add_argument("--nominal-height-m", type=float, default=3.0)
    p.set_defaults(fn=_cmd_build)
    p = sub.add_parser("validate", help="validate a published output")
    p.add_argument("out", type=Path)
    p.add_argument("--deep", action="store_true")
    p.add_argument("--inventory", type=Path)
    p.add_argument("--geoid", type=Path, help="the geoid model of the build: check it and every building's N")
    p.add_argument("--json", type=Path)
    p.set_defaults(fn=_cmd_validate)
    p = sub.add_parser("inspect", help="look at tiles that have no manifest (read-only)")
    p.add_argument("directory", type=Path)
    p.add_argument("--deep", action="store_true")
    p.add_argument("--json", type=Path)
    p.set_defaults(fn=_cmd_inspect)
    p = sub.add_parser("geoid-prepare", help="extract the EGM2008 window the build uses from the PROJ-data grid")
    p.add_argument("source", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(fn=_cmd_geoid_prepare)
    p = sub.add_parser("terrain-ellipsoidal", help="convert verified orthometric terrain to ellipsoidal (h = H + N)")
    p.add_argument("terrain", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--geoid", type=Path, required=True)
    p.add_argument("--inputs", type=Path, help="GLO-30 input directory: verify the source terrain against it first")
    p.set_defaults(fn=_cmd_terrain_ellipsoidal)
    p = sub.add_parser("terrain-verify", help="verify M6 terrain output against its manifest")
    p.add_argument("terrain", type=Path)
    p.add_argument("--inputs", type=Path, help="directory of the GLO-30 input files named by the manifest")
    p.add_argument("--json", type=Path)
    p.set_defaults(fn=_cmd_terrain)
    p = sub.add_parser("identity-map", help="export candidate -> wsp_id pairs of a run from the identity registry")
    p.add_argument("processing_run_id")
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(fn=_cmd_identity_map)
    p = sub.add_parser("currency", help="is a built output current with the identity registry? (exit 1: stale — an "
                                        "identity it draws has ended, or one it left out was reinstated)")
    p.add_argument("out", type=Path)
    p.set_defaults(fn=_cmd_currency)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except Tiles3DError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
