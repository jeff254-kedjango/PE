"""property_documents + property_document_events: owner-controlled floor plans and building documents

The listing's owning agent uploads documents (floor plans and other building documents) and
decides who may open each one — public, private, or eligible interested users only
(models/property_document.py, services/property_document_service.py,
routers/property_documents.py, services/property_document_tasks.py):

  - property_documents (NEW table) : one row per uploaded document —
      * id                  : PK (uuid)
      * property_id         : FK → properties.id ON DELETE CASCADE, indexed (`properties` itself
                              is not touched)
      * kind                : floor_plan | building_plan | other
      * title, original_filename, mime_type, file_size, sha256
      * storage_key         : relative key inside the PRIVATE document directory (never under the
                              public /uploads mount); NULL once the file is deleted
      * visibility          : public | private | interested — the owner's choice
      * uploaded_by_user_id : FK → users.id ON DELETE SET NULL
      * uploaded_at         : UTC; the start of the six months of the floor-plan rule
      * deleted_at, deletion_reason (owner_request | never_available_6_months): a deleted
                              document keeps its row
      * availability_warning_sent_at, deletion_warning_sent_at, expectation_unmet_notified_at :
                              each reminder is sent once
  - property_document_events (NEW table) : the availability / audit history, INSERT-only from
    application code — what holds for a document FROM `effective_at` (its visibility, whether the
    listing is active), who acted, and whether the owner acknowledged the consequences shown.
      * document_id         : FK → property_documents.id ON DELETE CASCADE, indexed
      * actor_user_id       : FK → users.id ON DELETE SET NULL
      * index (document_id, effective_at)

Additive only: two brand-new tables on the MANAGED_TABLES allow-list (env.py); touches no existing
table, column or row. Idempotent against a `create_all` that got there first. No backfill: no
document exists before this revision. Downgrade drops exactly what this adds — the rows, the
history included; the files in the private document directory are NOT removed by a downgrade.

PRIVACY: the documents are confidential to their listing's owner unless the owner chose otherwise.
The tables are granted to the runtime roles like every table (ops/db/privileges.py default
privileges). The INSERT-only rule on the history was the application's alone at this revision; the
next one, b0c1d2e3f4a5, makes PostgreSQL enforce it (append-only triggers; UPDATE / DELETE revoked).

Revision ID: a0b1c2d3e4f5
Revises: f9a0b1c2d3e4
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a0b1c2d3e4f5'
down_revision: Union[str, Sequence[str], None] = 'f9a0b1c2d3e4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # An app boot that ran before this migration (main.py create_all, development / test) may
    # already have made the tables from the models — with the same columns and indexes. Leave them.
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('property_documents'):
        op.create_table(
            'property_documents',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('property_id', sa.String(), nullable=False),
            sa.Column('kind', sa.String(length=32), nullable=False),
            sa.Column('title', sa.String(length=160), nullable=True),
            sa.Column('original_filename', sa.String(length=255), nullable=True),
            sa.Column('mime_type', sa.String(length=100), nullable=False),
            sa.Column('file_size', sa.Integer(), nullable=False),
            sa.Column('sha256', sa.String(length=64), nullable=False),
            sa.Column('storage_key', sa.String(length=255), nullable=True),
            sa.Column('visibility', sa.String(length=16), nullable=False),
            sa.Column('uploaded_by_user_id', sa.String(), nullable=True),
            sa.Column('uploaded_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('deletion_reason', sa.String(length=48), nullable=True),
            sa.Column('availability_warning_sent_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('deletion_warning_sent_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('expectation_unmet_notified_at', sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(['property_id'], ['properties.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['uploaded_by_user_id'], ['users.id'], ondelete='SET NULL'),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_property_documents_property_id', 'property_documents',
                        ['property_id'], unique=False)
    if not inspector.has_table('property_document_events'):
        op.create_table(
            'property_document_events',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('document_id', sa.String(), nullable=False),
            sa.Column('event_type', sa.String(length=32), nullable=False),
            sa.Column('visibility', sa.String(length=16), nullable=False),
            sa.Column('listing_active', sa.Boolean(), nullable=False),
            sa.Column('effective_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('actor_user_id', sa.String(), nullable=True),
            sa.Column('acknowledged_consequences', sa.Boolean(), nullable=False),
            sa.Column('detail', sa.String(length=255), nullable=True),
            sa.ForeignKeyConstraint(['document_id'], ['property_documents.id'], ondelete='CASCADE'),
            sa.ForeignKeyConstraint(['actor_user_id'], ['users.id'], ondelete='SET NULL'),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_property_document_events_document_id', 'property_document_events',
                        ['document_id'], unique=False)
        op.create_index('ix_property_document_events_document_effective', 'property_document_events',
                        ['document_id', 'effective_at'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_property_document_events_document_effective',
                  table_name='property_document_events')
    op.drop_index('ix_property_document_events_document_id',
                  table_name='property_document_events')
    op.drop_table('property_document_events')
    # The table's append-only triggers (b0c1d2e3f4a5, or the model's guard after a create_all) went
    # with it; their function would be left behind.
    if op.get_bind().dialect.name == 'postgresql':
        op.execute('DROP FUNCTION IF EXISTS property_document_events_append_only()')
    op.drop_index('ix_property_documents_property_id', table_name='property_documents')
    op.drop_table('property_documents')
