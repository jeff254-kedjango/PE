"""revocation outbox — durable propagation of revocations to commerce / InSAR

Adds (PE/SECURITY.md §11.11):

  auth_revocation_events   transactional outbox + replay log: one row per device revocation
                           (`session_revoked`) or account-wide epoch bump (`epoch_raised`),
                           inserted in the same transaction as the revocation
  auth_store_state         single row: the shared-store incarnation the database trusts
  auth_revocation_workers  heartbeats of the propagation workers

Backfill: every session revoked BEFORE this migration (auth_sessions.revoked_at set) gets a
`session_revoked` event, so its tombstone is part of the replay log from the first worker
cycle on (the worker republishes them idempotently). Nothing existing is altered or dropped.

Ordering: run `alembic upgrade head` BEFORE starting the new application version. If an app
boot got there first (main.py runs create_all at startup), the tables already exist with the
model's shape; this migration then skips their creation and still performs the backfill.

Downgrade drops the three tables (the revocations themselves live in auth_sessions /
users.auth_epoch and are untouched; the pre-outbox code publishes best-effort).

Revision ID: c5d6e7f8a9b0
Revises: b1c2d3e4f5a6
Create Date: 2026-11-04

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c5d6e7f8a9b0'
down_revision: Union[str, Sequence[str], None] = 'b1c2d3e4f5a6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PENDING = sa.text("published_at IS NULL")
_SESSION_KIND = sa.text("kind = 'session_revoked'")


def _exists(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    if not _exists('auth_revocation_events'):
        op.create_table(
            'auth_revocation_events',
            sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'),
                      primary_key=True, autoincrement=True),
            sa.Column('kind', sa.String(32), nullable=False),
            sa.Column('user_id', sa.String(36), nullable=False),
            sa.Column('sid', sa.String(36), nullable=True),
            sa.Column('epoch', sa.Integer(), nullable=True),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('redis_incarnation', sa.String(36), nullable=True),
            sa.Column('redis_write_seq', sa.BigInteger(), nullable=True),
            sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('last_attempt_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('last_error', sa.String(500), nullable=True),
            sa.Column('locked_by', sa.String(80), nullable=True),
            sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index('ix_auth_revocation_events_pending', 'auth_revocation_events',
                        ['next_attempt_at', 'id'], postgresql_where=_PENDING, sqlite_where=_PENDING)
        op.create_index('ix_auth_revocation_events_created', 'auth_revocation_events', ['created_at'])
        op.create_index('ix_auth_revocation_events_user', 'auth_revocation_events', ['user_id'])
        op.create_index('uq_auth_revocation_events_session', 'auth_revocation_events', ['sid'],
                        unique=True, postgresql_where=_SESSION_KIND, sqlite_where=_SESSION_KIND)
    if not _exists('auth_store_state'):
        op.create_table(
            'auth_store_state',
            sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
            sa.Column('incarnation', sa.String(36), nullable=True),
            sa.Column('established_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('last_recovery_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('last_recovery_reason', sa.String(200), nullable=True),
            sa.Column('last_recovery_events', sa.Integer(), nullable=True),
        )
    if not _exists('auth_revocation_workers'):
        op.create_table(
            'auth_revocation_workers',
            sa.Column('worker_id', sa.String(80), primary_key=True),
            sa.Column('hostname', sa.String(255), nullable=True),
            sa.Column('pid', sa.Integer(), nullable=True),
            sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('last_heartbeat_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('last_cycle_ok', sa.Boolean(), nullable=True),
            sa.Column('last_error', sa.String(500), nullable=True),
            sa.Column('events_published', sa.BigInteger(), nullable=False, server_default='0'),
        )

    # Sessions revoked before the outbox existed: make their tombstones replayable.
    op.execute(sa.text(
        "INSERT INTO auth_revocation_events (kind, user_id, sid, created_at, attempts, next_attempt_at) "
        "SELECT 'session_revoked', s.user_id, s.id, s.revoked_at, 0, s.revoked_at "
        "FROM auth_sessions s WHERE s.revoked_at IS NOT NULL AND NOT EXISTS ("
        "  SELECT 1 FROM auth_revocation_events e "
        "  WHERE e.kind = 'session_revoked' AND e.sid = s.id)"
    ))


def downgrade() -> None:
    op.drop_table('auth_revocation_workers')
    op.drop_table('auth_store_state')
    op.drop_index('uq_auth_revocation_events_session', table_name='auth_revocation_events')
    op.drop_index('ix_auth_revocation_events_user', table_name='auth_revocation_events')
    op.drop_index('ix_auth_revocation_events_created', table_name='auth_revocation_events')
    op.drop_index('ix_auth_revocation_events_pending', table_name='auth_revocation_events')
    op.drop_table('auth_revocation_events')
