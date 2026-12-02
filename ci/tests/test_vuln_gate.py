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


class GateCase(unittest.TestCase):
    """The fixture: a temporary repository root, a scanner report and a baseline on disk, the gate as a subprocess."""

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

    def scan(self, locks: dict) -> None:
        """Replace the scanner report on disk (the baseline file is left as it is)."""
        (self.root / "osv.json").write_text(json.dumps({"results": [
            {"source": {"path": str(self.root / lock), "type": "lockfile"}, "packages": pkgs} for lock, pkgs in locks.items()]}))

    def gate(self, *extra):
        """Run the gate on the report and the baseline that are on disk now."""
        r = subprocess.run([sys.executable, str(GATE), str(self.root / "osv.json"), str(self.root / "baseline.json"), str(self.root),
                            str(self.root / "out"), *extra], capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def on_disk(self) -> dict:
        return {e["id"]: e for e in json.loads((self.root / "baseline.json").read_text())["entries"]}


class Gate(GateCase):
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
                self.assertIn("baseline disposition is not an approval", out)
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
        self.assertIn("baseline disposition is not an approval", r.stdout)
        self.assertIn("new in ci/constraints/twin.txt", r.stdout)


class Dispositions(GateCase):
    """Only an explicit approval authorises an advisory: ACCEPTED[ pending upgrade|, no fix available]: <rationale>."""
    ADV = "GHSA-dddd-dddd-dddd"

    def judged(self, disposition, severity="HIGH", cvss="7.5", **change):
        pkgs = [package("x", "1.0", [(self.ADV, severity, cvss)])]
        e = entry("x", "1.0", self.ADV, severity or "HIGH", disposition=disposition, **change)
        return self.run_gate({WEESPAS: pkgs}, [e])

    def test_the_recognised_forms_of_an_approval_are_accepted(self):
        for disposition in ("ACCEPTED: reviewed by the owner on 2026-11-30; not reachable",
                            "ACCEPTED pending upgrade: RUNTIME, REACHABLE — weespas decodes user-uploaded images. PRIORITY: upgrade.",
                            "ACCEPTED, no fix available: RUNTIME (transitive: python-jose); NO FIXED RELEASE.",
                            "ACCEPTED: x"):
            with self.subTest(disposition=disposition):
                rc, out = self.judged(disposition)
                self.assertEqual(rc, 0, out)
                self.assertIn("0 new", out)

    def test_every_other_value_blocks(self):
        rejected = [
            "TRIAGE", "REJECTED", "UNKNOWN", "PENDING", "REJECTED: not acceptable", "PENDING: awaiting the owner", "UNKNOWN: ?",
            "DEFERRED: next quarter", "WONTFIX: no", "APPROVED: by the owner", "OK", "fine", "this is fine, really",
            "", " ", "\t\n", None, ...,                                                  # empty, whitespace, null, missing
            "accepted: reviewed", "Accepted: reviewed", "ACCEPTED PENDING UPGRADE: reviewed", "accepted pending upgrade: reviewed",
            "ACCEPTED", "ACCEPTED:", "ACCEPTED: ", "ACCEPTED:   ", "ACCEPTED pending upgrade:", "ACCEPTED, no fix available: ",
            "ACCEPTED reviewed by the owner", "ACCEPTEDreviewed", "ACCEPTED-reviewed", "ACCEPTED; reviewed", "ACCEPTED :reviewed",
            "ACCEPTED:reviewed",                                                         # the delimiter is a colon AND a space
            "ACCEPTED for now: reviewed", "ACCEPTED pending upgrade reviewed", "ACCEPTED, no fix: reviewed",
            " ACCEPTED: reviewed", "\nACCEPTED: reviewed", "NOT ACCEPTED: reviewed", "UNACCEPTED: reviewed", "xACCEPTED: reviewed",
            True, 1, 0, 3.5, ["ACCEPTED: reviewed"], {"status": "ACCEPTED: reviewed"},     # not a string
        ]
        for disposition in rejected:
            with self.subTest(disposition=disposition):
                pkgs = [package("x", "1.0", [(self.ADV, "HIGH", "7.5")])]
                e = entry("x", "1.0", self.ADV, "HIGH")
                if disposition is ...:
                    del e["disposition"]
                else:
                    e["disposition"] = disposition
                rc, out = self.run_gate({WEESPAS: pkgs}, [e])
                self.assertEqual(rc, 1, out)                                             # the blocking exit code
                self.assertIn("BLOCKING", out)
                self.assertIn("baseline disposition is not an approval", out)

    def test_an_unapproved_advisory_blocks_at_critical_high_and_unknown_and_is_reported_below_that(self):
        for severity, cvss, expected in (("CRITICAL", "9.8", 1), ("HIGH", "7.5", 1), (None, None, 1), ("MODERATE", "5.0", 0), ("LOW", "2.0", 0)):
            with self.subTest(severity=severity):
                rc, out = self.judged("REJECTED: the owner said no", severity=severity, cvss=cvss)
                self.assertEqual(rc, expected, out)
                self.assertIn("baseline disposition is not an approval", out)             # never listed as accepted

    def test_an_approval_for_one_lock_does_not_authorise_the_advisory_in_another(self):
        pkgs = [package("x", "1.0", [(self.ADV, "HIGH", "7.5")])]
        e = entry("x", "1.0", self.ADV, "HIGH", locks=[WEESPAS], disposition="ACCEPTED: reviewed for the weespas lock")
        self.assertEqual(self.run_gate({WEESPAS: pkgs}, [e])[0], 0)
        rc, out = self.run_gate({WEESPAS: pkgs, TWIN: pkgs}, [e])
        self.assertEqual(rc, 1)
        self.assertIn("new in ci/constraints/twin.txt", out)

    def test_the_gates_output_never_echoes_a_long_or_multi_line_disposition(self):
        rc, out = self.judged("REJECTED\nACCEPTED: forged second line " + "x" * 500)
        self.assertEqual(rc, 1)
        self.assertNotIn("x" * 60, out)
        self.assertNotIn("\nACCEPTED: forged", out)

    def test_a_malformed_baseline_is_not_read_as_empty_or_approved(self):
        pkgs = [package("x", "1.0", [(self.ADV, "MODERATE", "5.0")])]                     # would pass against an EMPTY baseline
        self.assertEqual(self.run_gate({WEESPAS: pkgs}, [])[0], 0)
        for baseline in ("", "not json", "null", "[]", "{}", '{"entries": null}', '{"entries": "ACCEPTED: all"}',
                         json.dumps({"entries": [{"package": "x", "disposition": "ACCEPTED: reviewed"}]})):
            with self.subTest(baseline=baseline[:30]):
                rc, out = self.run_gate({WEESPAS: pkgs}, [], baseline=baseline)
                self.assertEqual(rc, 2, out)
                self.assertIn("CANNOT JUDGE", out)


class BaselineRefresh(GateCase):
    """--write-baseline records; it never approves. Each case inspects the JSON it wrote AND the next gate run."""
    ADV = "GHSA-rrrr-rrrr-rrrr"
    OK = "ACCEPTED pending upgrade: reviewed at the recorded severity"

    def start(self, severity="HIGH", locks=(WEESPAS,), disposition=None, **change):
        """An explicitly accepted advisory at `severity`, on disk, and passing."""
        e = entry("pillow", "12.3.0", self.ADV, severity, locks=list(locks), disposition=self.OK if disposition is None else disposition,
                  **change)
        return e

    def observed(self, severity, cvss, locks=(WEESPAS,)):
        self.scan({lock: [package("pillow", "12.3.0", [(self.ADV, severity, cvss)])] for lock in locks})

    def test_C1_high_to_critical_is_reset_to_triage_and_blocks(self):
        rc, out = self.run_gate({WEESPAS: [package("pillow", "12.3.0", [(self.ADV, "HIGH", "7.5")])]}, [self.start("HIGH")])
        self.assertEqual(rc, 0, out)                                                     # accepted at HIGH
        self.observed("CRITICAL", "9.8")
        self.assertEqual(self.gate()[0], 1)                                              # the ordinary gate already blocks it
        rc, out = self.gate("--write-baseline")
        self.assertEqual(rc, 0, out)
        written = self.on_disk()[self.ADV]
        self.assertEqual((written["severity"], written["disposition"]), ("CRITICAL", "TRIAGE"))
        self.assertEqual((written["previous_severity"], written["previous_disposition"]), ("HIGH", self.OK))
        self.assertIn("1 reset to TRIAGE", out)
        rc, out = self.gate()
        self.assertEqual(rc, 1, out)                                                     # … and so does the gate after the refresh
        self.assertIn("BLOCKING", out)
        self.assertIn("baseline disposition is not an approval — 'TRIAGE'", out)
        # a second refresh does not restore the former approval from `previous_disposition`
        self.assertEqual(self.gate("--write-baseline")[0], 0)
        self.assertEqual(self.on_disk()[self.ADV]["disposition"], "TRIAGE")
        self.assertEqual(self.gate()[0], 1)

    def test_C2_high_to_unknown_is_reset_to_triage_and_blocks(self):
        self.assertEqual(self.run_gate({WEESPAS: [package("pillow", "12.3.0", [(self.ADV, "HIGH", "7.5")])]}, [self.start("HIGH")])[0], 0)
        self.observed(None, None)                                                        # the severity can no longer be determined
        rc, out = self.gate("--write-baseline")
        self.assertEqual(rc, 0, out)
        written = self.on_disk()[self.ADV]
        self.assertEqual((written["severity"], written["disposition"], written["previous_severity"]), ("UNKNOWN", "TRIAGE", "HIGH"))
        rc, out = self.gate()
        self.assertEqual(rc, 1, out)
        self.assertIn("[UNKNOWN]", out)

    def test_every_rise_in_severity_is_reset_and_no_fall_is(self):
        order = ["LOW", "MODERATE", "HIGH", "CRITICAL", "UNKNOWN"]
        cvss = {"LOW": "2.0", "MODERATE": "5.0", "HIGH": "7.5", "CRITICAL": "9.8", "UNKNOWN": None}
        for a, was in enumerate(order[:-1]):                                             # an entry cannot be approved at UNKNOWN …
            for b, now in enumerate(order):
                with self.subTest(was=was, now=now):
                    self.run_gate({WEESPAS: [package("pillow", "12.3.0", [(self.ADV, was, cvss[was])])]}, [self.start(was)])
                    self.observed(None if now == "UNKNOWN" else now, cvss[now])
                    self.assertEqual(self.gate("--write-baseline")[0], 0)
                    written = self.on_disk()[self.ADV]
                    self.assertEqual(written["severity"], now)
                    if b > a:
                        self.assertEqual(written["disposition"], "TRIAGE")
                        self.assertEqual(self.gate()[0], 1 if now in ("HIGH", "CRITICAL", "UNKNOWN") else 0)
                        self.assertIn("baseline disposition is not an approval", self.gate()[1])
                    else:
                        self.assertEqual(written["disposition"], self.OK)
                        self.assertEqual(self.gate()[0], 0)
        # … and a recorded severity that is not a severity is no approval at any level
        for recorded in ("", "SEVERE", "high-ish", None):
            with self.subTest(recorded=recorded):
                self.run_gate({WEESPAS: [package("pillow", "12.3.0", [(self.ADV, "HIGH", "7.5")])]}, [self.start(recorded)])
                self.assertEqual(self.gate("--write-baseline")[0], 0)
                self.assertEqual(self.on_disk()[self.ADV]["disposition"], "TRIAGE")
                self.assertEqual(self.gate()[0], 1)

    def test_C3_unchanged_severity_keeps_a_valid_approval_for_the_same_locks(self):
        self.assertEqual(self.run_gate({WEESPAS: [package("pillow", "12.3.0", [(self.ADV, "HIGH", "7.5")])]}, [self.start("HIGH")])[0], 0)
        self.assertEqual(self.gate("--write-baseline")[0], 0)
        written = self.on_disk()[self.ADV]
        self.assertEqual((written["severity"], written["disposition"], written["locks"]), ("HIGH", self.OK, [WEESPAS]))
        self.assertNotIn("previous_disposition", written)
        rc, out = self.gate()
        self.assertEqual(rc, 0, out)
        self.assertIn("0 new", out)

    def test_C4_reduced_severity_keeps_a_valid_approval(self):
        self.assertEqual(self.run_gate({WEESPAS: [package("pillow", "12.3.0", [(self.ADV, "HIGH", "7.5")])]}, [self.start("HIGH")])[0], 0)
        self.observed("MODERATE", "5.0")
        self.assertEqual(self.gate("--write-baseline")[0], 0)
        written = self.on_disk()[self.ADV]
        self.assertEqual((written["severity"], written["disposition"], written["locks"]), ("MODERATE", self.OK, [WEESPAS]))
        self.assertEqual(self.gate()[0], 0)
        # it was approved at MODERATE now: if it climbs back to HIGH it is new again — the old HIGH approval is gone
        self.observed("HIGH", "7.5")
        self.assertEqual(self.gate()[0], 1)
        self.assertEqual(self.gate("--write-baseline")[0], 0)
        self.assertEqual(self.on_disk()[self.ADV]["disposition"], "TRIAGE")

    def test_C5_a_refresh_does_not_extend_an_approval_to_a_new_lock(self):
        self.assertEqual(self.run_gate({WEESPAS: [package("pillow", "12.3.0", [(self.ADV, "HIGH", "7.5")])]}, [self.start("HIGH")])[0], 0)
        self.observed("HIGH", "7.5", locks=(WEESPAS, TWIN))                              # the advisory appears in a second lock
        rc, out = self.gate("--write-baseline")
        self.assertEqual(rc, 0, out)
        written = self.on_disk()[self.ADV]
        self.assertEqual((written["locks"], written["disposition"]), ([WEESPAS], self.OK))   # the twin lock was NOT added
        self.assertIn("1 lock(s) not added", out)
        rc, out = self.gate()
        self.assertEqual(rc, 1, out)
        self.assertIn("accepted for other locks; new in ci/constraints/twin.txt", out)
        # the advisory moves entirely to another lock: the approval covers nothing there
        self.observed("HIGH", "7.5", locks=(TWIN,))
        self.assertEqual(self.gate("--write-baseline")[0], 0)
        self.assertEqual(self.on_disk()[self.ADV]["locks"], [])
        self.assertEqual(self.gate()[0], 1)

    def test_C6_a_refresh_never_turns_an_unapproved_record_into_an_approval(self):
        pkgs = {WEESPAS: [package("pillow", "12.3.0", [(self.ADV, "HIGH", "7.5")])]}
        for was, kept in (("PENDING", "PENDING"), ("PENDING: awaiting the owner", "PENDING: awaiting the owner"),
                          ("REJECTED", "REJECTED"), ("REJECTED: the owner said no", "REJECTED: the owner said no"),
                          ("TRIAGE", "TRIAGE"), ("UNKNOWN", "UNKNOWN"), ("accepted: lower case", "accepted: lower case"),
                          ("ACCEPTED", "ACCEPTED"), ("ACCEPTED without a colon", "ACCEPTED without a colon"),
                          ("", "TRIAGE"), ("   ", "TRIAGE"), (None, "TRIAGE"), (7, "TRIAGE"), (["ACCEPTED: x"], "TRIAGE"), (..., "TRIAGE")):
            with self.subTest(was=was):
                e = self.start("HIGH")
                if was is ...:
                    del e["disposition"]
                else:
                    e["disposition"] = was
                self.assertEqual(self.run_gate(pkgs, [e])[0], 1)                         # blocked before the refresh
                rc, out = self.gate("--write-baseline")
                self.assertEqual(rc, 0, out)
                written = self.on_disk()[self.ADV]
                self.assertEqual(written["disposition"], kept)
                self.assertIn("1 kept unapproved", out)
                self.assertEqual(self.gate()[0], 1)                                      # … and blocked after it
        # an advisory nobody has recorded is written as TRIAGE and blocks
        self.run_gate(pkgs, [])
        self.assertEqual(self.gate("--write-baseline")[0], 0)
        self.assertEqual(self.on_disk()[self.ADV]["disposition"], "TRIAGE")
        self.assertEqual(self.gate()[0], 1)

    def test_a_refresh_refuses_a_malformed_baseline_or_scan_and_writes_nothing(self):
        pkgs = {WEESPAS: [package("pillow", "12.3.0", [(self.ADV, "HIGH", "7.5")])]}
        for baseline in ("not json", "[]", json.dumps({"entries": [{"package": "x"}]})):
            rc, out = self.run_gate(pkgs, [], "--write-baseline", baseline=baseline)
            self.assertEqual(rc, 2, out)
            self.assertEqual((self.root / "baseline.json").read_text(), baseline)        # untouched
        before = json.dumps({"recorded": "test", "entries": [self.start("HIGH")]})
        rc, out = self.run_gate({}, [], "--write-baseline", report="{}", baseline=before)
        self.assertEqual(rc, 2, out)
        self.assertEqual((self.root / "baseline.json").read_text(), before)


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
            self.assertTrue(self.gate.accepted_disposition(e["disposition"]), (key, e["disposition"][:60]))

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("vuln_gate", GATE)
        self.gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.gate)

    def test_every_distinct_form_in_the_recorded_baseline_is_a_recognised_approval(self):
        repo = Path(__file__).resolve().parents[2]
        base = json.loads((repo / "ci" / "security" / "vulnerability-baseline.json").read_text())
        heads = {e["disposition"].split(":", 1)[0] for e in base["entries"]}
        self.assertTrue(heads <= {"ACCEPTED", "ACCEPTED pending upgrade", "ACCEPTED, no fix available"}, heads)
        distinct = {e["disposition"] for e in base["entries"]}
        # An entry always carries a disposition. (Since 2026-12-02 the recorded baseline is EMPTY — every
        # accepted advisory was remediated — so "at least one form" holds only when there are entries.)
        self.assertEqual(bool(distinct), bool(base["entries"]))
        for d in distinct:
            self.assertTrue(self.gate.accepted_disposition(d), d[:80])


if __name__ == "__main__":
    unittest.main()
