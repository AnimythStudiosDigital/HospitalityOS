"""How many rooms of each type a hotel has

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-03

Optional, so existing hotels are unchanged until they fill it in at Setup.
When every room type has a count, the generated rate overview states the
hotel's total number of rooms, which nothing in the knowledge base could
say before.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: Union[str, None] = "0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("room_types", sa.Column("room_count", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("room_types", "room_count")
