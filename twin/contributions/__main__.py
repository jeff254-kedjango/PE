"""The contribution worker and its operator commands.

    export TWIN_DATABASE_URL=postgresql+psycopg2://twin_worker@db:5432/twin      # password: PGPASSFILE
    python -m PE.twin.contributions process                 # judge what is pending, once
    python -m PE.twin.contributions process --watch         # … and keep doing so (the worker of the API's upload path)
    python -m PE.twin.contributions label-sets [--role evaluation] [--all-versions]
    python -m PE.twin.contributions export-original SUBMISSION_UID --out FILE    # the original bytes, checksum verified
    python -m PE.twin.contributions contract                # the M7 CSV contract as JSON (no database)

The API files submissions with the twin_contributor credential and cannot validate, accept or read back a file; this
process does, as twin_worker. Exit status: 0 done, 1 refused / not found, 2 configuration or database error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from . import contract as C
from . import service as S


def _print(doc) -> None:
    print(json.dumps(doc, indent=1, sort_keys=True, default=S._default))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.twin.contributions", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("process", help="validate and register the submissions that have no result yet")
    p.add_argument("--watch", action="store_true", help="keep running")
    p.add_argument("--poll-s", type=float, default=0.5)
    p = sub.add_parser("label-sets", help="the label sets accepted contributions made available to matching evaluation")
    p.add_argument("--role", choices=C.LABEL_ROLES)
    p.add_argument("--all-versions", action="store_true", help="superseded versions too")
    p = sub.add_parser("export-original", help="write the original bytes of a submission to a file")
    p.add_argument("submission_uid")
    p.add_argument("--out", type=Path, required=True)
    sub.add_parser("contract", help="print the M7 CSV contract")
    a = ap.parse_args(argv)
    if a.command == "contract":
        _print(C.describe())
        return 0
    from PE.twin import db
    try:
        eng = db.runtime_engine(application_name="twin-contributions")
    except (db.ConfigurationError, db.NotReady, SQLAlchemyError) as exc:
        print(f"error: {type(exc).__name__}: {str(exc).strip()[:500]}", file=sys.stderr)
        return 2
    try:
        if a.command == "process":
            if a.watch:
                try:
                    S.serve(eng, poll_s=a.poll_s, log=lambda m: print(m, file=sys.stderr, flush=True))
                except KeyboardInterrupt:
                    pass
                return 0
            _print(S.process_pending(eng))
            return 0
        if a.command == "label-sets":
            raw = eng.raw_connection()
            try:
                _print(S.label_sets(raw.cursor(), role=a.role, current_only=not a.all_versions))
                raw.rollback()
            finally:
                raw.close()
            return 0
        got = S.original(eng, a.submission_uid)
        if got is None or not got["verified"]:
            print("error: no such submission, or its bytes do not match the recorded checksum", file=sys.stderr)
            return 1
        if a.out.exists():
            print(f"error: {a.out} exists; nothing is overwritten", file=sys.stderr)
            return 1
        a.out.write_bytes(got["content"])
        _print({"submission_uid": a.submission_uid, "sha256": got["sha256"], "bytes": len(got["content"]), "out": str(a.out)})
        return 0
    except SQLAlchemyError as exc:
        print(f"error: {type(exc).__name__}", file=sys.stderr)
        return 2
    finally:
        eng.dispose()


if __name__ == "__main__":
    sys.exit(main())
