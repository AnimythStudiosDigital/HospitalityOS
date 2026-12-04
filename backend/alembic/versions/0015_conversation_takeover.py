"""Staff takeover: who is handling a conversation, and since when

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-04

A staff reply used to leave the AI answering the guest over the staff
member. While taken_over_by_user_id is set, the AI says nothing.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: Union[str, None] = "0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("taken_over_by_user_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "conversations",
        sa.Column("taken_over_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("conversations", "taken_over_at")
    op.drop_column("conversations", "taken_over_by_user_id")
