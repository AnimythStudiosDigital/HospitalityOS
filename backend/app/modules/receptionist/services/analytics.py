"""
US-9: is the assistant saving the hotel's staff time?

    "As a hotel owner, I want basic analytics (conversation volume,
    escalation rate, resolution rate) ... to see whether this is actually
    saving my staff time." - matched against the pilot's 60% workload
    reduction goal.

So "resolution" here means the conversation never needed a person, not
that a staff member clicked "resolved". Every number is computed from rows
that already exist; nothing new is logged for this.

DEFINITIONS (stated, because a rate is only as honest as its denominator):

  window          conversations STARTED in the last `days` days
  escalated       a person was ever brought in: every escalation path
                  writes the fixed ESCALATION_CONFIRMED message, so its
                  presence survives the conversation later being resolved
  handled         window minus escalated - the assistant coped alone
  cost            sum of the PRICED ai_requests for those conversations
                  (a keyless turn is priced at exactly 0.0). Calls with no
                  price configured are counted in ai_calls_unpriced, so the
                  total can be shown as incomplete; with no priced call at
                  all the cost is unknown (None), never zero
  refused         an assistant message that is exactly a fixed refusal; the
                  guest message just before it is the question it could not
                  answer

CAPTURE - what a small hotel cares about: enquiries it would otherwise have
missed, not staff time saved.

  enquiries       conversations in the window with at least one guest message
  after_hours     enquiries whose first guest message arrived outside the
                  hotel's front desk hours (hotels.business_hours_*, in its
                  own timezone) AND got a reply - from the AI or from staff
  bookings        booking enquiries saved in the window
  fast_replies    enquiries whose first reply came within 60 seconds of the
                  first guest message. An AI reply is written in the same
                  request as the guest's message and carries its timestamp,
                  so it counts as immediate; staff replies are timed for real
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.receptionist.models import BookingInquiry
from app.platform.models import Hotel
from conversa.dialog.models import AiRequest, Conversation, Message, Sender
from conversa.dialog.replies import ESCALATION_CONFIRMED, is_fixed_refusal

MAX_DAYS = 365
TOP_REFUSED = 10


@dataclass
class DayCount:
    day: date
    conversations: int


@dataclass
class RefusedQuestion:
    question: str  # the most recent wording
    times: int
    last_asked: datetime


@dataclass
class Analytics:
    days: int
    conversations: int
    escalated: int
    handled_without_staff: int
    escalation_rate: float | None
    resolution_rate: float | None
    volume: list[DayCount]
    cost_total: float | None
    cost_per_conversation: float | None
    ai_calls: int
    ai_calls_unpriced: int
    refused_questions: list[RefusedQuestion] = field(default_factory=list)
    refusals: int = 0
    # Capture (see the module docstring).
    enquiries: int = 0
    after_hours: int = 0
    bookings: int = 0
    fast_replies: int = 0
    fast_reply_rate: float | None = None
    business_hours: str = "09:00-18:00"


def _normalise(question: str) -> str:
    """Group "What time is check out?" with "what time is check-out"."""
    text = re.sub(r"[^\w\s]", " ", question.lower())
    return " ".join(text.split())


def _tz(hotel: Hotel | None) -> ZoneInfo:
    try:
        return ZoneInfo((hotel.timezone if hotel else None) or "Asia/Kathmandu")
    except ZoneInfoNotFoundError:
        return ZoneInfo("Asia/Kathmandu")


async def analytics(db: AsyncSession, *, hotel_id: int, days: int = 30) -> Analytics:
    days = max(1, min(days, MAX_DAYS))
    hotel = await db.get(Hotel, hotel_id)
    tz = _tz(hotel)
    today = datetime.now(tz).date()
    first_day = today - timedelta(days=days - 1)
    since = datetime.combine(first_day, datetime.min.time(), tz).astimezone(timezone.utc)

    conversations = (
        await db.execute(
            select(Conversation.id, Conversation.started_at).where(
                Conversation.hotel_id == hotel_id, Conversation.started_at >= since
            )
        )
    ).all()
    ids = [c.id for c in conversations]

    escalated_ids: set[int] = set()
    if ids:
        escalated_ids = set(
            (
                await db.execute(
                    select(Message.conversation_id)
                    .where(
                        Message.conversation_id.in_(ids),
                        Message.sender == Sender.ai,
                        Message.content.in_(set(ESCALATION_CONFIRMED.values())),
                    )
                    .distinct()
                )
            ).scalars()
        )
        escalated_ids |= set(
            (
                await db.execute(
                    select(Conversation.id).where(
                        Conversation.id.in_(ids),
                        Conversation.escalation_trigger.is_not(None),
                    )
                )
            ).scalars()
        )

    per_day: Counter[date] = Counter(c.started_at.astimezone(tz).date() for c in conversations)
    volume = [
        DayCount(day=first_day + timedelta(days=i),
                 conversations=per_day.get(first_day + timedelta(days=i), 0))
        for i in range(days)
    ]

    cost_total = None
    calls = unpriced = 0
    if ids:
        row = (
            await db.execute(
                select(
                    func.count(AiRequest.id),
                    func.count(AiRequest.id).filter(AiRequest.cost_estimate.is_(None)),
                    func.sum(AiRequest.cost_estimate),
                ).where(AiRequest.conversation_id.in_(ids))
            )
        ).one()
        calls, unpriced, cost_total = row[0], row[1], row[2]

    total = len(ids)
    escalated = len(escalated_ids)
    refused, refusals = await _refused_questions(db, ids)
    start_h = hotel.business_hours_start if hotel else 9
    end_h = hotel.business_hours_end if hotel else 18
    enquiries, after_hours, fast = await _capture(db, ids, tz, start_h, end_h)
    bookings = (
        await db.execute(
            select(func.count(BookingInquiry.id)).where(
                BookingInquiry.hotel_id == hotel_id, BookingInquiry.created_at >= since
            )
        )
    ).scalar_one()
    return Analytics(
        days=days,
        conversations=total,
        escalated=escalated,
        handled_without_staff=total - escalated,
        escalation_rate=escalated / total if total else None,
        resolution_rate=(total - escalated) / total if total else None,
        volume=volume,
        cost_total=float(cost_total) if cost_total is not None else None,
        cost_per_conversation=(
            float(cost_total) / total if cost_total is not None and total else None
        ),
        ai_calls=calls,
        ai_calls_unpriced=unpriced,
        refused_questions=refused,
        refusals=refusals,
        enquiries=enquiries,
        after_hours=after_hours,
        bookings=bookings,
        fast_replies=fast,
        fast_reply_rate=fast / enquiries if enquiries else None,
        business_hours=f"{start_h:02d}:00-{end_h:02d}:00",
    )


async def _capture(
    db: AsyncSession, ids: list[int], tz: ZoneInfo, start_h: int, end_h: int
) -> tuple[int, int, int]:
    """(enquiries, answered outside business hours, first reply within 60s)."""
    if not ids:
        return 0, 0, 0
    rows = (
        await db.execute(
            select(Message.conversation_id, Message.sender, Message.created_at, Message.content)
            .where(Message.conversation_id.in_(ids))
            .order_by(Message.conversation_id, Message.id)
        )
    ).all()
    first_guest: dict[int, datetime] = {}
    first_reply: dict[int, datetime] = {}
    for cid, sender, created_at, content in rows:
        if sender is Sender.guest:
            first_guest.setdefault(cid, created_at)
        elif cid in first_guest and cid not in first_reply and (content or "").strip():
            first_reply[cid] = created_at
    enquiries = len(first_guest)
    after_hours = fast = 0
    for cid, asked in first_guest.items():
        replied = first_reply.get(cid)
        if replied is None:
            continue
        hour = asked.astimezone(tz).hour
        if not (start_h <= hour < end_h):
            after_hours += 1
        if (replied - asked).total_seconds() <= 60:
            fast += 1
    return enquiries, after_hours, fast


async def _refused_questions(
    db: AsyncSession, ids: list[int]
) -> tuple[list[RefusedQuestion], int]:
    if not ids:
        return [], 0
    # Compared the way the rest of the system recognises a refusal
    # (replies.is_fixed_refusal: typography folded, case and spacing
    # ignored), not byte for byte. A model asked to send the refusal
    # verbatim sometimes adds a non-breaking hyphen or a narrow space; an
    # exact match would silently stop counting those. Checked 3 Dec: the
    # refusals in a real test conversation all matched either way.
    refusal_rows = [
        row for row in (
            await db.execute(
                select(Message.conversation_id, Message.id, Message.content).where(
                    Message.conversation_id.in_(ids),
                    Message.sender == Sender.ai,
                )
            )
        ).all()
        if is_fixed_refusal(row.content)
    ]
    if not refusal_rows:
        return [], 0

    refused_convs = {r.conversation_id for r in refusal_rows}
    guest_rows = (
        await db.execute(
            select(Message.conversation_id, Message.id, Message.content, Message.created_at)
            .where(Message.conversation_id.in_(refused_convs), Message.sender == Sender.guest)
            .order_by(Message.id)
        )
    ).all()
    by_conversation: dict[int, list] = defaultdict(list)
    for g in guest_rows:
        by_conversation[g.conversation_id].append(g)

    groups: dict[str, RefusedQuestion] = {}
    for refusal in refusal_rows:
        # The guest message immediately before this refusal.
        before = [g for g in by_conversation[refusal.conversation_id] if g.id < refusal.id]
        if not before:
            continue
        asked = before[-1]
        key = _normalise(asked.content)
        if not key:
            continue
        group = groups.get(key)
        if group is None:
            groups[key] = RefusedQuestion(asked.content, 1, asked.created_at)
        else:
            group.times += 1
            if asked.created_at >= group.last_asked:
                group.question, group.last_asked = asked.content, asked.created_at

    ranked = sorted(groups.values(), key=lambda q: (-q.times, -q.last_asked.timestamp()))
    return ranked[:TOP_REFUSED], len(refusal_rows)
