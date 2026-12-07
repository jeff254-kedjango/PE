"""A check that did not run is recorded as NOT RUN — never as a pass, and never silently (ci/lib.sh pe_not_run,
ci/scripts/report.py). The case it was written for: ShellCheck on a machine that has no shellcheck (ci/security.sh)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

CI = Path(__file__).resolve().parents[1]


class NotRunStep(unittest.TestCase):
    def run_steps(self, script: str, **env):
        with tempfile.TemporaryDirectory() as d:
            e = {k: v for k, v in os.environ.items() if k not in ("GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY", "PE_JOB")}
            e.update(PE_WORK=f"{d}/work", PE_REPORTS=f"{d}/reports", **env)
            p = subprocess.run(["bash", "-c", f'source "{CI}/lib.sh"\n{script}'], capture_output=True, text=True, env=e)
            reports = Path(d) / "reports"
            return (p.returncode, p.stdout, p.stderr, (reports / "steps.tsv").read_text(),
                    json.loads((reports / "summary.json").read_text()),
                    {f.name: f.read_text() for f in reports.glob("*.log")})

    def test_a_step_that_did_not_run_is_recorded_as_not_run_and_does_not_fail_the_job(self):
        rc, table, err, tsv, summary, logs = self.run_steps(
            'pe_step syntax true\npe_not_run lint "the linter is not installed"\npe_finish')
        self.assertEqual(rc, 0, err)
        self.assertEqual(tsv.splitlines()[1], "lint\tNOT RUN\t0")
        self.assertEqual({s["step"]: s["status"] for s in summary["steps"]}, {"syntax": "pass", "lint": "NOT RUN"})
        self.assertEqual(logs["lint.log"], "NOT RUN: the linter is not installed\n")
        self.assertIn("| lint | ⚪ NOT RUN | 0 |", table)
        self.assertIn("NOT RUN — no result, not a pass: lint", table)
        self.assertNotRegex(table, r"\| lint \|[^|]*pass")
        self.assertNotIn("all steps passed", err)                        # the closing line names what did not run
        self.assertRegex(err, r"every step that ran passed — NOT RUN \(no result, not a pass\): lint")

    def test_a_job_where_everything_ran_still_says_so(self):
        rc, table, err, *_ = self.run_steps("pe_step syntax true\npe_finish")
        self.assertEqual(rc, 0, err)
        self.assertIn("all steps passed", err)
        self.assertNotIn("NOT RUN", table + err)

    def test_not_run_does_not_hide_a_failure(self):
        rc, table, err, *_ = self.run_steps('pe_step syntax false\npe_not_run lint "absent"\npe_finish')
        self.assertEqual(rc, 1)
        self.assertIn("| syntax | ❌ FAIL(1) |", table)
        self.assertIn("| lint | ⚪ NOT RUN |", table)

    def test_the_security_gate_never_reports_shellcheck_silently(self):
        text = (CI / "security.sh").read_text()
        # every branch taken when shellcheck is absent records a step; none only logs
        absent = re.findall(r"command -v shellcheck >/dev/null \|\| (\S+)", text)
        absent += re.findall(r"pe_step ci-scripts-shellcheck shellcheck[^\n]*\n\s*else\n\s*(\S+)", text)
        self.assertEqual(absent, ["shellcheck_absent", "shellcheck_absent"])
        body = text[text.index("shellcheck_absent() {"):]
        body = body[:body.index("\n      }")]
        self.assertIn('pe_not_run "$1"', body)                           # a developer machine: NOT RUN, job not failed
        self.assertRegex(body, r'"\$PE_IN_GHA" = "true" \]; then\s+pe_step "\$1" bash -c \'[^\']*exit 1\'')   # hosted: fails
        # and the syntax check does not present itself as more than it is
        self.assertIn("bash -n (syntax only — not ShellCheck): ok", text)


if __name__ == "__main__":
    unittest.main()
