"""ci/scripts/report.py — a run's summary states how many tests were DESELECTED (never run, absent from the JUnit
report), separately from `skipped`; and "not known" is never shown as 0."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPORT = Path(__file__).resolve().parents[1] / "scripts" / "report.py"
JUNIT = '<testsuites><testsuite name="pytest" tests="{n}" skipped="0" failures="0" errors="0" time="2.0"/></testsuites>'


class DeselectedInTheSummary(unittest.TestCase):
    def summarize(self, files: dict[str, str]):
        with tempfile.TemporaryDirectory() as d:
            for name, text in files.items():
                (Path(d) / name).write_text(text)
            p = subprocess.run([sys.executable, str(REPORT), d], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads((Path(d) / "summary.json").read_text())["suites"], p.stdout

    def test_deselected_tests_are_reported_beside_skipped_not_as_skipped(self):
        suites, table = self.summarize({
            "commerce-postgres.junit.xml": JUNIT.format(n=1679),
            "commerce-postgres.log": "collected 1682 items / 3 deselected / 1679 selected\n"
                                     "pe-guard: 0 skipped/xfailed (0 allowlisted, 0 not)\n"
                                     "========= 1679 passed, 3 deselected, 29 warnings in 1723.71s (0:28:43) =========\n",
        })
        s = suites["commerce-postgres"]
        self.assertEqual((s["tests"], s["passed"], s["skipped"], s["deselected"]), (1679, 1679, 0, 3))
        self.assertIn("deselected (not run)", table)
        self.assertIn("| commerce-postgres | 1679 | 1679 | 0 | 0 | 0 | 3 |", table)
        self.assertIn("Deselected tests were not run", table)

    def test_a_run_that_deselected_nothing_says_zero(self):
        suites, table = self.summarize({
            "commerce.junit.xml": JUNIT.format(n=1682),
            "commerce.log": "collected 1682 items\n============== 1682 passed, 20468 warnings in 1345.81s (0:22:25) ===============\n",
        })
        self.assertEqual(suites["commerce"]["deselected"], 0)
        self.assertNotIn("Deselected tests were not run", table)

    def test_the_last_pytest_summary_line_of_the_log_is_the_one_read(self):
        # e.g. the output of a test that itself ran pytest, quoted earlier in the log
        suites, _ = self.summarize({
            "s.junit.xml": JUNIT.format(n=5),
            "s.log": "===== 1 passed, 9 deselected in 0.10s =====\n===== 5 passed, 2 deselected in 3.00s =====\n",
        })
        self.assertEqual(suites["s"]["deselected"], 2)

    def test_without_a_pytest_summary_line_the_number_is_unknown_not_zero(self):
        suites, table = self.summarize({
            "no-log.junit.xml": JUNIT.format(n=4),
            "vitest-unit.junit.xml": JUNIT.format(n=7),
            "vitest-unit.log": " Test Files  3 passed (3)\n      Tests  7 passed (7)\n",
        })
        self.assertIsNone(suites["no-log"]["deselected"])
        self.assertIsNone(suites["vitest-unit"]["deselected"])
        self.assertIn("| no-log | 4 | 4 | 0 | 0 | 0 | n/a |", table)


if __name__ == "__main__":
    unittest.main()
