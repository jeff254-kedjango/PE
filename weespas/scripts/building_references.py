"""Listing references to the permanent building identity (M5.2 Workstream 2) — export / apply.

Weespas never writes to the digital twin. It exports a reference bundle; the twin's worker
registers the references and writes a result; Weespas applies that result next to its listings
(table `listing_building_identity`). A listing id is a reference to a building, never an identity:
a listing the twin could not resolve stays `unresolved` / `ambiguous` — nothing is guessed.

    # 1. export: every ACTIVE listing as `link` (exact stored point), every withdrawn listing
    #    that still holds an identity as `unlink`
    python -m PE.weespas.scripts.building_references export --out /secure/dir/weespas-refs.json

    # 2. (twin worker) python -m PE.twin.identity link-references weespas-refs.json --out result.json

    # 3. apply the twin's result — one transaction; re-applying the same result changes nothing
    python -m PE.weespas.scripts.building_references apply /secure/dir/result.json

PRIVACY: the bundle holds listing ids with EXACT coordinates and the result says which building a
listing is in — both as sensitive as a listing's exact location. `export` writes the file with mode
0600 and refuses a path inside the repository; keep the result file equally private and delete both
when applied. This command prints counts only: never a `wsp_id`, never a coordinate.

Runs with the application's database credential (DATABASE_URL), like the other scripts here.
Exit status: 0 done · 2 refused (nothing was written; the reason is printed on stderr).
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
from typing import Optional


def _default_actor() -> str:
    try:
        return f"weespas-export:{getpass.getuser()}"
    except Exception:
        return "weespas-export"


def _parse(argv: Optional[list[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m PE.weespas.scripts.building_references",
        description=__doc__.split("\n\n")[0],
    )
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export", help="write the reference bundle for the twin (mode 0600)")
    exp.add_argument("--out", required=True, help="bundle file to write — outside the repository")
    exp.add_argument("--actor", default=_default_actor(),
                     help="who exported it (recorded by the twin with every reference)")
    app = sub.add_parser("apply", help="apply a result document written by the twin")
    app.add_argument("result", help="the twin's RESULT.json for this application's bundle")
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse(argv)

    from PE.weespas.core.database import SessionLocal
    from PE.weespas.services import building_reference_service as refs

    try:
        if args.command == "export":
            refs.private_output_path(args.out)        # refuse before opening the database
            db = SessionLocal()
            try:
                summary = refs.export_bundle(db, args.out, actor=args.actor)
            finally:
                db.close()
        else:
            doc = refs.load_result(args.result)       # verified before the database is opened
            db = SessionLocal()
            try:
                summary = refs.apply_result(db, doc)
            finally:
                db.close()
    except refs.Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
