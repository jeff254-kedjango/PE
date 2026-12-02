"""listing_building_identity: the permanent building identity (wsp_id) of a listing

M5.2 Workstream 2. The digital twin issues the permanent building identity; Weespas exports a
reference bundle (listing id + exact point), the twin's worker registers the references, and
Weespas applies the result into this table (models/building_identity.py,
services/building_reference_service.py, scripts/building_references.py):

  - listing_building_identity (NEW table) : one row per listing a twin result has spoken about —
      * listing_id    : PK, FK → properties.id ON DELETE CASCADE (a listing id is a REFERENCE to
                        a building, never an identity; `properties` itself is not touched)
      * wsp_id        : the twin's permanent identifier, or NULL. NOT unique — several listings
                        in one building is the normal case. Indexed for the by-building lookup.
      * status        : linked | unresolved | ambiguous | conflict | invalid | unlinked
      * match_method  : how the twin established the reference (audit only)
      * result_sha256 : the twin result document the row was last written from
      * checked_at    : when that outcome was stored, UTC

Additive only: a brand-new table on the MANAGED_TABLES allow-list (env.py); touches no existing
table, column or row. Idempotent against a `create_all` that got there first. No backfill: a
listing with no row is "unchecked" until a twin result is applied. Downgrade drops exactly what
this adds (the identities are re-derivable: export the references again and apply the twin's
result).

PRIVACY: `wsp_id` says which building a listing is in — as sensitive as the listing's exact
coordinates. It is granted to the runtime roles like every table (ops/db/privileges.py default
privileges) and is read only by the listing's owner and by the server-side shop lookups.

Revision ID: f9a0b1c2d3e4
Revises: e8f9a0b1c2d3
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f9a0b1c2d3e4'
down_revision: Union[str, Sequence[str], None] = 'e8f9a0b1c2d3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # An app boot that ran before this migration (main.py create_all, development / test) may
    # already have made the table from the model — with the same columns and index. Leave it.
    if sa.inspect(op.get_bind()).has_table('listing_building_identity'):
        return
    op.create_table(
        'listing_building_identity',
        sa.Column('listing_id', sa.String(), nullable=False),
        sa.Column('wsp_id', sa.String(length=64), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('match_method', sa.String(length=48), nullable=True),
        sa.Column('result_sha256', sa.String(length=64), nullable=True),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['listing_id'], ['properties.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('listing_id'),
    )
    op.create_index('ix_listing_building_identity_wsp_id', 'listing_building_identity',
                    ['wsp_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_listing_building_identity_wsp_id',
                  table_name='listing_building_identity')
    op.drop_table('listing_building_identity')
