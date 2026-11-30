"""ci/scripts/ratchet.py — the bandit adapter does not read an empty or foreign document as "all fixed"."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RATCHET = Path(__file__).resolve().parents[1] / "scripts" / "ratchet.py"
FINDING = {"filename": "./a.py", "test_id": "B608", "issue_severity": "MEDIUM", "issue_confidence": "LOW", "line_number": 3}
METRICS = {"_totals": {"loc": 9}, "./a.py": {"loc": 9}}


class BanditRatchet(unittest.TestCase):
    def run_ratchet(self, report, baseline):
        with tempfile.TemporaryDirectory() as d:
            r, b = Path(d) / "report.json", Path(d) / "baseline.json"
            r.write_text(report if isinstance(report, str) else json.dumps(report))
            b.write_text(json.dumps(baseline))
            # bandit writes paths relative to the directory it ran in: the ratchet is run from there, as in CI
            p = subprocess.run([sys.executable, str(RATCHET), "bandit", str(r), str(b), d], capture_output=True, text=True, cwd=d)
            return p.returncode, p.stdout + p.stderr

    def test_recorded_findings_pass_and_a_new_one_fails(self):
        key = "a.py :: B608 (MEDIUM/LOW)"
        self.assertEqual(self.run_ratchet({"metrics": METRICS, "results": [FINDING], "errors": []}, {key: 1})[0], 0)
        self.assertEqual(self.run_ratchet({"metrics": METRICS, "results": [FINDING, FINDING], "errors": []}, {key: 1})[0], 1)
        self.assertEqual(self.run_ratchet({"metrics": METRICS, "results": [FINDING], "errors": []}, {})[0], 1)
        rc, out = self.run_ratchet({"metrics": METRICS, "results": [], "errors": []}, {key: 1})      # really fixed
        self.assertEqual(rc, 0)
        self.assertIn("fixed", out)

    def test_a_file_that_could_not_be_parsed_is_a_finding(self):
        rc, out = self.run_ratchet({"metrics": METRICS, "results": [], "errors": [{"filename": "./broken.py", "reason": "syntax"}]}, {})
        self.assertEqual(rc, 1)
        self.assertIn("parse-error", out)

    def test_an_empty_or_foreign_document_is_not_all_fixed(self):
        key = "a.py :: B608 (MEDIUM/LOW)"
        for report in ("{}", "[]", json.dumps({"results": []}), json.dumps({"results": None, "metrics": METRICS}),
                       json.dumps({"results": [], "metrics": {"_totals": {"loc": 0}}})):            # a scan of no file
            with self.subTest(report=report[:40]):
                rc, out = self.run_ratchet(report, {key: 1})
                self.assertEqual(rc, 1, out)
                self.assertIn("FATAL", out)
        with tempfile.TemporaryDirectory() as d:                                                     # not JSON at all: non-zero
            r = Path(d) / "r.json"
            r.write_text("")
            self.assertNotEqual(subprocess.run([sys.executable, str(RATCHET), "bandit", str(r), str(Path(d) / "b.json"), d],
                                               capture_output=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
