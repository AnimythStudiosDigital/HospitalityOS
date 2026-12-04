"""Front desk hours per hotel, for "answered outside business hours"

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: Union[str, None] = "0016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("hotels", sa.Column("business_hours_start", sa.Integer(), nullable=False, server_default="9"))
    op.add_column("hotels", sa.Column("business_hours_end", sa.Integer(), nullable=False, server_default="18"))


def downgrade() -> None:
    op.drop_column("hotels", "business_hours_end")
    op.drop_column("hotels", "business_hours_start")
