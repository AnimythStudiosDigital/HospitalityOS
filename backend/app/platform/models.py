"""
Platform data models — shared by every HospitalityOS module.

Slice A scope: the hotel profile and the manual room/rate/policy data a
staff member enters during setup (US-5). Every table carries hotel_id so
tenant scoping (NFR-3) is enforceable on the row.
"""
from __future__ import annotations

import enum
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Float,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from conversa.core.db import Base


class PolicyCategory(str, enum.Enum):
    """Fixed set from DATABASE_DESIGN.md — staff pick one, they don't invent them."""

    checkin_checkout = "checkin_checkout"
    cancellation = "cancellation"
    pets = "pets"
    payment = "payment"
    other = "other"


class Hotel(Base):
    __tablename__ = "hotels"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # `description` is not in the original DATABASE_DESIGN.md table list;
    # added for Slice A because staff need somewhere to describe the
    # property, and it doubles as RAG source material later.
    description: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(String(120))
    address: Mapped[str | None] = mapped_column(Text)
    phone: Mapped[str | None] = mapped_column(String(40))
    whatsapp_number: Mapped[str | None] = mapped_column(String(40))
    # Meta's id for this hotel's WhatsApp business number. Inbound webhooks
    # name it; it is how a message is routed to the right hotel. Unique: one
    # number belongs to one hotel. Set by the platform admin, not by staff.
    whatsapp_phone_number_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True
    )
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="NPR", server_default="NPR"
    )
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Asia/Kathmandu",
        server_default="Asia/Kathmandu",
    )
    # Websites allowed to show this hotel's guest chat in a frame, as CSP
    # host-sources ("www.example.com", "*.example.com", "https://x.com").
    # Empty means any site may - the behaviour before the list existed.
    # Validated in schemas.normalise_embed_domain: these end up in a
    # response header.
    # When the front desk is staffed, in the hotel's own timezone, as whole
    # hours [start, end). Analytics counts enquiries answered outside these
    # hours - the ones a small hotel would otherwise have missed.
    business_hours_start: Mapped[int] = mapped_column(
        Integer, nullable=False, default=9, server_default="9"
    )
    business_hours_end: Mapped[int] = mapped_column(
        Integer, nullable=False, default=18, server_default="18"
    )
    embed_domains: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]"
    )
    # How many days a closed conversation's transcript is kept before
    # `make transcripts-purge` removes what the guest and the assistant
    # wrote. NULL keeps it. Set only through PUT .../retention, never the
    # setup form's save, which would reset it on every autosave.
    transcript_retention_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Per-hotel overrides of CHAT_PER_HOTEL_PER_DAY and
    # AI_COST_PER_HOTEL_PER_MONTH (conversa/core/config.py). NULL = the
    # default. Set by a platform admin only, through PUT .../limits.
    daily_message_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    monthly_ai_cost_limit: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    room_types: Mapped[list["RoomType"]] = relationship(
        back_populates="hotel",
        cascade="all, delete-orphan",
        order_by="RoomType.id",
    )
    policies: Mapped[list["HotelPolicy"]] = relationship(
        back_populates="hotel",
        cascade="all, delete-orphan",
        order_by="HotelPolicy.id",
    )


class RoomType(Base):
    __tablename__ = "room_types"

    id: Mapped[int] = mapped_column(primary_key=True)
    hotel_id: Mapped[int] = mapped_column(
        ForeignKey("hotels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    # Numeric, not float — these are prices. NPR per night.
    base_rate: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    max_occupancy: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    # How many rooms of this type the hotel has. Optional: None until the
    # hotel says, and then the rate overview states the hotel's total.
    # Without it no passage said how many rooms a hotel has, so "how many
    # rooms do you have?" was refused (measured on the demo, 3 Dec).
    room_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Python attribute is `amenities`; the DB column keeps the name the
    # design doc specifies (`amenities_json`).
    amenities: Mapped[list[str]] = mapped_column(
        "amenities_json", JSON, nullable=False, default=list
    )

    hotel: Mapped["Hotel"] = relationship(back_populates="room_types")


class HotelPolicy(Base):
    __tablename__ = "hotel_policies"

    id: Mapped[int] = mapped_column(primary_key=True)
    hotel_id: Mapped[int] = mapped_column(
        ForeignKey("hotels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    category: Mapped[PolicyCategory] = mapped_column(
        Enum(
            PolicyCategory,
            name="policy_category",
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
    )
    content_text: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    hotel: Mapped["Hotel"] = relationship(back_populates="policies")


# conversations.taken_over_by_user_id (conversa/dialog/models.py) references
# the users table. Registered here, with the other platform tables, so the
# foreign key resolves in any process that loads the models - not only one
# that happened to import the auth code first. CI's R5 step runs alone and
# failed on exactly that (4 Dec).
from app.platform import users as _users  # noqa: E402,F401
