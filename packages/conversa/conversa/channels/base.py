"""
The channel adapter interface: how a guest's message gets in, and how a
reply gets back out, for every channel.

One conversation pipeline (dialog/, rag/) answers every guest. A channel is
only the transport around it, and every channel answers the same four
questions, which is what this interface is:

  1. What did the guest send?            -> InboundMessage, normalised
  2. Who is this guest on this channel?  -> InboundMessage.sender_ref
  3. Can we send to them right now?      -> ChannelAdapter.can_send
  4. Send this text to them.             -> ChannelAdapter.send

Two kinds of channel, and the difference matters for failure handling:

  PULL  the guest's own client fetches replies (the web widget: the reply
        rides back on the HTTP response, and staff replies are picked up
        by its polling). There is nothing to deliver and nothing to fail
        in delivery; `send` is never called.
  PUSH  replies must be sent to the guest by us (WhatsApp). Sending can
        fail, can be refused by policy (WhatsApp's 24-hour window), and is
        confirmed later by delivery callbacks. Every outcome is recorded
        on the message, never swallowed.

Adapters know nothing about hotels' data, retrieval or models. The service
that ties a channel to the pipeline lives with the receptionist module.
"""
from __future__ import annotations

import abc
import enum
from dataclasses import dataclass, field
from datetime import datetime

from conversa.dialog.models import Channel, Conversation


class InboundKind(str, enum.Enum):
    text = "text"
    # Anything the pipeline cannot read: an image, a voice note, a location,
    # a sticker. Recorded and handed to staff, never dropped.
    unsupported = "unsupported"
    # The guest tapped the button on our "please write back" message (see
    # ChannelAdapter.ask_to_reopen). They want the replies we are holding,
    # not an answer to the button's words: recorded, never answered.
    reopen = "reopen"


@dataclass(frozen=True)
class InboundMessage:
    """One guest message, the same shape whatever channel it came in on."""

    channel: Channel
    hotel_id: int | None
    # The channel's own id for this message (WhatsApp's wamid). The
    # idempotency key: the same id arriving twice is the same message.
    # None on channels that have no such id (the web widget).
    external_id: str | None
    # Who sent it, in the channel's terms: a WhatsApp number (wa_id). None
    # on the web widget, where the conversation token identifies the guest.
    sender_ref: str | None
    text: str
    kind: InboundKind = InboundKind.text
    # What the guest sent when kind is unsupported ("image", "audio"...).
    original_type: str | None = None
    received_at: datetime | None = None
    # Web only: the conversation the guest is continuing, already
    # authorised by its token.
    conversation_id: int | None = None
    profile_name: str | None = None


class DeliveryStatus(str, enum.Enum):
    """Where an outbound message stands. Stored on the message.

    Ordered: a later callback never moves a message backwards (WhatsApp
    can deliver 'delivered' after 'read'). `failed` is terminal for that
    attempt; whether it is worth retrying is in `SendResult.retryable`.
    """

    pending = "pending"
    # Written, but the channel will not take it yet: WhatsApp's 24-hour
    # window is closed and we have asked the guest to write back. Sent
    # when they do. Not retried on a timer - only the guest can open it.
    held = "held"
    sent = "sent"
    delivered = "delivered"
    read = "read"
    failed = "failed"


STATUS_ORDER = {
    DeliveryStatus.pending: 0,
    DeliveryStatus.sent: 1,
    DeliveryStatus.delivered: 2,
    DeliveryStatus.read: 3,
}


@dataclass(frozen=True)
class SendCheck:
    """Whether a free-form message may be sent now, and if not, why."""

    allowed: bool
    reason: str | None = None
    # Not allowed now, but the adapter can ask the guest to reopen the
    # conversation (ask_to_reopen), after which it will be.
    reopenable: bool = False


@dataclass(frozen=True)
class SendResult:
    ok: bool
    # The channel's id for the sent message; delivery callbacks name it.
    external_id: str | None = None
    error: str | None = None
    # A network failure or a 5xx is worth trying again; a refusal (bad
    # number, window closed, policy) is not.
    retryable: bool = False
    attempts: int = 1


@dataclass(frozen=True)
class FetchedMedia:
    """A guest's attachment, downloaded - or why not."""

    ok: bool
    content: bytes | None = None
    mime_type: str | None = None
    error: str | None = None
    # Network trouble or a 5xx: try again later. Not: gone, refused, too big.
    retryable: bool = False
    # Bigger than we keep (settings.whatsapp_media_max_bytes).
    too_large: bool = False
    size: int | None = None


@dataclass
class DeliveryUpdate:
    """A delivery callback, normalised: message `external_id` is now `status`."""

    external_id: str
    status: DeliveryStatus
    at: datetime | None = None
    error: str | None = None
    raw_errors: list = field(default_factory=list)


class ChannelAdapter(abc.ABC):
    channel: Channel
    #: True for channels we must send replies to (see the module docstring).
    push: bool

    def can_send(self, conversation: Conversation, *, now: datetime) -> SendCheck:
        """Policy check before a free-form send. Pull channels: always."""
        return SendCheck(True)

    @abc.abstractmethod
    async def send(self, *, account: str | None, to: str, text: str) -> SendResult:
        """Deliver `text` to the guest `to`, from the hotel's `account` on
        this channel (its WhatsApp phone_number_id). Never raises for a
        delivery failure: the result says what happened, so the caller can
        record it."""

    async def ask_to_reopen(
        self, *, account: str | None, to: str, hotel_name: str, language: str
    ) -> SendResult:
        """Ask a guest we may not message freely to write back, so the
        replies waiting for them can be sent. Only for channels whose
        can_send returns `reopenable`; others never get here."""
        return SendResult(False, error=f"{self.channel.value} cannot ask a guest to write back")

    async def fetch_media(self, *, account: str | None, media_ref: str) -> FetchedMedia:
        """Download an attachment the guest sent, by the channel's own id
        for it. Never raises for a download failure."""
        return FetchedMedia(False, error=f"{self.channel.value} has no attachments to fetch")
