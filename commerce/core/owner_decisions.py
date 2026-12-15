"""Recording and reading Project-Owner decisions (models/owner_decisions.py) — 2026-12-15 engineering.

The SIGNATURE is the decision. A decision document is recorded only together with an assertion the PROJECT OWNER
signed with a key registered under the ``commerce-owner-decision`` profile (ops/db/assertions.py: issuer
``pe-project-owner``, purpose ``owner_decision``, presented by ``commerce_migrator``), whose extra claims are

    dkd   the decision kind            (e.g. "financial_authority")
    dsh   SHA-256 hex of the EXACT document text stored
    okid  the Owner key id it is signed with

PostgreSQL verifies the signature (``pe_auth.establish``), the proof of possession of the presenter key (``cnf``)
and every claim against the row (``owner_decisions_guard``, core/rls_financial.py). Nothing here can make a
decision valid: this module only presents what the Owner signed.

Nothing in this module or the repository signs a decision. NO Project-Owner key is registered in any standing
database; until the Owner registers one and signs a document, every dependent authority stays default-deny.
"""
from __future__ import annotations

import hashlib
from typing import Optional

from sqlalchemy import text

from PE.ops.db import assertions as A

AUDIENCE = A.AUD_COMMERCE


def digest(document_text: str) -> str:
    """The ``dsh`` claim of a document: SHA-256 hex of its exact UTF-8 text (what the database recomputes)."""
    return hashlib.sha256(document_text.encode("utf-8")).hexdigest()


def record(conn, *, kind: str, document_text: str, owner_kid: str, assertion: Optional[str] = None,
           presenter: Optional[A.Presenter] = None) -> int:
    """Append one decision on ``conn`` — an open transaction of the MIGRATION credential (``SET ROLE`` the owner).
    PostgreSQL: the Owner's ``assertion`` is presented first (refused → nothing is written); the guard then checks it
    against the row. SQLite (tests / development only — never production): the row is written as given."""
    if conn.dialect.name == "postgresql":
        if not assertion:
            raise ValueError("an Owner decision is recorded only with the Project Owner's signed assertion")
        A.establish(conn, assertion, AUDIENCE, presenter)
    return conn.execute(text(
        "INSERT INTO owner_decisions (kind, document, document_sha256, owner_kid) "
        "VALUES (:k, :d, :h, :o) RETURNING id"),
        {"k": kind, "d": document_text, "h": digest(document_text), "o": owner_kid}).scalar()


def status(conn) -> dict:
    """Read-only: the latest financial-authority decision, whether it is in force, and the Owner keys registered."""
    latest = conn.execute(text(
        "SELECT id, kind, document_sha256, owner_kid, verified_subject, recorded_at FROM owner_decisions "
        "WHERE kind = 'financial_authority' ORDER BY id DESC LIMIT 1")).mappings().first()
    out = {"latest_financial_authority": dict(latest) if latest else None, "in_force": [], "owner_keys": []}
    if conn.dialect.name == "postgresql":
        out["in_force"] = [dict(r) for r in conn.execute(text(
            "SELECT decision_id, action, manager_outcome, delegable FROM commerce_financial_authority_in_force "
            "ORDER BY action")).mappings()]
        out["owner_keys"] = [dict(r) for r in conn.execute(text(
            "SELECT kid, in_force FROM pe_auth.key_status(:a) WHERE issuer = :i"),
            {"a": AUDIENCE, "i": A.ISSUER_PROJECT_OWNER}).mappings()]
    return out
