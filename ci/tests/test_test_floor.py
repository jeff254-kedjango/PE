"""ci/scripts/test_floor.py and ci/baselines/test-floors.json — the floor fails what it must, and every suite a runner
floors has one."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

CI = Path(__file__).resolve().parents[1]
FLOORS = CI / "baselines" / "test-floors.json"

_spec = importlib.util.spec_from_file_location("pe_test_floor", CI / "scripts" / "test_floor.py")
test_floor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(test_floor)

# Every suite name a runner passes to pe_floor (ci/lib.sh), by the script that does it.
FLOORED = {
    "test-backend.sh": {"weespas", "weespas-postgres", "commerce", "commerce-postgres", "insar", "mobility", "twin"},
    "test-frontend.sh": {"weespas-frontend-unit", "insar-frontend-unit"},
    "test-twin-e2e.sh": {"twin-e2e"},
    "test-e2e.sh": {"e2e-pr", "e2e-release"},
}


def junit(tests: int, *, skipped: int = 0, failures: int = 0, errors: int = 0) -> str:
    return (f'<testsuites><testsuite name="pytest" tests="{tests}" skipped="{skipped}" failures="{failures}" '
            f'errors="{errors}" time="1.0"/></testsuites>')


class FloorCheck(unittest.TestCase):
    def run_floor(self, floors, suite="s", report=junit(10), report_name="s.junit.xml"):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "test-floors.json"
            f.write_text(json.dumps(floors))
            r = Path(d) / report_name
            if report is not None:
                r.write_text(report)
            out = io.StringIO()
            with mock.patch.object(test_floor, "FLOORS", f), mock.patch.object(sys, "argv", ["test_floor.py", suite, str(r)]), \
                    contextlib.redirect_stdout(out):
                return test_floor.main(), out.getvalue()

    def test_the_floor_and_more_than_the_floor_pass_and_one_below_fails(self):
        self.assertEqual(self.run_floor({"s": 10})[0], 0)
        rc, out = self.run_floor({"s": 9})
        self.assertEqual(rc, 0)
        self.assertIn("raise the floor", out)
        rc, out = self.run_floor({"s": 11})
        self.assertEqual(rc, 1)
        self.assertIn("FEWER", out)

    def test_a_suite_without_a_floor_fails(self):
        rc, out = self.run_floor({"other": 1})
        self.assertEqual(rc, 1)
        self.assertIn("no floor recorded", out)

    def test_a_missing_report_fails_and_says_so(self):
        rc, out = self.run_floor({"s": 1}, report=None)
        self.assertEqual(rc, 1)
        self.assertIn("no report", out)

    def test_a_report_without_any_test_fails(self):
        self.assertEqual(self.run_floor({"s": 1}, report="<testsuites/>")[0], 1)
        self.assertEqual(self.run_floor({"s": 1}, report=junit(0))[0], 1)

    def test_a_floor_that_is_not_a_positive_integer_fails(self):
        for bad in (0, -1, True, "10", 10.0, None):
            with self.subTest(floor=bad):
                rc, out = self.run_floor({"s": bad})
                self.assertEqual(rc, 1)
                self.assertIn("not a positive integer", out)

    def test_skipped_failed_and_errored_tests_count_as_executed_and_deselected_ones_are_not_in_the_report(self):
        # JUnit's `tests` includes skipped, failed and errored cases (the skip guard and the suite's own status judge
        # those). A deselected test is in no JUnit report at all: 10 collected, 3 deselected is a report of 7.
        self.assertEqual(self.run_floor({"s": 10}, report=junit(10, skipped=2, failures=1, errors=1))[0], 0)
        self.assertEqual(self.run_floor({"s": 10}, report=junit(7))[0], 1)

    def test_a_playwright_report_is_counted_by_its_stats(self):
        stats = {"stats": {"expected": 5, "unexpected": 1, "flaky": 1, "skipped": 1}}
        self.assertEqual(self.run_floor({"s": 8}, report=json.dumps(stats), report_name="s.playwright.json")[0], 0)
        self.assertEqual(self.run_floor({"s": 9}, report=json.dumps(stats), report_name="s.playwright.json")[0], 1)


class FloorFile(unittest.TestCase):
    def setUp(self):
        self.floors = json.loads(FLOORS.read_text())

    def test_every_floor_is_a_positive_integer_and_the_history_is_recorded(self):
        self.assertIsInstance(self.floors.get("_about"), str)
        for suite, floor in self.floors.items():
            if suite == "_about":
                continue
            with self.subTest(suite=suite):
                self.assertIs(type(floor), int)
                self.assertGreaterEqual(floor, 1)

    def test_every_floored_suite_has_a_floor_and_no_floor_is_for_a_suite_nobody_runs(self):
        expected = set().union(*FLOORED.values())
        self.assertEqual(set(self.floors) - {"_about"}, expected)

    def test_the_runners_floor_exactly_the_suites_listed_here(self):
        # A runner that gains (or loses) a pe_floor call must be reflected in FLOORED above — and so in the floor file.
        calls = {p.name: len(re.findall(r"^\s*pe_floor\s", p.read_text(), flags=re.M)) for p in sorted(CI.glob("*.sh"))}
        self.assertEqual({n: c for n, c in calls.items() if c},
                         {"test-backend.sh": 7, "test-frontend.sh": 2, "test-twin-e2e.sh": 1, "test-e2e.sh": 1})
        backend = (CI / "test-backend.sh").read_text()
        for suite in FLOORED["test-backend.sh"] - {"commerce-postgres"}:
            self.assertRegex(backend, rf"(?m)^\s*(?:{re.escape(suite)}\||[a-z|-]*\|{re.escape(suite)}|{re.escape(suite)})\)")
        self.assertIn('pe_floor "$suite-postgres"', backend)

    def test_the_postgresql_pass_of_commerce_is_the_sqlite_pass_minus_its_named_deselections(self):
        # Both passes run the SAME directory; the PostgreSQL pass leaves out only what ci/test-backend.sh names with
        # --deselect. So the two floors differ by exactly that number: a fourth deselection — or a floor raised for one
        # pass only — is caught here, before a run.
        backend = (CI / "test-backend.sh").read_text()
        deselected = re.findall(r"--deselect\s+(\S+)", backend)
        self.assertEqual(len(deselected), len(set(deselected)))
        self.assertEqual(self.floors["commerce"] - self.floors["commerce-postgres"], len(deselected))


if __name__ == "__main__":
    unittest.main()
