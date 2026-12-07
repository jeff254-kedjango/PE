"""The `# nosec` comment grammar, proven with the INSTALLED bandit — not with a model of its parser.

ci/scripts/nosec_gate.py accepts one form, `# nosec B###[, B###]  # reason`, because of what the pinned bandit does with
anything else (M8 hardening completion, 2026-12-07). This test runs the real scanner (the tools venv of ci/security.sh)
on throwaway files whose one line triggers TWO distinct findings, and shows

  * with the former `# nosec B608: reason` form, a reason containing a bandit test name (`md5`, `pickle`) silences the
    SECOND finding as well — the defect;
  * with the accepted form the named rule alone is silenced and the other finding stays visible, whatever the reason says;
  * an id bandit does not know silences the whole line (so the gate must refuse it);
  * the gate (run as CI runs it, on the real reports) refuses each unsafe form and accepts the safe one — and a new
    suppression that is not in the reviewed inventory, or a suppressed HIGH finding without its recorded review, still fails;
  * the rule list the gate judges with (ci/security/bandit-rules.json) is the installed bandit's.

Without the tools venv (a machine that never ran ci/security.sh) the bandit cases are skipped — a skip is not a pass:
ci/security.sh sast builds the venv before it runs anything and runs this file again in step sast-nosec-grammar.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GATE = ROOT / "ci" / "scripts" / "nosec_gate.py"
HEAD = "import pickle\nfrom Crypto.Hash import MD5\n"                 # line 3 is the statement under test
SQL_AND_PICKLE = "cur.execute(\"SELECT * FROM t WHERE a = '%s'\" % pickle.loads(blob))"      # B608 + B301
SQL_AND_MD5 = "cur.execute(\"SELECT * FROM t WHERE h = '%s'\" % MD5.new(v).hexdigest())"      # B608 + B303


def tools_bin() -> Path | None:
    roots = [os.environ.get("PE_WORK", ""), str(ROOT / ".ci-work"), os.path.expanduser("~/.local/share/pe-ci-work")]
    for root in filter(None, roots):
        b = Path(root, "venvs", "tools", "bin")
        if (b / "bandit").exists() and (b / "python").exists():
            return b
    return None


class RealBandit(unittest.TestCase):
    def setUp(self):
        self.bin = tools_bin()
        if self.bin is None and os.environ.get("PE_REQUIRE_BANDIT") == "1":
            self.fail("PE_REQUIRE_BANDIT=1 but no tools venv with bandit was found: the grammar is unverified")
        if self.bin is None:
            self.skipTest("no tools venv with bandit on this machine (ci/security.sh sast builds it)")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def scan(self, files: dict, *flags) -> tuple[dict, str]:
        for name, text in files.items():
            (self.root / name).write_text(text)
        out = self.root / ("report" + "".join(flags) + ".json")
        r = subprocess.run([str(self.bin / "bandit"), "-q", "-r", ".", *flags, "-f", "json", "-o", str(out)],
                           cwd=self.root, capture_output=True, text=True)
        self.assertIn(r.returncode, (0, 1), r.stderr)
        return json.loads(out.read_text()), r.stderr

    def line3(self, statement: str, comment: str) -> list[str]:
        doc, _ = self.scan({"probe.py": HEAD + statement + comment + "\n"})
        return sorted(r["test_id"] for r in doc["results"] if r["line_number"] == 3)

    def test_the_fixture_line_has_two_distinct_findings(self):
        self.assertEqual(self.line3(SQL_AND_PICKLE, ""), ["B301", "B608"])
        self.assertEqual(self.line3(SQL_AND_MD5, ""), ["B303", "B608"])

    def test_the_former_colon_form_lets_a_reason_widen_the_suppression(self):
        """The defect, reproduced: this is why the gate refuses the form."""
        self.assertEqual(self.line3(SQL_AND_MD5, "  # nosec B608: h is md5 of the seed"), [])
        self.assertEqual(self.line3(SQL_AND_PICKLE, "  # nosec B608: the value is a pickle of our own blob"), [])
        self.assertEqual(self.line3(SQL_AND_PICKLE, "  # nosec B608 - the value is a pickle of our own blob"), [])
        # a reason without such a word happens to be harmless — which is why it went unnoticed
        self.assertEqual(self.line3(SQL_AND_PICKLE, "  # nosec B608: constants only"), ["B301"])

    def test_the_delimited_form_suppresses_the_named_rule_only(self):
        for statement, other, reason in ((SQL_AND_MD5, "B303", "h is md5 of the seed"),
                                         (SQL_AND_PICKLE, "B301", "the value is a pickle of our own blob; eval, random, marshal"),
                                         (SQL_AND_PICKLE, "B301", "see # the note above; pickle B301")):
            with self.subTest(reason=reason):
                self.assertEqual(self.line3(statement, f"  # nosec B608  # {reason}"), [other])      # still reported
                self.assertEqual(self.line3(statement, f"  # nosec B608 # {reason}"), [other])
                self.assertEqual(self.line3(statement, f"  # noqa: E501  # nosec B608  # {reason}"), [other])
        self.assertEqual(self.line3(SQL_AND_PICKLE, "  # nosec B608, B301  # both reviewed: constants, our own blob"), [])
        self.assertEqual(self.line3(SQL_AND_PICKLE, "  # nosec B301  # our own blob"), ["B608"])

    def test_an_unknown_or_malformed_id_silences_the_whole_line(self):
        for comment in ("  # nosec B999  # unknown id", "  # nosec b608  # lower-case id", "  # nosec"):
            with self.subTest(comment=comment):
                self.assertEqual(self.line3(SQL_AND_PICKLE, comment), [])

    def test_no_parser_warning_is_left_for_the_accepted_form(self):
        _, err = self.scan({"probe.py": HEAD + SQL_AND_PICKLE + "  # nosec B608  # the value is a pickle of our own blob\n"})
        self.assertNotIn("is not a test name or id", err)
        _, err = self.scan({"probe.py": HEAD + SQL_AND_PICKLE + "  # nosec B608: constants only\n"})
        self.assertIn("is not a test name or id", err)

    # ---- the gate, on the real scanner's reports ----
    def gate(self, source: str, inventory: list) -> tuple[int, str, list, list]:
        files = {"probe.py": HEAD + source + "\n", "other.py": "x = 1\n"}
        normal, _ = self.scan(files)
        ignoring, _ = self.scan(files, "--ignore-nosec")
        inv = self.root / "inv.json"
        inv.write_text(json.dumps({"entries": inventory}))
        r = subprocess.run([sys.executable, str(GATE), str(self.root / "report.json"), str(self.root / "report--ignore-nosec.json"),
                            str(inv), str(self.root), str(self.root / "out")], capture_output=True, text=True)
        key = lambda d: sorted((x["test_id"], x["line_number"]) for x in d["results"] if x["line_number"] == 3)   # noqa: E731
        return r.returncode, r.stdout + r.stderr, key(normal), key(ignoring)

    @staticmethod
    def entry(rule, disposition="REVIEWED: constant text and our own blob (test fixture)", **extra):
        return {"file": "probe.py", "rule": rule, "count": 1, "disposition": disposition, **extra}

    def test_the_gate_accepts_the_safe_form_and_the_other_finding_stays_in_the_scan(self):
        rc, out, visible, everything = self.gate(SQL_AND_MD5 + "  # nosec B608  # h is md5 of the seed", [self.entry("B608")])
        self.assertEqual(rc, 0, out)
        self.assertEqual(visible, [("B303", 3)])                       # the ratchet still sees the unsuppressed finding
        self.assertEqual(everything, [("B303", 3), ("B608", 3)])

    def test_the_gate_refuses_the_widening_form_even_when_the_inventory_records_only_the_named_rule(self):
        rc, out, visible, _ = self.gate(SQL_AND_MD5 + "  # nosec B608: h is md5 of the seed", [self.entry("B608")])
        self.assertEqual(visible, [])                                   # bandit hid both …
        self.assertEqual(rc, 1, out)                                    # … and the gate says so, three ways
        self.assertIn("has no `#` between the rule list and the reason", out)
        self.assertIn("probe.py: B303 suppressed 1× — the inventory records 0", out)
        self.assertIn("no `# nosec` comment of the file names B303", out)
        # recording the widened rule in the inventory does not make the comment acceptable
        rc, out, _, _ = self.gate(SQL_AND_MD5 + "  # nosec B608: h is md5 of the seed", [self.entry("B608"), self.entry("B303")])
        self.assertEqual(rc, 1, out)

    def test_the_gate_refuses_blanket_and_unknown_id_comments(self):
        for comment in ("  # nosec", "  # nosec B999  # an id bandit does not know", "  # nosec b608  # lower-case id here"):
            with self.subTest(comment=comment):
                rc, out, visible, _ = self.gate(SQL_AND_PICKLE + comment, [self.entry("B608"), self.entry("B301")])
                self.assertEqual(visible, [])
                self.assertEqual(rc, 1, out)

    def test_a_new_suppression_outside_the_reviewed_inventory_still_fails(self):
        good = SQL_AND_PICKLE + "  # nosec B608  # constant text; the value is our own blob"
        self.assertEqual(self.gate(good, [])[0], 1)                                           # not recorded at all
        self.assertEqual(self.gate(good, [self.entry("B608", "TRIAGE")])[0], 1)               # recorded, not reviewed
        self.assertEqual(self.gate(good, [self.entry("B608")])[0], 0)

    def test_a_suppressed_high_severity_finding_still_needs_its_recorded_review(self):
        high = "import subprocess\nimport os\nsubprocess.call(os.environ['CMD'] + ' x', shell=True)"      # B602, HIGH — on line 5
        src = high + "  # nosec B602  # fixture: a HIGH finding suppressed with a perfectly formed comment"
        files = {"probe.py": HEAD + src + "\n", "other.py": "x = 1\n"}
        ignoring, _ = self.scan(files, "--ignore-nosec")
        self.assertIn(("B602", "HIGH"), {(r["test_id"], r["issue_severity"]) for r in ignoring["results"]})
        rules = sorted({r["test_id"] for r in ignoring["results"]} - {r["test_id"] for r in self.scan(files)[0]["results"]})
        self.assertEqual(rules, ["B602"])
        rc, out, _, _ = self.gate(src, [self.entry("B602")])
        self.assertEqual(rc, 1, out)
        self.assertIn("suppresses a HIGH-severity finding", out)
        self.assertEqual(self.gate(src, [self.entry("B602", high_severity_reviewed=True)])[0], 0)

    def test_the_pinned_rule_list_is_the_installed_bandits(self):
        r = subprocess.run([str(self.bin / "python"), str(GATE), "--check-rules"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
