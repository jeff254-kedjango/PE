"""auth_sessions — individually revocable device sessions

Every sign-in now creates an `auth_sessions` row whose id is carried as the `sid` claim of
the access token and of the commerce / InSAR tokens minted from it. Revoking one row ends
that device only (PE/SECURITY.md §11.8); users.auth_epoch is untouched by it.

Tokens minted before this release carry no `sid` and so cannot be revoked one by one. They
are accepted only while `LEGACY_SESSIONLESS_TOKENS_UNTIL` (set it to deploy time + the
longest token TTL) has not passed, and never once it is unset — see core/config.py.

Hand-written, additive; a new table, so on SQLite (tests) and a fresh database the ORM
`create_all` path supplies it too.

Revision ID: b1c2d3e4f5a6
Revises: a9b0c1d2e3f4
Create Date: 2026-11-04

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b1c2d3e4f5a6'
down_revision: Union[str, Sequence[str], None] = 'a9b0c1d2e3f4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # An app boot that ran before this migration (main.py create_all) may already have made
    # the table with the model's shape; then there is nothing to create.
    if sa.inspect(op.get_bind()).has_table('auth_sessions'):
        return
    op.create_table(
        'auth_sessions',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('user_id', sa.String(), sa.ForeignKey('users.id', ondelete='CASCADE'),
                  nullable=False),
        sa.Column('user_agent', sa.String(500), nullable=True),
        sa.Column('ip_address', sa.String(64), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_auth_sessions_user_id', 'auth_sessions', ['user_id'])
    op.create_index('idx_auth_sessions_user_active', 'auth_sessions', ['user_id', 'revoked_at'])


def downgrade() -> None:
    op.drop_index('idx_auth_sessions_user_active', table_name='auth_sessions')
    op.drop_index('ix_auth_sessions_user_id', table_name='auth_sessions')
    op.drop_table('auth_sessions')
