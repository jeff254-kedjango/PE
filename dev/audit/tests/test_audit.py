"""Tests of the self-audit tool (dev/audit). Standard library only; every test works in a throwaway directory.

    dev/audit/pe-audit-selftest            (unittest, the interpreter pe-audit selects)
or under pytest from the import root:  python -m pytest PE/dev/audit/tests
"""
from __future__ import annotations

import json
import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from PE.dev.audit import execute, model, render, results, sync, verdict

MS_DIR = model.MILESTONES_REL

BASE = '''
id = "M2"
title = "Test milestone"
objective = "An objective"
planning = "active"
depends_on = []
design_docs = ["docs/design.md"]
implementation_records = ["docs/record.md"]

[[sources]]
doc = "docs/spec.md"
anchor = "2-acceptance"

[[work_packages]]
id = "Core"
title = "core"

[[spec_ids]]
doc = "docs/spec.md"
pattern = 'AC-T-\\d+'

[[criteria]]
id = "AC-T-1"
statement = "The thing works."
source = "spec §2"
work_package = "Core"
class = "engineering"
gate = "blocking"
paths = ["src/*.py"]
[criteria.check]
type = "pytest"
profile = "plain"
targets = ["tests/test_thing.py"]
threshold = "all pass, 0 skipped"

[[criteria]]
id = "AC-T-2"
statement = "The document says so."
source = "spec §2"
class = "engineering"
gate = "blocking"
[criteria.check]
type = "doc"
path = "docs/design.md"
must_contain = ["M2", "design"]
threshold = "the document exists and states it"

[[criteria]]
id = "OD-99"
statement = "The Owner decides the retention period."
source = "spec §3"
class = "owner_decision"
gate = "release_gate"
owner_decision = "OD-99"
safe_default = "Nothing is deleted automatically."
[criteria.check]
type = "evidence"
threshold = "NEEDS OWNER DECISION"
'''


class Repo:
    """A throwaway repository with one milestone (M2) that is in step with its documents."""

    def __init__(self, toml: str = BASE):
        self._tmp = tempfile.TemporaryDirectory(prefix="pe-audit-test-")
        self.root = Path(self._tmp.name)
        self.write("docs/spec.md", "# Spec\n\n## 2. Acceptance\n\n- AC-T-1 the thing works\n- AC-T-2 the document says so\n")
        self.write("docs/design.md", "# Design of M2\n\nthe design\n")
        self.write("docs/record.md", "# Record\n\n> Status: [milestones/STATUS.md#M2](milestones/STATUS.md#M2)\n\nMilestone 2 record\n")
        self.write("src/thing.py", "x = 1\n")
        self.write("tests/test_thing.py", "def test_x():\n    assert True\n")
        self.write(f"{MS_DIR}/M02.toml", toml)
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()

    def write(self, rel: str, text: str) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text) if rel.endswith(".md") else text, encoding="utf-8")
        return p

    def ms(self) -> model.Milestone:
        return model.load(self.root, "M2")

    def passed(self, cid: str, status: str = "PASS", **extra) -> None:
        """A `run` result for `cid` on the present tree, with an evidence file."""
        ms = self.ms()
        ev = self.evidence / f"{cid}.log"
        ev.write_text("ok\n")
        digest, n = model.content_hash(self.root, ms.criterion(cid))
        entry = {"status": status, "source": "run", "date": "2026-12-17T10:00:00+03:00", "head": "f224fb2",
                 "paths_sha256": digest, "files": n, "evidence": [str(ev)], **extra}
        execute.write_result(self.root, "M2", cid, entry)

    def verdict(self) -> verdict.Verdict:
        ms = self.ms()
        return verdict.decide(ms, results.states(self.root, ms), sync.static_drift(self.root, ["M2"]).get("M2", []))

    def close(self) -> None:
        self._tmp.cleanup()


class Case(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.addCleanup(self.repo.close)
        # never the host's shared lock: every test has its own lock file, and reaching for the host's raises
        env = mock.patch.dict(os.environ, {"PE_TEST_LOCK": str(self.repo.root / "test.lock"), "PE_AUDIT_SELFTEST": "1"})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(execute.HELD_ENV, None)


class TestParsing(Case):
    def test_a_valid_file_loads_without_errors(self):
        ms = self.repo.ms()
        self.assertEqual(ms.errors, [])
        self.assertEqual([c.id for c in ms.criteria], ["AC-T-1", "AC-T-2", "OD-99"])
        self.assertEqual(ms.criterion("AC-T-1").target_files(), ["tests/test_thing.py"])
        self.assertEqual(ms.criterion("OD-99").initial_status(), "NEEDS OWNER DECISION")
        self.assertEqual(ms.criterion("AC-T-1").initial_status(), "NOT RUN")

    def test_milestone_ids_are_normalised(self):
        self.assertEqual(model.milestone_id("m02"), "M2")
        self.assertEqual(model.milestone_file(self.repo.root, "M2").name, "M02.toml")
        with self.assertRaises(model.DefinitionError):
            model.milestone_id("twelve")

    def test_bad_enumerations_and_missing_fields_are_reported(self):
        bad = (BASE.replace('class = "engineering"\ngate = "blocking"\npaths', 'class = "magic"\ngate = "always"\npaths')
               .replace('threshold = "all pass, 0 skipped"', "")
               .replace('safe_default = "Nothing is deleted automatically."', ""))
        self.repo.write(f"{MS_DIR}/M02.toml", bad)
        errs = "\n".join(self.repo.ms().errors)
        self.assertIn("class 'magic'", errs)
        self.assertIn("gate 'always'", errs)
        self.assertIn("no `threshold`", errs)
        self.assertIn("needs a `safe_default`", errs)

    def test_a_default_status_can_never_be_a_pass(self):
        self.repo.write(f"{MS_DIR}/M02.toml", BASE.replace('owner_decision = "OD-99"', 'owner_decision = "OD-99"\ndefault_status = "PASS"'))
        self.assertTrue(any("may not be a pass" in e for e in self.repo.ms().errors))

    def test_an_unreadable_file_raises(self):
        self.repo.write(f"{MS_DIR}/M02.toml", "id = [broken")
        with self.assertRaises(model.DefinitionError):
            self.repo.ms()

    def test_a_milestone_without_criteria_must_say_where_they_will_be_specified(self):
        head = BASE.split("[[criteria]]")[0].replace('planning = "active"', 'planning = "proposed"')
        self.repo.write(f"{MS_DIR}/M02.toml", head)
        self.assertTrue(any("criteria_spec" in e for e in self.repo.ms().errors))
        self.repo.write(f"{MS_DIR}/M02.toml", 'criteria_spec = "docs/spec.md#m2"\n' + head)
        self.assertEqual(self.repo.ms().errors, [])


class TestStaleness(Case):
    def crit(self):
        return self.repo.ms().criterion("AC-T-1")

    def test_the_hash_is_stable_and_follows_content_not_time(self):
        a, n = model.content_hash(self.repo.root, self.crit())
        self.assertEqual(n, 2)  # src/thing.py + the target
        os.utime(self.repo.root / "src/thing.py", (1, 1))
        self.assertEqual(model.content_hash(self.repo.root, self.crit())[0], a)

    def test_a_changed_implementation_file_changes_the_hash(self):
        a, _ = model.content_hash(self.repo.root, self.crit())
        self.repo.write("src/thing.py", "x = 2\n")
        self.assertNotEqual(model.content_hash(self.repo.root, self.crit())[0], a)

    def test_a_changed_test_target_a_new_file_and_a_changed_check_change_the_hash(self):
        a, _ = model.content_hash(self.repo.root, self.crit())
        self.repo.write("tests/test_thing.py", "def test_x():\n    assert 1\n")
        b, _ = model.content_hash(self.repo.root, self.crit())
        self.repo.write("src/other.py", "")
        c, _ = model.content_hash(self.repo.root, self.crit())
        self.repo.write(f"{MS_DIR}/M02.toml", BASE.replace("all pass, 0 skipped", "all pass"))
        d, _ = model.content_hash(self.repo.root, self.crit())
        self.assertEqual(len({a, b, c, d}), 4)

    def test_cache_directories_are_not_part_of_the_hash(self):
        a, _ = model.content_hash(self.repo.root, self.crit())
        self.repo.write("src/__pycache__/thing.py", "junk")
        self.assertEqual(model.content_hash(self.repo.root, self.crit())[0], a)

    def test_a_result_is_current_until_its_paths_change(self):
        self.repo.passed("AC-T-1")
        st = results.states(self.repo.root, self.repo.ms())[0]
        self.assertTrue(st.current and st.passing)
        self.repo.write("src/thing.py", "x = 3\n")
        st = results.states(self.repo.root, self.repo.ms())[0]
        self.assertEqual((st.effective, st.recorded, st.passing), (results.STALE, "PASS", False))

    def test_a_result_whose_evidence_is_gone_is_not_a_pass(self):
        self.repo.passed("AC-T-1")
        (self.repo.evidence / "AC-T-1.log").unlink()
        st = results.states(self.repo.root, self.repo.ms())[0]
        self.assertEqual((st.effective, st.passing), (results.EVIDENCE_MISSING, False))
        self.assertEqual(len(st.missing_evidence), 1)

    def test_a_historical_record_is_never_current(self):
        toml = BASE.replace('[[criteria]]\nid = "AC-T-2"', '[criteria.historical]\nstatus = "PASS"\ndate = "2026-12-01"\n'
                            'record = "docs/record.md#record"\nevidence = "~/nowhere/x.log"\n\n[[criteria]]\nid = "AC-T-2"')
        self.repo.write(f"{MS_DIR}/M02.toml", toml)
        self.assertEqual(execute.import_history(self.repo.root, self.repo.ms()), (1, 0))
        st = results.states(self.repo.root, self.repo.ms())[0]
        self.assertEqual((st.effective, st.recorded, st.passing), (results.HISTORICAL, "PASS", False))
        self.assertEqual(st.missing_evidence, ["~/nowhere/x.log"])
        # an actual run result is never replaced by the transcription
        self.repo.passed("AC-T-1")
        self.assertEqual(execute.import_history(self.repo.root, self.repo.ms()), (0, 1))
        self.assertTrue(results.states(self.repo.root, self.repo.ms())[0].passing)


class TestVerdict(Case):
    def test_nothing_run_is_harden_with_every_blocking_criterion_listed(self):
        v = self.repo.verdict()
        self.assertEqual(v.decision, verdict.HARDEN)
        self.assertEqual([s.criterion.id for s in v.harden], ["AC-T-1", "AC-T-2"])
        self.assertEqual((v.passing, v.blocking_total, v.exit_code), (0, 2, 1))

    def test_proceed_when_engineering_passes_and_the_rest_is_gated_with_a_safe_default(self):
        self.repo.passed("AC-T-1")
        self.repo.passed("AC-T-2", "PASS WITH LIMITATIONS", limitations="fixture identities only")
        v = self.repo.verdict()
        self.assertEqual((v.decision, v.exit_code), (verdict.PROCEED, 0))
        self.assertEqual([s.criterion.id for s in v.gated], ["OD-99"])   # still open, for the Owner
        self.assertEqual(v.harden, [])

    def test_a_stale_pass_sends_the_milestone_back_to_harden(self):
        self.repo.passed("AC-T-1")
        self.repo.passed("AC-T-2")
        self.repo.write("src/thing.py", "x = 9\n")
        v = self.repo.verdict()
        self.assertEqual(v.decision, verdict.HARDEN)
        self.assertEqual([(s.criterion.id, s.effective) for s in v.harden], [("AC-T-1", results.STALE)])

    def test_failures_come_before_stale_before_not_run(self):
        ms = self.repo.ms()
        def state(cid, eff, current=True):
            c = model.Criterion(cid, "s", "src", "engineering", "blocking", {"type": "pytest", "threshold": "t"})
            return results.State(c, {"status": eff}, eff, eff, current, [])
        sts = [state("C-NOTRUN", "NOT RUN", False), state("C-STALE", results.STALE, False),
               state("C-FAIL", "FAIL"), state("C-HIST", results.HISTORICAL, False), state("C-PASS", "PASS")]
        v = verdict.decide(ms, sts, [])
        self.assertEqual([s.criterion.id for s in v.harden], ["C-FAIL", "C-STALE", "C-HIST", "C-NOTRUN"])

    def test_drift_alone_prevents_proceed(self):
        self.repo.passed("AC-T-1")
        self.repo.passed("AC-T-2")
        ms = self.repo.ms()
        v = verdict.decide(ms, results.states(self.repo.root, ms), ["M2: something is out of step"])
        self.assertEqual(v.decision, verdict.HARDEN)
        self.assertEqual(v.harden, [])

    def test_a_blocking_criterion_engineering_cannot_resolve_is_blocked(self):
        self.repo.write(f"{MS_DIR}/M02.toml", BASE.replace('gate = "release_gate"', 'gate = "blocking"'))
        self.repo.passed("AC-T-1")
        self.repo.passed("AC-T-2")
        v = self.repo.verdict()
        self.assertEqual((v.decision, v.exit_code), (verdict.BLOCKED, 2))
        self.assertIn("OD-99", v.blockers[0])

    def test_an_engineering_criterion_recorded_blocked_is_blocked(self):
        self.repo.passed("AC-T-1", "BLOCKED", limitations="needs the reference hardware")
        self.repo.passed("AC-T-2")
        v = self.repo.verdict()
        self.assertEqual(v.decision, verdict.BLOCKED)
        self.assertIn("reference hardware", v.blockers[0])

    def test_a_milestone_without_specified_criteria_is_blocked_not_passed(self):
        head = 'criteria_spec = "docs/spec.md#m2"\n' + BASE.split("[[criteria]]")[0]
        self.repo.write(f"{MS_DIR}/M02.toml", head.replace('planning = "active"', 'planning = "proposed"'))
        ms = self.repo.ms()
        v = verdict.decide(ms, [], [])
        self.assertEqual(v.decision, verdict.BLOCKED)
        self.assertIn("docs/spec.md#m2", v.blockers[0])

    def test_proposed_criteria_are_blocked_until_the_owner_approves_them(self):
        self.repo.write(f"{MS_DIR}/M02.toml", 'criteria_spec = "docs/spec.md#m2"\n' + BASE.replace('planning = "active"', 'planning = "proposed"'))
        self.repo.passed("AC-T-1")
        self.repo.passed("AC-T-2")
        v = self.repo.verdict()
        self.assertEqual(v.decision, verdict.BLOCKED)
        self.assertIn("require Owner approval", v.blockers[0])

    def test_reproduce_commands(self):
        ms = self.repo.ms()
        self.assertEqual(verdict.reproduce("M2", ms.criterion("AC-T-1")), "dev/audit/pe-audit run M2 --criterion AC-T-1")
        self.assertIn("pe-audit record M2 --criterion OD-99", verdict.reproduce("M2", ms.criterion("OD-99")))

    def test_the_disclaimer_names_what_the_threshold_is_not(self):
        for phrase in ("not Owner acceptance", "not real-world validation", "Development-pathway"):
            self.assertIn(phrase, verdict.DISCLAIMER)


class TestClassify(Case):
    def c(self, **check):
        crit = self.repo.ms().criterion("AC-T-1")
        crit.check.update(check)
        return crit

    def test_a_clean_run_passes(self):
        counts = {"collected": 3, "passed": 3, "failed": 0, "skipped": 0}
        self.assertEqual(execute.classify(self.c(), 0, counts, True), ("PASS", ""))

    def test_a_skip_is_not_a_pass(self):
        counts = {"collected": 3, "passed": 2, "failed": 0, "skipped": 1}
        self.assertEqual(execute.classify(self.c(), 0, counts, True)[0], "FAIL")

    def test_failures_a_missing_report_and_too_few_tests_fail(self):
        self.assertEqual(execute.classify(self.c(), 1, {"collected": 2, "passed": 1, "failed": 1, "skipped": 0}, True)[0], "FAIL")
        self.assertEqual(execute.classify(self.c(), 0, None, True)[0], "FAIL")
        self.assertEqual(execute.classify(self.c(), 0, {"collected": 0, "passed": 0, "failed": 0, "skipped": 0}, True)[0], "FAIL")
        counts = {"collected": 3, "passed": 3, "failed": 0, "skipped": 0}
        self.assertEqual(execute.classify(self.c(min_tests=10), 0, counts, True)[0], "FAIL")

    def test_a_set_up_failure_is_not_run_never_fail_or_pass(self):
        self.assertEqual(execute.classify(self.c(), 1, None, False)[0], "NOT RUN")

    def test_a_declared_limitation_makes_the_pass_a_pass_with_limitations(self):
        crit = self.c()
        crit.limitations = "development identities only"
        counts = {"collected": 1, "passed": 1, "failed": 0, "skipped": 0}
        self.assertEqual(execute.classify(crit, 0, counts, True), ("PASS WITH LIMITATIONS", "development identities only"))

    def test_junit_counts(self):
        p = self.repo.root / "r.xml"
        p.write_text('<testsuites><testsuite tests="5" failures="1" errors="1" skipped="1"/></testsuites>')
        self.assertEqual(execute.junit_counts(p, 0), {"collected": 5, "passed": 2, "failed": 2, "skipped": 1})
        self.assertIsNone(execute.junit_counts(p, p.stat().st_mtime + 60))   # written before this run: not its report
        self.assertIsNone(execute.junit_counts(self.repo.root / "absent.xml", 0))


class TestSync(Case):
    def drift(self) -> list[str]:
        return sync.static_drift(self.repo.root, ["M2"]).get("M2", [])

    def assertDrift(self, fragment: str):
        lines = self.drift()
        self.assertTrue(any(fragment in ln for ln in lines), f"{fragment!r} not in {lines}")

    def test_a_milestone_in_step_has_no_drift(self):
        self.assertEqual(self.drift(), [])

    def test_a_criterion_in_the_specification_but_not_in_the_milestone_file(self):
        self.repo.write("docs/spec.md", "# Spec\n\n## 2. Acceptance\n\n- AC-T-1 a\n- AC-T-2 b\n- AC-T-3 new requirement\n")
        self.assertDrift("criterion AC-T-3 is in docs/spec.md but not in")

    def test_a_criterion_in_the_milestone_file_but_no_longer_in_the_specification(self):
        self.repo.write("docs/spec.md", "# Spec\n\n## 2. Acceptance\n\n- AC-T-1 a\n")
        self.assertDrift("criterion AC-T-2 is in")

    def test_a_missing_test_target_and_a_dead_glob(self):
        (self.repo.root / "tests/test_thing.py").unlink()
        (self.repo.root / "src/thing.py").unlink()
        self.assertDrift("check target tests/test_thing.py does not exist")
        self.assertDrift("paths glob 'src/*.py' matches no file")

    def test_a_planned_target_that_now_exists_must_be_promoted(self):
        toml = BASE.replace('targets = ["tests/test_thing.py"]', 'targets = []\nplanned = ["tests/test_new_*.py"]')
        self.repo.write(f"{MS_DIR}/M02.toml", toml)
        self.assertEqual(self.drift(), [])
        self.repo.write("tests/test_new_feature.py", "")
        self.assertDrift("planned target tests/test_new_*.py now exists (tests/test_new_feature.py)")

    def test_a_test_file_of_the_milestone_that_no_criterion_uses_is_drift(self):
        self.repo.write(f"{MS_DIR}/M02.toml", 'test_globs = ["tests/test_*.py"]\n' + BASE)
        self.assertEqual(self.drift(), [])
        self.repo.write("tests/test_orphan.py", "")
        self.assertDrift("test file tests/test_orphan.py matches test_globs but is not a target of any criterion")

    def test_a_pass_with_verification_still_planned_is_incomplete_not_a_pass(self):
        toml = BASE.replace('targets = ["tests/test_thing.py"]', 'targets = ["tests/test_thing.py"]\nplanned = ["tests/test_browser_*.py"]')
        self.repo.write(f"{MS_DIR}/M02.toml", toml)
        self.repo.passed("AC-T-1")
        st = results.states(self.repo.root, self.repo.ms())[0]
        self.assertEqual((st.effective, st.recorded, st.passing), (results.INCOMPLETE, "PASS", False))

    def test_a_missing_section_anchor_and_a_missing_source(self):
        self.repo.write("docs/spec.md", "# Spec\n\n## 3. Renamed\n\nAC-T-1 AC-T-2\n")
        self.assertDrift("no section anchor #2-acceptance")
        (self.repo.root / "docs/spec.md").unlink()
        self.assertDrift("source docs/spec.md does not exist")

    def test_a_record_that_never_mentions_the_milestone_is_out_of_step(self):
        self.repo.write("docs/record.md", "# Record\n\nabout M20 and M21 only\n")
        self.assertDrift("implementation_record docs/record.md never mentions")
        self.assertDrift("implementation_record docs/record.md does not link to milestones/STATUS.md#M2")
        (self.repo.root / "docs/design.md").unlink()
        self.assertDrift("design_doc docs/design.md does not exist")

    def test_a_hand_edited_result_is_detected(self):
        self.repo.passed("AC-T-1", "FAIL")
        self.assertEqual(self.drift(), [])
        path = model.results_file(self.repo.root, "M2")
        data = json.loads(path.read_text())
        data["criteria"]["AC-T-1"]["status"] = "PASS"
        path.write_text(json.dumps(data))
        self.assertDrift("result AC-T-1 was edited by hand")

    def test_a_result_for_a_criterion_that_no_longer_exists(self):
        self.repo.passed("AC-T-1")
        self.repo.write(f"{MS_DIR}/M02.toml", BASE.replace('id = "AC-T-1"', 'id = "AC-T-9"'))
        self.assertDrift("holds a result for AC-T-1, which is not a criterion")

    def test_depends_on_must_equal_the_roadmap_graph(self):
        self.repo.write(sync.ROADMAP_GRAPH_DOC, "```mermaid\nflowchart LR\n  M1[One] --> M2[Two]\n  M5[Five] --> M2\n```\n")
        self.assertDrift("depends_on [] differs from the dependency graph")
        self.repo.write(f"{MS_DIR}/M02.toml", BASE.replace("depends_on = []", 'depends_on = ["M5"]'))
        self.repo.write(f"{MS_DIR}/M05.toml", BASE.replace('id = "M2"', 'id = "M5"'))
        self.assertEqual(self.drift(), [])

    def test_the_capability_register_must_point_at_existing_files(self):
        self.assertEqual(sync.capability_drift(self.repo.root), [])           # absent register: tolerated
        self.repo.write("docs/product/capability-register.md",
                        "| Capability | Route | Code |\n|---|---|---|\n| thing | `GET /api/thing` | `src/thing.py`, `src/gone.py` |\n")
        self.assertEqual(sync.capability_drift(self.repo.root),
                         ["capability register docs/product/capability-register.md:3: `src/gone.py` does not exist"])

    def test_the_generated_status_must_match(self):
        full = sync.full_drift(self.repo.root, ["M2"], all_milestones=False)
        self.assertTrue(any("STATUS.md does not exist" in ln for ln in full["global"]))
        render.write(self.repo.root)
        self.assertEqual(sync.full_drift(self.repo.root, ["M2"], all_milestones=False), {})
        self.repo.passed("AC-T-1")                                             # a new result: STATUS is now behind
        full = sync.full_drift(self.repo.root, ["M2"], all_milestones=False)
        self.assertTrue(any("STATUS.md is not what" in ln for ln in full["global"]))

    def test_heading_anchors_follow_the_github_rule(self):
        self.assertEqual(sync.slug("10. WP-C12 — M12: Digital shop floor and communication"),
                         "10-wp-c12--m12-digital-shop-floor-and-communication")
        self.assertEqual(sync.slug("2.1 Current development status (reconciled 2026-12-15)"),
                         "21-current-development-status-reconciled-2026-12-15")
        self.assertEqual(sync.anchors("# A\n## B b\n## B b\n```\n# not a heading\n```\n<a id=\"M12\"></a>\n"),
                         {"a", "b-b", "b-b-1", "M12"})


class TestRender(Case):
    def test_render_is_deterministic_and_carries_the_disclaimer(self):
        self.repo.passed("AC-T-1")
        a = render.render(self.repo.root)
        b = render.render(self.repo.root)
        self.assertEqual(a, b)
        self.assertIn(verdict.DISCLAIMER, a)
        self.assertIn('<a id="M2"></a><a id="m2"></a>', a)
        self.assertIn("| AC-T-1 | Core | engineering | blocking | **PASS** |", a)
        self.assertIn("**HARDEN**", a)
        self.assertIn("OD-99: Nothing is deleted automatically.", a)

    def test_render_follows_the_tree(self):
        self.repo.passed("AC-T-1")
        a = render.render(self.repo.root)
        self.repo.write("src/thing.py", "x = 5\n")
        b = render.render(self.repo.root)
        self.assertNotEqual(a, b)
        self.assertIn("| AC-T-1 | Core | engineering | blocking | **STALE** | PASS (run) |", b)


class TestRunAndRecord(Case):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"PE_AUDIT_EVIDENCE_DIR": str(self.repo.evidence)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_doc_check_runs_end_to_end_and_writes_evidence_and_a_sealed_result(self):
        ms = self.repo.ms()
        status = execute.run_criterion(self.repo.root, ms, ms.criterion("AC-T-2"), out=lambda *_: None)
        self.assertEqual(status, "PASS")
        entry = results.load(self.repo.root, "M2")["criteria"]["AC-T-2"]
        self.assertEqual((entry["status"], entry["source"]), ("PASS", "run"))
        self.assertEqual(entry["seal"], sync.seal(entry))
        self.assertTrue(all(results.evidence_path(e).is_file() for e in entry["evidence"]))
        self.assertTrue(any(e.endswith(".meta") for e in entry["evidence"]))
        st = [s for s in results.states(self.repo.root, self.repo.ms()) if s.criterion.id == "AC-T-2"][0]
        self.assertTrue(st.passing)

    def test_a_doc_check_fails_when_the_text_is_absent(self):
        self.repo.write("docs/design.md", "# Design of M2\n")       # "design" (lower case) is gone
        ms = self.repo.ms()
        self.assertEqual(execute.run_criterion(self.repo.root, ms, ms.criterion("AC-T-2"), out=lambda *_: None), "FAIL")

    def test_a_check_without_a_target_is_not_run_and_writes_no_result(self):
        (self.repo.root / "tests/test_thing.py").unlink()
        ms = self.repo.ms()
        self.assertEqual(execute.run_criterion(self.repo.root, ms, ms.criterion("AC-T-1"), out=lambda *_: None), "")
        self.assertEqual(results.load(self.repo.root, "M2")["criteria"], {})

    def test_an_evidence_criterion_cannot_be_executed(self):
        ms = self.repo.ms()
        self.assertEqual(execute.run_criterion(self.repo.root, ms, ms.criterion("OD-99"), out=lambda *_: None), "")

    def test_record_requires_an_existing_evidence_file(self):
        ms = self.repo.ms()
        crit = ms.criterion("AC-T-1")
        with self.assertRaises(ValueError):
            execute.record(self.repo.root, ms, crit, "PASS", [], "", None)
        with self.assertRaises(ValueError):
            execute.record(self.repo.root, ms, crit, "PASS", [str(self.repo.evidence / "absent.log")], "", None)
        with self.assertRaises(ValueError):
            execute.record(self.repo.root, ms, crit, "PASS WITH LIMITATIONS", [str(self.repo.root / "docs/spec.md")], "", None)
        ev = self.repo.evidence / "volume.log"
        ev.write_text("36000 accounts\n")
        execute.record(self.repo.root, ms, crit, "PASS", [str(ev)], "", {"collected": 1, "passed": 1, "failed": 0, "skipped": 0})
        entry = results.load(self.repo.root, "M2")["criteria"]["AC-T-1"]
        self.assertEqual((entry["status"], entry["source"]), ("PASS", "record"))
        self.assertTrue(results.states(self.repo.root, self.repo.ms())[0].passing)

    def test_the_lock_comes_from_the_environment(self):
        with mock.patch.dict(os.environ, {"PE_TEST_LOCK": "/somewhere/x.lock"}):
            self.assertEqual(execute.lock_path(), "/somewhere/x.lock")


class TestLock(Case):
    def test_every_test_runs_on_its_own_lock_file(self):
        self.assertEqual(execute.lock_path(), str(self.repo.root / "test.lock"))
        self.assertNotIn(os.path.realpath(execute.lock_path()),
                         {os.path.realpath(execute.DEFAULT_LOCK), os.path.realpath(execute._SESSION_LOCK)})

    def test_a_self_test_that_reaches_for_the_host_lock_is_refused_not_blocked(self):
        for host in (execute.DEFAULT_LOCK, execute._SESSION_LOCK):
            with mock.patch.dict(os.environ, {"PE_TEST_LOCK": host}):
                with self.assertRaises(execute.LockError):
                    execute.acquire_lock(out=lambda *_: None)
        with mock.patch.dict(os.environ):
            os.environ.pop("PE_TEST_LOCK")            # unset: the host default
            with self.assertRaises(execute.LockError):
                execute.acquire_lock(out=lambda *_: None)

    def test_the_lock_is_taken_once_and_nested_use_does_not_lock_again(self):
        import fcntl
        release = execute.acquire_lock(out=lambda *_: None)
        try:
            self.assertEqual(os.environ[execute.HELD_ENV], os.path.realpath(execute.lock_path()))
            with open(execute.lock_path()) as other:                     # somebody else cannot take it now
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            inner = execute.acquire_lock(out=lambda *_: None)             # a nested pe-audit: no second lock, no wait
            inner()
            self.assertIn(execute.HELD_ENV, os.environ)                   # the outer one still holds it
        finally:
            release()
        self.assertNotIn(execute.HELD_ENV, os.environ)
        with open(execute.lock_path()) as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_running_under_an_outer_flock_on_the_same_file_is_refused(self):
        import subprocess
        import sys
        lock = execute.lock_path()
        Path(lock).touch()
        code = ("import sys; from PE.dev.audit import execute\n"
                "try:\n    execute.acquire_lock(out=lambda *_: None)\nexcept execute.LockError as e:\n"
                "    print('REFUSED', e); sys.exit(7)\nsys.exit(0)")
        proc = subprocess.run(["flock", lock, sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 7, proc.stdout + proc.stderr)
        self.assertIn("do not wrap pe-audit in flock", proc.stdout)

    def test_a_check_that_needs_the_lock_uses_the_tests_own_file(self):
        self.repo.write("ui/package.json", "{}")
        toml = BASE.replace('type = "pytest"\nprofile = "plain"\ntargets = ["tests/test_thing.py"]',
                            'type = "vitest"\napp = "ui"\ntargets = ["tests/test_thing.py"]')
        self.repo.write(f"{MS_DIR}/M02.toml", toml)
        ms = self.repo.ms()
        with mock.patch.dict(os.environ, {"PE_AUDIT_EVIDENCE_DIR": str(self.repo.evidence)}):
            self.assertEqual(execute.run_criterion(self.repo.root, ms, ms.criterion("AC-T-1"), out=lambda *_: None), "")
        self.assertTrue((self.repo.root / "test.lock").exists())
        self.assertNotIn(execute.HELD_ENV, os.environ)


MULTI = '''
[[criteria]]
id = "AC-T-3"
statement = "Backend and screen both say so."
source = "spec §2"
class = "engineering"
gate = "blocking"
paths = ["src/*.py"]

[[criteria.checks]]
id = "design"
type = "doc"
path = "docs/design.md"
must_contain = ["design"]
threshold = "stated in the design"

[[criteria.checks]]
id = "screen"
type = "doc"
path = "docs/screen.md"
must_contain = ["button"]
paths = ["ui/*.tsx"]
threshold = "the screen has the button"
'''


class TestMultipleChecks(Case):
    def setUp(self):
        super().setUp()
        self.repo.write("docs/spec.md", "# Spec\n\n## 2. Acceptance\n\n- AC-T-1 a\n- AC-T-2 b\n- AC-T-3 c\n")
        self.repo.write("docs/screen.md", "# Screen\n\nthe button\n")
        self.repo.write("ui/Thing.tsx", "export const a = 1\n")
        self.repo.write(f"{MS_DIR}/M02.toml", BASE + MULTI)
        patcher = mock.patch.dict(os.environ, {"PE_AUDIT_EVIDENCE_DIR": str(self.repo.evidence)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run3(self) -> str:
        ms = self.repo.ms()
        return execute.run_criterion(self.repo.root, ms, ms.criterion("AC-T-3"), out=lambda *_: None)

    def state(self) -> results.State:
        return [s for s in results.states(self.repo.root, self.repo.ms()) if s.criterion.id == "AC-T-3"][0]

    def test_both_forms_load_and_the_single_form_is_unchanged(self):
        ms = self.repo.ms()
        self.assertEqual(ms.errors, [])
        self.assertEqual(sync.static_drift(self.repo.root, ["M2"]), {})
        self.assertEqual([c["id"] for c in ms.criterion("AC-T-3").checks], ["design", "screen"])
        self.assertEqual(len(ms.criterion("AC-T-1").checks), 1)
        self.assertEqual(ms.criterion("AC-T-1").check["profile"], "plain")

    def test_every_check_passing_is_a_pass_with_evidence_per_check(self):
        self.assertEqual(self.run3(), "PASS")
        entry = results.load(self.repo.root, "M2")["criteria"]["AC-T-3"]
        self.assertEqual([(c["id"], c["status"]) for c in entry["checks"]], [("design", "PASS"), ("screen", "PASS")])
        self.assertEqual(len([e for e in entry["evidence"] if e.endswith(".log")]), 2)
        self.assertTrue(all(c["evidence"] for c in entry["checks"]))
        self.assertTrue(self.state().passing)

    def test_one_failing_check_of_two_makes_the_criterion_fail(self):
        self.repo.write("docs/screen.md", "# Screen\n\nnothing here\n")
        self.assertEqual(self.run3(), "FAIL")
        entry = results.load(self.repo.root, "M2")["criteria"]["AC-T-3"]
        self.assertEqual([(c["id"], c["status"]) for c in entry["checks"]], [("design", "PASS"), ("screen", "FAIL")])
        self.assertIn("[screen] FAIL", entry["limitations"])
        st = self.state()
        self.assertEqual((st.effective, st.passing), ("FAIL", False))

    def test_a_check_that_cannot_run_keeps_the_criterion_from_passing(self):
        toml = (BASE + MULTI).replace('id = "screen"\ntype = "doc"\npath = "docs/screen.md"\nmust_contain = ["button"]',
                                      'id = "screen"\ntype = "vitest"\napp = "ui"\ntargets = ["ui/Thing.tsx"]')
        self.repo.write(f"{MS_DIR}/M02.toml", toml)       # ui/ has no node_modules: that check is NOT RUN
        self.assertEqual(self.run3(), "NOT RUN")
        self.assertFalse(self.state().passing)

    def test_a_change_under_one_checks_own_paths_makes_the_criterion_stale(self):
        self.assertEqual(self.run3(), "PASS")
        self.repo.write("ui/Thing.tsx", "export const a = 2\n")
        st = self.state()
        self.assertEqual((st.effective, st.recorded, st.passing), (results.STALE, "PASS", False))

    def test_recorded_evidence_cannot_be_mixed_with_executable_checks(self):
        self.repo.write(f"{MS_DIR}/M02.toml", (BASE + MULTI).replace('id = "screen"\ntype = "doc"', 'id = "screen"\ntype = "evidence"'))
        self.assertTrue(any("cannot be combined" in e for e in self.repo.ms().errors))

    def test_the_worst_status_wins_and_a_component_run_is_never_browser_evidence(self):
        self.assertEqual(execute.worst(["PASS", "PASS WITH LIMITATIONS"]), "PASS WITH LIMITATIONS")
        self.assertEqual(execute.worst(["PASS", "NOT RUN", "PASS"]), "NOT RUN")
        self.assertEqual(execute.worst(["NOT RUN", "FAIL"]), "FAIL")
        self.assertIn("COMPONENT", execute.EVIDENCE_CLASS["vitest"])
        self.assertIn("never browser", execute.EVIDENCE_CLASS["vitest"])
        self.assertIn("BROWSER", execute.EVIDENCE_CLASS["browser"])

    def test_playwright_counts_treat_flaky_as_failed(self):
        p = self.repo.root / "pw.json"
        p.write_text(json.dumps({"stats": {"expected": 5, "unexpected": 1, "flaky": 1, "skipped": 2}}))
        self.assertEqual(execute.playwright_counts(p, 0), {"collected": 9, "passed": 5, "failed": 2, "skipped": 2})

    def test_a_browser_profile_run_never_writes_keys_into_the_checkout(self):
        script = (Path(execute.__file__).parent / "browser.sh").read_text()
        self.assertIn("E2E_JWT_KEY_DIR", script)
        self.assertIn("unset PE_ALLOW_DEV_KEYGEN", script)
        self.assertNotIn("PE_ALLOW_DEV_KEYGEN=1", script)


if __name__ == "__main__":
    unittest.main()
