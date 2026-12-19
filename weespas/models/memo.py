"""Platform memos — short notices Weespas staff send to every signed-in user.

A memo is shown as a dismissible banner while it is ACTIVE (started, not ended, not withdrawn) until the
user closes it. ``placement`` decides where: ``workspace`` memos appear only on the business workspace (a
shop's POS / operations page), ``everywhere`` memos appear app-wide.

Two tables, both on the Alembic allow-list (migrations/env.py MANAGED_TABLES), created by revision
f4a5b6c7d8e9:

  * ``memos``            the memo itself. Never deleted: withdrawing sets ``withdrawn_at``. ``created_by`` is the
                         staff account that wrote it; ON DELETE SET NULL so erasing that account never blocks.
  * ``memo_dismissals``  one row per (memo, user) the user closed. ON DELETE CASCADE on both sides: erasing an
                         account removes its dismissals in the same transaction (the pattern of ``notifications``
                         and ``property_dismissals``) — they never block an erasure.

No row-level security: memos carry no personal data, and every read of ``memo_dismissals`` is scoped by the
caller's own user id in routers/memos.py.
"""
from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.sql import func

from PE.weespas.core.database import Base

SEVERITIES = ("info", "important", "critical")
PLACEMENTS = ("workspace", "everywhere")
TITLE_MAX = 120
BODY_MAX = 1000
LINK_URL_MAX = 500
LINK_LABEL_MAX = 60


class Memo(Base):
    __tablename__ = "memos"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String(TITLE_MAX), nullable=False)
    body = Column(Text, nullable=False)
    severity = Column(String(16), nullable=False, default="info")
    placement = Column(String(16), nullable=False, default="everywhere")
    # A relative in-app path ("/…") or an https URL — validated by the API (routers/memos.py).
    link_url = Column(String(LINK_URL_MAX), nullable=True)
    link_label = Column(String(LINK_LABEL_MAX), nullable=True)
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    withdrawn_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("severity IN ('info', 'important', 'critical')", name="ck_memos_severity"),
        CheckConstraint("placement IN ('workspace', 'everywhere')", name="ck_memos_placement"),
        CheckConstraint("ends_at IS NULL OR ends_at > starts_at", name="ck_memos_window"),
        # The active-memo read: WHERE placement = ? AND starts_at <= now ORDER BY starts_at DESC.
        Index("idx_memos_placement_starts", "placement", "starts_at"),
    )


class MemoDismissal(Base):
    __tablename__ = "memo_dismissals"

    memo_id = Column(String, ForeignKey("memos.id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    dismissed_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        # Erasure / per-user lookups (the PK leads with memo_id).
        Index("idx_memo_dismissals_user", "user_id"),
    )
