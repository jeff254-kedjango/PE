"""Project-Owner decisions the Commerce service enforces (2026-12-15 engineering; NOT itself an Owner decision).

Some authority in Commerce is the PROJECT OWNER's alone to give — today: which financial writes a Manager holds and
which of them a Manager may lend to Staff (plan 15 F-09; WP-C10). Until this table, such a decision reached the
service as a JSON file whose only "proof" was a non-empty ``approval_reference`` text — anybody able to write a file
and set an environment variable could activate financial authority, and PostgreSQL never saw the decision at all.

``owner_decisions`` is the ONE authoritative record of such a decision, for the application AND the database:

  * one row per decision, APPEND-ONLY for every role (the owner of the tables included: statement trigger); a later
    decision of the same kind SUPERSEDES the earlier (latest ``id`` wins); a withdrawal is a new decision;
  * ``document`` is the exact text the Owner signed; ``document_sha256`` its SHA-256 (the database recomputes it);
  * a row is accepted ONLY in a transaction where PostgreSQL itself verified (``pe_auth``, ops/db/assertions.py) an
    assertion of issuer ``pe-project-owner`` and purpose ``owner_decision`` whose claims name this ``kind`` (``dkd``)
    and this digest (``dsh``) and the Owner's key id (``okid``) — a registered key of that issuer, in force. The
    database fills ``verified_*`` from the verified claims; nothing the writer types is believed;
  * written by the MIGRATION credential only (ops/db/privileges.py COMMERCE.migration_only): the runtime and purpose
    roles READ it. The migration credential alone records nothing — it needs the Owner's signature;
  * a decision is IN FORCE while it is the latest of its kind AND the Owner key it was verified under is still in
    force (``pe_auth.key_status``): revoking the Owner's key withdraws every decision signed with it.

No key of issuer ``pe-project-owner`` is registered in any standing database: no decision can be recorded, and every
dependent authority is DEFAULT DENY. Registering the Owner's public key, and signing a decision, are the Owner's
acts (docs/commerce/financial-authority.md). Under SQLite (tests / local development) there is no verifier: the
service honours a row there only outside production (core/financial_authority.py ``current``).
"""
from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, DateTime, Index, Integer, String, Text
from sqlalchemy.sql import func

from PE.commerce.core.database import Base, utcnow

KIND_FINANCIAL_AUTHORITY = "financial_authority"
KINDS = (KIND_FINANCIAL_AUTHORITY,)
DOCUMENT_MAX = 16_384


class OwnerDecision(Base):
    __tablename__ = "owner_decisions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    kind = Column(String(40), nullable=False)
    document = Column(Text, nullable=False)                      # the exact signed text (JSON)
    document_sha256 = Column(String(64), nullable=False)
    owner_kid = Column(String(64), nullable=False)               # the Owner key it was verified under (claim okid)
    # filled by the DATABASE from the verified assertion (PostgreSQL); SQLite (tests / development): as written
    verified_issuer = Column(String(64), nullable=True)
    verified_subject = Column(String(255), nullable=True)
    verified_at = Column(DateTime(timezone=True), nullable=True)
    recorded_by = Column(String(128), nullable=True)             # the database login that wrote the row
    recorded_at = Column(DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now())

    __table_args__ = (
        CheckConstraint("kind IN ('financial_authority')", name="ck_owner_decisions_kind"),
        CheckConstraint("length(document_sha256) = 64", name="ck_owner_decisions_digest"),
        CheckConstraint(f"length(document) BETWEEN 2 AND {DOCUMENT_MAX}", name="ck_owner_decisions_document"),
        Index("ix_owner_decisions_kind_id", "kind", "id"),
    )
