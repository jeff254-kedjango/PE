"""Recorded results (milestones/results/M<NN>.json) and the effective state of a criterion on the CURRENT tree.

A result is written by `run` (an execution), by `record` (an external run, with an evidence file) or by
`import-history` (a status transcribed from an older record: never current). Nothing else writes these files.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from . import model

SCHEMA = "pe-audit-result/1"
SOURCES = ("run", "record", "historical-record")

# effective states that are not recorded statuses
STALE = "STALE"
HISTORICAL = "HISTORICAL"
EVIDENCE_MISSING = "EVIDENCE MISSING"
INCOMPLETE = "INCOMPLETE"


def load(repo: Path, mid: str) -> dict:
    path = model.results_file(repo, mid)
    if not path.is_file():
        return {"schema": SCHEMA, "milestone": model.milestone_id(mid), "criteria": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("criteria", {})
    return data


def save(repo: Path, mid: str, data: dict) -> Path:
    path = model.results_file(repo, mid)
    path.parent.mkdir(parents=True, exist_ok=True)
    data["schema"] = SCHEMA
    data["milestone"] = model.milestone_id(mid)
    data["criteria"] = dict(sorted(data["criteria"].items()))
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return path


def evidence_path(text: str) -> Path:
    """An evidence reference is a path, optionally followed by `#anchor` (a section of a record document)."""
    return Path(os.path.expanduser(text.split("#", 1)[0]))


@dataclass
class State:
    """What a criterion's recorded result means now."""
    criterion: model.Criterion
    result: dict | None
    effective: str           # a status, or STALE / HISTORICAL / EVIDENCE MISSING
    recorded: str            # the recorded status ("" when none)
    current: bool            # the result was produced on exactly the present content
    missing_evidence: list[str]
    reason: str = ""

    @property
    def passing(self) -> bool:
        return self.current and self.effective in model.PASSING


def evaluate(repo: Path, crit: model.Criterion, result: dict | None) -> State:
    if not result:
        return State(crit, None, crit.initial_status(), "", False, [], "no result recorded")
    recorded = result.get("status", "")
    missing = [e for e in result.get("evidence", []) if not (repo / evidence_path(e)).exists()
               and not evidence_path(e).exists()]
    if result.get("source") == "historical-record":
        return State(crit, result, HISTORICAL, recorded, False, missing,
                     f"transcribed from {result.get('record', 'an older record')} ({result.get('date', '?')}); "
                     "not re-verified on this tree")
    digest, _ = model.content_hash(repo, crit)
    if result.get("paths_sha256") != digest:
        return State(crit, result, STALE, recorded, False, missing,
                     "the check definition or a file under the criterion's paths changed since the result")
    if missing or not result.get("evidence"):
        return State(crit, result, EVIDENCE_MISSING, recorded, False, missing,
                     "the evidence of the recorded result is not on disk: " + (", ".join(missing) or "none recorded"))
    if recorded in model.PASSING and crit.planned:
        return State(crit, result, INCOMPLETE, recorded, False, [],
                     "the wired part passes, but part of the verification is not in the tree yet: "
                     + ", ".join(crit.planned))
    return State(crit, result, recorded, recorded, True, [], "")


def states(repo: Path, ms: model.Milestone, data: dict | None = None) -> list[State]:
    data = data if data is not None else load(repo, ms.id)
    return [evaluate(repo, c, data["criteria"].get(c.id)) for c in ms.criteria]
