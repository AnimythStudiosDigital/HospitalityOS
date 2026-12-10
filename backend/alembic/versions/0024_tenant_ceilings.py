"""Per-hotel ceilings: guest messages a day, model spend a month

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: Union[str, None] = "0023"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("hotels", sa.Column("daily_message_limit", sa.Integer(), nullable=True))
    op.add_column("hotels", sa.Column("monthly_ai_cost_limit", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("hotels", "monthly_ai_cost_limit")
    op.drop_column("hotels", "daily_message_limit")
