"""ci/scripts/bandit_stderr.py — the per-word `# nosec` parser warnings are counted in one line; every other line of
bandit's stderr is shown in full; nothing is dropped from the record."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CI = Path(__file__).resolve().parents[1]
SCRIPT = CI / "scripts" / "bandit_stderr.py"
W = "[manager]\tWARNING\tTest in comment: {} is not a test name or id, ignoring"
TESTER = "[tester]\tWARNING\tnosec encountered (B608), but no failed test on file commerce/core/rls.py:66"
ERROR = "[manager]\tERROR\tException occurred when executing tests against twin/x.py."


class BanditStderr(unittest.TestCase):
    def show(self, text: str | None):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "bandit.stderr.log"
            if text is not None:
                f.write_text(text)
            p = subprocess.run([sys.executable, str(SCRIPT), str(f)], capture_output=True, text=True)
            return p.returncode, p.stdout, (f.read_text() if text is not None else None)

    def test_parser_warnings_become_one_line_and_every_other_line_is_shown_in_full(self):
        text = "\n".join([W.format("constant"), TESTER, W.format("DDL"), W.format("constant"), ERROR, W.format("is")]) + "\n"
        rc, out, kept = self.show(text)
        self.assertEqual(rc, 0)
        lines = out.splitlines()
        self.assertEqual(lines[:2], [TESTER, ERROR])                       # unchanged, in order
        self.assertEqual(len(lines), 3)
        self.assertIn("4 parser warning(s)", lines[2])
        self.assertIn("3 distinct word(s)", lines[2])
        self.assertIn("2 other line(s), shown above in full", lines[2])
        self.assertNotIn("Test in comment: constant", out)
        self.assertEqual(kept, text)                                       # the record is not rewritten

    def test_a_line_that_only_resembles_a_parser_warning_is_shown(self):
        odd = ["[manager]\tERROR\tTest in comment: x is not a test name or id, ignoring",        # another level
               "[manager]\tWARNING\tTest in comment: x is not a test name or id, ignoring and more",
               "Traceback (most recent call last):"]
        rc, out, _ = self.show("\n".join(odd) + "\n")
        self.assertEqual(out.splitlines()[:3], odd)
        self.assertIn("0 parser warning(s)", out)

    def test_a_quiet_scan_says_zero_and_a_missing_file_is_said_not_hidden(self):
        self.assertIn("0 parser warning(s)", self.show("")[1])
        rc, out, _ = self.show(None)
        self.assertEqual(rc, 0)
        self.assertIn("cannot be read", out)

    def test_the_gate_keeps_the_whole_stderr_and_shows_it_before_judging_the_exit_status(self):
        text = (CI / "security.sh").read_text()
        run = text[text.index("bandit_run() {"):text.index("pe_step sast-bandit bandit_run")]
        keep = run.index('2> "$PE_REPORTS/bandit.stderr.log"')
        show = run.index('python3 ci/scripts/bandit_stderr.py "$PE_REPORTS/bandit.stderr.log"')
        judge = run.index('[ "$rc" -le 1 ] || return "$rc"')
        self.assertTrue(keep < show < judge)
        self.assertNotIn("/dev/null", run)                                 # stderr is never discarded
        # the --ignore-nosec scan is not filtered at all
        nosec = text[text.index("nosec_run() {"):text.index("pe_step sast-nosec-audit nosec_run")]
        self.assertNotIn("2>", nosec)


if __name__ == "__main__":
    unittest.main()
