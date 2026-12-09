"""Booking inquiries may be incomplete

A guest who gives dates but not a guest count (or the reverse) and then
stops answering is still a lead. The dates and guest count become
nullable; `BookingInquiry.complete` says whether all three are present.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: Union[str, None] = "0018"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (("check_in_date", sa.Date()), ("check_out_date", sa.Date()),
            ("guest_count", sa.Integer()))


def upgrade() -> None:
    for name, type_ in _COLUMNS:
        op.alter_column("booking_inquiries", name, existing_type=type_, nullable=True)


def downgrade() -> None:
    # Incomplete inquiries cannot exist under the old schema. They did not
    # exist before this revision either, so removing them restores it.
    op.execute(
        "DELETE FROM booking_inquiries WHERE check_in_date IS NULL "
        "OR check_out_date IS NULL OR guest_count IS NULL"
    )
    for name, type_ in _COLUMNS:
        op.alter_column("booking_inquiries", name, existing_type=type_, nullable=False)
