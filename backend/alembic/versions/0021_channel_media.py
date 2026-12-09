"""Channels: keep the photos, voice notes and documents guests send

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: Union[str, None] = "0020"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("channel_inbound", sa.Column("media", sa.JSON(), nullable=True))
    op.create_table(
        "channel_media",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("hotel_id", sa.Integer(),
                  sa.ForeignKey("hotels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_id", sa.Integer(),
                  sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("media_ref", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=True),
        sa.Column("filename", sa.String(255), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("content", sa.LargeBinary(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("stored_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("message_id", name="channel_media_message_id_key"),
    )
    op.create_index("ix_channel_media_hotel_id", "channel_media", ["hotel_id"])


def downgrade() -> None:
    # The downloaded files go with the table; the messages that mention
    # them ("[image] ...") stay.
    op.drop_index("ix_channel_media_hotel_id", table_name="channel_media")
    op.drop_table("channel_media")
    op.drop_column("channel_inbound", "media")
