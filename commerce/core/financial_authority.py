"""Who holds financial-write authority in a business (M10 / WP-C10) — by ROLE. A Staff member's authority is never a
role's: it is a delegation (services/financial_delegation.py).

What is ESTABLISHED (plan 15 §2.2, §8, §14.3; owner-decision register OD-30 note of 2026-12-04, OD-31 item 1) and
FIXED here — no document changes it:

  * the OWNER reads the business's financial records READ-ONLY: every financial write is ``denied`` for the Owner;
  * a MANAGER cannot rewrite financial history (no route updates or deletes; the database refuses both) and lends a
    bounded part of ITS OWN authority to Staff — never more than it holds, never onward;
  * STAFF hold no financial write by role or by duty profile: ``denied``. A Staff member acts only under a delegation;
  * ending a delegation is not a financial write: the Owner may revoke one, and so may a Manager who may grant one.
    Reading the shop's delegations follows the same rule.

What is NOT established: WHICH financial writes a Manager holds ("permitted finance", plan 15 F-09 — the detailed
allocation is the Project Owner's). Therefore the outcome in force is DENY: without an Owner-approved FINANCIAL
AUTHORITY no Manager can record a payment or grant a delegation, and so nobody can.

WHERE THE AUTHORITY COMES FROM (2026-12-15 correction). It used to be a JSON file named by
COMMERCE_FINANCIAL_AUTHORITY_FILE, accepted when it carried any non-empty ``approval_reference`` — a text, not proof
that the Owner decided anything — and held only in this process's memory: PostgreSQL admitted any Manager write
whatever the file said. Now there is ONE authoritative record, read by the application and the database alike:

  * the decision is a row of ``owner_decisions`` (models/owner_decisions.py), kind ``financial_authority``, recorded
    ONLY under a Project-Owner assertion that PostgreSQL itself verified (pe_auth; issuer ``pe-project-owner``,
    purpose ``owner_decision``, claims naming the decision's kind and SHA-256);
  * ``commerce_financial_authority_in_force`` (core/rls_financial.py) is its one reading: the latest decision, while
    the Owner key it was verified under is in force. The row policies and guards of the financial tables judge every
    write against it; ``current`` below reads the SAME view for the application — no second copy can disagree;
  * the file setting is RETIRED: a configured file refuses the start (main.py). No key of the Project Owner is
    registered anywhere: production is DEFAULT DENY.

The document the Owner signs (``validate`` checks the shape; the database guard checks it again):

    {"manager":   {"payments.cash.record": "allowed", "staff.delegation.grant": "allowed", ...},
     "delegable": ["payments.cash.record", ...],
     "note": "<free text, optional>", "approval_reference": "<free text, optional — informational only>"}

It names Manager outcomes of the FINANCIAL-bound permissions only (``allowed`` | ``denied`` | ``approval_required``;
granting is ``allowed`` or ``denied``) and which payment actions a Manager may lend. It cannot give the Owner or
Staff anything, cannot make a delegation key delegable (no onward delegation), and a document marked a proposal is
refused. Tests record SYNTHETIC decisions under a SYNTHETIC Owner key registered only in their disposable databases
(tests/owner_decision_support.py) — none is policy, and none can exist where the Owner's own key is not registered.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Mapping, Optional

from PE.commerce.core import permissions as perms
from PE.commerce.core.database import utcnow

GRANT, REVOKE, READ = "staff.delegation.grant", "staff.delegation.revoke", "staff.delegation.read"
# The financial writes of the catalogue that are in use: the actions a delegation may name (never GRANT itself).
PAYMENT_ACTIONS: frozenset[str] = frozenset(
    p.key for p in perms.CATALOGUE if p.kind == perms.FINANCIAL_WRITE and not p.planned and p.area == "payments")
MANAGER_KEYS: frozenset[str] = PAYMENT_ACTIONS | {GRANT}

POLICY_DEFAULT_DENY = "default deny (no Owner-approved financial authority)"


class FinancialAuthorityError(ValueError):
    """A document that would change what is fixed, or names what does not exist."""


@dataclass(frozen=True)
class FinancialAuthority:
    approval_reference: str                      # where it came from (an Owner decision id), for the label only
    manager: Mapping[str, str] = field(default_factory=dict)
    delegable: frozenset = frozenset()


def validate(document: Mapping, *, reference: str = "") -> FinancialAuthority:
    """The SHAPE of a financial-authority document. A valid shape is not an approval: only a decision the database
    verified is ever in force (``current``)."""
    if not isinstance(document, Mapping):
        raise FinancialAuthorityError("a financial authority is a JSON object")
    if str(document.get("status", "")).strip().lower().startswith("proposal"):
        raise FinancialAuthorityError("this document is a PROPOSAL: only an approved financial authority is applied")
    unknown = set(document) - {"approval_reference", "manager", "delegable", "status", "note"}
    if unknown:
        raise FinancialAuthorityError(f"unknown entries {sorted(unknown)} (manager, delegable): the Owner and Staff "
                                      "hold no financial write by role")
    manager = document.get("manager", {})
    if not isinstance(manager, Mapping):
        raise FinancialAuthorityError("'manager' is an object {permission: outcome}")
    for key, outcome in manager.items():
        if key not in MANAGER_KEYS:
            raise FinancialAuthorityError(f"{key!r} is not a financial write a Manager can hold")
        if outcome not in perms.OUTCOMES or (key == GRANT and outcome == perms.APPROVAL_REQUIRED):
            raise FinancialAuthorityError(f"{key}: unknown outcome {outcome!r}")
    delegable = document.get("delegable", [])
    if not isinstance(delegable, (list, tuple)) or not all(isinstance(k, str) for k in delegable):
        raise FinancialAuthorityError("'delegable' is a list of permission keys")
    for key in delegable:
        if key not in PAYMENT_ACTIONS:
            raise FinancialAuthorityError(f"{key!r} cannot be lent (payment actions only; no onward delegation)")
        if manager.get(key) != perms.ALLOWED:
            raise FinancialAuthorityError(f"{key}: a Manager lends only what it holds outright")
    return FinancialAuthority(approval_reference=reference, manager=dict(manager), delegable=frozenset(delegable))


def current(db) -> Optional[FinancialAuthority]:
    """The financial authority IN FORCE for this request — read from the database, every time:

      PostgreSQL  the view ``commerce_financial_authority_in_force`` — the database-verified Owner decision the row
                  policies and guards of the financial tables judge by. Nothing in force: None (default deny).
      otherwise   (SQLite: tests / local development — no verifier exists) the latest ``owner_decisions`` row of
                  its kind, re-validated; NEVER in production (None).
    """
    from sqlalchemy import text
    bind = db.get_bind()
    if bind.dialect.name == "postgresql":
        rows = db.execute(text("SELECT decision_id, action, manager_outcome, delegable "
                               "FROM commerce_financial_authority_in_force")).all()
        if not rows:
            return None
        return FinancialAuthority(approval_reference=f"owner decision #{rows[0][0]} (database-verified)",
                                  manager={r[1]: r[2] for r in rows},
                                  delegable=frozenset(r[1] for r in rows if r[3]))
    from PE.commerce.core.config import settings
    if settings.is_production():
        return None
    from PE.commerce.models.owner_decisions import KIND_FINANCIAL_AUTHORITY, OwnerDecision
    row = db.query(OwnerDecision).filter(OwnerDecision.kind == KIND_FINANCIAL_AUTHORITY).order_by(
        OwnerDecision.id.desc()).first()
    if row is None:
        return None
    try:
        decided = validate(json.loads(row.document), reference=f"owner decision #{row.id} (unverified: {bind.dialect.name})")
    except (ValueError, TypeError):
        return None                                         # an invalid document authorises nothing
    return decided if decided.manager else None


def policy_label(authority: Optional[FinancialAuthority]) -> str:
    return POLICY_DEFAULT_DENY if authority is None else f"approved financial authority ({authority.approval_reference})"


def manager_outcome(key: str, authority: Optional[FinancialAuthority]) -> str:
    if authority is None or key not in MANAGER_KEYS:
        return perms.DENIED
    return authority.manager.get(key, perms.DENIED)


def evaluate(key: str, role: str, authority: Optional[FinancialAuthority]) -> str:
    """The outcome of a FINANCIAL-bound permission for a ROLE (a delegation is not a role: see the module text)."""
    if key not in perms.FINANCIAL_BOUND or role not in perms.ROLES:
        return perms.DENIED
    if key in (REVOKE, READ):
        if role == perms.OWNER:
            return perms.ALLOWED
        return perms.ALLOWED if role == perms.MANAGER and manager_outcome(GRANT, authority) == perms.ALLOWED \
            else perms.DENIED
    if role == perms.MANAGER:
        return manager_outcome(key, authority)
    return perms.DENIED                                   # the Owner: read-only; Staff: only under a delegation


def delegable(key: str, authority: Optional[FinancialAuthority]) -> bool:
    """May a Manager lend ``key``? Only a payment action the authority in force lists — and the Manager holds."""
    return (authority is not None and key in PAYMENT_ACTIONS and key in authority.delegable
            and manager_outcome(key, authority) == perms.ALLOWED)


# ----------------------------- the clock -----------------------------
# Every time-bound decision of the financial engine (a delegation's window, a limit's shift) reads ``now()``. Tests
# replace CLOCK to stand one second after an expiry; production never sets it. The DATABASE judges the same window
# with its own clock (core/rls_financial.py), whatever this one says.
CLOCK: Callable[[], datetime] = utcnow


def now() -> datetime:
    return CLOCK()
