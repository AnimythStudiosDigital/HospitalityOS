"""
Per-hotel ceilings: guest messages a day, model spend a month.

One hotel's traffic - a busy week, a bot, a prompt that loops - must not
run up the platform's model bill or starve the other hotels. Two ceilings,
each a deployment default (conversa/core/config.py) a platform admin can
override per hotel (PUT /platform/hotels/{id}/limits):

  messages   guest messages in any 24 hours, web and WhatsApp together.
             Enforced with the hourly per-hotel ceiling, by the same rate
             limiter and the same response (a 429 on the web, recorded but
             unanswered on WhatsApp).
  spend      model cost this calendar month (UTC), summed from
             ai_requests. Over it, the hotel's guests are still answered,
             by rules and the hotel's own passages, without a model: see
             model_router.suspended. Staff see why on GET .../staff/usage.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.models import Hotel
from conversa.core.config import settings
from conversa.dialog.models import AiRequest, Conversation, Message, Sender

COST_CEILING = "monthly AI cost ceiling reached"


def month_start(now: datetime) -> datetime:
    return now.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def _overrides(db: AsyncSession, hotel_id: int) -> tuple[int | None, float | None]:
    row = (await db.execute(
        select(Hotel.daily_message_limit, Hotel.monthly_ai_cost_limit).where(Hotel.id == hotel_id)
    )).one_or_none()
    return (row[0], row[1]) if row else (None, None)


async def message_limit(db: AsyncSession, hotel_id: int) -> int:
    own, _ = await _overrides(db, hotel_id)
    return own if own is not None else settings.chat_per_hotel_per_day


async def cost_limit(db: AsyncSession, hotel_id: int) -> float | None:
    _, own = await _overrides(db, hotel_id)
    return own if own is not None else settings.ai_cost_per_hotel_per_month


async def cost_this_month(db: AsyncSession, hotel_id: int, now: datetime | None = None) -> float:
    since = month_start(now or datetime.now(timezone.utc))
    total = await db.scalar(
        select(func.coalesce(func.sum(AiRequest.cost_estimate), 0.0))
        .join(Conversation, Conversation.id == AiRequest.conversation_id)
        .where(Conversation.hotel_id == hotel_id, AiRequest.created_at >= since)
    )
    return float(total or 0.0)


async def over_cost_ceiling(db: AsyncSession, hotel_id: int, now: datetime | None = None) -> bool:
    limit = await cost_limit(db, hotel_id)
    if limit is None:
        return False
    return await cost_this_month(db, hotel_id, now) >= limit


async def report(db: AsyncSession, hotel_id: int, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    messages = await db.scalar(
        select(func.count()).select_from(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Conversation.hotel_id == hotel_id, Message.sender == Sender.guest,
               Message.created_at >= now - timedelta(hours=24))
    )
    spent = await cost_this_month(db, hotel_id, now)
    ceiling = await cost_limit(db, hotel_id)
    suspended = ceiling is not None and spent >= ceiling
    return {
        "guest_messages_24h": int(messages or 0),
        "daily_message_limit": await message_limit(db, hotel_id),
        "ai_cost_this_month": round(spent, 6),
        "monthly_ai_cost_limit": ceiling,
        "month_started": month_start(now),
        "models_suspended": suspended,
        "reason": COST_CEILING if suspended else None,
    }
