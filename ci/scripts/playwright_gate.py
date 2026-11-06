"""Gate on a Playwright JSON report (weespas-frontend/e2e/playwright.config.cjs writes one).

    python3 ci/scripts/playwright_gate.py <results.json> <skip-allowlist.txt>

Fails unless every test ran and passed on its FIRST attempt:
  * a failed, timed-out or interrupted test fails the gate;
  * a test that passed only on a retry (flaky) fails the gate — retries may diagnose, never hide;
  * a skipped test fails the gate unless ci/skip-allowlist.txt names it (same format as the pytest
    guard; the node id here is `e2e:<spec file> > <title path> [<project>]`).
Also fails if the report holds no test at all (a run that collected nothing proves nothing).
"""
from __future__ import annotations

import fnmatch
import json
import re
import sys
from pathlib import Path


def _glob(name: str, pattern: str) -> bool:
    """Shell-style match where only `*` and `?` are wildcards. Node ids contain literal brackets —
    `[mobile]`, `[c6d44bd]` — which fnmatch would read as character classes and silently not match."""
    return fnmatch.fnmatchcase(name, pattern.replace("[", "[[]"))


def _allowlist(path: Path):
    out = []
    for line in path.read_text().splitlines() if path.exists() else []:
        line = line.strip()
        if line and not line.startswith("#"):
            glob, rx, why = [p.strip() for p in line.split("|")]
            out.append((glob, re.compile(rx), why))
    return out


def _walk(suite, titles):
    for spec in suite.get("specs", []):
        for test in spec.get("tests", []):
            yield [*titles, spec["title"]], spec.get("file", suite.get("file", "?")), test
    for child in suite.get("suites", []):
        yield from _walk(child, [*titles, child["title"]] if child.get("title") and not child["title"].endswith(".cjs") else titles)


def main() -> int:
    report, allow = json.loads(Path(sys.argv[1]).read_text()), _allowlist(Path(sys.argv[2]))
    total = passed = 0
    bad, allowed = [], []
    for top in report.get("suites", []):
        for titles, file, test in _walk(top, []):
            total += 1
            node = f"e2e:{Path(file).name} > {' > '.join(titles)} [{test.get('projectName', '?')}]"
            results = test.get("results", [])
            first = results[0]["status"] if results else "skipped"
            if test.get("status") == "skipped" or first == "skipped":
                reason = "; ".join(a.get("description", "") for a in test.get("annotations", []) if a.get("type") == "skip")
                hit = next((w for g, rx, w in allow if _glob(node, g) and rx.search(reason)), None)
                (allowed if hit else bad).append(f"SKIPPED {node}: {reason or '(no reason)'}" + (f"  [{hit}]" if hit else ""))
            elif first != "passed":
                bad.append(f"{'FLAKY (failed first, passed on retry)' if test.get('status') == 'flaky' else first.upper()} {node}")
            else:
                passed += 1
    print(f"playwright: {total} tests, {passed} passed first time, {len(allowed)} allowlisted skips, {len(bad)} refused")
    for line in allowed:
        print(f"  ALLOWED  {line}")
    for line in bad:
        print(f"  REFUSED  {line}")
    if total == 0:
        print("  REFUSED  the report contains no test")
    return 1 if bad or total == 0 else 0


if __name__ == "__main__":
    sys.exit(main())
