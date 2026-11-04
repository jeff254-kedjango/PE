"""Durable propagation of revocations to the store commerce / InSAR read.

`auth_revocation_events` is a transactional outbox: every revocation — one device signed out
(`session_revoked`) or an account-wide credential-epoch bump (`epoch_raised`) — inserts its
event IN THE SAME TRANSACTION as the revocation itself, so a committed revocation always has a
durable record of what commerce / InSAR still have to be told. Workers
(services/revocation_outbox.py) claim pending events with a lease, write them to Redis
(idempotently) and only then mark them published. Events are also the replay log used to
rebuild the store after it loses data, so published events are kept for the retention window
(the longest downstream-token lifetime plus a margin) before cleanup.

No foreign key to users on purpose: a revocation must stay replayable even if the account
row is later removed.
"""
from sqlalchemy import BigInteger, Boolean, Column, DateTime, Index, Integer, String, text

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
    # Delivery bookkeeping. published_at is set ONLY after Redis acknowledged the write.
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
        # The pending queue (small, hot) and the replay/cleanup range scan.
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


class AuthStoreState(Base):
    """Single row (id=1): which incarnation of the shared store the database trusts.

    A worker that finds the store missing data (flushed, restarted empty, restored from an
    older snapshot) starts a NEW incarnation, replays every retained event into it and records
    it here; only acknowledgements made in this incarnation count when the store is verified."""
    __tablename__ = "auth_store_state"

    id = Column(Integer, primary_key=True)
    incarnation = Column(String(36), nullable=True)
    established_at = Column(DateTime(timezone=True), nullable=True)
    last_recovery_at = Column(DateTime(timezone=True), nullable=True)
    last_recovery_reason = Column(String(200), nullable=True)
    last_recovery_events = Column(Integer, nullable=True)


class RevocationWorker(Base):
    """Heartbeat of each running propagation worker (health / runbook)."""
    __tablename__ = "auth_revocation_workers"

    worker_id = Column(String(80), primary_key=True)
    hostname = Column(String(255), nullable=True)
    pid = Column(Integer, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=False)
    last_heartbeat_at = Column(DateTime(timezone=True), nullable=False)
    last_cycle_ok = Column(Boolean, nullable=True)
    last_error = Column(String(500), nullable=True)
    events_published = Column(BigInteger, nullable=False, default=0, server_default="0")
