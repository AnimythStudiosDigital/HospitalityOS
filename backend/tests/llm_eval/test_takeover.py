"""
Staff takeover: when a person is talking to the guest, the AI says nothing.

Found in guest testing (4 Dec): a staff reply left the conversation
"active", and the AI answered the guest's next message over the staff
member. Now the first staff reply takes the conversation over, the AI is
silent until it is handed back, and the guest's widget can see who joined.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.demo import load as demo_load
from app.modules.receptionist.services import conversation as convo
from app.modules.receptionist.services import staff as staff_svc
from app.platform.users import User, UserRole
from conversa.dialog.models import ConversationResolution, ConversationStatus, Message, Sender

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def setup(db):
    hotel_id = (await demo_load.load(db)).hotel_id
    user = User(email="maya@juniper-demo.com", hashed_password="x", full_name="Maya Gurung",
                hotel_id=hotel_id, role=UserRole.staff)
    db.add(user)
    await db.flush()
    return hotel_id, user


async def _ai_messages(db, cid):
    return (await db.execute(select(Message).where(
        Message.conversation_id == cid, Message.sender == Sender.ai))).scalars().all()


async def test_a_staff_reply_takes_over_and_silences_the_ai(db, setup):
    hotel_id, user = setup
    first = await convo.send_message(db, hotel_id=hotel_id, text="What time is check-out?")
    cid = first.conversation_id
    await staff_svc.post_staff_message(db, conversation_id=cid, hotel_id=hotel_id,
                                       content="Hi, Maya here.", user_id=user.id)
    ai_before = len(await _ai_messages(db, cid))

    turn = await convo.send_message(db, hotel_id=hotel_id, text="Is breakfast included?",
                                    conversation_id=cid)

    assert turn.intent is convo.ChatIntent.staff
    assert turn.reply == ""
    assert len(await _ai_messages(db, cid)) == ai_before, "the AI added a message"
    guest = [m.content for m in await convo.get_messages(db, cid) if m.sender is Sender.guest]
    assert guest[-1] == "Is breakfast included?", "the guest's message must still be recorded"


async def test_take_over_without_replying_also_silences_the_ai(db, setup):
    hotel_id, user = setup
    cid = (await convo.send_message(db, hotel_id=hotel_id, text="Hello")).conversation_id
    conv = await staff_svc.take_over(db, conversation_id=cid, hotel_id=hotel_id, user_id=user.id)
    assert conv.status is ConversationStatus.escalated and conv.taken_over_by_user_id == user.id
    turn = await convo.send_message(db, hotel_id=hotel_id, text="Do you have parking?",
                                    conversation_id=cid)
    assert turn.intent is convo.ChatIntent.staff and turn.reply == ""


async def test_hand_back_lets_the_ai_answer_again(db, setup):
    hotel_id, user = setup
    cid = (await convo.send_message(db, hotel_id=hotel_id, text="Hello")).conversation_id
    await staff_svc.take_over(db, conversation_id=cid, hotel_id=hotel_id, user_id=user.id)
    conv = await staff_svc.hand_back(db, conversation_id=cid, hotel_id=hotel_id)
    assert conv.taken_over_by_user_id is None and conv.status is ConversationStatus.active
    turn = await convo.send_message(db, hotel_id=hotel_id, text="What time is check-out?",
                                    conversation_id=cid)
    assert turn.intent is convo.ChatIntent.answer


async def test_resolving_hands_back_too(db, setup):
    hotel_id, user = setup
    cid = (await convo.send_message(db, hotel_id=hotel_id, text="Hello")).conversation_id
    await staff_svc.take_over(db, conversation_id=cid, hotel_id=hotel_id, user_id=user.id)
    conv = await staff_svc.set_conversation_status(db, conversation_id=cid, hotel_id=hotel_id,
                                                   status=ConversationStatus.resolved,
                                                   resolution=ConversationResolution.answered)
    assert conv.taken_over_by_user_id is None


async def test_takeover_api_and_guest_view(db, setup):
    from httpx import ASGITransport, AsyncClient

    from app.core.auth import Principal, require_staff
    from app.main import app
    from conversa.core.db import get_db

    hotel_id, user = setup
    first = await convo.send_message(db, hotel_id=hotel_id, text="Hello")
    cid, token = first.conversation_id, first.conversation_token

    async def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[require_staff] = lambda: Principal(
        user_id=user.id, email=user.email, role="staff", hotel_id=hotel_id, method="jwt")
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post(f"/api/receptionist/staff/conversations/{cid}/take-over",
                             json={"hotel_id": hotel_id})
            assert r.status_code == 200, r.text
            assert r.json()["handled_by"] == "Maya" and r.json()["handled_by_user_id"] == user.id
            g = await c.get(f"/api/receptionist/conversations/{cid}", params={"hotel_id": hotel_id},
                            headers={"X-Conversation-Token": token})
            assert g.status_code == 200, g.text
            assert g.json()["handled_by"] == "Maya"
            assert g.json()["handled_by_user_id"] is None, "the guest must not see staff ids"
            r = await c.post(f"/api/receptionist/staff/conversations/{cid}/hand-back",
                             json={"hotel_id": hotel_id})
            assert r.status_code == 200 and r.json()["handled_by"] is None
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(require_staff, None)


async def test_staff_replies_are_in_the_history_the_model_sees(db, setup):
    """Left out, a question staff had answered looked unanswered to the model,
    which after a hand-back refused it again before answering the new one
    (browser test, 4 Dec)."""
    hotel_id, user = setup
    cid = (await convo.send_message(db, hotel_id=hotel_id, text="Hello")).conversation_id
    await staff_svc.post_staff_message(db, conversation_id=cid, hotel_id=hotel_id,
                                       content="Breakfast is included.", user_id=user.id)
    turns = [convo._as_turn(m) for m in await convo.get_messages(db, cid)]
    staff_turns = [t for t in turns if "Breakfast is included." in t["content"]]
    assert staff_turns and staff_turns[0]["role"] == "assistant"
    assert staff_turns[0]["content"].startswith("[Hotel staff")
