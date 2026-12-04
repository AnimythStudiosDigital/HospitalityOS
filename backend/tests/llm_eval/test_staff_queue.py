"""
The staff queue: needs you, waiting on guest, done - and why it was closed.

A conversation a person is involved in sits in "needs you" until a person
speaks, then in "waiting on guest" until the guest does. Resolving requires a
reason (answered / booked / lost / spam). Conversations the AI handled alone
are "done" without anyone touching them.
"""
from __future__ import annotations

import pytest

from app.demo import load as demo_load
from app.modules.receptionist.services import conversation as convo
from app.modules.receptionist.services import staff as staff_svc
from app.platform.users import User, UserRole
from conversa.dialog.models import ConversationResolution, ConversationStatus

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def setup(db):
    hotel_id = (await demo_load.load(db)).hotel_id
    user = User(email="maya@juniper-demo.com", hashed_password="x", full_name="Maya Gurung",
                hotel_id=hotel_id, role=UserRole.staff)
    db.add(user)
    await db.flush()
    return hotel_id, user


async def _queue(db, hotel_id, cid):
    rows = await staff_svc.list_conversations(db, hotel_id=hotel_id)
    return next(r.queue for r in rows if r.id == cid)


async def test_a_conversation_moves_through_the_queue(db, setup):
    hotel_id, user = setup
    cid = (await convo.send_message(db, hotel_id=hotel_id, text="What time is check-out?")).conversation_id
    assert await _queue(db, hotel_id, cid) == "done", "the AI handled it alone"

    await convo.send_message(db, hotel_id=hotel_id, text="I want to talk to a person", conversation_id=cid)
    assert await _queue(db, hotel_id, cid) == "needs_you"

    await staff_svc.post_staff_message(db, conversation_id=cid, hotel_id=hotel_id,
                                       content="Maya here.", user_id=user.id)
    assert await _queue(db, hotel_id, cid) == "waiting_on_guest"

    await convo.send_message(db, hotel_id=hotel_id, text="Thanks, one more thing", conversation_id=cid)
    assert await _queue(db, hotel_id, cid) == "needs_you", "the guest spoke last"

    await staff_svc.set_conversation_status(db, conversation_id=cid, hotel_id=hotel_id,
                                            status=ConversationStatus.resolved,
                                            resolution=ConversationResolution.booked)
    assert await _queue(db, hotel_id, cid) == "done"
    row = next(r for r in await staff_svc.list_conversations(db, hotel_id=hotel_id) if r.id == cid)
    assert row.resolution == "booked"


async def test_the_queue_filter_and_counts_agree(db, setup):
    hotel_id, user = setup
    a = (await convo.send_message(db, hotel_id=hotel_id, text="I want to talk to a person")).conversation_id
    b = (await convo.send_message(db, hotel_id=hotel_id, text="I want to talk to a person")).conversation_id
    await staff_svc.post_staff_message(db, conversation_id=b, hotel_id=hotel_id, content="Hi", user_id=user.id)
    c = (await convo.send_message(db, hotel_id=hotel_id, text="Is there parking?")).conversation_id

    by_queue = {q: {r.id for r in await staff_svc.list_conversations(db, hotel_id=hotel_id, queue=q)}
                for q in staff_svc.QUEUES}
    assert a in by_queue["needs_you"] and b in by_queue["waiting_on_guest"] and c in by_queue["done"]
    m = await staff_svc.metrics(db, hotel_id=hotel_id)
    assert (m.needs_you, m.waiting_on_guest, m.done) == tuple(len(by_queue[q]) for q in staff_svc.QUEUES)


async def test_resolving_needs_a_reason_and_reopening_clears_it(db, setup):
    hotel_id, _ = setup
    cid = (await convo.send_message(db, hotel_id=hotel_id, text="Hello")).conversation_id
    with pytest.raises(ValueError):
        await staff_svc.set_conversation_status(db, conversation_id=cid, hotel_id=hotel_id,
                                                status=ConversationStatus.resolved)
    conv = await staff_svc.set_conversation_status(db, conversation_id=cid, hotel_id=hotel_id,
                                                   status=ConversationStatus.resolved,
                                                   resolution=ConversationResolution.spam)
    assert conv.resolution == "spam"
    conv = await staff_svc.set_conversation_status(db, conversation_id=cid, hotel_id=hotel_id,
                                                   status=ConversationStatus.active)
    assert conv.resolution is None and conv.resolved_at is None
