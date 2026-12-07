"""A suite must execute at least as many tests as it did when last recorded.

    python3 ci/scripts/test_floor.py <suite> <junit.xml | playwright.json>

Floors live in ci/baselines/test-floors.json. Executing FEWER tests than the floor fails: a deleted,
deselected or uncollected test is a reduction of coverage that must be explained in a reviewed
change to the floor, never happen silently. More tests than the floor passes, with a reminder to
raise it. (Skips are counted as executed here; the skip guards refuse them separately.)
"""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

FLOORS = Path(__file__).resolve().parents[1] / "baselines" / "test-floors.json"


def count(report: Path) -> int:
    if report.suffix == ".json":
        s = json.loads(report.read_text())["stats"]
        return s["expected"] + s["unexpected"] + s["flaky"] + s["skipped"]
    root = ET.parse(report).getroot()
    return sum(int(s.get("tests", 0)) for s in ([root] if root.tag == "testsuite" else root.iter("testsuite")))


def main() -> int:
    suite, report = sys.argv[1], Path(sys.argv[2])
    floors = json.loads(FLOORS.read_text())
    if suite not in floors:
        print(f"test floor: no floor recorded for {suite!r} in {FLOORS.name} — add one")
        return 1
    floor = floors[suite]
    # A floor of 0 (or true, or "1679") would pass a suite that executed nothing: only a positive integer is a floor.
    if type(floor) is not int or floor < 1:
        print(f"test floor: the floor recorded for {suite!r} in {FLOORS.name} is {floor!r}, not a positive integer")
        return 1
    if not report.is_file():
        print(f"test floor: {suite} has no report at {report} — the suite did not run to its end; nothing was counted")
        return 1
    n = count(report)
    if n < floor:
        print(f"test floor: {suite} executed {n} tests, FEWER than its floor of {floor} — "
              f"{floor - n} test(s) removed or not collected. Restore them, or lower the floor in a reviewed change.")
        return 1
    print(f"test floor: {suite} executed {n} tests (floor {floor})"
          + (f" — {n - floor} more: raise the floor in {FLOORS.name}" if n > floor else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
