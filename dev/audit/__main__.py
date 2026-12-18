"""python -m PE.dev.audit — see dev/audit/pe-audit and docs/insar-city-digital-twin/milestones/README.md."""
from __future__ import annotations

import argparse
import json
import sys

if sys.version_info < (3, 11):  # tomllib
    sys.exit("PE.dev.audit needs Python >= 3.11 (tomllib): use dev/audit/pe-audit, which selects a project interpreter")

from . import execute, model, render, results, sync, verdict  # noqa: E402

REPO = model.REPO


def _load(mid: str) -> model.Milestone:
    try:
        return model.load(REPO, mid)
    except model.DefinitionError as exc:
        sys.exit(f"pe-audit: {exc}")


def _targets(args) -> list[str]:
    if getattr(args, "all", False) or not args.milestone:
        return model.all_milestone_ids(REPO)
    return [model.milestone_id(args.milestone)]


def cmd_status(args) -> int:
    ms = _load(args.milestone)
    sts = results.states(REPO, ms)
    drift = sync.static_drift(REPO, [ms.id]).get(ms.id, [])
    v = verdict.decide(ms, sts, drift)
    if args.json:
        print(json.dumps({"milestone": ms.id, "decision": v.decision, "drift": drift, "criteria": [
            {"id": s.criterion.id, "class": s.criterion.cls, "gate": s.criterion.gate, "state": s.effective,
             "recorded": s.recorded, "current": s.current, "reason": s.reason, "missing_evidence": s.missing_evidence}
            for s in sts]}, indent=2))
        return 0
    print(f"{ms.id} — {ms.title}   [planning: {ms.planning}; depends on: {', '.join(ms.depends_on) or '—'}]")
    if not sts:
        print(f"  no acceptance criteria specified yet — to be specified in: {ms.criteria_spec}")
    w = max([len(s.criterion.id) for s in sts] + [9])
    print(f"  {'criterion':<{w}}  {'class':<14} {'gate':<13} {'state now':<22} {'recorded':<22} {'date':<10}  note")
    for s in sts:
        c, r = s.criterion, s.result or {}
        note = s.reason or (r.get("limitations", "") if s.effective != "PASS" else "")
        if s.missing_evidence:
            note = "[EVIDENCE NOT ON DISK] " + note
        cnt = r.get("counts")
        if cnt and s.current:
            note = f"{cnt['collected']}c/{cnt['passed']}p/{cnt['failed']}f/{cnt['skipped']}s " + note
        print(f"  {c.id:<{w}}  {c.cls:<14} {c.gate:<13} {s.effective:<22} {s.recorded or '—':<22} "
              f"{str(r.get('date', ''))[:10]:<10}  {note[:110]}")
    if drift:
        print(f"  static drift: {len(drift)} item(s) — `pe-audit sync {ms.id}` lists them")
    print(f"VERDICT (static; `pe-audit gate {ms.id}` runs the full drift check): {verdict.summary_line(v)}")
    print(verdict.DISCLAIMER)
    return 0


def cmd_sync(args) -> int:
    mids = _targets(args)
    return sync.main_report(sync.full_drift(REPO, mids, all_milestones=len(mids) > 1 or args.all))


def _gate(ms: model.Milestone) -> verdict.Verdict:
    drift = sync.full_drift(REPO, [ms.id], all_milestones=False)
    lines = drift.get(ms.id, []) + drift.get("global", [])
    return verdict.decide(ms, results.states(REPO, ms), lines)


def print_gate(ms: model.Milestone, v: verdict.Verdict) -> None:
    print(f"GATE {ms.id} — {ms.title}")
    print(f"DECISION: {verdict.summary_line(v)}")
    deps = []
    for dep in ms.depends_on:
        try:
            dm = model.load(REPO, dep)
            dv = verdict.decide(dm, results.states(REPO, dm), sync.static_drift(REPO, [dep]).get(dep, []))
            deps.append(f"{dep} {dv.decision} ({dv.passing}/{dv.blocking_total})")
        except model.DefinitionError:
            deps.append(f"{dep} (no milestone file)")
    if deps:
        print(f"Depends on (shown, not enforced): {', '.join(deps)}")
    if v.decision == verdict.BLOCKED:
        print("BLOCKED — engineering cannot proceed without:")
        for b in v.blockers:
            print(f"  - {b}")
    if v.drift:
        print(f"Drift to fix first ({len(v.drift)}) — `dev/audit/pe-audit sync {ms.id}`:")
        for d in v.drift:
            print(f"  - {d}")
    if v.harden:
        print(f"Engineering criteria to harden ({len(v.harden)}), in priority order:")
        for i, s in enumerate(v.harden, 1):
            c = s.criterion
            print(f"  {i}. {c.id} [{s.effective}{' ← recorded ' + s.recorded if s.recorded and s.recorded != s.effective else ''}] {c.statement}")
            print(f"       source: {c.source}; threshold: {c.thresholds()}")
            if s.reason:
                print(f"       why: {s.reason}")
            print(f"       reproduce: {verdict.reproduce(ms.id, c)}")
    if v.gated:
        print(f"Remaining, not part of the engineering threshold ({len(v.gated)}) — stays gated:")
        for s in v.gated:
            c = s.criterion
            who = {"owner_decision": "Project Owner", "real_data": "real-data evidence", "external": "external (infrastructure / regulatory / partner)",
                   "engineering": "engineering (non-blocking)"}[c.cls]
            print(f"  - {c.id} [{s.effective}] {c.gate}, for: {who}{' (' + c.owner_decision + ')' if c.owner_decision else ''} — {c.statement}")
            if c.safe_default:
                print(f"       safe default in force: {c.safe_default}")
    if v.decision == verdict.PROCEED:
        nxt = f"M{ms.number + 1}"
        print(f"PROCEED: the engineering threshold of {ms.id} is met on the current tree. Record the dated entry in the "
              f"engineering acceptance register, then start {nxt} from its milestone file (`dev/audit/pe-audit status {nxt}`).")
    elif v.decision == verdict.HARDEN:
        print(f"HARDEN: fix the items above, then `dev/audit/pe-audit run {ms.id}` and `dev/audit/pe-audit gate {ms.id}` again.")
    print(verdict.DISCLAIMER)


def cmd_gate(args) -> int:
    ms = _load(args.milestone)
    v = _gate(ms)
    print_gate(ms, v)
    return v.exit_code


def cmd_run(args) -> int:
    ms = _load(args.milestone)
    sts = results.states(REPO, ms)
    if args.criterion:
        unknown = [c for c in args.criterion if not ms.criterion(c)]
        if unknown:
            sys.exit(f"pe-audit: not a criterion of {ms.id}: {', '.join(unknown)}")
        chosen = [s for s in sts if s.criterion.id in args.criterion]
    elif args.all:
        chosen = sts
    else:
        no_current = (results.STALE, results.HISTORICAL, results.EVIDENCE_MISSING)
        if args.only_stale:
            chosen = [s for s in sts if not s.passing and (s.result is None or s.effective in no_current)]
        elif args.failed:
            chosen = [s for s in sts if s.current and s.effective == "FAIL"]
        else:
            chosen = [s for s in sts if not s.passing]
    runnable = [s for s in chosen if s.criterion.executable]
    print(f"run {ms.id}: {len(runnable)} check(s) to execute ({len(chosen) - len(runnable)} selected criteria are "
          f"verified by recorded evidence / not yet specified); lock {execute.lock_path()}")
    try:
        for s in runnable:
            execute.run_criterion(REPO, ms, s.criterion)
    except execute.LockError as exc:
        sys.exit(f"pe-audit: {exc}")
    render.write(REPO)
    ms = _load(args.milestone)
    v = _gate(ms)
    print()
    print_gate(ms, v)
    return v.exit_code


def cmd_record(args) -> int:
    ms = _load(args.milestone)
    crit = ms.criterion(args.criterion)
    if not crit:
        sys.exit(f"pe-audit: not a criterion of {ms.id}: {args.criterion}")
    counts = None
    if args.counts:
        try:
            c, p, f, s = (int(x) for x in args.counts.split("/"))
        except ValueError:
            sys.exit("pe-audit: --counts is collected/passed/failed/skipped, e.g. 40/40/0/0")
        counts = {"collected": c, "passed": p, "failed": f, "skipped": s}
    try:
        execute.record(REPO, ms, crit, args.status, args.evidence, args.limitations or "", counts)
    except ValueError as exc:
        sys.exit(f"pe-audit: {exc}")
    render.write(REPO)
    print(f"recorded {ms.id} {crit.id}: {args.status} (evidence: {', '.join(args.evidence)}); STATUS.md rendered")
    return 0


def cmd_render(_args) -> int:
    path = render.write(REPO)
    print(f"rendered {path.relative_to(REPO)}")
    return 0


def cmd_import_history(args) -> int:
    for mid in _targets(args):
        written, kept = execute.import_history(REPO, _load(mid))
        if written or kept:
            print(f"{mid}: {written} historical result(s) written, {kept} newer result(s) kept")
    render.write(REPO)
    return 0


def cmd_list(_args) -> int:
    for mid in model.all_milestone_ids(REPO):
        ms = _load(mid)
        print(f"{ms.id:<4} {ms.planning:<9} {len(ms.criteria):>3} criteria  {ms.title}")
    return 0


def cmd_selftest(_args) -> int:
    import os
    import unittest

    # The tool's tests work in throwaway directories and never take the host's shared lock (each test points
    # PE_TEST_LOCK at a file of its own; reaching for the host lock raises). Never wrap this command in flock.
    os.environ["PE_AUDIT_SELFTEST"] = "1"

    suite = unittest.defaultTestLoader.loadTestsFromName(__package__ + ".tests.test_audit")
    return 0 if unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful() else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pe-audit", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status", help="recorded results of a milestone against the current tree (read-only, runs nothing)")
    p.add_argument("milestone"); p.add_argument("--json", action="store_true"); p.set_defaults(fn=cmd_status)
    p = sub.add_parser("sync", help="drift check: design files ⇄ milestone files ⇄ results ⇄ code (exit 1 on drift)")
    p.add_argument("milestone", nargs="?"); p.add_argument("--all", action="store_true"); p.set_defaults(fn=cmd_sync)
    p = sub.add_parser("run", help="execute checks under the shared lock, keep evidence, update results, print the gate")
    p.add_argument("milestone"); p.add_argument("--criterion", action="append")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--only-stale", action="store_true", help="only criteria without a current result (stale / historical / not run)")
    g.add_argument("--failed", action="store_true", help="only criteria whose current result is FAIL")
    g.add_argument("--all", action="store_true", help="every executable criterion, passing ones too")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("gate", help="PROCEED (exit 0) / HARDEN (1) / BLOCKED (2) — the engineering threshold")
    p.add_argument("milestone"); p.set_defaults(fn=cmd_gate)
    p = sub.add_parser("render", help="generate milestones/STATUS.md"); p.set_defaults(fn=cmd_render)
    p = sub.add_parser("record", help="record a result produced outside `run` — an evidence file is required")
    p.add_argument("milestone"); p.add_argument("--criterion", required=True)
    p.add_argument("--status", required=True, choices=model.STATUSES)
    p.add_argument("--evidence", action="append", required=True); p.add_argument("--limitations")
    p.add_argument("--counts", help="collected/passed/failed/skipped"); p.set_defaults(fn=cmd_record)
    p = sub.add_parser("import-history", help="transcribe [criteria.historical] blocks as historical-record results (never current)")
    p.add_argument("milestone", nargs="?"); p.add_argument("--all", action="store_true"); p.set_defaults(fn=cmd_import_history)
    p = sub.add_parser("list", help="the milestone files"); p.set_defaults(fn=cmd_list)
    p = sub.add_parser("selftest", help="the tool's own tests (dev/audit/tests; throwaway directories only)"); p.set_defaults(fn=cmd_selftest)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
