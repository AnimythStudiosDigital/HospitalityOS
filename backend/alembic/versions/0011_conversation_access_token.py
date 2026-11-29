"""Guest access token on conversations

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-30

Conversation ids are sequential, and GET /conversations/{id} was guarded
only by knowing the id, so every transcript was readable by counting. The
widget now holds a random token issued when its conversation starts; only
its SHA-256 is stored (see conversa/dialog/access.py).

NO BACKFILL, deliberately. Existing rows keep NULL, which makes them
unreachable from the public widget. Inventing a token for them would be
pointless - nobody holds it - and staff still see every one of them
through the dashboard. The cost: a widget tab left open across the deploy
loses its live updates and has to start a new conversation.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: Union[str, None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("access_token_hash", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("conversations", "access_token_hash")
