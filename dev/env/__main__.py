"""python -m PE.dev.env {doctor|upgrade} — see PE/dev/env/README.md.

  doctor  [--server HOST:PORT] [--json FILE]
          READ-ONLY diagnosis. A service whose runtime URL is not configured is tried as its conventional runtime
          role and database on --server (default 127.0.0.1:5433; password from ~/.pgpass).
  upgrade [--dry-run] [--adopt-legacy] [--provision auto|always|never] [--mark-development] [--only SERVICE …]
          provision roles → twin → commerce → weespas (install | upgrade | adopt-legacy, as detected) → grants →
          keys (when configured) → doctor. Safe to re-run. Development tap and a local server only.

Exit status: 0 ready · 1 done / inspected with findings · 2 usage or configuration · 3 refused by a safety gate
(nothing changed) · 4 a step failed (the step's own transaction was rolled back; earlier steps stay applied).
"""
from __future__ import annotations

import argparse
import sys

from PE.dev.env import EXIT_REFUSED, EXIT_USAGE
from PE.dev.env import config as C


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m PE.dev.env", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    d = sub.add_parser("doctor", help="read-only diagnosis")
    d.add_argument("--server", default="127.0.0.1:5433", help="HOST:PORT used for a service whose runtime URL is not "
                   "configured (default: the standing development cluster)")
    d.add_argument("--json", default=None, help="also write the raw probe results to FILE")
    u = sub.add_parser("upgrade", help="bring the three databases to this release")
    u.add_argument("--dry-run", action="store_true", help="inspect and print the plan; change nothing")
    u.add_argument("--adopt-legacy", action="store_true",
                   help="allow the one-time adoption of a pre-Alembic legacy Weespas database (take a backup first)")
    u.add_argument("--provision", choices=("auto", "always", "never"), default="auto",
                   help="run the superuser provisioning step: when needed (default), always, or never")
    u.add_argument("--mark-development", action="store_true",
                   help="mark the three databases as DEVELOPMENT databases (COMMENT ON DATABASE … "
                        "'pe-demo-seed:development'), the precondition of the development seed")
    u.add_argument("--only", action="append", choices=C.SERVICES, default=None, help="limit to these services")
    a = ap.parse_args(argv)
    try:
        if a.command == "doctor":
            from PE.dev.env import doctor
            return doctor.main(a)
        from PE.dev.env import upgrade
        return upgrade.main(a)
    except C.ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except C.Refused as exc:
        print(f"refused (nothing was changed): {exc}", file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
