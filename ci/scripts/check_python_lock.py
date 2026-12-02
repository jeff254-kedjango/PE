"""Lockfile consistency for one Python environment.

    <venv>/bin/python ci/scripts/check_python_lock.py <venv> <constraints.txt> <requirements.txt>

Run with the environment's OWN interpreter. Fails (exit 1) unless:
  * every distribution installed in the environment is pinned in the constraints file, at exactly
    the installed version (nothing resolved freely, nothing drifted);
  * every top-level requirement is pinned there, the pin satisfies the requirement's specifier, and the
    requirement is INSTALLED (an environment whose `pip install` failed part-way — a network timeout — holds
    nothing that contradicts the lock: without this check an empty environment passed. Found 2026-12-02).
"""
from __future__ import annotations

import re
import sys
from importlib import metadata
from pathlib import Path

_IGNORED = {"pip", "setuptools", "wheel", "pkg-resources", "distribute"}   # the venv's own tooling


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pins(path: Path) -> dict[str, str]:
    pins = {}
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;]+)", line)
        if not m:
            sys.exit(f"{path}:{n}: not an exact pin: {raw!r}")
        pins[_norm(m.group(1))] = m.group(2)
    return pins


def main() -> int:
    venv, constraints, requirements = (Path(a) for a in sys.argv[1:4])
    try:
        from packaging.requirements import Requirement
    except ImportError:                      # not every service depends on packaging; pip vendors it
        from pip._vendor.packaging.requirements import Requirement

    pins = _pins(constraints)
    problems = []
    installed = {}
    for dist in metadata.distributions():
        name = _norm(dist.metadata["Name"])
        if name in _IGNORED:
            continue
        installed[name] = dist.version
        if name not in pins:
            problems.append(f"installed but not locked: {name}=={dist.version}")
        elif pins[name] != dist.version:
            problems.append(f"drift: {name} installed {dist.version}, locked {pins[name]}")
    for n, raw in enumerate(requirements.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        req = Requirement(line)
        name = _norm(req.name)
        if name not in pins:
            problems.append(f"{requirements.name}:{n}: {req} is not locked")
        elif req.specifier and not req.specifier.contains(pins[name], prereleases=True):
            problems.append(f"{requirements.name}:{n}: lock pins {name}=={pins[name]}, outside {req.specifier}")
        if name not in installed and (req.marker is None or req.marker.evaluate()):
            problems.append(f"{requirements.name}:{n}: {req.name} is required but not installed (incomplete environment)")
    unused = sorted(set(pins) - set(installed))
    print(f"lock {constraints.name}: {len(installed)} installed, {len(pins)} pinned"
          f"{f', {len(unused)} pinned but not needed here' if unused else ''} (env {venv})")
    for p in problems:
        print(f"  LOCK: {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
