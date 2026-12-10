"""
Staff-side operations: the queue, the transcript, and the handoff.

Everything here is tenant-scoped by hotel_id at the query level, not by the
caller remembering to filter. The dashboard exposes complete guest
transcripts, so a missing WHERE clause is a data breach rather than a bug.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from conversa.core.config import settings
from conversa.dialog.models import (
    SYSTEM_RESOLUTIONS, AiRequest, Conversation, ConversationResolution, ConversationStatus,
    Message, Sender,
)
from app.modules.receptionist.models import BookingInquiry, InquiryStatus


@dataclass
class ConversationSummary:
    id: int
    status: ConversationStatus
    channel: str
    started_at: datetime
    resolved_at: datetime | None
    message_count: int
    last_message_at: datetime | None
    last_message_preview: str | None
    awaiting_staff: bool
    # Why it was escalated (US-4). None means the guest asked for a human
    # themselves, which reads differently to staff than the AI deciding
    # the conversation was failing.
    escalation_trigger: str | None = None
    escalation_reason: str | None = None
    # needs_you | waiting_on_guest | done - see queue_of().
    queue: str = "done"
    resolution: str | None = None
    handled_by_user_id: int | None = None
    # In needs_you with nothing said for STALE_NEEDS_YOU_OVERDUE_DAYS: a
    # guest has been waiting days for a person. Closed as unanswered at
    # STALE_NEEDS_YOU_CLOSE_DAYS (services/expiry.py).
    overdue: bool = False


#: The three tabs of the staff queue.
QUEUES = ("needs_you", "waiting_on_guest", "done")


def queue_of(status: ConversationStatus, last_sender: Sender | None) -> str:
    """Where a conversation sits in the staff queue.

    needs_you         a person is involved (escalated, or taken over) and a
                      person has not spoken last - the guest is waiting
    waiting_on_guest  a person is involved and spoke last
    done              resolved, or the AI handled it without anyone (shown
                      as "Answered by AI"); a guest who then asks for a
                      person escalates it, which moves it to needs_you
    """
    if status is ConversationStatus.escalated:
        return "waiting_on_guest" if last_sender is Sender.staff else "needs_you"
    return "done"


@dataclass
class Metrics:
    conversations_total: int
    escalated: int
    resolved: int
    inquiries_new: int
    inquiries_partial: int = 0
    # Tab counts for the queue.
    needs_you: int = 0
    waiting_on_guest: int = 0
    done: int = 0
    #: Of needs_you, how many are overdue (see ConversationSummary.overdue).
    overdue: int = 0


def _overdue_before(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now - timedelta(days=settings.stale_needs_you_overdue_days)


async def metrics(db: AsyncSession, *, hotel_id: int) -> Metrics:
    """Four counts for the dashboard header (the useful half of US-9)."""
    convo_counts = (
        await db.execute(
            select(
                func.count(Conversation.id),
                func.count(
                    case((Conversation.status == ConversationStatus.escalated, 1))
                ),
                func.count(
                    case((Conversation.status == ConversationStatus.resolved, 1))
                ),
            ).where(Conversation.hotel_id == hotel_id)
        )
    ).one()

    new_inquiries, partial_inquiries = (
        await db.execute(
            select(
                func.count(BookingInquiry.id).filter(BookingInquiry.complete),
                func.count(BookingInquiry.id).filter(~BookingInquiry.complete),
            ).where(
                BookingInquiry.hotel_id == hotel_id,
                BookingInquiry.status == InquiryStatus.new,
            )
        )
    ).one()

    # Escalated conversations split by who spoke last; the rest are done.
    last_sender = (
        select(Message.sender)
        .where(Message.conversation_id == Conversation.id)
        .order_by(Message.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    waiting = (
        await db.execute(
            select(func.count(Conversation.id)).where(
                Conversation.hotel_id == hotel_id,
                Conversation.status == ConversationStatus.escalated,
                last_sender == Sender.staff,
            )
        )
    ).scalar_one()

    last_at = (
        select(func.max(Message.created_at))
        .where(Message.conversation_id == Conversation.id)
        .scalar_subquery()
    )
    overdue = (
        await db.execute(
            select(func.count(Conversation.id)).where(
                Conversation.hotel_id == hotel_id,
                Conversation.status == ConversationStatus.escalated,
                (last_sender != Sender.staff) | last_sender.is_(None),
                func.coalesce(last_at, Conversation.started_at) < _overdue_before(),
            )
        )
    ).scalar_one()

    return Metrics(
        conversations_total=convo_counts[0],
        escalated=convo_counts[1],
        resolved=convo_counts[2],
        inquiries_new=new_inquiries,
        inquiries_partial=partial_inquiries,
        needs_you=convo_counts[1] - waiting,
        waiting_on_guest=waiting,
        done=convo_counts[0] - convo_counts[1],
        overdue=overdue,
    )


async def list_conversations(
    db: AsyncSession,
    *,
    hotel_id: int,
    status: ConversationStatus | None = None,
    queue: str | None = None,
    limit: int = 100,
) -> list[ConversationSummary]:
    """The staff queue.

    Escalated conversations sort first regardless of age: a guest waiting on
    a human is the highest-stakes item on the screen, and burying it under
    newer chatter is how a lead is lost (UI_UX_PLAN).
    """
    last_message = (
        select(
            Message.conversation_id.label("cid"),
            func.max(Message.id).label("last_id"),
            func.count(Message.id).label("n"),
        )
        .group_by(Message.conversation_id)
        .subquery()
    )

    stmt = (
        select(
            Conversation,
            func.coalesce(last_message.c.n, 0),
            Message.content,
            Message.created_at,
            Message.sender,
        )
        .outerjoin(last_message, last_message.c.cid == Conversation.id)
        .outerjoin(Message, Message.id == last_message.c.last_id)
        .where(Conversation.hotel_id == hotel_id)
        .order_by(
            # escalated (0) before everything else (1), then newest activity
            case((Conversation.status == ConversationStatus.escalated, 0), else_=1),
            Conversation.id.desc(),
        )
        .limit(limit)
    )
    if status is not None:
        stmt = stmt.where(Conversation.status == status)
    if queue == "done":
        stmt = stmt.where(Conversation.status != ConversationStatus.escalated)
    elif queue in ("needs_you", "waiting_on_guest"):
        stmt = stmt.where(Conversation.status == ConversationStatus.escalated)
        stmt = stmt.where(
            (Message.sender == Sender.staff) if queue == "waiting_on_guest"
            else ((Message.sender != Sender.staff) | (Message.sender.is_(None)))
        )

    rows = (await db.execute(stmt)).all()
    overdue_before = _overdue_before()
    out: list[ConversationSummary] = []
    for conversation, count, content, created_at, sender in rows:
        out.append(
            ConversationSummary(
                id=conversation.id,
                status=conversation.status,
                channel=conversation.channel.value,
                started_at=conversation.started_at,
                resolved_at=conversation.resolved_at,
                message_count=count,
                last_message_at=created_at,
                last_message_preview=(content or "")[:140] or None,
                # Escalated and no human has spoken last. Checking for
                # "guest spoke last" was wrong: request-human appends an AI
                # message ("I have flagged this for a staff member"), so a
                # freshly escalated conversation had an AI last message and
                # was never flagged - exactly when staff most need it.
                awaiting_staff=(
                    conversation.status is ConversationStatus.escalated
                    and sender is not Sender.staff
                ),
                escalation_trigger=conversation.escalation_trigger,
                escalation_reason=conversation.escalation_reason,
                queue=queue_of(conversation.status, sender),
                resolution=conversation.resolution,
                handled_by_user_id=conversation.taken_over_by_user_id,
                overdue=(
                    queue_of(conversation.status, sender) == "needs_you"
                    and (created_at or conversation.started_at) < overdue_before
                ),
            )
        )
    return out


async def set_conversation_status(
    db: AsyncSession,
    *,
    conversation_id: int,
    hotel_id: int,
    status: ConversationStatus,
    resolution: ConversationResolution | None = None,
) -> Conversation:
    """Move a conversation through the queue, maintaining resolved_at.

    resolved_at existed since Slice C and was never written by anything;
    this is the first code that owns it. Reopening clears it, so the column
    always answers "when was this closed" rather than "when was it last
    touched".
    """
    conversation = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.hotel_id == hotel_id,
            )
        )
    ).scalar_one_or_none()
    if conversation is None:
        raise LookupError(f"Conversation {conversation_id} not found")

    if status is ConversationStatus.resolved and resolution is None:
        # The Done list says what happened, so a reason is required.
        raise ValueError("Say why it is resolved: answered, booked, lost or spam.")
    if resolution in SYSTEM_RESOLUTIONS:
        # Written only by the expiry job, so "unanswered" always means
        # nobody replied - never a person's judgement call.
        raise ValueError("Say why it is resolved: answered, booked, lost or spam.")
    conversation.status = status
    if status is ConversationStatus.resolved:
        conversation.resolved_at = datetime.now(timezone.utc)
        conversation.resolution = resolution.value
    else:
        conversation.resolved_at = None
        conversation.resolution = None
    if status is not ConversationStatus.escalated:
        # Leaving "a person is handling this" by any route hands it back to
        # the AI, or a resolved conversation would keep the AI silent.
        conversation.taken_over_by_user_id = None
        conversation.taken_over_at = None

    await db.flush()
    return conversation


async def _load(db: AsyncSession, conversation_id: int, hotel_id: int) -> Conversation:
    conversation = (
        await db.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.hotel_id == hotel_id,
            )
        )
    ).scalar_one_or_none()
    if conversation is None:
        raise LookupError(f"Conversation {conversation_id} not found")
    return conversation


def _take_over(conversation: Conversation, user_id: int) -> None:
    conversation.taken_over_by_user_id = user_id
    conversation.taken_over_at = datetime.now(timezone.utc)
    # A person is in the conversation: it counts as escalated everywhere
    # (queue, analytics), and reopens if it had been resolved.
    conversation.status = ConversationStatus.escalated
    conversation.resolved_at = None


async def take_over(
    db: AsyncSession, *, conversation_id: int, hotel_id: int, user_id: int
) -> Conversation:
    """A staff member takes the conversation: the AI goes silent."""
    conversation = await _load(db, conversation_id, hotel_id)
    _take_over(conversation, user_id)
    await db.flush()
    return conversation


async def hand_back(
    db: AsyncSession, *, conversation_id: int, hotel_id: int
) -> Conversation:
    """Back to the AI: it answers the guest's next message again."""
    conversation = await _load(db, conversation_id, hotel_id)
    conversation.taken_over_by_user_id = None
    conversation.taken_over_at = None
    conversation.status = ConversationStatus.active
    await db.flush()
    return conversation


async def post_staff_message(
    db: AsyncSession, *, conversation_id: int, hotel_id: int, content: str,
    user_id: int | None = None,
) -> Message:
    """A real person replying in the thread.

    The first staff reply takes the conversation over, so the AI stops
    answering the guest over the person who is now talking to them - which
    is what happened before (guest testing, 4 Dec). It does not resolve
    anything: a reply does not mean the matter is settled.
    """
    conversation = await _load(db, conversation_id, hotel_id)
    if conversation.taken_over_by_user_id is None and user_id is not None:
        _take_over(conversation, user_id)

    message = Message(
        conversation_id=conversation.id,
        sender=Sender.staff,
        content=content.strip(),
        language_detected=None,
    )
    db.add(message)
    await db.flush()
    return message


async def list_inquiries(
    db: AsyncSession,
    *,
    hotel_id: int,
    status: InquiryStatus | None = None,
    include_partial: bool = False,
    limit: int = 200,
) -> list[BookingInquiry]:
    stmt = (
        select(BookingInquiry)
        .where(BookingInquiry.hotel_id == hotel_id)
        .order_by(BookingInquiry.id.desc())
        .limit(limit)
    )
    if not include_partial:
        stmt = stmt.where(BookingInquiry.complete)
    if status is not None:
        stmt = stmt.where(BookingInquiry.status == status)
    return list((await db.execute(stmt)).scalars().all())


async def set_inquiry_status(
    db: AsyncSession, *, inquiry_id: int, hotel_id: int, status: InquiryStatus
) -> BookingInquiry:
    inquiry = (
        await db.execute(
            select(BookingInquiry).where(
                BookingInquiry.id == inquiry_id,
                BookingInquiry.hotel_id == hotel_id,
            )
        )
    ).scalar_one_or_none()
    if inquiry is None:
        raise LookupError(f"Booking inquiry {inquiry_id} not found")

    inquiry.status = status
    await db.flush()
    return inquiry


@dataclass
class Degradation:
    degraded: bool
    window_minutes: int
    events: int
    last_at: datetime | None
    providers: list[str]
    by_purpose: dict[str, int]


async def degradation(
    db: AsyncSession, *, hotel_id: int, minutes: int = 15
) -> Degradation:
    """Has anything run on rules because a model call failed, recently?

    Any single event counts. During light traffic one degraded turn may be
    the only guest of the hour, and that guest's booking request came back
    as a refusal - waiting for a rate to look bad would hide exactly the
    case this is meant to surface.

    Rows where degraded_from is NULL ran normally, including deliberately
    keyless setups. Only genuine failures are counted.
    """
    since = datetime.now(timezone.utc) - timedelta(minutes=minutes)

    rows = (
        await db.execute(
            select(AiRequest)
            .join(Conversation, Conversation.id == AiRequest.conversation_id)
            .where(
                Conversation.hotel_id == hotel_id,
                AiRequest.degraded_from.is_not(None),
                AiRequest.created_at >= since,
            )
            .order_by(AiRequest.created_at.desc())
        )
    ).scalars().all()

    by_purpose: dict[str, int] = {}
    providers: set[str] = set()
    for row in rows:
        key = row.purpose.value if hasattr(row.purpose, "value") else str(row.purpose)
        by_purpose[key] = by_purpose.get(key, 0) + 1
        if row.degraded_from:
            providers.add(row.degraded_from)

    return Degradation(
        degraded=bool(rows),
        window_minutes=minutes,
        events=len(rows),
        last_at=rows[0].created_at if rows else None,
        providers=sorted(providers),
        by_purpose=by_purpose,
    )
