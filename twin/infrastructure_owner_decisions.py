"""Project-Owner decisions for M10 sensitive infrastructure (twin migration 0027) — 2026-12-15 engineering.

THE SIGNATURE IS THE DECISION. A C4 access grant, every C4 read (through the grant it rests on), the public
generalisation of C4 presence of a dataset and the activation of a restricted disclosure policy each require a row of
`twin_owner_decision` — and that row is insertable ONLY in a transaction in which PostgreSQL itself verified an RS256
assertion of the PROJECT OWNER's key (ops/db/assertions.py, profile `twin-owner-decision`: issuer `pe-project-owner`,
audience `pe-db:twin`, purpose `owner_decision`, presented by `twin_migrator`) whose extra claims are

    dkd   the decision kind                       (one of KINDS)
    dsh   SHA-256 hex of the EXACT document text stored
    okid  the id of the Owner key it is signed with (the claim names of commerce/core/owner_decisions.py)

The database recomputes the digest, checks the kind, requires that `okid` names the ONLY Owner key in force for the
audience (so the claimed kid is necessarily the signing key), parses the document and checks that what it authorises
has exactly the shape of its kind. A dependent row (grant, dataset, disclosure policy) must match the decision's
`authorises` EXACTLY, and is in force only while the decision's key is in force (`pe_auth.key_status`): revoking the
Owner key withdraws every decision signed under it.

What is NOT a decision: a non-empty `approval_reference` / `granted_by` text, a JSON file that declares itself
approved, a configuration flag, the migration credential on its own. NO Project-Owner key is registered in any
standing database; until the Owner registers one and signs a document, everything that depends on a decision is
default-deny. Nothing in this module or the repository signs a decision.
"""
from __future__ import annotations

import hashlib
import json
from typing import Optional

from sqlalchemy import text

from PE.ops.db import assertions as A
from PE.twin import infrastructure_contract as C

AUDIENCE = A.AUD_TWIN
ISSUER = A.ISSUER_PROJECT_OWNER
PURPOSE = A.PURPOSE_OWNER_DECISION
DOCUMENT_FORMAT = "pe-twin-owner-decision/1"
KINDS = {
    # who may read C4 of one family in one county, under which agreement (06 §3)
    "infrastructure_c4_access_grant": ("subject", "capability", "family", "county", "valid_until", "organisation",
                                       "agreement_reference"),
    # one dataset (source and version) may have its C4 presence published as 1 000 m cells, for these families / counties
    "infrastructure_c4_public_generalisation": ("source_id", "source_version", "families", "counties", "cell_size_m"),
    # the standing rule: C4 presence of a family in a county may be shown generalised (06 §4)
    "infrastructure_disclosure_policy_activation": ("policy", "family", "county", "cell_size_m"),
}
CAPABILITIES = ("institutional_read", "staff_break_glass")
POLICIES = ("c4_generalised_presence",)


class NotAuthorised(PermissionError):
    """No verified Owner decision authorises exactly this action (fail closed)."""


def digest(document_text: str) -> str:
    """The `dsh` claim: SHA-256 hex of the exact UTF-8 document text (what the database recomputes)."""
    return hashlib.sha256(document_text.encode("utf-8")).hexdigest()


def document(kind: str, authorises: dict, *, statement: str, decided_on: str) -> str:
    """The canonical text of a decision document (sorted keys, no whitespace variation). The Owner signs its digest."""
    check_authorises(kind, authorises)
    return json.dumps({"format": DOCUMENT_FORMAT, "kind": kind, "authorises": authorises, "statement": statement,
                       "decided_on": decided_on}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def check_authorises(kind: str, a) -> None:
    """The application-level mirror of the database's shape check (twin_owner_decision_scope_ok, 0027)."""
    keys = KINDS.get(kind)
    if keys is None:
        raise NotAuthorised(f"decision kind {kind!r} is not one of {sorted(KINDS)}")
    if not isinstance(a, dict) or set(a) != set(keys):
        raise NotAuthorised(f"a {kind} decision authorises exactly {list(keys)}")
    fams, counties = set(C.FAMILIES), set(C.COUNTIES)
    ok = {
        "infrastructure_c4_access_grant": lambda: a["capability"] in CAPABILITIES and a["family"] in fams
            and a["county"] in counties and isinstance(a["subject"], str) and 1 <= len(a["subject"]) <= 255
            and isinstance(a["organisation"], str) and len(a["organisation"].strip()) >= 2
            and isinstance(a["agreement_reference"], str) and len(a["agreement_reference"].strip()) >= 3
            and (a["valid_until"] is None or isinstance(a["valid_until"], str)),
        "infrastructure_c4_public_generalisation": lambda: isinstance(a["source_id"], str) and isinstance(a["source_version"], str)
            and isinstance(a["families"], list) and a["families"] and set(a["families"]) <= fams
            and isinstance(a["counties"], list) and a["counties"] and set(a["counties"]) <= counties
            and a["cell_size_m"] == C.GENERALISATION_CELL_M,
        "infrastructure_disclosure_policy_activation": lambda: a["policy"] in POLICIES and a["family"] in fams
            and a["county"] in counties and a["cell_size_m"] == C.GENERALISATION_CELL_M,
    }[kind]
    if not ok():
        raise NotAuthorised(f"the {kind} decision's scope is malformed")


def record(conn, *, kind: str, document_text: str, assertion: Optional[str],
           presenter: Optional[A.Presenter] = None) -> str:
    """Append one decision on `conn` — an open transaction of the MIGRATION credential (SET ROLE the owner). The Owner's
    assertion is presented first (refused → nothing is written); the database then checks it against the row.
    Returns the decision_uid."""
    if not assertion:
        raise NotAuthorised("an Owner decision is recorded only with the Project Owner's signed assertion")
    A.establish(conn, assertion, AUDIENCE, presenter)
    return str(conn.execute(text("INSERT INTO twin_owner_decision (decision_kind, document) VALUES (:k, :d) "
                                 "RETURNING decision_uid"), {"k": kind, "d": document_text}).scalar())


IN_FORCE_SQL = """
    SELECT d.decision_uid::text, d.decision_kind, d.authorises, d.owner_kid, public.twin_owner_kid_in_force(d.owner_kid)
      FROM twin_owner_decision d WHERE d.decision_uid = CAST(:u AS uuid)"""


def require_in_force(conn, decision_uid: Optional[str], kind: str, authorises: dict) -> dict:
    """Application-level check (a credential that can read twin_owner_decision: the registrar or the owner): the
    decision exists, is of `kind`, its key is in force, and it authorises EXACTLY `authorises`. Raises NotAuthorised."""
    if not decision_uid:
        raise NotAuthorised(f"no Owner decision is referenced ({kind})")
    row = conn.execute(text(IN_FORCE_SQL), {"u": str(decision_uid)}).first()
    if row is None:
        raise NotAuthorised(f"Owner decision {decision_uid} does not exist")
    if row[1] != kind:
        raise NotAuthorised(f"Owner decision {decision_uid} is a {row[1]} decision, not {kind}")
    if not row[4]:
        raise NotAuthorised(f"Owner decision {decision_uid} is not in force: its signing key {row[3]} is revoked, expired "
                            f"or not registered")
    if row[2] != authorises:
        raise NotAuthorised(f"Owner decision {decision_uid} does not authorise exactly this action")
    return {"decision_uid": row[0], "kind": row[1], "authorises": row[2], "owner_kid": row[3]}


def owner_keys(conn) -> list:
    """Read-only: the Project-Owner keys registered for the twin audience and whether each is in force."""
    return [dict(r) for r in conn.execute(text(
        "SELECT kid, in_force FROM pe_auth.key_status(:a) WHERE issuer = :i AND :p = ANY (purposes) ORDER BY kid"),
        {"a": AUDIENCE, "i": ISSUER, "p": PURPOSE}).mappings()]
