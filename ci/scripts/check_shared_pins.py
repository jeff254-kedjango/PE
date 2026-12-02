"""One integration environment: the same Python and the same version of every shared package.

    python3 ci/scripts/check_shared_pins.py <python X.Y.Z> <service> <service> [<service> ...] [--report FILE]

For the named services (ci/lib.sh PE_INTEGRATION_SERVICES: weespas, commerce, twin) it reads the locks
ci/constraints/<service>.txt and fails (exit 1) unless:
  * every lock says, in its first line, that it was generated for the SAME Python minor version as <python>;
  * every package that appears in MORE THAN ONE of the locks is pinned to the SAME version in each of them.

A package only one service uses is that service's business. A justified exception would be listed in ALLOWED below
with its reason; there is none. With --report the table of shared packages is written as JSON (evidence).
Standard library only: it runs before any virtualenv exists.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOWED: dict[str, str] = {}       # package -> why its versions may differ between the integration services (none)


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(service: str) -> tuple[str, dict[str, str]]:
    path = ROOT / "ci" / "constraints" / f"{service}.txt"
    lines = path.read_text().splitlines()
    m = re.search(r"— Python (\d+\.\d+)\. ", lines[0]) if lines else None
    if not m:
        sys.exit(f"{path}: the first line does not name the Python the lock was generated for")
    pins = {}
    for n, raw in enumerate(lines, 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        pin = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;]+)", line)
        if not pin:
            sys.exit(f"{path}:{n}: not an exact pin: {raw!r}")
        pins[norm(pin.group(1))] = pin.group(2)
    return m.group(1), pins


def compare(python: str, services: list[str]) -> tuple[list[str], dict]:
    problems, locks = [], {}
    for s in services:
        minor, pins = read_lock(s)
        locks[s] = pins
        if minor != python.rsplit(".", 1)[0]:
            problems.append(f"ci/constraints/{s}.txt is a lock for Python {minor}; the integration environment is Python {python}")
    shared = {}
    for name in sorted({n for pins in locks.values() for n in pins}):
        have = {s: locks[s][name] for s in services if name in locks[s]}
        if len(have) < 2:
            continue
        shared[name] = have
        if len(set(have.values())) > 1 and name not in ALLOWED:
            problems.append(f"{name}: " + ", ".join(f"{s} {v}" for s, v in have.items()) + " — a shared package has ONE version")
    return problems, shared


def main(argv: list[str]) -> int:
    report = None
    if "--report" in argv:
        i = argv.index("--report")
        report = Path(argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    if len(argv) < 3 or not re.fullmatch(r"\d+\.\d+\.\d+", argv[0]):
        sys.exit(__doc__)
    python, services = argv[0], argv[1:]
    problems, shared = compare(python, services)
    if report is not None:
        report.write_text(json.dumps({"python": python, "services": services, "shared_packages": shared,
                                      "allowed_differences": ALLOWED, "problems": problems}, indent=1, sort_keys=True) + "\n")
    if problems:
        print("shared-package check FAILED:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 1
    print(f"shared-package check: Python {python}; {len(shared)} packages shared by {', '.join(services)}, one version each")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
