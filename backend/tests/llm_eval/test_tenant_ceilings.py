"""
Per-hotel ceilings (security batch, 10 Dec): guest messages a day and model
spend a month, each a deployment default a platform admin can override.

The message ceiling runs over real HTTP against real Redis (as in
test_rate_limits.py); the spend ceiling against real Postgres, with the
model provider faked.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from starlette.concurrency import run_in_threadpool
from sqlalchemy import delete, select

from app.modules.receptionist.services import conversation as convo
from app.modules.receptionist.services import usage
from app.platform import audit
from app.platform.models import Hotel
from conversa.core import model_router
from conversa.core.config import settings
from conversa.dialog.models import AiPurpose, AiRequest, Channel, Conversation

from tests.llm_eval.test_tenant_isolation import (  # noqa: F401
    _configured,
    _platform_admin,
    _staff_of,
    client,
    tenants,
)

CHAT = "/api/receptionist/chat"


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


def _start(client, hotel_id):
    return client.post(CHAT, json={"hotel_id": hotel_id, "message": "hello"})


# --- the switch ------------------------------------------------------------

@pytest.fixture
def fake_fast(monkeypatch):
    calls = []
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "groq")
    monkeypatch.setattr(model_router, "_spent_until", {})

    def handler(system, prompt, *, max_tokens):
        calls.append(prompt)
        return "Hello", {}

    monkeypatch.setitem(model_router._FAST_PROVIDERS, "groq", handler)
    return calls


def test_suspended_calls_never_reach_the_provider(fake_fast):
    with model_router.suspended("test"):
        with pytest.raises(model_router.ModelsSuspended):
            model_router.translate("namaste")
    assert fake_fast == []
    model_router.translate("namaste")
    assert len(fake_fast) == 1, "the switch must not outlive its block"


def test_it_follows_the_turn_into_the_threadpool(fake_fast):
    async def turn():
        with model_router.suspended("test"):
            await run_in_threadpool(model_router.translate, "namaste")
    with pytest.raises(model_router.ModelsSuspended):
        asyncio.run(turn())
    assert fake_fast == []


def test_one_hotels_switch_is_not_anothers(fake_fast):
    async def over():
        with model_router.suspended("test"):
            await asyncio.sleep(0.01)
            try:
                await run_in_threadpool(model_router.translate, "a")
            except model_router.ModelsSuspended:
                return "suspended"

    async def under():
        await asyncio.sleep(0.005)
        await run_in_threadpool(model_router.translate, "b")
        return "answered"

    async def both():
        return await asyncio.gather(over(), under())
    assert asyncio.run(both()) == ["suspended", "answered"]
    assert len(fake_fast) == 1, "only the hotel under its ceiling called the model"


# --- spend -----------------------------------------------------------------

def _spend(hotel_id, amounts_and_dates):
    async def add(db):
        conv = Conversation(hotel_id=hotel_id, channel=Channel.website)
        db.add(conv)
        await db.flush()
        for amount, when in amounts_and_dates:
            db.add(AiRequest(conversation_id=conv.id, model_used="m",
                             purpose=AiPurpose.chat, cost_estimate=amount, created_at=when))
        await db.commit()
    _run(add)


NOW = datetime(2027, 3, 15, 12, tzinfo=timezone.utc)


def test_spend_is_this_hotels_this_month(tenants):
    a, b = tenants["a"], tenants["b"]
    _spend(a, [(0.40, datetime(2027, 3, 1, 0, 0, 1, tzinfo=timezone.utc)),
               (0.10, datetime(2027, 3, 14, tzinfo=timezone.utc)),
               (9.00, datetime(2027, 2, 28, 23, 59, tzinfo=timezone.utc)),
               (None, datetime(2027, 3, 10, tzinfo=timezone.utc))])
    _spend(b, [(5.00, datetime(2027, 3, 10, tzinfo=timezone.utc))])
    assert _run(lambda db: usage.cost_this_month(db, a, NOW)) == pytest.approx(0.50)


def test_the_ceiling_default_and_override(tenants, monkeypatch):
    a = tenants["a"]
    _spend(a, [(0.50, datetime(2027, 3, 2, tzinfo=timezone.utc))])
    monkeypatch.setattr(settings, "ai_cost_per_hotel_per_month", None)
    assert not _run(lambda db: usage.over_cost_ceiling(db, a, NOW))
    monkeypatch.setattr(settings, "ai_cost_per_hotel_per_month", 0.25)
    assert _run(lambda db: usage.over_cost_ceiling(db, a, NOW))

    async def lift(db):
        (await db.get(Hotel, a)).monthly_ai_cost_limit = 10.0
        await db.commit()
    _run(lift)
    assert not _run(lambda db: usage.over_cost_ceiling(db, a, NOW))


def test_a_turn_over_the_ceiling_runs_without_models(tenants, monkeypatch):
    a, b = tenants["a"], tenants["b"]
    _spend(a, [(1.00, datetime.now(timezone.utc))])
    monkeypatch.setattr(settings, "ai_cost_per_hotel_per_month", 0.50)
    seen = []
    real = convo._send_message_or_start

    async def spy(db, **kw):
        seen.append((kw["hotel_id"], model_router._SUSPENDED.get()))
        return await real(db, **kw)
    monkeypatch.setattr(convo, "_send_message_or_start", spy)

    async def turn(db, hotel_id):
        result = await convo.send_message(db, hotel_id=hotel_id, text="Is there parking?")
        await db.rollback()
        return result
    assert _run(lambda db: turn(db, a)).reply
    _run(lambda db: turn(db, b))
    assert seen == [(a, usage.COST_CEILING), (b, None)]


# --- messages --------------------------------------------------------------

def test_the_daily_message_ceiling(client, tenants, monkeypatch):
    a, b = tenants["a"], tenants["b"]
    monkeypatch.setattr(settings, "chat_per_hotel_per_day", 2)
    assert [_start(client, a).status_code for _ in range(3)] == [200, 200, 429]
    assert _start(client, b).status_code == 200


def test_a_platform_admin_raises_one_hotels_ceiling(client, tenants, monkeypatch):
    a = tenants["a"]
    monkeypatch.setattr(settings, "chat_per_hotel_per_day", 1)
    res = client.put(f"/api/platform/hotels/{a}/limits",
                     json={"daily_message_limit": 3, "monthly_ai_cost_limit": 20},
                     headers=_platform_admin())
    assert res.status_code == 200, res.text
    assert res.json()["daily_message_limit"] == 3
    assert [_start(client, a).status_code for _ in range(4)] == [200, 200, 200, 429]

    async def rows(db):
        return list((await db.execute(select(audit.AuditLog).where(
            audit.AuditLog.hotel_id == a, audit.AuditLog.action == "hotel.limits"))).scalars())
    [row] = _run(rows)
    assert row.detail["changes"] == {
        "daily_message_limit": [None, 3], "monthly_ai_cost_limit": [None, 20.0]}

    async def cleanup(db):
        await db.execute(delete(audit.AuditLog).where(audit.AuditLog.hotel_id == a))
        await db.commit()
    _run(cleanup)


def test_staff_see_where_they_stand(client, tenants, monkeypatch):
    a = tenants["a"]
    monkeypatch.setattr(settings, "ai_cost_per_hotel_per_month", 0.50)
    _spend(a, [(0.75, datetime.now(timezone.utc))])
    _start(client, a)
    res = client.get(f"/api/receptionist/staff/usage?hotel_id={a}", headers=_staff_of(a))
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["guest_messages_24h"] == 1
    assert body["ai_cost_this_month"] == pytest.approx(0.75)
    assert body["models_suspended"] is True
    assert body["reason"] == usage.COST_CEILING
