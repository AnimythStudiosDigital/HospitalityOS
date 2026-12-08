"""Channels: WhatsApp routing, inbound durability, delivery status

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: Union[str, None] = "0017"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("hotels", sa.Column("whatsapp_phone_number_id", sa.String(64), nullable=True))
    op.create_unique_constraint(
        "hotels_whatsapp_phone_number_id_key", "hotels", ["whatsapp_phone_number_id"]
    )

    op.add_column("conversations", sa.Column("external_ref", sa.String(64), nullable=True))
    op.add_column(
        "conversations",
        sa.Column("last_inbound_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_conversations_channel_ref", "conversations",
        ["hotel_id", "channel", "external_ref"],
    )

    op.add_column("messages", sa.Column("external_id", sa.String(128), nullable=True))
    op.create_unique_constraint("messages_external_id_key", "messages", ["external_id"])
    op.add_column("messages", sa.Column("delivery_status", sa.String(16), nullable=True))
    op.add_column("messages", sa.Column("delivery_error", sa.Text(), nullable=True))
    op.add_column("messages", sa.Column("delivery_attempts", sa.Integer(), nullable=True))
    op.add_column(
        "messages",
        sa.Column("delivery_updated_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "channel_inbound",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("external_id", sa.String(128), nullable=False),
        sa.Column("hotel_id", sa.Integer(),
                  sa.ForeignKey("hotels.id", ondelete="CASCADE"), nullable=True),
        sa.Column("channel_account", sa.String(64), nullable=True),
        sa.Column("sender_ref", sa.String(64), nullable=False),
        sa.Column("profile_name", sa.String(200), nullable=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("original_type", sa.String(32), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("conversation_id", sa.Integer(),
                  sa.ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("channel", "external_id", name="uq_channel_inbound_external"),
    )
    op.create_index("ix_channel_inbound_hotel_id", "channel_inbound", ["hotel_id"])


def downgrade() -> None:
    op.drop_index("ix_channel_inbound_hotel_id", table_name="channel_inbound")
    op.drop_table("channel_inbound")
    for column in ("delivery_updated_at", "delivery_attempts", "delivery_error",
                   "delivery_status"):
        op.drop_column("messages", column)
    op.drop_constraint("messages_external_id_key", "messages", type_="unique")
    op.drop_column("messages", "external_id")
    op.drop_index("ix_conversations_channel_ref", table_name="conversations")
    op.drop_column("conversations", "last_inbound_at")
    op.drop_column("conversations", "external_ref")
    op.drop_constraint("hotels_whatsapp_phone_number_id_key", "hotels", type_="unique")
    op.drop_column("hotels", "whatsapp_phone_number_id")
