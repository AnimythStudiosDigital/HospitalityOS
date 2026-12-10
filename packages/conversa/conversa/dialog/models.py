"""
Conversation models: the guest-facing transcript and its AI telemetry.

Scoped to the receptionist module. Conversations foreign-key into platform
data (hotels, guests); that direction is allowed, the reverse is not.
"""
from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from conversa.core.db import Base


class Channel(str, enum.Enum):
    website = "website"
    whatsapp = "whatsapp"


class ConversationStatus(str, enum.Enum):
    active = "active"
    escalated = "escalated"
    resolved = "resolved"


class ConversationResolution(str, enum.Enum):
    """Why a conversation was closed. Required when resolving, so the queue's
    Done list says what happened rather than only that something did."""

    answered = "answered"
    booked = "booked"
    lost = "lost"
    spam = "spam"
    # Closed by `make conversations-expire`, never by a person (staff
    # cannot choose these): see receptionist/services/expiry.py.
    #   no_reply    staff answered and the guest never wrote back
    #   unanswered  the guest was waiting for a person and nobody replied -
    #               a miss, and counted as one in analytics
    no_reply = "no_reply"
    unanswered = "unanswered"


#: Resolutions only the expiry job writes.
SYSTEM_RESOLUTIONS = frozenset({ConversationResolution.no_reply, ConversationResolution.unanswered})


class Sender(str, enum.Enum):
    guest = "guest"
    ai = "ai"
    staff = "staff"


class AiPurpose(str, enum.Enum):
    chat = "chat"
    classification = "classification"
    embedding = "embedding"
    # Added in Slice D (migration 0004). Translation is the highest-volume
    # model call once Nepali is live, so it gets its own bucket rather than
    # being hidden inside 'classification'.
    translation = "translation"


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    hotel_id: Mapped[int] = mapped_column(
        ForeignKey("hotels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Nullable: a website visitor has no phone number and therefore no guest
    # record. WhatsApp (Slice F) is where guests actually get identified.
    guest_id: Mapped[int | None] = mapped_column(
        ForeignKey("guests.id", ondelete="SET NULL"), nullable=True, index=True
    )
    channel: Mapped[Channel] = mapped_column(
        Enum(Channel, name="conversation_channel",
             values_callable=lambda e: [m.value for m in e]),
        nullable=False, default=Channel.website,
    )
    status: Mapped[ConversationStatus] = mapped_column(
        Enum(ConversationStatus, name="conversation_status",
             values_callable=lambda e: [m.value for m in e]),
        nullable=False, default=ConversationStatus.active,
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Why this was escalated (US-4). NULL means the guest asked for a
    # human themselves, which is both the historical case and the correct
    # reading of every row that predates automatic escalation.
    escalation_trigger: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )
    escalation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A staff member has taken the conversation over: the AI says nothing
    # until they hand it back. NULL means the AI is answering. Set by "Take
    # over" or by the first staff reply; see services/staff.py.
    taken_over_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    taken_over_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Set with status=resolved; cleared on reopening. A plain string, not a
    # database enum: adding a reason later must not need a migration that
    # rewrites a type.
    resolution: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # SHA-256 of the guest's access token. See conversa/dialog/access.py:
    # the id is sequential, so this - not the id - is what lets a widget
    # read its own transcript. NULL means no token was ever issued.
    access_token_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    # Push channels (WhatsApp): who the guest is on that channel - their
    # WhatsApp number - so replies can be sent and their next message finds
    # this conversation. Stored here, scoped to the hotel by the row, rather
    # than on the platform-wide guests table: a phone number must never
    # become a key that links one hotel's guest to another's.
    external_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # When the guest last wrote on a push channel. WhatsApp allows free-form
    # replies only within 24 hours of it; see channels/whatsapp.py.
    last_inbound_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # When we last asked the guest to write back because a reply was ready
    # but the 24-hour window had closed (the reopen template), and that
    # message's id. A request later than last_inbound_at is still waiting:
    # no second one is sent until the guest has written.
    reopen_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reopen_external_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, index=True
    )
    # When the hotel's retention setting removed this transcript: its
    # messages, attachments and anything identifying the guest. The row
    # stays, so counts, outcomes and model costs still add up.
    transcript_purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        Index("ix_conversations_channel_ref", "hotel_id", "channel", "external_ref"),
    )

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.id",
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    sender: Mapped[Sender] = mapped_column(
        Enum(Sender, name="message_sender",
             values_callable=lambda e: [m.value for m in e]),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Always "en" for Slice C. Slice D populates this from real detection
    # rather than assumption, which is why it is stored per message and not
    # once per conversation - guests switch language mid-thread.
    language_detected: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # The query retrieval actually ran, when it differs from `content`.
    # NULL means the guest's own words were searched - which also records
    # that the contextualisation heuristic did not fire. See
    # conversa/dialog/contextualise.py.
    retrieval_query: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Stamped by the application when the row is INSERTED, not by Postgres.
    # now() in Postgres is the time the TRANSACTION began, and a guest's
    # message and the AI's reply are written in one transaction - so until
    # 9 Dec 2026 every AI reply carried its guest message's timestamp to
    # the microsecond, and "replied within a minute" counted them all as
    # instant. Rows from before then still do; analytics treats an exactly
    # equal pair as untimed. The server default stays for rows written
    # outside the ORM.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
        default=lambda: datetime.now(timezone.utc),
    )
    # The channel's own id for this message: WhatsApp's wamid, inbound or
    # outbound. Unique, which is what makes a retried webhook harmless and
    # lets a delivery callback find the message it is about.
    external_id: Mapped[str | None] = mapped_column(
        String(128), nullable=True, unique=True
    )
    # Outbound on a push channel only (conversa.channels.base.DeliveryStatus):
    # pending, held (waiting for the guest to reopen WhatsApp's window),
    # sent, delivered, read or failed. NULL for guest messages and
    # for anything on the web widget, where the guest's client fetches it.
    delivery_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Why it failed, in words staff can act on ("outside WhatsApp's 24-hour
    # window"). Kept after a later success, until the next attempt.
    delivery_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    delivery_attempts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    delivery_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")


class ChannelInbound(Base):
    """Every message a push channel delivered to us, stored BEFORE any work.

    The webhook writes this row and commits it before the pipeline runs,
    so a model outage, a crash or a deploy mid-request cannot lose what a
    guest wrote: an unprocessed row is picked up by the next webhook or by
    `make channels-retry`. (channel, external_id) is unique - the same
    message delivered twice, as Meta does when unsure, is stored once.
    """

    __tablename__ = "channel_inbound"
    __table_args__ = (
        UniqueConstraint("channel", "external_id", name="uq_channel_inbound_external"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # NULL when the message was for a number no hotel has claimed: kept, not
    # discarded, so a misconfigured hotel can be found and fixed.
    hotel_id: Mapped[int | None] = mapped_column(
        ForeignKey("hotels.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # The business number it was sent to (Meta's phone_number_id).
    channel_account: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sender_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    profile_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    original_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # The id of our message this one answers, when the channel says (a tap
    # on a button of ours carries it). How a tap on the reopen template
    # finds the conversation whose replies are waiting.
    reply_to: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # An attachment, as the channel described it: {"id", "mime_type",
    # "sha256", "filename"}. Stored with the row, so a download that fails
    # or never starts can be tried again from what the webhook said.
    media: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # received -> processed, or limited (recorded in the conversation but
    # not answered: the sender was over their rate limit). Stored directly
    # as unroutable (no hotel) or ignored (a reaction). A row left at
    # received with an error is retried.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="received")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ChannelMedia(Base):
    """A photo, voice note, video or document a guest sent, kept for staff.

    Downloaded after the guest's message is recorded and answered, never
    before: a slow or failed download must not delay the reply or lose the
    message. Served only to staff of the hotel (see the staff routes), and
    deleted with the message.
    """

    __tablename__ = "channel_media"

    id: Mapped[int] = mapped_column(primary_key=True)
    hotel_id: Mapped[int] = mapped_column(
        ForeignKey("hotels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    message_id: Mapped[int] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    # The channel's id for the file (WhatsApp media id).
    media_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    # image, audio, video, document, sticker.
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, deferred=True)
    # pending -> stored, or failed (retried while retryable), too_large,
    # gone (the channel no longer has it). See channels/service.py.
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    stored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AiRequest(Base):
    """One row per model call: the raw material for NFR-4 cost tracking."""

    __tablename__ = "ai_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=True, index=True,
    )
    model_used: Mapped[str] = mapped_column(String(120), nullable=False)
    purpose: Mapped[AiPurpose] = mapped_column(
        Enum(AiPurpose, name="ai_request_purpose",
             values_callable=lambda e: [m.value for m in e]),
        nullable=False, default=AiPurpose.chat,
    )
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Nullable on purpose: unset pricing yields NULL, never a made-up number.
    cost_estimate: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Which chunks fed this answer. NFR-7 requires every AI answer to be
    # traceable to its source knowledge, and DATABASE_DESIGN.md anticipates
    # exactly this column.
    retrieved_chunk_ids: Mapped[list[int] | None] = mapped_column(JSON, nullable=True)
    # Names the provider that failed, when this turn ran on deterministic
    # rules because a model call did not succeed. NULL means the turn ran
    # normally - including when no provider is configured at all, which is a
    # deliberate setting rather than a failure.
    degraded_from: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Indexed: the dashboard asks "did anything degrade in the last 15
    # minutes" on every 5s poll. Declared here as well as in migration
    # 0006 so the models stay the honest description of the schema.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
        index=True,
    )
