"""ci/scripts/vuln_gate.py — what the dependency gate accepts, blocks and refuses to judge.

    python3 -m unittest discover -s ci/tests -t .          (ci/security.sh deps runs it before the scan)

Every case builds a small OSV-Scanner-shaped report and a baseline in a temporary directory and runs the gate as CI
does (a subprocess, its exit code). Exit 0 = pass, 1 = a blocking advisory, 2 = the input cannot be judged.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "scripts" / "vuln_gate.py"
WEESPAS, TWIN, WEB = "ci/constraints/weespas.txt", "ci/constraints/twin.txt", "InSAR-Final-main/frontend/package-lock.json"


def package(name, version, advisories=(), ecosystem="PyPI", dev=False):
    """advisories: (id, severity or None, cvss or None)."""
    out = {"package": {"name": name, "version": version, "ecosystem": ecosystem}}
    if dev:
        out["dependency_groups"] = ["dev"]
    if advisories:
        out["vulnerabilities"] = [{"id": i, "summary": f"{name} advisory {i}",
                                   **({"database_specific": {"severity": sev}} if sev else {}),
                                   "affected": [{"ranges": [{"events": [{"introduced": "0"}, {"fixed": "99.0"}]}]}]}
                                  for i, sev, _ in advisories]
        out["groups"] = [{"ids": [i], "aliases": [i], **({"max_severity": cvss} if cvss else {})} for i, _, cvss in advisories]
    return out


def entry(name, version, advisory, severity="HIGH", locks=(WEESPAS,), ecosystem="PyPI", disposition="ACCEPTED pending upgrade: reviewed", **change):
    e = {"ecosystem": ecosystem, "package": name, "version": version, "id": advisory, "severity": severity, "summary": "",
         "aliases": [], "locks": list(locks), "dev_only": False, "fixed_in": [], "disposition": disposition}
    e.update(change)
    return e


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def run_gate(self, locks: dict, entries, *extra, report=None, baseline=None, absolute=True):
        """locks: {repo-relative lock: [package, ...]}."""
        doc = {"results": [{"source": {"path": str(self.root / lock) if absolute else lock, "type": "lockfile"}, "packages": pkgs}
                           for lock, pkgs in locks.items()]} if report is None else report
        rp, bp = self.root / "osv.json", self.root / "baseline.json"
        rp.write_text(doc if isinstance(doc, str) else json.dumps(doc))
        if baseline is None:
            baseline = {"recorded": "test", "entries": list(entries)}
        bp.write_text(baseline if isinstance(baseline, str) else json.dumps(baseline))
        r = subprocess.run([sys.executable, str(GATE), str(rp), str(bp), str(self.root), str(self.root / "out"), *extra],
                           capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    # ---- lock scope ---------------------------------------------------------------------------------------------
    def test_an_advisory_accepted_in_one_lock_blocks_in_another(self):
        pkgs = [package("pillow", "12.3.0", [("GHSA-aaaa-bbbb-cccc", "HIGH", "7.5")])]
        base = [entry("pillow", "12.3.0", "GHSA-aaaa-bbbb-cccc", locks=[WEESPAS])]
        self.assertEqual(self.run_gate({WEESPAS: pkgs}, base)[0], 0)
        rc, out = self.run_gate({WEESPAS: pkgs, TWIN: pkgs}, base)
        self.assertEqual(rc, 1)
        self.assertIn("accepted for other locks; new in ci/constraints/twin.txt", out)
        self.assertNotIn("new in ci/constraints/weespas.txt", out)
        # MODERATE in another lock: reported, not blocking
        mod = [package("anyio", "3.7.1", [("GHSA-mmmm-mmmm-mmmm", "MODERATE", "5.0")])]
        rc, out = self.run_gate({WEESPAS: mod, TWIN: mod}, [entry("anyio", "3.7.1", "GHSA-mmmm-mmmm-mmmm", "MODERATE")])
        self.assertEqual(rc, 0)
        self.assertIn("new       PyPI anyio 3.7.1 GHSA-mmmm-mmmm-mmmm [MODERATE]", out)

    def test_a_legacy_entry_without_lock_information_accepts_no_lock(self):
        """The mandatory case: an entry from before `locks` was recorded must not be read as 'accepted everywhere'."""
        pkgs = [package("pillow", "12.3.0", [("GHSA-aaaa-bbbb-cccc", "CRITICAL", "9.8")])]
        for locks in (..., [], None, "ci/constraints/weespas.txt", [""], [7], {"ci/constraints/weespas.txt": True}):
            with self.subTest(locks=locks):
                base = [entry("pillow", "12.3.0", "GHSA-aaaa-bbbb-cccc", "CRITICAL")]
                if locks is ...:
                    del base[0]["locks"]                                                   # the field does not exist at all
                else:
                    base[0]["locks"] = locks
                for scanned in ({WEESPAS: pkgs}, {WEESPAS: pkgs, TWIN: pkgs}):
                    rc, out = self.run_gate(scanned, base)
                    self.assertEqual(rc, 1, out)
                    self.assertIn("baseline entry lists no locks (legacy or malformed): re-triage per lock", out)

    def test_lock_paths_are_compared_normalised_and_a_renamed_lock_is_a_new_lock(self):
        pkgs = [package("pillow", "12.3.0", [("GHSA-aaaa-bbbb-cccc", "HIGH", "7.5")])]
        base = [entry("pillow", "12.3.0", "GHSA-aaaa-bbbb-cccc", locks=["./ci/constraints//weespas.txt"])]
        self.assertEqual(self.run_gate({WEESPAS: pkgs}, base)[0], 0)
        self.assertEqual(self.run_gate({"./ci/constraints/weespas.txt": pkgs}, base, absolute=False)[0], 0)
        rc, out = self.run_gate({"ci/constraints/weespas-renamed.txt": pkgs}, base)       # the lock moved: triage again
        self.assertEqual(rc, 1)
        self.assertIn("new in ci/constraints/weespas-renamed.txt", out)
        rc, out = self.run_gate({"weespas.txt": pkgs}, base)                               # same file name elsewhere: another lock
        self.assertEqual(rc, 1)
        # a lock outside the repository matches no entry
        outside = {"results": [{"source": {"path": "/somewhere/else/ci/constraints/weespas.txt"}, "packages": pkgs}]}
        self.assertEqual(self.run_gate({}, base, report=outside)[0], 1)

    def test_package_scope_is_ecosystem_name_version_and_advisory(self):
        base = [entry("pillow", "12.3.0", "GHSA-aaaa-bbbb-cccc")]
        for name, version, advisory, eco in (("pillow", "12.3.1", "GHSA-aaaa-bbbb-cccc", "PyPI"),      # another version
                                             ("pillow", "12.3.0", "GHSA-zzzz-zzzz-zzzz", "PyPI"),      # another advisory
                                             ("pillow", "12.3.0", "GHSA-aaaa-bbbb-cccc", "npm")):      # another ecosystem
            with self.subTest(name=name, version=version, advisory=advisory, eco=eco):
                rc, out = self.run_gate({WEESPAS: [package(name, version, [(advisory, "HIGH", "7.5")], ecosystem=eco)]}, base)
                self.assertEqual(rc, 1)
                self.assertIn("not in the baseline", out)
        # the name is compared case-insensitively (PyPI names are)
        self.assertEqual(self.run_gate({WEESPAS: [package("Pillow", "12.3.0", [("GHSA-aaaa-bbbb-cccc", "HIGH", "7.5")])]}, base)[0], 0)

    # ---- new advisories and severity ---------------------------------------------------------------------------
    def test_new_and_newly_published_advisories(self):
        known = ("GHSA-aaaa-bbbb-cccc", "HIGH", "7.5")
        base = [entry("pillow", "12.3.0", known[0])]
        for sev, cvss, rc_expected in (("CRITICAL", "9.8", 1), ("HIGH", "7.5", 1), ("MODERATE", "5.0", 0), ("LOW", "2.0", 0)):
            with self.subTest(sev=sev):
                # the pin did not change; an advisory was published against it
                rc, out = self.run_gate({WEESPAS: [package("pillow", "12.3.0", [known, ("GHSA-nnnn-nnnn-nnnn", sev, cvss)])]}, base)
                self.assertEqual(rc, rc_expected, out)
                self.assertIn("GHSA-nnnn-nnnn-nnnn", out)
        self.assertEqual(self.run_gate({WEESPAS: [package("pillow", "12.3.0", [known])]}, base)[0], 0)
        self.assertEqual(self.run_gate({WEESPAS: [package("pillow", "12.3.0")]}, [])[0], 0)           # nothing found, nothing recorded

    def test_unknown_or_missing_severity_blocks(self):
        for sev, cvss in ((None, None), (None, "not-a-number"), (None, "0"), (None, "")):
            with self.subTest(cvss=cvss):
                rc, out = self.run_gate({WEESPAS: [package("x", "1.0", [("GHSA-uuuu-uuuu-uuuu", sev, cvss)])]}, [])
                self.assertEqual(rc, 1, out)
                self.assertIn("[UNKNOWN]", out)
        # the CVSS score is used only when no reviewed severity exists
        self.assertEqual(self.run_gate({WEESPAS: [package("x", "1.0", [("GHSA-uuuu-uuuu-uuuu", None, "5.1")])]}, [])[0], 0)
        self.assertEqual(self.run_gate({WEESPAS: [package("x", "1.0", [("GHSA-uuuu-uuuu-uuuu", None, "7.0")])]}, [])[0], 1)
        self.assertEqual(self.run_gate({WEESPAS: [package("x", "1.0", [("GHSA-uuuu-uuuu-uuuu", "MEDIUM", "9.9")])]}, [])[0], 0)

    def test_an_accepted_advisory_that_became_more_severe_is_new_again(self):
        adv = "GHSA-ssss-ssss-ssss"
        for recorded, now, cvss, rc_expected in (("MODERATE", "HIGH", "7.5", 1), ("MODERATE", "CRITICAL", "9.8", 1),
                                                 ("HIGH", "CRITICAL", "9.8", 1), ("LOW", "MODERATE", "5.0", 0),
                                                 ("HIGH", "HIGH", "7.5", 0), ("CRITICAL", "HIGH", "7.5", 0),
                                                 ("MODERATE", None, None, 1),            # can no longer be determined
                                                 ("", "HIGH", "7.5", 1), ("SEVERE", "HIGH", "7.5", 1)):   # nothing usable recorded
            with self.subTest(recorded=recorded, now=now):
                rc, out = self.run_gate({WEESPAS: [package("x", "1.0", [(adv, now, cvss)])]}, [entry("x", "1.0", adv, recorded)])
                self.assertEqual(rc, rc_expected, out)
                if recorded != now:
                    self.assertEqual("severity is now" in out, recorded != "CRITICAL")

    def test_an_entry_without_a_disposition_accepts_nothing(self):
        pkgs = [package("x", "1.0", [("GHSA-dddd-dddd-dddd", "HIGH", "7.5")])]
        for disposition in ("TRIAGE", "", "  "):
            with self.subTest(disposition=disposition):
                rc, out = self.run_gate({WEESPAS: pkgs}, [entry("x", "1.0", "GHSA-dddd-dddd-dddd", disposition=disposition)])
                self.assertEqual(rc, 1)
                self.assertIn("baseline entry has no disposition (TRIAGE)", out)
        base = [entry("x", "1.0", "GHSA-dddd-dddd-dddd")]
        del base[0]["disposition"]
        self.assertEqual(self.run_gate({WEESPAS: pkgs}, base)[0], 1)

    def test_fixed_advisories_are_reported_as_resolved_and_do_not_block(self):
        base = [entry("pillow", "12.3.0", "GHSA-aaaa-bbbb-cccc"), entry("gone", "1.0", "GHSA-gggg-gggg-gggg", "CRITICAL")]
        rc, out = self.run_gate({WEESPAS: [package("pillow", "13.0.0"), package("other", "1.0")]}, base)
        self.assertEqual(rc, 0)
        self.assertIn("resolved  PyPI pillow 12.3.0 GHSA-aaaa-bbbb-cccc — remove it from the baseline", out)
        self.assertIn("2 baseline entries no longer present", out)

    # ---- input that cannot be judged ---------------------------------------------------------------------------
    def test_an_empty_malformed_or_incomplete_report_is_not_a_pass(self):
        for report in ("", "{}", "[]", "null", '{"results": null}', '{"results": {}}', "not json", '{"results": [{"packages": []}]}',
                       '{"results": [{"source": {"path": "x"}, "packages": {}}]}',
                       '{"results": [{"source": {"path": "x"}, "packages": [{"package": {"name": "p"}, "groups": [{"ids": ["A"]}]}]}]}'):
            with self.subTest(report=report):
                rc, out = self.run_gate({}, [], report=report)
                self.assertEqual(rc, 2, out)
                self.assertIn("CANNOT JUDGE", out)
        # a well-formed report that does not cover every lock that was scanned
        pkgs = [package("x", "1.0")]
        ok = ("--expect-lock", WEESPAS, "--expect-lock", TWIN)
        self.assertEqual(self.run_gate({WEESPAS: pkgs, TWIN: pkgs}, [], *ok)[0], 0)
        for scanned in ({WEESPAS: pkgs}, {WEESPAS: pkgs, TWIN: []}, {}):
            rc, out = self.run_gate(scanned, [], *ok)
            self.assertEqual(rc, 2, out)
            self.assertIn("shows no packages for", out)
            self.assertIn(TWIN, out)
        rc, out = self.run_gate({}, [], report='{"results": []}')                          # no --expect-lock: nothing to compare with
        self.assertEqual(rc, 0)

    def test_a_missing_report_file_is_not_a_pass(self):
        r = subprocess.run([sys.executable, str(GATE), str(self.root / "absent.json"), str(self.root / "b.json"), str(self.root),
                            str(self.root / "out")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(subprocess.run([sys.executable, str(GATE)], capture_output=True).returncode, 2)

    def test_a_baseline_that_is_malformed_or_ambiguous_is_refused(self):
        pkgs = [package("x", "1.0", [("GHSA-dddd-dddd-dddd", "MODERATE", "5.0")])]
        dup = entry("x", "1.0", "GHSA-dddd-dddd-dddd", "MODERATE")
        for baseline in ("not json", "[]", '{"entries": {}}', json.dumps({"entries": [{"package": "x"}]}),
                         json.dumps({"entries": [dup, {**dup, "locks": [TWIN]}]}),      # one advisory, two dispositions
                         json.dumps({"entries": ["x"]})):
            with self.subTest(baseline=baseline[:30]):
                rc, out = self.run_gate({WEESPAS: pkgs}, [], baseline=baseline)
                self.assertEqual(rc, 2, out)
                self.assertIn("CANNOT JUDGE", out)

    # ---- --write-baseline never accepts ------------------------------------------------------------------------
    def test_writing_the_baseline_grants_no_acceptance(self):
        old, new = ("GHSA-aaaa-bbbb-cccc", "HIGH", "7.5"), ("GHSA-nnnn-nnnn-nnnn", "CRITICAL", "9.8")
        scanned = {WEESPAS: [package("pillow", "12.3.0", [old, new])], TWIN: [package("pillow", "12.3.0", [old])]}
        base = [entry("pillow", "12.3.0", old[0], locks=[WEESPAS])]
        self.assertEqual(self.run_gate(scanned, base)[0], 1)
        rc, out = self.run_gate(scanned, base, "--write-baseline")
        self.assertEqual(rc, 0)
        written = {e["id"]: e for e in json.loads((self.root / "baseline.json").read_text())["entries"]}
        self.assertEqual(written[old[0]]["locks"], [WEESPAS])                             # did not gain the twin lock
        self.assertEqual(written[old[0]]["disposition"], base[0]["disposition"])
        self.assertEqual(written[new[0]]["disposition"], "TRIAGE")
        # judged against what was just written, the gate still blocks — both the new advisory and the new lock
        r = subprocess.run([sys.executable, str(GATE), str(self.root / "osv.json"), str(self.root / "baseline.json"), str(self.root),
                            str(self.root / "out")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("baseline entry has no disposition (TRIAGE)", r.stdout)
        self.assertIn("new in ci/constraints/twin.txt", r.stdout)


class RepositoryBaseline(unittest.TestCase):
    """The recorded baseline itself: every entry is usable by the rules above."""

    def test_every_recorded_entry_names_its_locks_severity_and_disposition(self):
        repo = Path(__file__).resolve().parents[2]
        base = json.loads((repo / "ci" / "security" / "vulnerability-baseline.json").read_text())
        seen = set()
        for e in base["entries"]:
            key = (e["ecosystem"], e["package"].lower(), e["version"], e["id"])
            self.assertNotIn(key, seen)
            seen.add(key)
            self.assertIn(e["severity"], ("CRITICAL", "HIGH", "MODERATE", "LOW"), key)
            self.assertTrue(e["locks"] and all((repo / lock).is_file() for lock in e["locks"]), key)
            self.assertNotIn(e["disposition"].strip(), ("", "TRIAGE"), key)


if __name__ == "__main__":
    unittest.main()
