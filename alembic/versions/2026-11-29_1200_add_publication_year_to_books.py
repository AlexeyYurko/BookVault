"""add publication year to books

Revision ID: 7b4f0c2a9d31
Revises: 2e25de2b374b
Create Date: 2026-11-29 12:00:00.000000

"""
from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '7b4f0c2a9d31'
down_revision: Union[str, Sequence[str], None] = '2e25de2b374b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('books', sa.Column('publication_year', sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('books', 'publication_year')
