"""Check that the three places that name the approved media origins agree.

The approved media origins are configured in three files, one per deployable:

    weespas-frontend  VITE_MEDIA_ORIGINS   what a browser may LOAD (page-side check + img-src CSP)
    weespas           MEDIA_ORIGINS        what the API will STORE (profile avatar)
    commerce          MEDIA_ORIGINS        what the API will STORE (media_urls, shop avatar/banner)

A mismatch always fails closed — an origin missing from a backend cannot be stored, one
missing from the frontend is stored but shown as a placeholder — so drift is never a privacy
problem, only a confusing one. This check makes it loud instead of silent: run it wherever the
three env files are assembled (CI, a deploy script).

    PYTHONPATH=<parent of PE> python -m PE.weespas.scripts.check_media_origins \\
        --frontend weespas-frontend/.env.production --weespas weespas/.env --commerce commerce/.env

Each argument is an env file (KEY=VALUE lines); a file that does not set the variable counts as
"no extra origin". Exit status: 0 = all three agree, 1 = they differ or an entry is not a bare
origin, 2 = a file could not be read. Reads only; changes nothing.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional

from PE.weespas.core.media_policy import parse_media_origins


def read_env_value(path: Path, key: str) -> str:
    """The value of ``key`` in an env file ('' if absent). Last assignment wins, as in a shell."""
    value = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, rest = line.partition("=")
        if name.strip().removeprefix("export ").strip() == key:
            value = rest.strip().strip("'\"")
    return value


def compare(values: dict[str, str]) -> list[str]:
    """Human-readable problems with ``{label: raw value}``; empty when all agree."""
    problems: list[str] = []
    parsed: dict[str, frozenset] = {}
    for label, raw in values.items():
        try:
            parsed[label] = parse_media_origins(raw)
        except ValueError as exc:
            problems.append(f"{label}: {exc}")
    if problems:
        return problems
    everything = frozenset().union(*parsed.values())
    for label, origins in parsed.items():
        missing = sorted(everything - origins)
        if missing:
            problems.append(f"{label} is missing {', '.join(missing)}")
    return problems


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check that the approved media origins agree across deployables.")
    parser.add_argument("--frontend", required=True, type=Path, help="env file with VITE_MEDIA_ORIGINS")
    parser.add_argument("--weespas", required=True, type=Path, help="env file with MEDIA_ORIGINS (weespas)")
    parser.add_argument("--commerce", required=True, type=Path, help="env file with MEDIA_ORIGINS (commerce)")
    args = parser.parse_args(argv)
    try:
        values = {
            f"frontend VITE_MEDIA_ORIGINS ({args.frontend})": read_env_value(args.frontend, "VITE_MEDIA_ORIGINS"),
            f"weespas MEDIA_ORIGINS ({args.weespas})": read_env_value(args.weespas, "MEDIA_ORIGINS"),
            f"commerce MEDIA_ORIGINS ({args.commerce})": read_env_value(args.commerce, "MEDIA_ORIGINS"),
        }
    except OSError as exc:
        print(f"check_media_origins: {exc}", file=sys.stderr)
        return 2
    problems = compare(values)
    if problems:
        print("Approved media origins DIFFER between deployables:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    origins = sorted(parse_media_origins(next(iter(values.values()))))
    print("Approved media origins agree: " + (", ".join(origins) if origins else "(none beyond the page and API origins)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
