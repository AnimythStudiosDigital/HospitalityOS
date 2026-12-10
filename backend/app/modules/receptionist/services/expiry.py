"""
Stale conversations: closed after days of silence, never quietly.

    make conversations-expire          (daily, from cron)

A conversation a person is involved in (escalated, or taken over) sits in
the staff queue until someone closes it. Left alone, the queue fills with
threads nobody will act on, and a guest left waiting looks the same as one
who just went quiet. Silence is counted from the conversation's LAST
MESSAGE, by whoever:

  waiting on guest   staff spoke last. After STALE_WAITING_ON_GUEST_DAYS
                     (7) it is resolved as `no_reply`: the hotel answered
                     and the guest moved on. Nothing was missed.
  needs you          a guest is waiting for a person. Never closed
                     quietly: flagged overdue in the queue after
                     STALE_NEEDS_YOU_OVERDUE_DAYS (3), and only after
                     STALE_NEEDS_YOU_CLOSE_DAYS (14) resolved as
                     `unanswered` - a miss, counted as one in analytics.

Both resolutions are written only here (staff cannot choose them), so they
always mean what they say, and the job writes one system audit row per
hotel per run listing what it closed. A guest who writes again later gets
the same treatment as after a staff close.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform import audit
from conversa.core.config import settings
from conversa.dialog.models import (
    Conversation,
    ConversationResolution,
    ConversationStatus,
    Message,
    Sender,
)


async def expire(db: AsyncSession, *, now: datetime | None = None) -> dict:
    """Close what has gone stale. Commits. Returns
    {hotel_id: {"no_reply": [ids], "unanswered": [ids]}} for hotels where it
    closed anything."""
    now = now or datetime.now(timezone.utc)
    last = (
        select(
            Message.conversation_id.label("cid"),
            func.max(Message.id).label("last_id"),
        )
        .group_by(Message.conversation_id)
        .subquery()
    )
    rows = (
        await db.execute(
            select(Conversation, Message.sender, Message.created_at)
            .outerjoin(last, last.c.cid == Conversation.id)
            .outerjoin(Message, Message.id == last.c.last_id)
            .where(Conversation.status == ConversationStatus.escalated)
            .order_by(Conversation.id)
        )
    ).all()

    guest_gone = now - timedelta(days=settings.stale_waiting_on_guest_days)
    nobody_came = now - timedelta(days=settings.stale_needs_you_close_days)
    closed: dict[int, dict[str, list[int]]] = defaultdict(lambda: {"no_reply": [], "unanswered": []})
    for conversation, sender, last_at in rows:
        last_at = last_at or conversation.started_at
        if sender is Sender.staff and last_at < guest_gone:
            resolution = ConversationResolution.no_reply
        elif sender is not Sender.staff and last_at < nobody_came:
            resolution = ConversationResolution.unanswered
        else:
            continue
        conversation.status = ConversationStatus.resolved
        conversation.resolution = resolution.value
        conversation.resolved_at = now
        # As a staff close does: a resolved conversation is the AI's again.
        conversation.taken_over_by_user_id = None
        conversation.taken_over_at = None
        closed[conversation.hotel_id][resolution.value].append(conversation.id)

    for hotel_id, ids in closed.items():
        db.add(audit.AuditLog(
            hotel_id=hotel_id, actor_type="system", actor_id=None,
            actor_email="(stale conversations)", action="conversations.expire",
            target_table="conversations", target_id=None, ip=None,
            detail={
                "label": (f"no reply from the guest for {settings.stale_waiting_on_guest_days} "
                          f"days; nobody answered the guest for "
                          f"{settings.stale_needs_you_close_days} days"),
                **ids,
            },
        ))
    await db.commit()
    return {h: dict(v) for h, v in closed.items()}
