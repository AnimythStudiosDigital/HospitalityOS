"""
Transcript retention: a hotel decides how long it keeps what guests wrote.

    make transcripts-purge          (nightly, from cron)

A hotel with `transcript_retention_days` set has every CLOSED conversation
whose last message is older than that many days REDACTED, not deleted:

  removed   the messages (and with them any photo, voice note or document
            the guest sent), the raw inbound copies the channel delivered,
            the guest's number and access token on the conversation, the
            escalation reason (it can quote the guest), the guest's own
            words on a closed booking inquiry, and the guest record itself
            once nothing else points at it
  kept      the conversation row - channel, dates, status, resolution -
            and its model-cost rows, so counts, outcomes and the monthly
            cost ceiling still add up; booking inquiries, minus raw_request

Deleting the row would cascade into ai_requests and booking_inquiries, so
retention would quietly rewrite the hotel's cost history and its leads.

Never touched: a conversation that is still open (active or escalated),
one with a message newer than the cut-off, and one with a booking inquiry
staff have not finished with (new or contacted). Each run that removes
anything writes one audit row per hotel: what, how many, and the setting.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, delete, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.receptionist.models.booking import BookingInquiry, InquiryStatus
from app.platform import audit
from app.platform.guests import Guest
from app.platform.models import Hotel
from conversa.dialog.models import (
    ChannelInbound,
    Conversation,
    ConversationStatus,
    Message,
)

#: Conversations handled per statement, so one hotel's backlog cannot
#: hold a lock on the whole table.
BATCH = 200


def _purgeable(hotel_id: int, cutoff: datetime):
    return (
        select(Conversation.id)
        .where(
            Conversation.hotel_id == hotel_id,
            Conversation.status == ConversationStatus.resolved,
            Conversation.transcript_purged_at.is_(None),
            Conversation.started_at < cutoff,
            ~exists().where(
                Message.conversation_id == Conversation.id,
                Message.created_at >= cutoff,
            ),
            ~exists().where(
                BookingInquiry.conversation_id == Conversation.id,
                BookingInquiry.status.in_([InquiryStatus.new, InquiryStatus.contacted]),
            ),
        )
        .order_by(Conversation.id)
        .limit(BATCH)
    )


async def _redact(db: AsyncSession, ids: list[int], now: datetime) -> None:
    guests = set(
        (await db.execute(
            select(Conversation.guest_id).where(
                Conversation.id.in_(ids), Conversation.guest_id.is_not(None))
        )).scalars()
    ) | set(
        (await db.execute(
            select(BookingInquiry.guest_id).where(
                BookingInquiry.conversation_id.in_(ids), BookingInquiry.guest_id.is_not(None))
        )).scalars()
    )
    # channel_media goes with its message (ON DELETE CASCADE).
    await db.execute(delete(Message).where(Message.conversation_id.in_(ids)))
    await db.execute(delete(ChannelInbound).where(ChannelInbound.conversation_id.in_(ids)))
    await db.execute(
        update(BookingInquiry)
        .where(BookingInquiry.conversation_id.in_(ids))
        .values(raw_request=None, guest_id=None)
    )
    await db.execute(
        update(Conversation)
        .where(Conversation.id.in_(ids))
        .values(
            guest_id=None, external_ref=None, access_token_hash=None,
            escalation_reason=None, transcript_purged_at=now,
        )
    )
    if guests:
        await db.execute(
            delete(Guest).where(
                Guest.id.in_(guests),
                ~exists().where(Conversation.guest_id == Guest.id),
                ~exists().where(BookingInquiry.guest_id == Guest.id),
            )
        )


async def purge(db: AsyncSession, *, now: datetime | None = None) -> dict:
    """Redact every transcript past its hotel's retention. Commits per batch.

    Returns {hotel_id: {"conversations", "inbound_copies"}} for hotels
    where it removed anything."""
    now = now or datetime.now(timezone.utc)
    hotels = (
        await db.execute(
            select(Hotel.id, Hotel.transcript_retention_days)
            .where(Hotel.transcript_retention_days.is_not(None))
            .order_by(Hotel.id)
        )
    ).all()
    done: dict[int, dict] = {}
    for hotel_id, days in hotels:
        cutoff = now - timedelta(days=days)
        count = 0
        while ids := list((await db.execute(_purgeable(hotel_id, cutoff))).scalars()):
            await _redact(db, ids, now)
            await db.commit()
            count += len(ids)
        # What the channel delivered that never became part of a
        # conversation (ignored reactions, rate-limited repeats): the same
        # words and the same phone number. Rows still waiting to be
        # processed are left for `make channels-retry`.
        stray = (await db.execute(
            delete(ChannelInbound).where(
                ChannelInbound.hotel_id == hotel_id,
                ChannelInbound.conversation_id.is_(None),
                ChannelInbound.status != "received",
                ChannelInbound.received_at < cutoff,
            )
        )).rowcount or 0
        await db.commit()
        if count or stray:
            db.add(audit.AuditLog(
                hotel_id=hotel_id, actor_type="system", actor_id=None,
                actor_email="(transcript retention)", action="transcripts.purge",
                target_table="conversations", target_id=None, ip=None,
                detail={"label": f"older than {days} days",
                        "conversations": count, "inbound_copies": stray,
                        "retention_days": days},
            ))
            await db.commit()
            done[hotel_id] = {"conversations": count, "inbound_copies": stray}
    return done
