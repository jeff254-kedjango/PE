"""Exchange shop → building references with the twin (M5.2 Workstream 2; services/building_identity.py).

    PYTHONPATH=<parent of PE> python -m PE.commerce.scripts.building_references export --out BUNDLE.json
    #   … the twin's worker:  python -m PE.twin.identity link-references BUNDLE.json --out RESULT.json
    PYTHONPATH=<parent of PE> python -m PE.commerce.scripts.building_references apply RESULT.json

``export`` reads every shop (SELECT only, never commits) and writes one ``link`` reference per shop —
its native id and stored point — as an owner-only (0600) file. ``apply`` stores each shop's ``wsp_id``
and outcome from the twin's result in ONE transaction and prints a JSON summary. A shop the twin could
not link stays explicitly not linked; unknown shop ids are skipped and counted; a second apply of the
same result changes nothing. Commerce never writes to the twin and never invents a ``wsp_id``.

Runs with the service's environment (DATABASE_URL — the runtime credential is enough: SELECT / UPDATE
on ``shops``). The columns come from the schema upgrade (``python -m PE.commerce.scripts.db_migrate apply``).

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
        db.rollback()  # export wrote nothing; apply already committed or rolled back
        db.close()
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
