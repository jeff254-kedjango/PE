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
        for name, text in (sources or {"a.py": "x = 1  # nosec B608: a constant fragment only\n"}).items():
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
        return {"unexplained_legacy": legacy or {}, "entries": [
            {"file": f, "rule": r, "count": c, "disposition": d, **extra} for f, r, c, d, extra in entries]}

    def test_recorded_suppressions_pass_and_a_new_one_fails(self):
        hidden = [finding("a.py", "B608", 1)]
        ok = self.inv(("a.py", "B608", 1, "REVIEWED: constants", {}))
        self.assertEqual(self.run_gate([], hidden, ok)[0], 0)
        # one more in the same pair
        rc, out = self.run_gate([], hidden + [finding("a.py", "B608", 2)], ok,
                                {"a.py": "x = 1  # nosec B608: a constant fragment only\ny = 2  # nosec B608: another constant\n"})
        self.assertEqual(rc, 1)
        self.assertIn("a.py: B608 suppressed 2× — the inventory records 1", out)
        # another rule on a recorded file, and a file that is not recorded at all
        self.assertEqual(self.run_gate([], [finding("a.py", "B603", 1)], ok, {"a.py": "x = 1  # nosec B603: fixed argument vector\n"})[0], 1)
        self.assertEqual(self.run_gate([], [finding("b.py", "B608", 1)], ok, {"b.py": "x = 1  # nosec B608: a constant fragment only\n"})[0], 1)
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
        src = {"a.py": "x = 1  # nosec B202: our own archive\n"}
        rc, out = self.run_gate([], hidden, self.inv(("a.py", "B202", 1, "INHERITED", {})), src)
        self.assertEqual(rc, 1)
        self.assertIn("suppresses a HIGH-severity finding", out)
        self.assertEqual(self.run_gate([], hidden, self.inv(("a.py", "B202", 1, "REVIEWED", {"high_severity_reviewed": True})), src)[0], 0)
        self.assertEqual(self.run_gate([], hidden, self.inv(("a.py", "B202", 1, "REVIEWED", {"high_severity_reviewed": "yes"})), src)[0], 1)

    def test_a_comment_must_name_its_rule_and_give_a_reason(self):
        inv = self.inv(("a.py", "B608", 1, "REVIEWED", {}))
        hidden = [finding("a.py", "B608", 1)]
        for text, expect, message in (("x = 1  # nosec\n", 1, "names no rule"),
                                      ("x = 1  #nosec\n", 1, "names no rule"),
                                      ("x = 1  # nosec: trust me\n", 1, "names no rule"),
                                      ("x = 1  # nosec B608\n", 1, "without a reason"),
                                      ("x = 1  # nosec B608: ok\n", 1, "without a reason"),
                                      ("x = 1  # nosec B608 B603\n", 1, "without a reason"),
                                      ("x = 1  # nosec B608: a constant fragment only\n", 0, ""),
                                      ("x = 1  # nosec B608, B603 — fixed argument vector\n", 0, "")):
            with self.subTest(text=text):
                rc, out = self.run_gate([], hidden, inv, {"a.py": text})
                self.assertEqual(rc, expect, out)
                self.assertIn(message, out)
        # legacy comments without a reason: allowed up to the recorded number, never more
        two = "x = 1  # nosec B608\ny = 2  # nosec B608\n"
        both = [finding("a.py", "B608", 1), finding("a.py", "B608", 2)]
        self.assertEqual(self.run_gate([], both, self.inv(("a.py", "B608", 2, "INHERITED", {}), legacy={"a.py": 2}), {"a.py": two})[0], 0)
        self.assertEqual(self.run_gate([], both, self.inv(("a.py", "B608", 2, "INHERITED", {}), legacy={"a.py": 1}), {"a.py": two})[0], 1)

    def test_scans_that_cannot_be_compared_are_not_a_pass(self):
        inv = self.inv(("a.py", "B608", 1, "REVIEWED", {}))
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
    def test_every_recorded_pair_has_a_disposition_and_names_a_file_of_the_repository(self):
        repo = Path(__file__).resolve().parents[2]
        inv = json.loads((repo / "ci" / "security" / "nosec-inventory.json").read_text())
        seen = set()
        for e in inv["entries"]:
            self.assertNotIn((e["file"], e["rule"]), seen)
            seen.add((e["file"], e["rule"]))
            self.assertTrue((repo / e["file"]).is_file(), e["file"])
            self.assertGreater(e["count"], 0)
            self.assertTrue(e["disposition"].startswith(("REVIEWED", "INHERITED")), e)
        for f in inv["unexplained_legacy"]:
            self.assertTrue((repo / f).is_file(), f)
        # the files of M5.2 WS1 carry no unexplained suppression
        for f in inv["unexplained_legacy"]:
            self.assertFalse(f.startswith(("twin/api/", "dev/m5/identity_", "dev/m5/synthetic_")), f)
            self.assertNotIn(f, ("twin/identity/adjudication.py", "twin/identity/lifecycle.py", "twin/identity/matching.py",
                                 "twin/identity/admission.py"))


if __name__ == "__main__":
    unittest.main()
