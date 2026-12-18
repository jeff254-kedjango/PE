"""The engineering gate — the DEVELOPMENT STANDARD of milestones/README.md, as a pure function.

PROCEED  every class=engineering, gate=blocking criterion is PASS (or PASS WITH LIMITATIONS, limitation recorded) on
         the CURRENT tree, `sync` is clean, and every other criterion that is not a current pass is either a
         non-blocking engineering criterion or of class real_data / owner_decision / external with a safe default.
BLOCKED  engineering cannot go on without something it cannot produce: a blocking criterion that is not an
         engineering criterion is unresolved, an engineering blocking criterion is recorded BLOCKED on the current
         tree, the milestone has no specified blocking engineering
         criterion, or its criteria are only PROPOSED (planning = "proposed": they require Owner approval).
HARDEN   anything else: engineering work or re-verification is outstanding.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import model, results

PROCEED, HARDEN, BLOCKED = "PROCEED", "HARDEN", "BLOCKED"
EXIT = {PROCEED: 0, HARDEN: 1, BLOCKED: 2}
DISCLAIMER = (
    "Engineering threshold is not Owner acceptance and is not real-world validation. Development-pathway (synthetic / "
    "fixture) evidence satisfies engineering criteria only; real-data, Owner-decision and external criteria stay "
    "open until their own evidence exists. Nothing here records an Owner decision."
)
# order in which outstanding engineering work is listed
_PRIORITY = {"FAIL": 0, "BLOCKED": 1, results.EVIDENCE_MISSING: 2, results.STALE: 3, results.INCOMPLETE: 4, "NOT VERIFIED": 4,
             results.HISTORICAL: 5, "NOT RUN": 6, model.NEEDS_OWNER: 7}


@dataclass
class Verdict:
    milestone: str
    decision: str
    harden: list[results.State] = field(default_factory=list)      # engineering blocking, not a current pass
    blockers: list[str] = field(default_factory=list)              # why BLOCKED
    gated: list[results.State] = field(default_factory=list)       # remaining, not engineering-blocking
    drift: list[str] = field(default_factory=list)
    passing: int = 0
    blocking_total: int = 0

    @property
    def exit_code(self) -> int:
        return EXIT[self.decision]


def reproduce(ms_id: str, crit: model.Criterion) -> str:
    kinds = {chk.get("type") for chk in crit.checks}
    if kinds == {"evidence"}:
        return (f"dev/audit/pe-audit record {ms_id} --criterion {crit.id} --status <STATUS> --evidence <file> "
                f"[--limitations …]   # after the external run / decision")
    if kinds == {"unspecified"}:
        return f"# no check is specified yet for {crit.id}: define it in the milestone file first"
    return f"dev/audit/pe-audit run {ms_id} --criterion {crit.id}"


def decide(ms: model.Milestone, states: list[results.State], drift: list[str]) -> Verdict:
    v = Verdict(milestone=ms.id, decision=HARDEN, drift=list(drift))
    blocking_eng = [s for s in states if s.criterion.cls == "engineering" and s.criterion.gate == "blocking"]
    v.blocking_total = len(blocking_eng)
    v.passing = sum(1 for s in blocking_eng if s.passing)
    v.harden = sorted((s for s in blocking_eng if not s.passing),
                      key=lambda s: (_PRIORITY.get(s.effective, 9), s.criterion.id))
    for s in states:
        if s in blocking_eng or s.passing:
            continue
        v.gated.append(s)
        c = s.criterion
        if c.cls != "engineering" and c.gate == "blocking":
            v.blockers.append(f"{c.id} ({c.cls}, blocking) is {s.effective}: {c.statement}")
    for s in v.harden:
        if s.current and s.effective == "BLOCKED":
            v.blockers.append(f"{s.criterion.id} is recorded BLOCKED on the current tree: "
                              f"{(s.result or {}).get('limitations') or s.criterion.statement}")
    if ms.planning == "proposed":
        v.blockers.append(f"the acceptance criteria of {ms.id} are PROPOSED and require Owner approval "
                          f"({ms.criteria_spec or 'see its sources'}); set planning = \"active\" only after that approval")
    elif not blocking_eng:
        where = ms.criteria_spec or "the milestone's sources"
        v.blockers.append(f"no blocking engineering criterion is specified for {ms.id} — specify them first ({where})")
    if v.blockers:
        v.decision = BLOCKED
    elif v.harden or v.drift:
        v.decision = HARDEN
    else:
        v.decision = PROCEED
    return v


def summary_line(v: Verdict) -> str:
    return f"{v.decision} — {v.passing}/{v.blocking_total} blocking engineering criteria pass on the current tree"
