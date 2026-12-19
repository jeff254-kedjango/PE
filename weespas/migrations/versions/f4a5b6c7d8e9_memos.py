"""memos: platform memos from Weespas staff, and the per-user record of which ones a user closed

ADDITIVE: two new tables on the MANAGED_TABLES allow-list (migrations/env.py); no existing table is touched.

  * memos            title (<= 120), body, severity ('info' | 'important' | 'critical'), placement ('workspace' |
                     'everywhere'), optional link (relative path or https URL — checked by the API) + label, the
                     active window starts_at / ends_at (CHECK ends_at > starts_at), created_by (ON DELETE SET NULL:
                     erasing the staff account that wrote a memo never blocks), created_at, withdrawn_at.
  * memo_dismissals  PK (memo_id, user_id), dismissed_at. ON DELETE CASCADE on both foreign keys: account erasure
                     removes the person's dismissals in the same transaction (the pattern of `notifications`).

No row-level security and no append-only guard: memos carry no personal data and are withdrawn (never edited);
dismissals are a mutable per-user preference. The runtime roles receive their table privileges through the role
model's default privileges (ops/db/privileges.py), like every table this schema's owner creates.

Idempotent (a development create_all may already have made the tables): each table and index is created only
when absent. On SQLite (tests / single-user development) create_all builds them; nothing to do here.

Downgrade drops both tables (the previous release does not know them).

Revision ID: f4a5b6c7d8e9
Revises: e3f4a5b6c7d8
Create Date: 2026-12-19
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f4a5b6c7d8e9'
down_revision: Union[str, Sequence[str], None] = 'e3f4a5b6c7d8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    have = set(sa.inspect(bind).get_table_names())
    if "memos" not in have:
        op.create_table('memos',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('title', sa.String(length=120), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('severity', sa.String(length=16), nullable=False),
        sa.Column('placement', sa.String(length=16), nullable=False),
        sa.Column('link_url', sa.String(length=500), nullable=True),
        sa.Column('link_label', sa.String(length=60), nullable=True),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ends_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('withdrawn_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("severity IN ('info', 'important', 'critical')", name='ck_memos_severity'),
        sa.CheckConstraint("placement IN ('workspace', 'everywhere')", name='ck_memos_placement'),
        sa.CheckConstraint('ends_at IS NULL OR ends_at > starts_at', name='ck_memos_window'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id')
        )
    if "memo_dismissals" not in have:
        op.create_table('memo_dismissals',
        sa.Column('memo_id', sa.String(), nullable=False),
        sa.Column('user_id', sa.String(), nullable=False),
        sa.Column('dismissed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['memo_id'], ['memos.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('memo_id', 'user_id')
        )
    op.execute("CREATE INDEX IF NOT EXISTS idx_memos_placement_starts ON memos (placement, starts_at)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_memo_dismissals_user ON memo_dismissals (user_id)")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute("DROP TABLE IF EXISTS memo_dismissals")
    op.execute("DROP TABLE IF EXISTS memos")
