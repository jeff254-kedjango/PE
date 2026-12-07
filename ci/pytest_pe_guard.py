"""pytest plugin used by every CI backend suite (`-p pytest_pe_guard`, ci/test-backend.sh).

Two guarantees a green run must carry, enforced only when PE_CI_GUARD=1:

1. **Nothing was skipped.** A skip in CI means a dependency (Redis, PostgreSQL, PostGIS, git
   history, a seeded DuckDB, ...) was missing and the test silently did not run. Every skip and
   xfail fails the session unless ci/skip-allowlist.txt names it with a justification:

       <nodeid glob> | <reason regex> | <why this skip is legitimate in CI>

2. **The code under test is this checkout's.** The services import through the `PE.*` namespace
   (and InSAR through `app.*`), resolved from sys.path. A stray `PE/` beside the checkout — another
   clone, an old worktree — can win that lookup, and the suite would then test other code. After
   collection every such module must live under PE_REPO_ROOT, or the session stops.

Always prints a one-line skip summary, so a local run shows what CI would refuse.
"""
from __future__ import annotations

import fnmatch
import os
import re
import sys
from pathlib import Path


def _glob(name: str, pattern: str) -> bool:
    """Shell-style match where only `*` and `?` are wildcards. Node ids contain literal brackets —
    `[mobile]`, `[c6d44bd]` — which fnmatch would read as character classes and silently not match."""
    return fnmatch.fnmatchcase(name, pattern.replace("[", "[[]"))

import pytest

_ON = os.environ.get("PE_CI_GUARD", "").strip().lower() in {"1", "true", "yes"}
_PACKAGES = ("PE", "app", "scripts")


def _allowlist() -> list[tuple[str, re.Pattern, str]]:
    path = Path(os.environ.get("PE_SKIP_ALLOWLIST", Path(__file__).with_name("skip-allowlist.txt")))
    entries = []
    if path.exists():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) != 3 or not all(parts):
                raise pytest.UsageError(f"{path}:{n}: expected '<nodeid glob> | <reason regex> | <justification>'")
            entries.append((parts[0], re.compile(parts[1]), parts[2]))
    return entries


def _reason(report) -> str:
    if hasattr(report, "wasxfail"):
        return f"xfail: {report.wasxfail}"
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    return str(longrepr)


class _Guard:
    def __init__(self):
        self.skips: list[tuple[str, str]] = []
        self.deselected: list[str] = []

    def pytest_collection_finish(self, session):
        root = os.environ.get("PE_REPO_ROOT")
        if not root:
            if _ON:
                raise pytest.UsageError("PE_CI_GUARD=1 needs PE_REPO_ROOT (the checkout under test)")
            return
        root = Path(root).resolve()
        foreign = []
        for name, mod in list(sys.modules.items()):
            top = name.split(".", 1)[0]
            # Only code that was actually EXECUTED counts: a namespace package (`PE`, `PE.weespas`)
            # may have a harmless empty portion elsewhere on sys.path; its modules may not.
            f = getattr(mod, "__file__", None)
            if top not in _PACKAGES or not f:
                continue
            p = Path(f).resolve()
            if root in p.parents:
                continue
            if top != "PE" and "site-packages" in p.parts:   # a third-party `app` / `scripts`
                continue
            foreign.append(f"{name} -> {p}")
        if foreign:
            msg = ("pe-guard: modules imported from OUTSIDE the checkout under test "
                   f"({root}):\n  " + "\n  ".join(sorted(foreign)[:20]))
            if _ON:
                pytest.exit(msg, returncode=3)
            print("\n" + msg, file=sys.stderr)

    def pytest_deselected(self, items):
        # A deselected test (--deselect, -k, -m) is NOT a skip: it is never run, it is absent from the JUnit report and
        # from every count taken from it ("0 skipped" says nothing about it). Named here so that the log does.
        self.deselected.extend(item.nodeid for item in items)

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            self.skips.append((report.nodeid, _reason(report)))

    def pytest_sessionfinish(self, session, exitstatus):
        allow = _allowlist()
        refused, allowed = [], []
        for nodeid, reason in self.skips:
            hit = next((j for g, rx, j in allow if _glob(nodeid, g) and rx.search(reason)), None)
            (allowed if hit else refused).append((nodeid, reason, hit))
        tr = session.config.pluginmanager.get_plugin("terminalreporter")
        write = (lambda s: tr.write_line(s)) if tr else print
        write(f"pe-guard: {len(self.skips)} skipped/xfailed ({len(allowed)} allowlisted, "
              f"{len(refused)} not){'' if _ON else ' [guard off: PE_CI_GUARD unset]'}")
        write(f"pe-guard: {len(self.deselected)} deselected (not run, not in the JUnit report, not counted as skipped)")
        for nodeid in self.deselected[:25]:
            write(f"pe-guard: DESELECTED  {nodeid}")
        if len(self.deselected) > 25:
            write(f"pe-guard: DESELECTED  … and {len(self.deselected) - 25} more")
        for nodeid, reason, why in allowed:
            write(f"pe-guard: ALLOWED  {nodeid}: {reason}  [{why}]")
        for nodeid, reason, _ in refused:
            write(f"pe-guard: REFUSED  {nodeid}: {reason}")
        if _ON and refused and session.exitstatus == 0:
            write("pe-guard: FAIL — a skipped test did not run; provide its dependency or justify it "
                  "in ci/skip-allowlist.txt")
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_configure(config):
    config.pluginmanager.register(_Guard(), "pe_guard")
