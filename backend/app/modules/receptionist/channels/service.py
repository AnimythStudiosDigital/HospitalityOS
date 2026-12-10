"""
Channels meet the pipeline: receive, record, answer, deliver, retry.

The rule this module exists to keep: A GUEST'S MESSAGE IS NEVER SILENTLY
LOST. For a push channel (WhatsApp) every step after receipt can fail, and
each failure has a defined, visible outcome:

  step                     if it fails
  -----------------------  ------------------------------------------------
  1 store (webhook)        nothing was stored: the webhook answers 500 and
                           Meta delivers it again later
  2 answer (pipeline)      the guest's message is recorded anyway, the
                           conversation goes to staff ("the assistant could
                           not answer"), and the guest is told a person
                           will reply
  3 even that fails        the stored row stays `received`, with the error;
                           the next webhook or `make channels-retry` runs it
  4 deliver the reply      recorded on the message: `pending` with the
                           error (retried by channels-retry), `held` (the
                           24-hour window is closed and the guest has been
                           asked to write back; sent when they do) or
                           `failed` with the reason (refused; retrying
                           cannot help)

Step 1 commits before step 2 starts, which is the whole design: what a
guest wrote is durable before any model, network or code that might fail
gets near it.

The web widget goes through `receive` too, but it is a pull channel: the
reply rides back on the HTTP response, so steps 1, 3 and 4 do not apply,
and a pipeline failure is a 503 the guest's widget shows and can retry.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import ratelimit
from conversa.channels.base import (
    STATUS_ORDER,
    ChannelAdapter,
    DeliveryStatus,
    DeliveryUpdate,
    InboundKind,
    InboundMessage,
)
from conversa.core.config import settings
from conversa.dialog.language import Language, detect
from conversa.dialog.models import (
    Channel,
    ChannelInbound,
    ChannelMedia,
    Conversation,
    ConversationStatus,
    Message,
    Sender,
)
from conversa.dialog.replies import ESCALATION_CONFIRMED
from app.modules.receptionist.channels.web import WebAdapter
from app.modules.receptionist.channels.whatsapp import IGNORED_TYPES, WhatsAppAdapter
from app.modules.receptionist.services import conversation as convo
from app.modules.receptionist.services import usage
from app.platform.models import Hotel

log = logging.getLogger(__name__)

_ADAPTERS: dict[Channel, ChannelAdapter] = {
    Channel.website: WebAdapter(),
    Channel.whatsapp: WhatsAppAdapter(),
}

#: Sent when the guest sends something the assistant cannot read.
UNSUPPORTED_REPLY: dict[Language, str] = {
    Language.en: (
        "I can only read text messages here, so I have passed this to a staff "
        "member. They can see this conversation and will reply here shortly."
    ),
    Language.ne_romanized: (
        "Ma yaha text message matra padhna sakchu, tyasaile staff lai pathaye. "
        "Wahaharu le chandai yahi jawaf dinu hunecha."
    ),
    Language.ne_devanagari: (
        "म यहाँ टेक्स्ट सन्देश मात्र पढ्न सक्छु, त्यसैले स्टाफलाई पठाएँ। "
        "उहाँहरूले चाँडै यहीँ जवाफ दिनुहुनेछ।"
    ),
}


#: Sent once when a sender goes over their limit. Later messages in the same
#: window are recorded but not answered, so a script cannot turn the
#: assistant into a bill - or into an endless reply loop with another bot.
TOO_FAST_REPLY: dict[Language, str] = {
    Language.en: (
        "You're sending messages faster than we can answer. Please wait a "
        "minute, then send your question again."
    ),
    Language.ne_romanized: (
        "Tapai le dherai chhito message pathaudai hunuhuncha. Kripaya ek "
        "minute parkhera aafno prashna feri pathaunu hola."
    ),
    Language.ne_devanagari: (
        "तपाईंले धेरै छिटो सन्देश पठाउँदै हुनुहुन्छ। कृपया एक मिनेट पर्खेर "
        "आफ्नो प्रश्न फेरि पठाउनुहोला।"
    ),
}


#: A stored message that has failed this often needs a person, not a retry.
MAX_INBOUND_ATTEMPTS = 10
#: Downloads of a guest's attachment tried before giving up on it.
MAX_MEDIA_ATTEMPTS = 5
#: A reply marked pending this recently may be mid-send by another request.
IN_FLIGHT = timedelta(seconds=60)


def adapter_for(channel: Channel) -> ChannelAdapter:
    return _ADAPTERS[channel]


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- receive: every channel ---------------------------------------------------


async def receive(
    db: AsyncSession, inbound: InboundMessage, *, conversation_id: int | None = None
) -> convo.ChatTurn:
    """One guest message through the pipeline. Caller commits.

    `conversation_id` overrides the message's own: a push channel finds the
    conversation from the sender, a pull channel brings it (token-checked).
    """
    return await convo.send_message(
        db,
        hotel_id=inbound.hotel_id,
        text=inbound.text,
        conversation_id=conversation_id or inbound.conversation_id,
        channel=inbound.channel,
        guest_external_id=inbound.external_id,
    )


# --- push channels: store first ---------------------------------------------


async def store_inbound(db: AsyncSession, channel: Channel, rows: list[dict]) -> list[int]:
    """Record each guest message once. Caller commits.

    Returns the ids of rows still waiting to be processed - new ones, and a
    redelivered one whose first processing never finished (that is how a
    Meta retry doubles as our retry). A redelivery of a processed message
    returns nothing: it is the same message, already answered.
    """
    if not rows:
        return []
    accounts = {r["channel_account"] for r in rows if r.get("channel_account")}
    hotels = {}
    if accounts:
        hotels = dict(
            (
                await db.execute(
                    select(Hotel.whatsapp_phone_number_id, Hotel.id).where(
                        Hotel.whatsapp_phone_number_id.in_(accounts)
                    )
                )
            ).all()
        )
    for row in rows:
        hotel_id = hotels.get(row.get("channel_account"))
        if hotel_id is None:
            status = "unroutable"
            log.warning(
                "whatsapp: message %s for phone_number_id %s, which no hotel has; "
                "stored as unroutable", row["external_id"], row.get("channel_account"),
            )
        elif row["kind"] == InboundKind.unsupported.value and row.get("original_type") in IGNORED_TYPES:
            status = "ignored"
        else:
            status = "received"
        await db.execute(
            insert(ChannelInbound)
            .values(channel=channel.value, hotel_id=hotel_id, status=status, attempts=0, **row)
            .on_conflict_do_nothing(constraint="uq_channel_inbound_external")
        )
    ids = [r["external_id"] for r in rows]
    return list(
        (
            await db.execute(
                select(ChannelInbound.id).where(
                    ChannelInbound.channel == channel.value,
                    ChannelInbound.external_id.in_(ids),
                    ChannelInbound.status == "received",
                ).order_by(ChannelInbound.id)
            )
        ).scalars()
    )


def _same_guest(hotel_id: int, channel: str, sender_ref: str):
    return (
        Conversation.hotel_id == hotel_id,
        Conversation.channel == Channel(channel),
        Conversation.external_ref == sender_ref,
    )


async def _conversation_for(db: AsyncSession, row: ChannelInbound) -> Conversation:
    """The guest's open conversation with this hotel on this channel, or a
    new one. A resolved conversation is not reopened by a new message: the
    queue shows it as a new enquiry, which is what it is.

    Except a tap on the reopen button: it belongs to the conversation that
    asked, resolved or not, and must not start a new enquiry of its own.
    """
    conversation = None
    if row.kind == InboundKind.reopen.value and row.reply_to:
        conversation = (
            await db.execute(
                select(Conversation).where(
                    *_same_guest(row.hotel_id, row.channel, row.sender_ref),
                    Conversation.reopen_external_id == row.reply_to,
                ).limit(1)
            )
        ).scalar_one_or_none()
    if conversation is None:
        conversation = (
            await db.execute(
                select(Conversation)
                .where(
                    *_same_guest(row.hotel_id, row.channel, row.sender_ref),
                    Conversation.status != ConversationStatus.resolved,
                )
                .order_by(Conversation.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    if conversation is None:
        conversation = Conversation(
            hotel_id=row.hotel_id, channel=Channel(row.channel),
            external_ref=row.sender_ref,
        )
        db.add(conversation)
    sent = row.sent_at or row.received_at or _now()
    if conversation.last_inbound_at is None or sent > conversation.last_inbound_at:
        conversation.last_inbound_at = sent
    await db.flush()
    # WhatsApp's window is per guest number, not per conversation: writing
    # in a new conversation reopens it for their resolved ones too, where a
    # late staff reply may be waiting.
    await db.execute(
        update(Conversation)
        .where(
            *_same_guest(row.hotel_id, row.channel, row.sender_ref),
            Conversation.id != conversation.id,
            (Conversation.last_inbound_at.is_(None)) | (Conversation.last_inbound_at < sent),
        )
        .values(last_inbound_at=sent)
        .execution_options(synchronize_session=False)
    )
    return conversation


async def _lock(db: AsyncSession, inbound_id: int) -> ChannelInbound | None:
    """The row, if it still needs processing and nobody else has it."""
    return (
        await db.execute(
            select(ChannelInbound)
            .where(ChannelInbound.id == inbound_id, ChannelInbound.status == "received")
            .with_for_update(skip_locked=True)
        )
    ).scalar_one_or_none()


def _guest_language(messages: list[Message], text: str) -> Language:
    found = detect(text).language if text else None
    if found is not None:
        return found
    for message in reversed(messages):
        if message.sender is Sender.guest and message.language_detected:
            try:
                return Language(message.language_detected)
            except ValueError:
                break
    return Language.en


async def _record_guest(
    db: AsyncSession, row: ChannelInbound
) -> tuple[Conversation, Language]:
    """Put the guest's message in their conversation, without the pipeline."""
    conversation = await _conversation_for(db, row)
    history = await convo.get_messages(db, conversation.id)
    language = _guest_language(history, row.text)
    content = row.text or f"[{row.original_type or 'message'}]"
    if row.kind == InboundKind.unsupported.value:
        content = f"[{row.original_type or 'message'}]" + (f" {row.text}" if row.text else "")
    db.add(Message(
        conversation_id=conversation.id, sender=Sender.guest, content=content,
        language_detected=language.value, external_id=row.external_id,
    ))
    return conversation, language


def _limits(row: ChannelInbound, per_day: int) -> tuple[ratelimit.Rule, ...]:
    sender = f"{row.hotel_id}:{row.sender_ref}"
    return (
        ratelimit.Rule(f"{row.channel}-sender-1m", sender,
                       settings.whatsapp_per_sender_per_minute, 60),
        ratelimit.Rule(f"{row.channel}-sender-1h", sender,
                       settings.whatsapp_per_sender_per_hour, 3600),
        # The same key the web chat uses: one ceiling per hotel, whichever
        # channel the messages come from.
        ratelimit.Rule("chat-hotel-1h", str(row.hotel_id),
                       settings.chat_per_hotel_per_hour, 3600),
        ratelimit.Rule("chat-hotel-1d", str(row.hotel_id), per_day, 86400),
    )


async def _record_limited(
    db: AsyncSession, row: ChannelInbound, *, tell_guest: bool
) -> Message | None:
    """Over the limit: record the message, run no model, and on the first
    refusal in the window tell the guest to slow down. Not escalated - a
    flood would otherwise bury the staff queue it is meant to protect."""
    conversation, language = await _record_guest(db, row)
    row.error = "rate limited: recorded, not answered"
    if not tell_guest or conversation.taken_over_by_user_id is not None:
        await db.flush()
        return None
    reply = Message(
        conversation_id=conversation.id, sender=Sender.ai,
        content=TOO_FAST_REPLY.get(language, TOO_FAST_REPLY[Language.en]),
        language_detected=language.value,
    )
    db.add(reply)
    await db.flush()
    return reply


async def _hand_to_staff(
    db: AsyncSession, row: ChannelInbound, *, trigger: str, reason: str,
    replies: dict[Language, str],
) -> Message | None:
    """Record the guest's message without the pipeline, flag the
    conversation for staff, and write the reply that tells the guest so."""
    conversation, language = await _record_guest(db, row)
    conversation.status = ConversationStatus.escalated
    conversation.resolved_at = None
    conversation.escalation_trigger = trigger
    conversation.escalation_reason = reason
    # Silent if a person already has it: they will answer, and the AI must
    # not talk over them (as in conversation.py, step 0a).
    if conversation.taken_over_by_user_id is not None:
        await db.flush()
        return None
    reply = Message(
        conversation_id=conversation.id, sender=Sender.ai,
        content=replies.get(language, replies[Language.en]),
        language_detected=language.value,
    )
    db.add(reply)
    await db.flush()
    return reply


async def process_inbound(db: AsyncSession, inbound_id: int) -> int | None:
    """Answer one stored guest message. Returns the id of the reply to
    deliver, if there is one. Commits.
    """
    row = await _lock(db, inbound_id)
    if row is None:
        await db.rollback()
        return None
    row.attempts += 1

    # Already recorded (a crash between recording and marking the row):
    # finish it rather than record the guest's message twice.
    if (
        await db.execute(select(Message.id).where(Message.external_id == row.external_id))
    ).scalar_one_or_none() is not None:
        return await _finish(db, row, None)

    # Counted once, on the first attempt: a retry is the same message.
    if row.attempts == 1:
        verdict = await ratelimit.check(
            *_limits(row, await usage.message_limit(db, row.hotel_id))
        )
        if not verdict.allowed:
            reply = await _record_limited(db, row, tell_guest=verdict.first_refusal)
            return await _finish(db, row, reply.id if reply else None, status="limited")

    if row.kind == InboundKind.reopen.value:
        # "Show me the reply": recorded, and handle_inbound sends what is
        # held. Not a question for the assistant, and not for staff either.
        await _record_guest(db, row)
        return await _finish(db, row, None)

    if row.kind == InboundKind.unsupported.value:
        reply = await _hand_to_staff(
            db, row, trigger="unsupported_message",
            reason=f"The guest sent a {row.original_type or 'message'} on WhatsApp, "
                   "which the assistant cannot read.",
            replies=UNSUPPORTED_REPLY,
        )
        await _expect_media(db, row)
        return await _finish(db, row, reply.id if reply else None)

    try:
        conversation = await _conversation_for(db, row)
        turn = await receive(
            db,
            InboundMessage(
                channel=Channel(row.channel), hotel_id=row.hotel_id,
                external_id=row.external_id, sender_ref=row.sender_ref, text=row.text,
            ),
            conversation_id=conversation.id,
        )
        reply_id = None
        if turn.reply:
            reply_id = (
                await db.execute(
                    select(Message.id)
                    .where(Message.conversation_id == conversation.id,
                           Message.sender == Sender.ai)
                    .order_by(Message.id.desc()).limit(1)
                )
            ).scalar_one_or_none()
        return await _finish(db, row, reply_id)
    except Exception as exc:  # noqa: BLE001 - every failure is handled below
        error = f"{type(exc).__name__}: {exc}"
        log.exception("whatsapp: pipeline failed for inbound %s", inbound_id)
        await db.rollback()

    # The pipeline failed. Record the guest's message and hand it to staff,
    # in a fresh transaction.
    try:
        row = await _lock(db, inbound_id)
        if row is None:
            await db.rollback()
            return None
        row.attempts += 1
        row.error = error
        reply = await _hand_to_staff(
            db, row, trigger="ai_unavailable",
            reason="The assistant could not answer this message "
                   f"({error[:200]}). A person needs to reply.",
            replies=ESCALATION_CONFIRMED,
        )
        return await _finish(db, row, reply.id if reply else None)
    except Exception as exc:  # noqa: BLE001
        log.exception("whatsapp: could not even record inbound %s", inbound_id)
        await db.rollback()
        await _note_failure(db, inbound_id, f"{error}; then {type(exc).__name__}: {exc}")
        return None


async def _expect_media(db: AsyncSession, row: ChannelInbound) -> None:
    """Note the guest's attachment for download, in the transaction that
    records their message. Fetched by handle_inbound once the reply is
    out, so a slow download never delays it."""
    media = row.media or {}
    if not settings.whatsapp_media_download or not media.get("id"):
        return
    message_id = (
        await db.execute(select(Message.id).where(Message.external_id == row.external_id))
    ).scalar_one_or_none()
    if message_id is None:
        return
    db.add(ChannelMedia(
        hotel_id=row.hotel_id, message_id=message_id, media_ref=str(media["id"])[:128],
        kind=row.original_type or "file", mime_type=media.get("mime_type"),
        filename=(media.get("filename") or None) and str(media["filename"])[:255],
        status="pending", attempts=0,
    ))
    await db.flush()


async def fetch_media(db: AsyncSession, media_id: int) -> ChannelMedia | None:
    """Download one attachment and record the outcome on its row. Commits.
    Never raises for a download failure."""
    media = (
        await db.execute(
            select(ChannelMedia)
            .where(ChannelMedia.id == media_id, ChannelMedia.status == "pending")
            .with_for_update(skip_locked=True)
        )
    ).scalar_one_or_none()
    if media is None:
        await db.rollback()
        return None
    hotel = await db.get(Hotel, media.hotel_id)
    media.attempts += 1
    # The row stays locked over the download: a second fetcher skips it.
    result = await adapter_for(Channel.whatsapp).fetch_media(
        account=hotel.whatsapp_phone_number_id if hotel else None,
        media_ref=media.media_ref,
    )
    if result.ok:
        media.content = result.content
        media.size_bytes = result.size
        media.mime_type = result.mime_type or media.mime_type
        media.status = "stored"
        media.error = None
        media.stored_at = _now()
    else:
        media.error = result.error
        media.size_bytes = result.size or media.size_bytes
        if result.too_large:
            media.status = "too_large"
        elif not result.retryable:
            media.status = "failed"
        elif media.attempts >= MAX_MEDIA_ATTEMPTS:
            media.status = "failed"
        log.warning("whatsapp: attachment %s not downloaded: %s", media.id, result.error)
    await db.commit()
    return media


async def _fetch_media_of(db: AsyncSession, external_id: str) -> None:
    media_id = (
        await db.execute(
            select(ChannelMedia.id)
            .join(Message, Message.id == ChannelMedia.message_id)
            .where(Message.external_id == external_id, ChannelMedia.status == "pending")
        )
    ).scalar_one_or_none()
    await db.rollback()
    if media_id is not None:
        await fetch_media(db, media_id)


async def mark_pending(db: AsyncSession, message: Message) -> None:
    """Mark a reply on a push channel as owed to the guest, in the same
    transaction that writes it. If the process dies before it is sent, it
    is still `pending`, so channels-retry sends it; without this it would
    sit with no status, looking like a web message nobody needs to send."""
    conversation = await db.get(Conversation, message.conversation_id)
    if conversation is not None and adapter_for(conversation.channel).push:
        message.delivery_status = DeliveryStatus.pending.value
        message.delivery_updated_at = _now()


async def _finish(
    db: AsyncSession, row: ChannelInbound, reply_id: int | None, *, status: str = "processed"
) -> int | None:
    if reply_id is not None:
        reply = await db.get(Message, reply_id)
        if reply is not None:
            await mark_pending(db, reply)
    row.status = status
    row.processed_at = _now()
    conversation_id = (
        await db.execute(
            select(Message.conversation_id).where(Message.external_id == row.external_id)
        )
    ).scalar_one_or_none()
    row.conversation_id = conversation_id
    await db.commit()
    return reply_id


async def _note_failure(db: AsyncSession, inbound_id: int, error: str) -> None:
    """Leave the row `received`, with the error, for the next retry."""
    try:
        await db.execute(
            update(ChannelInbound)
            .where(ChannelInbound.id == inbound_id)
            .values(error=error[:2000], attempts=ChannelInbound.attempts + 1)
        )
        await db.commit()
    except Exception:  # noqa: BLE001 - the database itself is down
        log.exception("whatsapp: could not record the failure of inbound %s", inbound_id)
        await db.rollback()


# --- deliver -----------------------------------------------------------------


async def deliver(db: AsyncSession, message_id: int) -> Message | None:
    """Send one of our messages to the guest, if their channel is push, and
    record what happened on the message. Commits. Never raises for a
    delivery failure."""
    message = await db.get(Message, message_id)
    if message is None or message.sender is Sender.guest:
        return message
    conversation = await db.get(Conversation, message.conversation_id)
    adapter = adapter_for(conversation.channel)
    if not adapter.push or message.delivery_status in (
        DeliveryStatus.sent.value, DeliveryStatus.delivered.value, DeliveryStatus.read.value
    ):
        return message

    now = _now()
    check = adapter.can_send(conversation, now=now)
    if not check.allowed and check.reopenable:
        return await _hold(db, message, conversation, adapter, check.reason)
    if not check.allowed:
        message.delivery_status = DeliveryStatus.failed.value
        message.delivery_error = check.reason
        message.delivery_updated_at = now
        await db.commit()
        return message

    hotel = await db.get(Hotel, conversation.hotel_id)
    message.delivery_status = DeliveryStatus.pending.value
    message.delivery_updated_at = now
    await db.commit()  # recorded as pending before the network is touched

    result = await adapter.send(
        account=hotel.whatsapp_phone_number_id if hotel else None,
        to=conversation.external_ref, text=message.content,
    )
    message.delivery_attempts = (message.delivery_attempts or 0) + result.attempts
    message.delivery_updated_at = _now()
    if result.ok:
        message.external_id = result.external_id
        message.delivery_status = DeliveryStatus.sent.value
        message.delivery_error = None
    else:
        exhausted = message.delivery_attempts >= settings.whatsapp_max_delivery_attempts
        # pending: will be retried. failed: retrying cannot help.
        message.delivery_status = (
            DeliveryStatus.pending.value if result.retryable and not exhausted
            else DeliveryStatus.failed.value
        )
        message.delivery_error = result.error
        log.warning("whatsapp: message %s not delivered: %s", message.id, result.error)
    await db.commit()
    return message


async def _waiting_request(db: AsyncSession, conversation: Conversation) -> Conversation | None:
    """This guest's conversation (any, at this hotel) whose request to write
    back has not been answered yet: one sent since they last wrote."""
    return (
        await db.execute(
            select(Conversation)
            .where(
                *_same_guest(conversation.hotel_id, conversation.channel.value,
                             conversation.external_ref),
                Conversation.reopen_sent_at.is_not(None),
                (Conversation.last_inbound_at.is_(None))
                | (Conversation.reopen_sent_at > Conversation.last_inbound_at),
            )
            .order_by(Conversation.reopen_sent_at.desc())
            .limit(1)
        )
    ).scalars().first()


async def _hold(
    db: AsyncSession, message: Message, conversation: Conversation,
    adapter: ChannelAdapter, reason: str | None,
) -> Message:
    """The window is closed. Hold the reply, and ask the guest to write
    back - once: a second reply while we wait is held without asking again,
    so a guest gets one such message however many replies pile up."""
    now = _now()
    waiting = await _waiting_request(db, conversation)
    if waiting is not None:
        message.delivery_status = DeliveryStatus.held.value
        message.delivery_error = _held_reason(waiting.reopen_sent_at)
        message.delivery_updated_at = now
        await db.commit()
        return message

    hotel = await db.get(Hotel, conversation.hotel_id)
    history = await convo.get_messages(db, conversation.id)
    language = _guest_language(history, "")
    message.delivery_status = DeliveryStatus.pending.value
    message.delivery_updated_at = now
    await db.commit()  # pending before the network, as in deliver

    result = await adapter.ask_to_reopen(
        account=hotel.whatsapp_phone_number_id if hotel else None,
        to=conversation.external_ref, hotel_name=hotel.name if hotel else "",
        language=language.value,
    )
    message.delivery_attempts = (message.delivery_attempts or 0) + result.attempts
    message.delivery_updated_at = _now()
    if result.ok:
        conversation.reopen_sent_at = _now()
        conversation.reopen_external_id = result.external_id
        message.delivery_status = DeliveryStatus.held.value
        message.delivery_error = _held_reason(conversation.reopen_sent_at)
    else:
        exhausted = message.delivery_attempts >= settings.whatsapp_max_delivery_attempts
        message.delivery_status = (
            DeliveryStatus.pending.value if result.retryable and not exhausted
            else DeliveryStatus.failed.value
        )
        message.delivery_error = (
            f"{reason}. Asking the guest to write back failed too: {result.error}"
        )
        log.warning("whatsapp: reopen request for message %s failed: %s",
                    message.id, result.error)
    await db.commit()
    return message


def _held_reason(asked_at: datetime | None) -> str:
    when = f" at {asked_at:%Y-%m-%d %H:%M} UTC" if asked_at else ""
    return (
        "waiting for the guest: WhatsApp's 24-hour window had closed, so we "
        f"asked them{when} to write back. This is sent as soon as they do."
    )


async def release_held(db: AsyncSession, hotel_id: int, channel: str, sender_ref: str) -> int:
    """The guest wrote: send every reply held for them, oldest first, in any
    of their conversations at this hotel. Each is claimed (held -> pending)
    in one statement, so two webhooks at once cannot send one twice.
    Returns how many were sent."""
    claimed = list(
        (
            await db.execute(
                update(Message)
                .where(
                    Message.delivery_status == DeliveryStatus.held.value,
                    Message.conversation_id.in_(
                        select(Conversation.id).where(
                            *_same_guest(hotel_id, channel, sender_ref))
                    ),
                )
                .values(delivery_status=DeliveryStatus.pending.value,
                        delivery_updated_at=_now())
                .returning(Message.id)
                .execution_options(synchronize_session=False)
            )
        ).scalars()
    )
    await db.commit()
    sent = 0
    for message_id in sorted(claimed):
        message = await deliver(db, message_id)
        if message is not None and message.delivery_status == DeliveryStatus.sent.value:
            sent += 1
    return sent


async def handle_inbound(db: AsyncSession, inbound_id: int) -> int | None:
    """Process one stored message, then send what the guest is owed: replies
    held for them first (they are older), then the answer to this one. Last,
    download any attachment they sent, for staff."""
    reply_id = await process_inbound(db, inbound_id)
    row = await db.get(ChannelInbound, inbound_id)
    if row is not None and row.hotel_id is not None and row.status in ("processed", "limited"):
        await release_held(db, row.hotel_id, row.channel, row.sender_ref)
    if reply_id is not None:
        await deliver(db, reply_id)
    if row is not None and row.media:
        await _fetch_media_of(db, row.external_id)
    return reply_id


async def apply_delivery_updates(db: AsyncSession, updates: list[DeliveryUpdate]) -> int:
    """Meta's sent/delivered/read/failed callbacks. Caller commits.

    Never moves a message backwards: callbacks arrive out of order, and a
    late 'delivered' must not hide that it was read. A failure always
    lands, with its reason. Callbacks for ids we never sent are ignored.
    """
    applied = 0
    for u in updates:
        message = (
            await db.execute(select(Message).where(Message.external_id == u.external_id))
        ).scalar_one_or_none()
        if message is None and u.status is DeliveryStatus.failed:
            applied += await _reopen_failed(db, u)
            continue
        if message is None or message.sender is Sender.guest:
            continue
        if u.status is DeliveryStatus.failed:
            message.delivery_status = DeliveryStatus.failed.value
            message.delivery_error = u.error or "WhatsApp reported the message failed"
        else:
            current = message.delivery_status
            try:
                rank = STATUS_ORDER.get(DeliveryStatus(current), -1) if current else -1
            except ValueError:
                rank = -1
            if current == DeliveryStatus.failed.value or STATUS_ORDER[u.status] <= rank:
                continue
            message.delivery_status = u.status.value
        message.delivery_updated_at = u.at or _now()
        applied += 1
    return applied


async def _reopen_failed(db: AsyncSession, u: DeliveryUpdate) -> int:
    """Meta accepted our request to write back, then could not deliver it.
    Nothing held for that guest will be sent, so say so on each reply,
    and let the next staff reply ask again."""
    conversation = (
        await db.execute(
            select(Conversation).where(Conversation.reopen_external_id == u.external_id)
        )
    ).scalar_one_or_none()
    if conversation is None:
        return 0
    conversation.reopen_sent_at = None
    error = (
        "never sent: WhatsApp's 24-hour window had closed and our request "
        "for the guest to write back could not be delivered "
        f"({u.error or 'WhatsApp reported it failed'})"
    )
    await db.execute(
        update(Message)
        .where(
            Message.delivery_status == DeliveryStatus.held.value,
            Message.conversation_id.in_(
                select(Conversation.id).where(*_same_guest(
                    conversation.hotel_id, conversation.channel.value,
                    conversation.external_ref))
            ),
        )
        .values(delivery_status=DeliveryStatus.failed.value, delivery_error=error,
                delivery_updated_at=u.at or _now())
        .execution_options(synchronize_session=False)
    )
    return 1


# --- retry -------------------------------------------------------------------


async def retry_pending(db: AsyncSession, *, limit: int = 50) -> dict[str, int]:
    """Process stored messages that never finished, and resend replies that
    failed for a reason worth retrying. Safe to run concurrently with the
    webhook and with itself (rows are locked, delivered messages skipped).
    """
    inbound_ids = list(
        (
            await db.execute(
                select(ChannelInbound.id)
                .where(ChannelInbound.status == "received",
                       ChannelInbound.attempts < MAX_INBOUND_ATTEMPTS)
                .order_by(ChannelInbound.id).limit(limit)
            )
        ).scalars()
    )
    await db.rollback()
    processed = delivered = 0
    for inbound_id in inbound_ids:
        await handle_inbound(db, inbound_id)
        processed += 1
    message_ids = list(
        (
            await db.execute(
                select(Message.id)
                .where(
                    Message.delivery_status == DeliveryStatus.pending.value,
                    # Not one a request is sending right now.
                    Message.delivery_updated_at < _now() - IN_FLIGHT,
                )
                .order_by(Message.id).limit(limit)
            )
        ).scalars()
    )
    await db.rollback()
    for message_id in message_ids:
        message = await deliver(db, message_id)
        if message is not None and message.delivery_status == DeliveryStatus.sent.value:
            delivered += 1
    media_ids = list(
        (
            await db.execute(
                select(ChannelMedia.id)
                .where(ChannelMedia.status == "pending",
                       ChannelMedia.attempts < MAX_MEDIA_ATTEMPTS)
                .order_by(ChannelMedia.id).limit(limit)
            )
        ).scalars()
    )
    await db.rollback()
    fetched = 0
    for media_id in media_ids:
        media = await fetch_media(db, media_id)
        if media is not None and media.status == "stored":
            fetched += 1
    return {"inbound_processed": processed, "replies_resent": delivered,
            "replies_tried": len(message_ids), "attachments_fetched": fetched}
