"""Record the query retrieval actually ran

Revision ID: 0010
Revises: 0009
Create Date: 2026-09-09

A follow-up fragment is rewritten into a standalone question before it
reaches the retriever ("for a single bed" -> "what are the rates for
suites for a single bed"). Without storing the rewrite, a wrong answer is
undebuggable: the transcript shows what the guest typed, the citations
show what was found, and nothing explains how one led to the other.

ONE COLUMN, NOT TWO. The original is already messages.content; storing it
again would give two copies that can disagree. NULL here means the guest's
own words went to the retriever - which also records that the heuristic
did not fire, for free.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: Union[str, None] = "0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "messages",
        sa.Column("retrieval_query", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("messages", "retrieval_query")
