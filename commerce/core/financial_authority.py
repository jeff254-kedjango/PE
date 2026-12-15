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
allocation is the Owner's). Therefore the outcome in force is DENY: without an Owner-approved FINANCIAL AUTHORITY no
Manager can record a payment or grant a delegation, and so nobody can. An approved document —

    {"approval_reference": "<where the Owner approved it>",
     "manager":   {"payments.cash.record": "allowed", "staff.delegation.grant": "allowed", ...},
     "delegable": ["payments.cash.record", ...]}

— is applied with ``apply`` (at start-up from COMMERCE_FINANCIAL_AUTHORITY_FILE, or by a test). It names Manager
outcomes of the FINANCIAL-bound permissions only (``allowed`` | ``denied`` | ``approval_required``; granting is
``allowed`` or ``denied``), and which payment actions a Manager may lend. It cannot give the Owner or Staff anything,
cannot make a delegation key delegable (no onward delegation), and a document marked a proposal or naming no approval
is refused. The engine was proven under documents that exist in the tests only (tests/test_financial_delegation.py …): none is policy.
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
    approval_reference: str
    manager: Mapping[str, str] = field(default_factory=dict)
    delegable: frozenset = frozenset()


def validate(document: Mapping) -> FinancialAuthority:
    if not isinstance(document, Mapping):
        raise FinancialAuthorityError("a financial authority is a JSON object")
    reference = document.get("approval_reference")
    if not isinstance(reference, str) or not reference.strip():
        raise FinancialAuthorityError("a financial authority names the Owner's approval (approval_reference)")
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
    return FinancialAuthority(approval_reference=reference.strip(), manager=dict(manager),
                              delegable=frozenset(delegable))


_authority: Optional[FinancialAuthority] = None


def apply(authority: Optional[FinancialAuthority]) -> Optional[FinancialAuthority]:
    """Put ``authority`` in force (None = default deny); returns the previous one."""
    global _authority
    previous, _authority = _authority, authority
    return previous


def in_force() -> Optional[FinancialAuthority]:
    return _authority


def load_file(path: str) -> FinancialAuthority:
    with open(path, "r", encoding="utf-8") as fh:
        return validate(json.load(fh))


def policy_label() -> str:
    return POLICY_DEFAULT_DENY if _authority is None else f"approved financial authority ({_authority.approval_reference})"


def manager_outcome(key: str) -> str:
    if _authority is None or key not in MANAGER_KEYS:
        return perms.DENIED
    return _authority.manager.get(key, perms.DENIED)


def evaluate(key: str, role: str) -> str:
    """The outcome of a FINANCIAL-bound permission for a ROLE (a delegation is not a role: see the module text)."""
    if key not in perms.FINANCIAL_BOUND or role not in perms.ROLES:
        return perms.DENIED
    if key in (REVOKE, READ):
        if role == perms.OWNER:
            return perms.ALLOWED
        return perms.ALLOWED if role == perms.MANAGER and manager_outcome(GRANT) == perms.ALLOWED else perms.DENIED
    if role == perms.MANAGER:
        return manager_outcome(key)
    return perms.DENIED                                   # the Owner: read-only; Staff: only under a delegation


def delegable(key: str) -> bool:
    """May a Manager lend ``key``? Only a payment action the approved authority lists — and the Manager holds."""
    return (_authority is not None and key in PAYMENT_ACTIONS and key in _authority.delegable
            and manager_outcome(key) == perms.ALLOWED)


# ----------------------------- the clock -----------------------------
# Every time-bound decision of the financial engine (a delegation's window, a limit's shift) reads ``now()``. Tests
# replace CLOCK to stand one second after an expiry; production never sets it. The DATABASE judges the same window
# with its own clock (core/rls_financial.py), whatever this one says.
CLOCK: Callable[[], datetime] = utcnow


def now() -> datetime:
    return CLOCK()
