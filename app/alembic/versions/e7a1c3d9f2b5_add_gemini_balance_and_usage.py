"""Add gemini_balance and gemini_usage tables (Gemini balance estimate)

Revision ID: e7a1c3d9f2b5
Revises: d5e9f3a8b4c6
Create Date: 2026-12-15 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e7a1c3d9f2b5'
down_revision: Union[str, Sequence[str], None] = 'd5e9f3a8b4c6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'gemini_balance',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('balance_usd', sa.Numeric(12, 2), nullable=False),
        sa.Column('set_by', sa.String(255), nullable=True),
        sa.Column('set_on', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'gemini_usage',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('created_on', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('model', sa.String(100), nullable=False),
        sa.Column('prompt_tokens', sa.Integer(), nullable=False),
        sa.Column('cached_tokens', sa.Integer(), nullable=False),
        sa.Column('output_tokens', sa.Integer(), nullable=False),
        sa.Column('image_tokens', sa.Integer(), nullable=False),
        sa.Column('images', sa.Integer(), nullable=False),
        sa.Column('cost_usd', sa.Numeric(12, 6), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_gemini_usage_created_on', 'gemini_usage', ['created_on'])


def downgrade() -> None:
    op.drop_index('ix_gemini_usage_created_on', table_name='gemini_usage')
    op.drop_table('gemini_usage')
    op.drop_table('gemini_balance')
