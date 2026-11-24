"""Owner approvals (dev/m3qa/owner-decisions.json, or $PE_M3_OWNER_DECISIONS). The validator only READS them.

  * a PASS_WITH_LIMITATIONS check names the approval it needs (`approval_id`); listed and APPROVED → it stays
    PASS_WITH_LIMITATIONS with the approval reference; otherwise it becomes NOT_VERIFIED ("awaiting owner
    approval") — an unapproved limitation is never presented as accepted;
  * threshold decisions carry a `value`; a check without an approved threshold reports NOT_VERIFIED.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

DEFAULT = Path(__file__).resolve().parent / "owner-decisions.json"


class Approvals:
    def __init__(self, doc: dict, path: str = ""):
        self.path = path
        self.doc = doc
        self.by_id = {a["id"]: a for a in doc.get("approvals", []) if a.get("decision") == "APPROVED" and a.get("id")
                      and a.get("approved_by") and a.get("date")}

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Approvals":
        p = Path(path or os.environ.get("PE_M3_OWNER_DECISIONS") or DEFAULT)
        return cls(json.loads(p.read_text()), str(p)) if p.is_file() else cls({"approvals": []}, f"{p} (absent)")

    def get(self, approval_id: str) -> Optional[dict]:
        return self.by_id.get(approval_id)

    def threshold(self, approval_id: str):
        a = self.get(approval_id)
        return None if a is None else a.get("value")

    def ref(self, approval_id: str) -> Optional[str]:
        a = self.get(approval_id)
        return None if a is None else f"{a['id']} — {a['approved_by']}, {a['date']}, {a.get('reference', '')}".strip(", ")
