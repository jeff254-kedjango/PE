"""Exchange shop → building references with the twin (M5.2 Workstream 2; services/building_identity.py).

    PYTHONPATH=<parent of PE> python -m PE.commerce.scripts.building_references export --out BUNDLE.json
    #   … the twin's worker:  python -m PE.twin.identity link-references BUNDLE.json --out RESULT.json
    PYTHONPATH=<parent of PE> python -m PE.commerce.scripts.building_references apply RESULT.json

``export`` reads every shop (SELECT only, never commits) and writes one reference per shop — its native
id, its stored point (``link``; a shop without a point is an ``unlink``) and the location state the
reference is exported for (``source_state``) — as an owner-only (0600) file. ``apply`` stores each
shop's ``wsp_id`` and outcome from the twin's result in ONE transaction and prints a JSON summary. A
shop the twin could not link stays explicitly not linked; unknown shop ids are skipped and counted; a
second apply of the same result changes nothing. Commerce never writes to the twin and never invents a
``wsp_id``.

A result is applied to the shop state it was exported for, and to nothing else. An inconsistent
document (an outcome that does not answer its action, an entry that does not name its ``source_state``,
a wrong entry count, a bad hash, another source, a dry run) is refused whole: exit 2, nothing written.
An entry for a shop whose point changed after the export is STALE: it is refused for that shop —
nothing about the shop changes — and counted in the summary (``skipped_stale``, ``skipped_stale_shop_ids``)
while the current entries apply (exit 0). When ``skipped_stale`` is not zero, run another round.

M7 (WP-C7): ``apply`` never points a shop that already has a building at ANOTHER building — a building
merge, split or retirement in the registry is REPORTED for review (the summary's ``review_required`` /
``building_changes``) and no business is ever touched. The reported changes are read and settled here:

    … building_references reviews                              # the open reviews, as JSON (read-only)
    … building_references accept REVIEW_ID --actor "<person>"  # apply ONE reported change to ONE shop

``--actor`` is a free-text LABEL: it is required and recorded, and it does not authenticate anybody.
What the system itself verified — the database login this tool connected as and the operating-system
account running it — is recorded separately in the append-only event (``recorded_by``) and printed
(``attribution``). Commerce has no per-operator identity yet: who may accept a review, and how that
person is authenticated, is an open owner decision (OD-30). Until it is taken, the gate on this command
is the database credential and the host account, and the audit row says exactly that.

Runs with the service's environment (DATABASE_URL — the runtime credential is enough: SELECT / UPDATE
on ``shops`` and ``shop_building_reviews``, INSERT on the append-only ``business_identity_events``). The columns come from the schema upgrade (``python -m PE.commerce.scripts.db_migrate apply``).

Exit status: 0 = done, 2 = refused / could not run (nothing written).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m PE.commerce.scripts.building_references",
                                     description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_export = sub.add_parser("export", help="write the reference bundle for the twin")
    p_export.add_argument("--out", required=True, type=Path, help="bundle file to write (mode 0600)")
    p_apply = sub.add_parser("apply", help="store the wsp_ids of a twin result")
    p_apply.add_argument("result", type=Path, help="the twin's pe-identity-reference-result/1 file")
    sub.add_parser("reviews", help="list the building changes that were reported for review")
    p_accept = sub.add_parser("accept", help="apply one reported building change to its shop")
    p_accept.add_argument("review_id")
    p_accept.add_argument("--actor", required=True,
                          help="a label naming the person accepting it (recorded; NOT a verified identity)")
    args = parser.parse_args(argv)

    from PE.commerce.services import building_identity as bi

    doc = None
    if args.command == "apply":                  # refuse a bad document before opening the database
        try:
            doc = bi.load_result(args.result)
        except bi.Refused as exc:
            print(f"building_references: refused: {exc}", file=sys.stderr)
            return 2
    try:
        from PE.commerce.core.database import SessionLocal
        db = SessionLocal()
    except Exception as exc:  # configuration / connection problems
        print(f"building_references: could not start: {exc}", file=sys.stderr)
        return 2
    try:
        if args.command == "export":
            bundle, stats = bi.export_bundle(db)
            bi.write_private(args.out, bundle)
            summary = {"exported": True, "out": str(args.out), "source_id": bundle["source_id"],
                       "source_version": bundle["source_version"], "bundle_sha256": bundle["bundle_sha256"], **stats}
        elif args.command == "reviews":
            rows = bi.open_reviews(db)
            summary = {"open_reviews": len(rows), "reviews": rows}
        elif args.command == "accept":
            summary = bi.accept_review(db, args.review_id, actor=args.actor)
        else:
            summary = bi.apply_result(db, doc)
    except bi.Refused as exc:
        print(f"building_references: refused: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # database problems: apply_result rolled back, nothing was stored
        detail = getattr(exc, "orig", None) or exc
        print(f"building_references: {args.command} failed: {type(detail).__name__}: {str(detail).strip()}",
              file=sys.stderr)
        return 2
    finally:
        db.rollback()  # export / reviews wrote nothing; apply / accept already committed or rolled back
        db.close()
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
