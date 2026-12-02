"""Verify with VeriFi: source excerpts and receipts.

Revision ID: d7a1c3e5f9b2
Revises: c2f4a7e91b3d
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd7a1c3e5f9b2'
down_revision: Union[str, Sequence[str], None] = 'c2f4a7e91b3d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'source_fetches',
        sa.Column('document_id', sa.String(), sa.ForeignKey('documents.document_id', ondelete='CASCADE'), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('sha256', sa.String(), nullable=True),
        sa.Column('byte_count', sa.Integer(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('fetched_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('document_id'),
    )
    op.create_table(
        'source_excerpts',
        sa.Column('excerpt_id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('document_id', sa.String(), sa.ForeignKey('documents.document_id', ondelete='CASCADE'), nullable=False),
        sa.Column('element', sa.String(), nullable=False),
        sa.Column('context_ref', sa.String(), nullable=False),
        sa.Column('period_start', sa.Date(), nullable=True),
        sa.Column('period_end', sa.Date(), nullable=True),
        sa.Column('instant', sa.Date(), nullable=True),
        sa.Column('dimensions', sa.JSON(), nullable=False),
        sa.Column('unit_ref', sa.String(), nullable=True),
        sa.Column('decimals', sa.String(), nullable=True),
        sa.Column('raw_value', sa.Text(), nullable=False),
        sa.Column('raw_line', sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint('excerpt_id'),
    )
    op.create_index('ix_source_excerpts_document_id', 'source_excerpts', ['document_id'])
    op.create_index('ix_source_excerpts_doc_element', 'source_excerpts', ['document_id', 'element'])

    op.create_table(
        'verification_receipts',
        sa.Column('receipt_id', sa.String(), nullable=False),
        sa.Column('owner_user_id', sa.String(), nullable=True),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('content_sha256', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('revoked_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('receipt_id'),
    )
    op.create_index('ix_verification_receipts_owner_user_id', 'verification_receipts', ['owner_user_id'])


def downgrade() -> None:
    op.drop_table('verification_receipts')
    op.drop_table('source_excerpts')
    op.drop_table('source_fetches')
