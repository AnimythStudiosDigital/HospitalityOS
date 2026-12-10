"""
Stale conversations (agreed 10 Dec): closed after days of silence, never
quietly.

  waiting on guest  staff spoke last; 7 days of silence -> no_reply
  needs you         a guest is waiting for a person; overdue at 3 days,
                    closed as unanswered at 14 - and counted as a miss

Against real Postgres, with fixed clocks.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select

from app.modules.receptionist.services import analytics, expiry, staff
from app.platform import audit
from app.platform.models import Hotel
from conversa.core.config import settings
from conversa.dialog.models import (
    Channel, Conversation, ConversationResolution, ConversationStatus, Message, Sender,
)
from conversa.dialog.replies import ESCALATION_CONFIRMED


def _run(fn):
    async def wrapped():
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        engine = create_async_engine(settings.database_url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                return await fn(db)
        finally:
            await engine.dispose()
    return asyncio.run(wrapped())


NOW = datetime.now(timezone.utc)
HANDOVER = next(iter(ESCALATION_CONFIRMED.values()))


def _ago(days):
    return NOW - timedelta(days=days)


@pytest.fixture
def queue():
    """One hotel, one conversation per case. Each: (status, [(sender, days ago, text)])."""
    cases = {
        "staff_8d": (ConversationStatus.escalated,
                     [(Sender.guest, 9, "Is the pool open?"), (Sender.ai, 9, HANDOVER),
                      (Sender.staff, 8, "Yes, 7 to 7.")]),
        "staff_6d": (ConversationStatus.escalated,
                     [(Sender.guest, 7, "Parking?"), (Sender.ai, 7, HANDOVER),
                      (Sender.staff, 6, "Yes, free.")]),
        "guest_15d": (ConversationStatus.escalated,
                      [(Sender.guest, 15, "Can I speak to someone?"), (Sender.ai, 15, HANDOVER)]),
        # Overdue for a week, and still not closed: 14 days, not 7.
        "guest_10d": (ConversationStatus.escalated,
                      [(Sender.guest, 10, "Please call me back"), (Sender.ai, 10, HANDOVER)]),
        "guest_4d": (ConversationStatus.escalated,
                     [(Sender.guest, 4, "Hello? Anyone?"), (Sender.ai, 4, HANDOVER)]),
        "guest_2d": (ConversationStatus.escalated,
                     [(Sender.guest, 2, "Is someone there?"), (Sender.ai, 2, HANDOVER)]),
        # Staff replied once, then the guest wrote again and waited 15 days.
        "guest_again_15d": (ConversationStatus.escalated,
                            [(Sender.guest, 20, "Rooms on the 3rd?"), (Sender.ai, 20, HANDOVER),
                             (Sender.staff, 19, "Let me check."),
                             (Sender.guest, 15, "Any news?")]),
        "ai_only_30d": (ConversationStatus.active,
                        [(Sender.guest, 30, "Breakfast?"), (Sender.ai, 30, "7 to 10.")]),
    }
    ids: dict = {}

    async def setup(db):
        hotel = Hotel(name=f"Stale {uuid.uuid4().hex[:8]}", city="Pokhara")
        db.add(hotel)
        await db.flush()
        ids["hotel"] = hotel.id
        for key, (status, messages) in cases.items():
            c = Conversation(hotel_id=hotel.id, channel=Channel.website, status=status,
                             started_at=_ago(messages[0][1]) - timedelta(minutes=1),
                             escalation_trigger="guest_request"
                             if status is ConversationStatus.escalated else None)
            db.add(c)
            await db.flush()
            for i, (sender, days, text) in enumerate(messages):
                db.add(Message(conversation_id=c.id, sender=sender, content=text,
                               created_at=_ago(days) + timedelta(seconds=i)))
            ids[key] = c.id
        await db.commit()
    _run(setup)
    yield ids

    async def teardown(db):
        await db.execute(delete(audit.AuditLog).where(audit.AuditLog.hotel_id == ids["hotel"]))
        await db.execute(delete(Hotel).where(Hotel.id == ids["hotel"]))
        await db.commit()
    _run(teardown)


def _state(ids, key):
    async def get(db):
        c = await db.get(Conversation, ids[key])
        return c.status, c.resolution
    return _run(get)


def _expire():
    return _run(lambda db: expiry.expire(db, now=NOW))


def test_what_closes_and_how(queue):
    _expire()
    resolved = ConversationStatus.resolved
    assert _state(queue, "staff_8d") == (resolved, "no_reply")
    assert _state(queue, "guest_15d") == (resolved, "unanswered")
    assert _state(queue, "guest_again_15d") == (resolved, "unanswered")
    for key in ("staff_6d", "guest_10d", "guest_4d", "guest_2d"):
        assert _state(queue, key) == (ConversationStatus.escalated, None), key
    assert _state(queue, "ai_only_30d") == (ConversationStatus.active, None)


def test_a_guest_waiting_is_overdue_before_it_is_closed(queue):
    rows = _run(lambda db: staff.list_conversations(db, hotel_id=queue["hotel"]))
    overdue = {r.id for r in rows if r.overdue}
    assert overdue == {queue["guest_15d"], queue["guest_10d"], queue["guest_4d"],
                       queue["guest_again_15d"]}
    metrics = _run(lambda db: staff.metrics(db, hotel_id=queue["hotel"]))
    assert metrics.overdue == 4
    _expire()
    rows = _run(lambda db: staff.list_conversations(db, hotel_id=queue["hotel"]))
    assert {r.id for r in rows if r.overdue} == {queue["guest_10d"], queue["guest_4d"]}


def test_once_audited_then_nothing_more(queue):
    first = _expire()[queue["hotel"]]
    assert sorted(first["unanswered"]) == sorted([queue["guest_15d"], queue["guest_again_15d"]])
    assert first["no_reply"] == [queue["staff_8d"]]
    assert queue["hotel"] not in _expire()

    async def rows(db):
        return list((await db.execute(select(audit.AuditLog).where(
            audit.AuditLog.hotel_id == queue["hotel"],
            audit.AuditLog.action == "conversations.expire"))).scalars())
    [row] = _run(rows)
    assert row.actor_type == "system"
    assert row.detail["no_reply"] == [queue["staff_8d"]]


def test_a_closed_take_over_hands_back_to_the_ai(queue):
    async def take(db):
        c = await db.get(Conversation, queue["guest_15d"])
        c.taken_over_by_user_id, c.taken_over_at = None, _ago(15)
        await db.commit()
    _run(take)
    _expire()

    async def check(db):
        c = await db.get(Conversation, queue["guest_15d"])
        return c.taken_over_at, c.resolved_at
    taken_at, resolved_at = _run(check)
    assert taken_at is None and resolved_at is not None


def test_unanswered_counts_as_a_miss(queue):
    before = _run(lambda db: analytics.analytics(db, hotel_id=queue["hotel"], days=60))
    _expire()
    after = _run(lambda db: analytics.analytics(db, hotel_id=queue["hotel"], days=60))
    assert (after.closed_unanswered, after.closed_no_reply) == (2, 1)
    assert after.staff_waits_missed == 2
    assert after.staff_waits_open == before.staff_waits_open - 2


@pytest.mark.parametrize("resolution", ["no_reply", "unanswered"])
def test_staff_cannot_choose_the_systems_resolutions(queue, resolution):
    async def close(db):
        return await staff.set_conversation_status(
            db, conversation_id=queue["guest_2d"], hotel_id=queue["hotel"],
            status=ConversationStatus.resolved,
            resolution=ConversationResolution(resolution))
    with pytest.raises(ValueError):
        _run(close)
