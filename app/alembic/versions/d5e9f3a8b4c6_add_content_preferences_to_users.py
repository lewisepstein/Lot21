"""Add content_preferences column to users table

Revision ID: d5e9f3a8b4c6
Revises: c4d8e1f2a7b3
Create Date: 2026-11-27 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd5e9f3a8b4c6'
down_revision: Union[str, Sequence[str], None] = 'c4d8e1f2a7b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('users', sa.Column('content_preferences', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('users', 'content_preferences')
