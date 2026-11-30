"""Per-hotel allowlist of sites that may embed the guest chat

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-01

The guest widget at /widget could be framed by any website, for any hotel
id. A hotel can now list its own sites; the frontend sends them as that
hotel's CSP frame-ancestors. Existing hotels get an empty list, which keeps
today's behaviour (any site) until they choose.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: Union[str, None] = "0011"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "hotels",
        sa.Column("embed_domains", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    op.drop_column("hotels", "embed_domains")
