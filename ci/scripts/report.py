"""Summarize one CI job's reports directory: every step's status + duration, every JUnit suite's
counts. Prints a table, writes summary.json beside the reports, and (in GitHub Actions) appends a
Markdown table to the job summary.

    python3 ci/scripts/report.py <reports-dir>
"""
from __future__ import annotations

import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _junit(path: Path) -> dict:
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "time": 0.0}
    for s in suites:
        for k in ("tests", "failures", "errors", "skipped"):
            total[k] += int(s.get(k, 0))
        total["time"] += float(s.get("time", 0.0))
    total["passed"] = total["tests"] - total["failures"] - total["errors"] - total["skipped"]
    return total


_PYTEST_END = re.compile(r"^=+ (.*\bin [0-9.]+s\b.*) =+$")


def _deselected(log: Path) -> int | None:
    """The number of tests pytest DESELECTED in the run whose output is `log` (its last summary line: "1679 passed,
    3 deselected, … in 1723.71s"). A deselected test is not run and is not in the JUnit report, so no count taken from
    that report shows it — "0 skipped" does not mean "everything collected ran". None: no pytest summary line to read
    (another runner, or no log), which is "not known", never "0"."""
    try:
        ends = [m.group(1) for m in map(_PYTEST_END.match, log.read_text(errors="replace").splitlines()) if m]
    except OSError:
        return None
    if not ends:
        return None
    found = re.search(r"\b(\d+) deselected\b", ends[-1])
    return int(found.group(1)) if found else 0


def _playwright(path: Path) -> dict | None:
    try:
        stats = json.loads(path.read_text()).get("stats", {})
    except (OSError, ValueError):
        return None
    passed, failed = stats.get("expected", 0), stats.get("unexpected", 0)
    flaky, skipped = stats.get("flaky", 0), stats.get("skipped", 0)
    return {"tests": passed + failed + flaky + skipped, "passed": passed, "failures": failed,
            "errors": 0, "skipped": skipped, "flaky": flaky, "time": stats.get("duration", 0) / 1000}


def main() -> int:
    reports = Path(sys.argv[1])
    steps = []
    tsv = reports / "steps.tsv"
    if tsv.exists():
        for line in tsv.read_text().splitlines():
            name, status, secs = line.split("\t")
            steps.append({"step": name, "status": status, "seconds": int(secs)})
    suites = {p.name.removesuffix(".junit.xml"): _junit(p) for p in sorted(reports.glob("*.junit.xml"))}
    for name, r in suites.items():
        r["deselected"] = _deselected(reports / f"{name}.log")       # beside the JUnit report: the step's own log
    for p in sorted(reports.glob("*.playwright.json")):
        r = _playwright(p)
        if r is not None:
            suites[p.name.removesuffix(".playwright.json")] = r

    (reports / "summary.json").write_text(json.dumps({"steps": steps, "suites": suites}, indent=2))

    lines = ["| step | result | seconds |", "|---|---|---:|"]
    # `NOT RUN` (ci/lib.sh pe_not_run): the check was not performed — neither a pass nor a failure, and shown as neither.
    mark = lambda status: "✅ pass" if status == "pass" else "⚪ NOT RUN" if status == "NOT RUN" else "❌ " + status
    lines += [f"| {s['step']} | {mark(s['status'])} | {s['seconds']} |" for s in steps]
    not_run = [s["step"] for s in steps if s["status"] == "NOT RUN"]
    if not_run:
        lines += ["", f"NOT RUN — no result, not a pass: {', '.join(not_run)} (the reason is in each step's log)."]
    if suites:
        lines += ["", "| suite | tests | passed | failed | errors | skipped | deselected (not run) | seconds |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        lines += [f"| {n} | {r['tests']} | {r['passed']} | {r['failures']} | {r['errors']} | {r['skipped']}"
                  f"{' (+' + str(r['flaky']) + ' flaky)' if r.get('flaky') else ''}"
                  f" | {'n/a' if r.get('deselected') is None else r['deselected']} | {r['time']:.0f} |"
                  for n, r in suites.items()]
        if any(r.get("deselected") for r in suites.values()):
            lines += ["", "Deselected tests were not run and are in none of the other columns (`tests` = executed); "
                          "the step's log names them (`pe-guard: DESELECTED`)."]
    text = "\n".join(lines)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write(f"### {os.environ.get('PE_JOB_TITLE', reports.name)}\n\n{text}\n\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
