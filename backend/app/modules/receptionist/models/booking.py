"""
Booking inquiries: the structured record extracted from a guest conversation.

An inquiry is a lead, not a reservation. The MVP has no inventory locking
and no payment, so this records what the guest asked for and leaves staff to
follow up (US-8). `status` tracks that follow-up, not the stay.

An inquiry can be INCOMPLETE: the guest asked to book and gave some of the
details (dates but no guest count, say), then stopped answering. It is
saved anyway, because it is still a lead - on WhatsApp staff have the
guest's number - and it fills in if the guest comes back. `complete` says
which; the dates and guest count are only guaranteed when it is true.
"""
from __future__ import annotations

import enum
from datetime import date, datetime

from sqlalchemy import Date, DateTime, Enum, ForeignKey, Integer, String, Text, and_, func
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from conversa.core.db import Base


class InquiryStatus(str, enum.Enum):
    new = "new"
    contacted = "contacted"
    confirmed = "confirmed"
    lost = "lost"


class BookingInquiry(Base):
    __tablename__ = "booking_inquiries"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    hotel_id: Mapped[int] = mapped_column(
        ForeignKey("hotels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    guest_id: Mapped[int | None] = mapped_column(
        ForeignKey("guests.id", ondelete="SET NULL"), nullable=True
    )

    check_in_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    check_out_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    guest_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    room_type_preference: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )

    status: Mapped[InquiryStatus] = mapped_column(
        Enum(InquiryStatus, name="inquiry_status",
             values_callable=lambda e: [m.value for m in e]),
        nullable=False, default=InquiryStatus.new,
    )
    # What the guest actually typed. Extraction is a model output and can be
    # subtly wrong; staff need the original wording to sanity-check dates
    # before they call anyone back.
    raw_request: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    conversation = relationship("Conversation")

    @hybrid_property
    def complete(self) -> bool:
        return (
            self.check_in_date is not None
            and self.check_out_date is not None
            and self.guest_count is not None
        )

    @complete.inplace.expression
    @classmethod
    def _complete_expression(cls):
        return and_(
            cls.check_in_date.is_not(None),
            cls.check_out_date.is_not(None),
            cls.guest_count.is_not(None),
        )

    @property
    def missing(self) -> list[str]:
        """The details still needed, by slot name (as booking.REQUIRED_SLOTS)."""
        return [
            name for name in ("check_in_date", "check_out_date", "guest_count")
            if getattr(self, name) is None
        ]

    @property
    def nights(self) -> int | None:
        if self.check_in_date is None or self.check_out_date is None:
            return None
        return (self.check_out_date - self.check_in_date).days
