"""The revocation log: one row per committed revocation, written in the revoking transaction.

`auth_revocation_events` records every revocation — one device signed out (`session_revoked`,
at most one per session: unique index) or an account-wide credential-epoch bump
(`epoch_raised`, carrying the new epoch) — IN THE SAME TRANSACTION as the revocation itself, so
there is no committed revocation without its record (audit, runbook:
scripts/revocation_status.py).

History. Until M3 (SECURITY.md §11.12) this table was a transactional OUTBOX: workers delivered
each event to a Redis store that commerce / InSAR authorized from, and `published_at` /
`attempts` / `locked_*` / `redis_*` tracked that delivery. Commerce and InSAR now ask the session
authority instead, so there is nothing to deliver: a new row is written already "published"
(published_at = created_at) and the delivery columns stay NULL. They are kept, unused, so the
previous application version still runs against this schema during a rollout (and is harmless:
it finds nothing pending); a later contract migration can drop them. The retired tables
`auth_store_state` / `auth_revocation_workers` are no longer mapped here (migration d7e8f9a0b1c2).

No foreign key to users on purpose: the record outlives the account row.
"""
from sqlalchemy import BigInteger, Column, DateTime, Index, Integer, String, text

from PE.weespas.core.database import Base

# BIGINT in Postgres; plain INTEGER on SQLite so it is the rowid (autoincrement) there.
_BigId = BigInteger().with_variant(Integer(), "sqlite")

KIND_SESSION_REVOKED = "session_revoked"
KIND_EPOCH_RAISED = "epoch_raised"


class RevocationEvent(Base):
    __tablename__ = "auth_revocation_events"

    id = Column(_BigId, primary_key=True, autoincrement=True)
    kind = Column(String(32), nullable=False)
    user_id = Column(String(36), nullable=False)
    sid = Column(String(36), nullable=True)            # session_revoked only
    epoch = Column(Integer, nullable=True)             # epoch_raised only: the NEW epoch value
    created_at = Column(DateTime(timezone=True), nullable=False)
    # Pre-M3 delivery bookkeeping (see the module docstring): written as published, otherwise unused.
    published_at = Column(DateTime(timezone=True), nullable=True)
    redis_incarnation = Column(String(36), nullable=True)   # store incarnation the write landed in
    redis_write_seq = Column(BigInteger, nullable=True)     # its position in that incarnation
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    next_attempt_at = Column(DateTime(timezone=True), nullable=False)
    last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(500), nullable=True)
    locked_by = Column(String(80), nullable=True)
    locked_until = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        # The pre-M3 pending queue (empty now: rows are written published) and the range scan.
        Index("ix_auth_revocation_events_pending", "next_attempt_at", "id",
              postgresql_where=text("published_at IS NULL"),
              sqlite_where=text("published_at IS NULL")),
        Index("ix_auth_revocation_events_created", "created_at"),
        Index("ix_auth_revocation_events_user", "user_id"),
        # One event per revoked session: a repeated or concurrent revocation cannot add a second.
        Index("uq_auth_revocation_events_session", "sid", unique=True,
              postgresql_where=text("kind = 'session_revoked'"),
              sqlite_where=text("kind = 'session_revoked'")),
    )
