"""ci/scripts/nosec_gate.py — a `# nosec` comment is not a way past the bandit ratchet.

Each case writes two bandit-shaped reports (the normal scan and the --ignore-nosec scan), an inventory and the source
files into a temporary directory and runs the gate as CI does. Exit 0 = pass, 1 = a problem, 2 = cannot judge.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "scripts" / "nosec_gate.py"
METRICS = {"_totals": {"loc": 10}, "a.py": {"loc": 5}, "b.py": {"loc": 5}}


def finding(file, rule, line, severity="MEDIUM"):
    return {"filename": "./" + file, "test_id": rule, "line_number": line, "issue_severity": severity, "issue_confidence": "LOW",
            "issue_text": "t"}


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def run_gate(self, visible, hidden, inventory, sources=None, *extra, normal_doc=None, ignoring_doc=None):
        for name, text in (sources or {"a.py": "x = 1  # nosec B608  # a constant fragment only\n"}).items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text)
        n, i, v = self.root / "n.json", self.root / "i.json", self.root / "inv.json"
        n.write_text(normal_doc if normal_doc is not None else json.dumps({"metrics": METRICS, "results": visible}))
        i.write_text(ignoring_doc if ignoring_doc is not None else json.dumps({"metrics": METRICS, "results": visible + hidden}))
        if inventory is not None:
            v.write_text(inventory if isinstance(inventory, str) else json.dumps(inventory))
        r = subprocess.run([sys.executable, str(GATE), str(n), str(i), str(v), str(self.root), str(self.root / "out"), *extra],
                           capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    @staticmethod
    def inv(*entries, legacy=None):
        return {**({"unexplained_legacy": legacy} if legacy is not None else {}), "entries": [
            {"file": f, "rule": r, "count": c, "disposition": d, **extra} for f, r, c, d, extra in entries]}

    def test_recorded_suppressions_pass_and_a_new_one_fails(self):
        hidden = [finding("a.py", "B608", 1)]
        ok = self.inv(("a.py", "B608", 1, "REVIEWED: constants", {}))
        self.assertEqual(self.run_gate([], hidden, ok)[0], 0)
        # one more in the same pair
        rc, out = self.run_gate([], hidden + [finding("a.py", "B608", 2)], ok,
                                {"a.py": "x = 1  # nosec B608  # a constant fragment only\ny = 2  # nosec B608  # another constant\n"})
        self.assertEqual(rc, 1)
        self.assertIn("a.py: B608 suppressed 2× — the inventory records 1", out)
        # another rule on a recorded file, and a file that is not recorded at all
        self.assertEqual(self.run_gate([], [finding("a.py", "B603", 1)], ok, {"a.py": "x = 1  # nosec B603  # fixed argument vector\n"})[0], 1)
        self.assertEqual(self.run_gate([], [finding("b.py", "B608", 1)], ok, {"b.py": "x = 1  # nosec B608  # a constant fragment only\n"})[0], 1)
        self.assertEqual(self.run_gate([], hidden, self.inv())[0], 1)
        self.assertEqual(self.run_gate([], hidden, None)[0], 1)                          # no inventory: nothing is recorded
        # fewer than recorded: fine, and said
        rc, out = self.run_gate([], [], ok, {"a.py": "x = 1\n"})
        self.assertEqual(rc, 0)
        self.assertIn("fewer a.py B608: 1 → 0", out)
        # findings the ratchet can see are not this gate's business
        self.assertEqual(self.run_gate([finding("a.py", "B101", 3)], hidden, ok)[0], 0)

    def test_a_placeholder_disposition_records_nothing(self):
        hidden = [finding("a.py", "B608", 1)]
        for d in ("TRIAGE", "", "  "):
            self.assertEqual(self.run_gate([], hidden, self.inv(("a.py", "B608", 1, d, {})))[0], 1)
        rc, _ = self.run_gate([], hidden, self.inv(), None, "--write-inventory")
        self.assertEqual(rc, 0)
        written = json.loads((self.root / "inv.json").read_text())
        self.assertEqual([(e["file"], e["rule"], e["count"], e["disposition"]) for e in written["entries"]], [("a.py", "B608", 1, "TRIAGE")])
        r = subprocess.run([sys.executable, str(GATE), str(self.root / "n.json"), str(self.root / "i.json"), str(self.root / "inv.json"),
                            str(self.root), str(self.root / "out")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)                                                 # what was just written accepts nothing

    def test_a_suppressed_high_severity_finding_needs_a_recorded_review(self):
        hidden = [finding("a.py", "B202", 1, "HIGH")]
        src = {"a.py": "x = 1  # nosec B202  # our own archive\n"}
        rc, out = self.run_gate([], hidden, self.inv(("a.py", "B202", 1, "REVIEWED: looked at, but not marked", {})), src)
        self.assertEqual(rc, 1)
        self.assertIn("suppresses a HIGH-severity finding", out)
        self.assertEqual(self.run_gate([], hidden, self.inv(("a.py", "B202", 1, "REVIEWED: our own archive", {"high_severity_reviewed": True})), src)[0], 0)
        self.assertEqual(self.run_gate([], hidden, self.inv(("a.py", "B202", 1, "REVIEWED: our own archive", {"high_severity_reviewed": "yes"})), src)[0], 1)

    def test_a_comment_must_name_its_rule_and_give_a_reason(self):
        """The one accepted form is `# nosec B###[, B###]  # reason`; everything else is a problem."""
        inv = self.inv(("a.py", "B608", 1, "REVIEWED: constant fragments", {}))
        hidden = [finding("a.py", "B608", 1)]
        no_rule, no_hash, form, unknown, no_reason = ("names no rule", "has no `#` between the rule list and the reason",
                                                      "is not in the form", "not a rule of bandit", "gives no reason")
        for text, expect, message in (
                # blanket
                ("x = 1  # nosec\n", 1, no_rule), ("x = 1  #nosec\n", 1, no_rule), ("x = 1  # nosec: trust me\n", 1, no_rule),
                ("x = 1  # nosec  # a reason but no rule at all\n", 1, no_rule),
                # the former colon form, and any other text before the delimiter: ambiguous, refused
                ("x = 1  # nosec B608: a constant fragment only\n", 1, no_hash),
                ("x = 1  # nosec B608, B603 — fixed argument vector\n", 1, no_hash),
                ("x = 1  # nosec B608 - a constant fragment only\n", 1, no_hash),
                ("x = 1  # nosec B608\n", 1, no_hash), ("x = 1  # nosec B608 B603\n", 1, no_hash),
                ("x = 1  # nosec B608: constants  # a constant fragment only\n", 1, form),
                ("x = 1  # nosec B608 constants  # a constant fragment only\n", 1, form),
                ("x = 1  # nosec: B608  # a constant fragment only\n", 1, form),
                ("x = 1  #nosec B608  # a constant fragment only\n", 1, form),
                ("x = 1  # nosec B608 B603  # a constant fragment only\n", 1, form),          # ids are comma-separated
                ("x = 1  # nosec B608,B603  # a constant fragment only\n", 1, form),
                # unknown or malformed ids, and rule NAMES in the list
                ("x = 1  # nosec B999  # a constant fragment only\n", 1, unknown),
                ("x = 1  # nosec B608, B000  # a constant fragment only\n", 1, unknown),
                ("x = 1  # nosec b608  # a constant fragment only\n", 1, no_rule),    # bandit: no known rule = blanket
                ("x = 1  # nosec B60  # a constant fragment only\n", 1, no_rule),    # bandit: no known rule = blanket
                ("x = 1  # nosec B6080  # a constant fragment only\n", 1, form),
                ("x = 1  # nosec hardcoded_sql_expressions  # a constant fragment only\n", 1, form),
                ("x = 1  # nosec B608, md5  # a constant fragment only\n", 1, form),
                ("x = 1  # nosec B608, B608  # a constant fragment only\n", 1, "names a rule twice"),
                # no reason, or not a meaningful one
                ("x = 1  # nosec B608  #\n", 1, form), ("x = 1  # nosec B608  # ok\n", 1, no_reason),
                ("x = 1  # nosec B608  # ........\n", 1, no_reason), ("x = 1  # nosec B608  # B603, B607\n", 1, no_reason),
                ("x = 1  # nosec B608  # 12345678 ab\n", 1, no_reason),
                # accepted — and words of the reason that are bandit test names change nothing
                ("x = 1  # nosec B608  # a constant fragment only\n", 0, ""),
                ("x = 1  # nosec B608 # a constant fragment only\n", 0, ""),
                ("x = 1  # noqa: E501  # nosec B608  # a constant fragment only\n", 0, ""),
                ("x = 1  # nosec B608  # h is md5 of the seed; eval, exec_used, pickle, random, marshal are only words\n", 0, ""),
                ("x = 1  # nosec B608  # constants (see # the note above) B303 B301\n", 0, "")):
            with self.subTest(text=text):
                rc, out = self.run_gate([], hidden, inv, {"a.py": text})
                self.assertEqual(rc, expect, out)
                self.assertIn(message, out)
        rc, out = self.run_gate([], [finding("a.py", "B608", 1), finding("a.py", "B603", 1)],
                                self.inv(("a.py", "B608", 1, "REVIEWED: constants", {}), ("a.py", "B603", 1, "REVIEWED: fixed vector", {})),
                                {"a.py": "x = 1  # nosec B608, B603  # constants and a fixed argument vector\n"})
        self.assertEqual(rc, 0, out)
        # there is no allowance for older comments: a comment without a reason fails whatever the inventory says,
        # and an inventory that still carries the former `unexplained_legacy` allowance is refused outright
        two = "x = 1  # nosec B608\ny = 2  # nosec B608\n"
        both = [finding("a.py", "B608", 1), finding("a.py", "B608", 2)]
        rc, out = self.run_gate([], both, self.inv(("a.py", "B608", 2, "REVIEWED: constants", {})), {"a.py": two})
        self.assertEqual(rc, 1)
        self.assertEqual(out.count(no_hash), 2)
        rc, out = self.run_gate([], both, self.inv(("a.py", "B608", 2, "REVIEWED: constants", {}), legacy={"a.py": 2}), {"a.py": two})
        self.assertEqual(rc, 2)
        self.assertIn("that allowance no longer exists", out)

    def test_a_reason_cannot_widen_a_suppression(self):
        """What bandit does with a comment is recomputed with bandit's own patterns: it must be exactly the ids named."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("nosec_gate", GATE)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        rules = gate.Rules()
        for name in ("md5", "eval", "exec_used", "pickle", "random", "marshal", "yaml_load", "hardcoded_sql_expressions"):
            self.assertIn(name, rules.names, name)                                  # they ARE bandit test names
        # the former form: bandit reads the reason — the test names in it are extra suppressions
        self.assertEqual(rules.effective("# nosec B608: h is md5 of the seed"), {"B608", rules.names["md5"]})
        self.assertEqual(rules.effective("# nosec B608: a pickle we wrote, never eval"), {"B608", rules.names["pickle"], rules.names["eval"]})
        self.assertEqual(rules.effective("# nosec B999  # unknown"), set())           # empty = EVERY rule on the line
        self.assertEqual(rules.effective("# nosec b608  # lower case"), set())
        self.assertEqual(rules.effective("# nosecurity note"), set())                 # bandit's pattern has no word boundary
        self.assertIsNone(rules.effective("# no suppression here, see the nosec inventory"))
        # the accepted form: the second `#` ends the list
        self.assertEqual(rules.effective("# nosec B608  # h is md5 of the seed; a pickle, eval, random"), {"B608"})
        self.assertEqual(rules.effective("# nosec B603, B607  # git from PATH; exec_used is only a word"), {"B603", "B607"})
        for comment in ("# nosec B608: h is md5 of the seed", "# nosec B608: a pickle we wrote", "# nosec B999  # unknown rule id",
                        "# nosec b608  # lower case id", "# nosecurity note", "# nosec md5  # by name"):
            self.assertIsNotNone(gate.judge(comment, rules)[1], comment)
        self.assertEqual(gate.judge("# nosec B608  # h is md5 of the seed; a pickle, eval, random", rules), (("B608",), None))
        self.assertIsNone(gate.judge("# an ordinary comment", rules))

    def test_every_file_the_scan_read_is_judged_and_a_comment_inside_a_string_is_not_one(self):
        inv = self.inv(("a.py", "B608", 1, "REVIEWED: constant fragments", {}))
        hidden = [finding("a.py", "B608", 1)]
        good = "x = 1  # nosec B608  # a constant fragment only\n"
        # b.py has no finding at all today — its comment is judged all the same (METRICS lists it as scanned)
        rc, out = self.run_gate([], hidden, inv, {"a.py": good, "b.py": "y = 2  # nosec B608: uses pickle\n"})
        self.assertEqual(rc, 1, out)
        self.assertIn("b.py:1", out)
        rc, out = self.run_gate([], hidden, inv, {"a.py": good, "b.py": 'y = "text with # nosec inside a string"\nz = """\n# nosec\n"""\n'})
        self.assertEqual(rc, 0, out)
        # a file the tokenizer cannot finish is judged line by line — nothing goes unjudged
        rc, out = self.run_gate([], hidden, inv, {"a.py": good, "b.py": 'y = (1,\nz = 3  # nosec\n'})
        self.assertEqual(rc, 1, out)

    def test_a_finding_suppressed_under_a_rule_no_comment_names_fails(self):
        """Should a comment ever suppress more than its ids (a grammar this gate does not know), the scans show it."""
        inv = self.inv(("a.py", "B608", 1, "REVIEWED: constants", {}), ("a.py", "B303", 1, "REVIEWED: recorded, but not named", {}))
        rc, out = self.run_gate([], [finding("a.py", "B608", 1), finding("a.py", "B303", 1)], inv,
                                {"a.py": "x = 1  # nosec B608  # h is md5 of the seed\n"})
        self.assertEqual(rc, 1, out)
        self.assertIn("a.py: B303 suppressed 1× but no `# nosec` comment of the file names B303", out)

    def test_the_pinned_rule_list_is_required_and_well_formed(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("nosec_gate", GATE)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        rules = gate.Rules()
        self.assertGreaterEqual(len(rules.ids), 70)
        self.assertTrue({"B608", "B603", "B607", "B303", "B301", "B324"} <= rules.ids)
        self.assertTrue(set(rules.names.values()) <= rules.ids)
        self.assertEqual(rules.comment.pattern, r"#\s*nosec:?\s*(?P<tests>[^#]+)?#?")
        for broken in ("", "{}", json.dumps({"bandit_version": "x", "ids": [], "names": {}, "nosec_comment_pattern": "#", "nosec_tests_pattern": "x"})):
            bad = self.root / "rules.json"
            bad.write_text(broken)
            with self.assertRaises(gate.Unusable):
                gate.Rules(bad)

    def test_a_suppression_nobody_reviewed_is_untriaged_and_fails(self):
        """Old is not reviewed: INHERITED, TRIAGE, an empty or malformed disposition never accept a suppression."""
        hidden = [finding("a.py", "B608", 1)]
        for disposition in ("INHERITED — recorded so that it cannot grow; not reviewed", "INHERITED", "TRIAGE", "", "  ",
                            "REVIEWED", "REVIEWED:", "REVIEWED: ", "REVIEWED - fine", "reviewed: constants", "Reviewed: constants",
                            "ACCEPTED: constants", "safe", None, 7, ["REVIEWED: constants"]):
            with self.subTest(disposition=disposition):
                rc, out = self.run_gate([], hidden, self.inv(("a.py", "B608", 1, disposition, {})))
                self.assertEqual(rc, 1, out)
                self.assertIn("UNTRIAGED", out)
        self.assertEqual(self.run_gate([], hidden, self.inv(("a.py", "B608", 1, "REVIEWED: a constant fragment only", {})))[0], 0)
        # a higher recorded count does not rescue an untriaged pair, and a reviewed pair does not cover another one
        rc, out = self.run_gate([], hidden + [finding("b.py", "B603", 1)],
                                self.inv(("a.py", "B608", 9, "INHERITED", {}), ("b.py", "B603", 1, "REVIEWED: fixed argument vector", {})),
                                {"a.py": "x = 1  # nosec B608  # a constant fragment only\n", "b.py": "y = 2  # nosec B603  # fixed argument vector\n"})
        self.assertEqual(rc, 1)
        self.assertIn("a.py: B608", out)
        self.assertNotIn("b.py: B603", out)

    def test_scans_that_cannot_be_compared_are_not_a_pass(self):
        inv = self.inv(("a.py", "B608", 1, "REVIEWED: constant fragments", {}))
        good = json.dumps({"metrics": METRICS, "results": []})
        for kw in ({"normal_doc": ""}, {"ignoring_doc": ""}, {"ignoring_doc": "{}"}, {"normal_doc": "[]"},
                   {"ignoring_doc": json.dumps({"metrics": {"_totals": {}}, "results": []})},      # a scan of no file
                   {"ignoring_doc": json.dumps({"metrics": METRICS, "results": [{"filename": "a.py"}]})},
                   {"normal_doc": json.dumps({"metrics": METRICS, "results": [finding("a.py", "B101", 9)]}), "ignoring_doc": good}):
            with self.subTest(kw=str(kw)[:60]):
                rc, out = self.run_gate([], [], inv, None, **kw)
                self.assertEqual(rc, 2, out)
                self.assertIn("CANNOT JUDGE", out)
        # the --ignore-nosec scan is of another tree: it lacks a finding the normal scan has
        rc, out = self.run_gate([], [], inv, None, normal_doc=json.dumps({"metrics": METRICS, "results": [finding("a.py", "B101", 9)]}),
                                ignoring_doc=json.dumps({"metrics": METRICS, "results": [finding("b.py", "B101", 1)]}))
        self.assertEqual(rc, 2)
        for inventory in ("not json", json.dumps({"entries": [{"file": "a.py"}]}),
                          json.dumps({"entries": [{"file": "a.py", "rule": "B608", "count": 1, "disposition": "x"}] * 2})):
            self.assertEqual(self.run_gate([], [], inventory)[0], 2)


class RepositoryInventory(unittest.TestCase):
    def test_every_recorded_pair_is_reviewed_and_names_a_file_of_the_repository(self):
        import importlib.util
        repo = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location("nosec_gate", GATE)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        inv = json.loads((repo / "ci" / "security" / "nosec-inventory.json").read_text())
        self.assertNotIn("unexplained_legacy", inv)                                       # no allowance left
        seen = set()
        for e in inv["entries"]:
            self.assertNotIn((e["file"], e["rule"]), seen)
            seen.add((e["file"], e["rule"]))
            self.assertTrue((repo / e["file"]).is_file(), e["file"])
            self.assertGreater(e["count"], 0)
            self.assertTrue(gate.reviewed(e["disposition"]), e)                           # zero untriaged suppressions

    def test_every_suppression_comment_in_the_scanned_tree_is_in_the_accepted_form(self):
        import importlib.util
        import subprocess
        repo = Path(__file__).resolve().parents[2]
        spec = importlib.util.spec_from_file_location("nosec_gate", GATE)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        files = subprocess.run(["git", "-C", str(repo), "ls-files", "-co", "--exclude-standard", "--", "weespas", "commerce", "mobility",
                                "InSAR-Final-main/backend", "twin", "dev", "ops"], capture_output=True, text=True).stdout.split("\n")
        scanned = [f for f in files if f.endswith(".py") and "/tests/" not in f and "/e2e/" not in f and "node_modules" not in f]
        self.assertGreater(len(scanned), 300)
        bad, named = gate.comments(repo, scanned)
        self.assertEqual(bad, [])                                                         # every comment: `# nosec B###  # reason`
        self.assertGreater(sum(len(v) for v in named.values()), 100)
        # and no reason is read by bandit at all: what each comment suppresses is exactly the ids it names
        rules = gate.Rules()
        total = 0
        for f in scanned:
            for _n, comment in gate.comment_tokens((repo / f).read_text(errors="replace")):
                verdict = gate.judge(comment, rules)
                if verdict is not None:
                    total += 1
                    self.assertEqual(rules.effective(comment), set(verdict[0]), (f, comment))
        self.assertGreater(total, 300)


if __name__ == "__main__":
    unittest.main()
