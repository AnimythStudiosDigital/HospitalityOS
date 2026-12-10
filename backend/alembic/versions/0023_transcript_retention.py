"""Transcript retention: how long a hotel keeps what guests wrote

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: Union[str, None] = "0022"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("hotels", sa.Column("transcript_retention_days", sa.Integer(), nullable=True))
    op.add_column(
        "conversations",
        sa.Column("transcript_purged_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("conversations", "transcript_purged_at")
    op.drop_column("hotels", "transcript_retention_days")
