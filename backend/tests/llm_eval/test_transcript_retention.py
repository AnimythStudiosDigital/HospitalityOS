"""
Transcript retention (security batch, 10 Dec).

Against real Postgres: retention.purge redacts what it should, leaves what
it must, and the setting has its own admin-only, audited route that the
setup form's autosave cannot reset.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.core.security import issue_token
from app.main import app
from app.modules.receptionist.models.booking import BookingInquiry, InquiryStatus
from app.modules.receptionist.services import retention
from app.platform import audit
from app.platform.guests import Guest
from app.platform.models import Hotel
from conversa.core.config import settings
from conversa.core.db import get_db
from conversa.dialog.models import (
    AiRequest, Channel, ChannelInbound, ChannelMedia, Conversation,
    ConversationStatus, Message, Sender,
)

NOW = datetime(2027, 6, 1, 3, 30, tzinfo=timezone.utc)
JWT_SECRET = "test-jwt-secret-for-the-retention-suite"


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


def _ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


@pytest.fixture
def world():
    """Hotel K keeps 30 days; hotel F keeps everything."""
    tag = uuid.uuid4().hex[:8]
    ids: dict = {}

    async def setup(db):
        keep = Hotel(name=f"Retention K {tag}", city="Pokhara", transcript_retention_days=30)
        forever = Hotel(name=f"Retention F {tag}", city="Pokhara")
        db.add_all([keep, forever])
        await db.flush()
        shared_guest = Guest(phone=f"+97798{tag[:6]}", name="Shared")
        lone_guest = Guest(phone=f"+97797{tag[:6]}", name="Lone")
        db.add_all([shared_guest, lone_guest])
        await db.flush()

        def convo(hotel, status, started, last, **kw):
            c = Conversation(hotel_id=hotel.id, channel=Channel.whatsapp, status=status,
                             started_at=started, external_ref=f"9779{tag}", **kw)
            db.add(c)
            return c, last

        old, _ = convo(keep, ConversationStatus.resolved, _ago(45), _ago(40),
                       guest_id=lone_guest.id, access_token_hash="x" * 64,
                       escalation_reason="Guest said: my card was charged twice")
        recent_reply, _ = convo(keep, ConversationStatus.resolved, _ago(45), _ago(5))
        still_open, _ = convo(keep, ConversationStatus.escalated, _ago(45), _ago(40))
        open_lead, _ = convo(keep, ConversationStatus.resolved, _ago(45), _ago(40),
                             guest_id=shared_guest.id)
        young, _ = convo(keep, ConversationStatus.resolved, _ago(20), _ago(20))
        elsewhere, _ = convo(forever, ConversationStatus.resolved, _ago(400), _ago(400))
        await db.flush()

        last = {old.id: _ago(40), recent_reply.id: _ago(5), still_open.id: _ago(40),
                open_lead.id: _ago(40), young.id: _ago(20), elsewhere.id: _ago(400)}
        for cid, when in last.items():
            db.add(Message(conversation_id=cid, sender=Sender.guest,
                           content="My room number is 204", created_at=when - timedelta(hours=1)))
            db.add(Message(conversation_id=cid, sender=Sender.ai,
                           content="Thanks", created_at=when))
        await db.flush()
        photo_msg = (await db.execute(
            select(Message.id).where(Message.conversation_id == old.id).limit(1))).scalar_one()
        db.add(ChannelMedia(hotel_id=keep.id, message_id=photo_msg, media_ref="m1",
                            kind="image", status="stored"))
        db.add(ChannelInbound(channel="whatsapp", external_id=f"wamid.{tag}.1", hotel_id=keep.id,
                              sender_ref="9779", kind="text", text="My room number is 204",
                              status="processed", conversation_id=old.id,
                              received_at=_ago(40)))
        db.add(ChannelInbound(channel="whatsapp", external_id=f"wamid.{tag}.2", hotel_id=keep.id,
                              sender_ref="9779", kind="reaction", text="👍",
                              status="ignored", received_at=_ago(40)))
        db.add(ChannelInbound(channel="whatsapp", external_id=f"wamid.{tag}.3", hotel_id=keep.id,
                              sender_ref="9779", kind="text", text="still waiting",
                              status="received", received_at=_ago(40)))
        db.add(AiRequest(conversation_id=old.id, model_used="m", cost_estimate=0.002))
        db.add(BookingInquiry(conversation_id=old.id, hotel_id=keep.id, guest_id=lone_guest.id,
                              status=InquiryStatus.confirmed, raw_request="2 people, 24-27 Dec"))
        db.add(BookingInquiry(conversation_id=open_lead.id, hotel_id=keep.id,
                              guest_id=shared_guest.id, status=InquiryStatus.new,
                              raw_request="4 people, 30 Dec"))
        await db.commit()
        ids.update(keep=keep.id, forever=forever.id, old=old.id, recent_reply=recent_reply.id,
                   still_open=still_open.id, open_lead=open_lead.id, young=young.id,
                   elsewhere=elsewhere.id, shared_guest=shared_guest.id,
                   lone_guest=lone_guest.id, tag=tag)

    _run(setup)
    yield ids

    async def teardown(db):
        hotels = [ids["keep"], ids["forever"]]
        await db.execute(delete(audit.AuditLog).where(audit.AuditLog.hotel_id.in_(hotels)))
        await db.execute(delete(Hotel).where(Hotel.id.in_(hotels)))
        await db.execute(delete(Guest).where(Guest.id.in_([ids["shared_guest"], ids["lone_guest"]])))
        await db.commit()
    _run(teardown)


def _messages(db, cid):
    return db.scalar(select(func.count()).select_from(Message).where(Message.conversation_id == cid))


def test_an_old_closed_transcript_is_redacted_not_deleted(world):
    _run(lambda db: retention.purge(db, now=NOW))

    async def check(db):
        c = await db.get(Conversation, world["old"])
        assert c is not None and c.transcript_purged_at == NOW
        assert (c.external_ref, c.access_token_hash, c.escalation_reason, c.guest_id) == (None,) * 4
        assert c.status == ConversationStatus.resolved
        assert await _messages(db, world["old"]) == 0
        assert await db.scalar(select(func.count()).select_from(ChannelMedia)
                               .where(ChannelMedia.hotel_id == world["keep"])) == 0
        assert await db.scalar(select(func.count()).select_from(ChannelInbound)
                               .where(ChannelInbound.conversation_id == world["old"])) == 0
        # Costs and the lead stay; the guest's own words and identity go.
        assert await db.scalar(select(func.count()).select_from(AiRequest)
                               .where(AiRequest.conversation_id == world["old"])) == 1
        inquiry = (await db.execute(select(BookingInquiry)
                   .where(BookingInquiry.conversation_id == world["old"]))).scalar_one()
        assert inquiry.status == InquiryStatus.confirmed
        assert (inquiry.raw_request, inquiry.guest_id) == (None, None)
        assert await db.get(Guest, world["lone_guest"]) is None
    _run(check)


def test_what_it_must_not_touch(world):
    _run(lambda db: retention.purge(db, now=NOW))

    async def check(db):
        for key in ("recent_reply", "still_open", "open_lead", "young", "elsewhere"):
            c = await db.get(Conversation, world[key])
            assert c.transcript_purged_at is None, key
            assert await _messages(db, world[key]) == 2, key
        # Shared with an unfinished booking inquiry: the guest stays.
        assert await db.get(Guest, world["shared_guest"]) is not None
        stray = {r.status for r in (await db.execute(select(ChannelInbound).where(
            ChannelInbound.hotel_id == world["keep"],
            ChannelInbound.conversation_id.is_(None)))).scalars()}
        assert stray == {"received"}  # the ignored reaction went; the unprocessed one waits
    _run(check)


def test_it_is_audited_once_and_a_rerun_does_nothing(world):
    first = _run(lambda db: retention.purge(db, now=NOW))
    assert first[world["keep"]] == {"conversations": 1, "inbound_copies": 1}
    assert world["forever"] not in first
    second = _run(lambda db: retention.purge(db, now=NOW))
    assert world["keep"] not in second

    async def rows(db):
        return list((await db.execute(select(audit.AuditLog).where(
            audit.AuditLog.hotel_id == world["keep"],
            audit.AuditLog.action == "transcripts.purge"))).scalars())
    [row] = _run(rows)
    assert row.actor_type == "system"
    assert row.detail["conversations"] == 1 and row.detail["retention_days"] == 30


# --- the setting -----------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    monkeypatch.setattr(settings, "jwt_secret", JWT_SECRET)
    monkeypatch.setattr(settings, "jwt_expire_minutes", 60)

    async def _override():
        engine = create_async_engine(settings.database_url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as s:
                yield s
        finally:
            await engine.dispose()

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


def _as(hotel_id, role="admin"):
    token, _ = issue_token(user_id=987655, email=f"{role}@retention-fixture.com",
                           role=role, hotel_id=hotel_id)
    return {"Authorization": f"Bearer {token}"}


def test_an_admin_sets_it_and_it_is_audited(client, world):
    url = f"/api/platform/hotels/{world['forever']}/retention"
    res = client.put(url, json={"transcript_retention_days": 90}, headers=_as(world["forever"]))
    assert res.status_code == 200, res.text
    assert res.json()["transcript_retention_days"] == 90

    async def rows(db):
        return list((await db.execute(select(audit.AuditLog).where(
            audit.AuditLog.hotel_id == world["forever"],
            audit.AuditLog.action == "hotel.retention"))).scalars())
    [row] = _run(rows)
    assert row.detail["changes"] == {"transcript_retention_days": [None, 90]}


@pytest.mark.parametrize("role,days,expected", [
    ("staff", 90, 403),
    ("manager", 90, 403),
    ("admin", 3, 422),
    ("admin", 5000, 422),
])
def test_who_and_how_little(client, world, role, days, expected):
    res = client.put(f"/api/platform/hotels/{world['forever']}/retention",
                     json={"transcript_retention_days": days}, headers=_as(world["forever"], role))
    assert res.status_code == expected


def test_another_hotels_admin_gets_404(client, world):
    res = client.put(f"/api/platform/hotels/{world['keep']}/retention",
                     json={"transcript_retention_days": None}, headers=_as(world["forever"]))
    assert res.status_code == 404


def test_the_setup_autosave_cannot_reset_it(client, world):
    who = _as(world["keep"])
    hotel = client.get(f"/api/platform/hotels/{world['keep']}", headers=who).json()
    res = client.put(f"/api/platform/hotels/{world['keep']}",
                     json={"name": hotel["name"], "room_types": [], "policies": [],
                           "transcript_retention_days": None},
                     headers=who)
    assert res.status_code == 200
    assert res.json()["transcript_retention_days"] == 30
