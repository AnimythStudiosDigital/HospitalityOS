"""WhatsApp: ask a guest to write back when the 24-hour window has closed

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: Union[str, None] = "0019"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("reopen_sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "conversations", sa.Column("reopen_external_id", sa.String(128), nullable=True)
    )
    op.create_index(
        "ix_conversations_reopen_external_id", "conversations", ["reopen_external_id"]
    )
    op.add_column("channel_inbound", sa.Column("reply_to", sa.String(128), nullable=True))


def downgrade() -> None:
    # A held reply means nothing without the request that holds it: back to
    # what the old code would have recorded.
    op.execute(
        "UPDATE messages SET delivery_status = 'failed', delivery_error = "
        "'outside WhatsApp''s 24-hour window: never sent' "
        "WHERE delivery_status = 'held'"
    )
    op.execute("UPDATE channel_inbound SET kind = 'text' WHERE kind = 'reopen'")
    op.drop_column("channel_inbound", "reply_to")
    op.drop_index("ix_conversations_reopen_external_id", table_name="conversations")
    op.drop_column("conversations", "reopen_external_id")
    op.drop_column("conversations", "reopen_sent_at")
