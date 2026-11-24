"""Structured acceptance results: one Check per requirement, deterministic JSON."""
from __future__ import annotations

import json
import math
import threading
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

_LOCK = threading.Lock()
STATUSES = ("PASS", "PASS_WITH_LIMITATIONS", "FAIL", "NOT_VERIFIED", "BLOCKED", "INFORMATIONAL")


@dataclass
class Check:
    id: str                      # stable, e.g. "dem.nodata.nakuru.processing_extent"
    requirement: str
    threshold: Any
    authority: str               # APPROVED / PRODUCT / PROPOSED / INFORMATIONAL (+ reference)
    measured: Any
    status: str
    dataset: str
    scope: str                   # geographic / file scope
    method: str
    evidence: str = ""
    note: str = ""
    approval_id: str = ""        # the owner approval a PASS_WITH_LIMITATIONS needs (see approvals.py)
    approval_ref: str = ""       # set when that approval exists

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"unknown status {self.status!r}")


def _clean(v):
    """JSON-safe, deterministic: floats rounded to 10 significant digits, NaN/inf as strings."""
    if isinstance(v, float):
        if not math.isfinite(v):
            return str(v)
        return float(f"{v:.10g}")
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    return v


@dataclass
class Report:
    checks: List[Check] = field(default_factory=list)
    sections: Dict[str, Any] = field(default_factory=dict)      # measurements per dataset / county
    errors: List[Dict[str, str]] = field(default_factory=list)   # phases that could not run

    def add(self, **kw) -> Check:
        c = Check(**kw)
        with _LOCK:                     # phases run concurrently; the order of checks is irrelevant (output is sorted by id)
            if any(x.id == c.id for x in self.checks):
                raise ValueError(f"duplicate check id {c.id}")
            self.checks.append(c)
        return c

    def apply_approvals(self, approvals) -> None:
        """PASS_WITH_LIMITATIONS stands only with an explicit owner approval; otherwise NOT_VERIFIED."""
        for c in self.checks:
            if c.status != "PASS_WITH_LIMITATIONS":
                continue
            ref = approvals.ref(c.approval_id) if c.approval_id else None
            if ref:
                c.approval_ref = ref
            else:
                c.status = "NOT_VERIFIED"
                c.note = (f"AWAITING OWNER APPROVAL '{c.approval_id}': the technical check passes with a documented limitation "
                          "that has not been approved. " if c.approval_id else
                          "Limitation without an approval route: not accepted. ") + c.note

    def error(self, phase: str, exc: BaseException) -> None:
        self.errors.append({"phase": phase, "error": f"{type(exc).__name__}: {exc}"})

    def status_of(self, prefix: str) -> str:
        """Worst status of the checks under `prefix` (gate status of a dataset)."""
        sel = [c.status for c in self.checks if c.id == prefix or c.id.startswith(prefix + ".")]
        sel = [s for s in sel if s != "INFORMATIONAL"]
        if not sel:
            return "NOT_VERIFIED"
        for worst in ("BLOCKED", "FAIL", "NOT_VERIFIED", "PASS_WITH_LIMITATIONS"):
            if worst in sel:
                return worst
        return "PASS"

    def to_dict(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        counts = {s: sum(1 for c in self.checks if c.status == s) for s in STATUSES}
        return _clean({"meta": meta, "summary": counts,
                       "checks": [asdict(c) for c in sorted(self.checks, key=lambda c: c.id)],
                       "sections": self.sections, "errors": self.errors})

    def write(self, path, meta: Dict[str, Any]) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(meta), f, indent=2, sort_keys=True, ensure_ascii=False)
            f.write("\n")


def gate(ok: Optional[bool], *, limitations: bool = False) -> str:
    if ok is None:
        return "NOT_VERIFIED"
    if not ok:
        return "FAIL"
    return "PASS_WITH_LIMITATIONS" if limitations else "PASS"
