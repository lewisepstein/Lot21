"""Add feature, prompt and baseline_prompt_tokens to gemini_usage (Usage Review page)

Revision ID: f3b8d2e6a1c4
Revises: e7a1c3d9f2b5
Create Date: 2026-12-31 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f3b8d2e6a1c4'
down_revision: Union[str, Sequence[str], None] = 'e7a1c3d9f2b5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('gemini_usage', sa.Column('feature', sa.String(60), nullable=True))
    op.add_column('gemini_usage', sa.Column('prompt', sa.String(200), nullable=True))
    op.add_column('gemini_usage', sa.Column('baseline_prompt_tokens', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column('gemini_usage', 'baseline_prompt_tokens')
    op.drop_column('gemini_usage', 'prompt')
    op.drop_column('gemini_usage', 'feature')
