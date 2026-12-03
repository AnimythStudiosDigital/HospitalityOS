"""
A question about capacity is a fact, not a booking.

Found on the dev stack (3 Dec): with Groq classifying, "how many people per
room" and "kati jana auna milxa" opened the booking flow and asked for a
check-in date. The guest wanted a number; the conversation died. Here the
model's verdict is forced to the wrong answer, to prove the override holds
whatever the model says.
"""
from __future__ import annotations

import pytest

from app.demo import load as demo_load
from app.modules.receptionist.services import conversation as convo
from conversa.dialog import intent as intent_svc
from conversa.dialog.intent import GuestIntent, IntentResult

pytestmark = pytest.mark.asyncio


@pytest.fixture
def model_says_booking(monkeypatch):
    monkeypatch.setattr(
        intent_svc, "classify",
        lambda text, **kw: IntentResult(GuestIntent.booking_request, method="model"),
    )


@pytest.mark.parametrize(
    "text",
    [
        "how many people per room",
        "How many guests can stay in the Family Room?",
        "what is the maximum occupancy of the suite?",
        "kati jana auna milxa",
        "family room ma kati jana basna milcha?",
        "फेमिली रुममा कति जना बस्न मिल्छ?",
    ],
)
async def test_a_capacity_question_is_answered_not_booked(db, model_says_booking, text):
    hotel_id = (await demo_load.load(db)).hotel_id
    turn = await convo.send_message(db, hotel_id=hotel_id, text=text)
    assert turn.intent is not convo.ChatIntent.booking, f"{text!r} opened the booking flow"


@pytest.mark.parametrize(
    "text",
    [
        "we are 3, can we book a room from 22 December to 25 December?",
        "Room for 2 people from 22 December, how many can the suite sleep?",
        "२२ डिसेम्बर देखि ३ जना, कोठा मिल्छ?",
    ],
)
async def test_a_message_with_the_guests_own_stay_stays_a_booking(db, model_says_booking, text):
    hotel_id = (await demo_load.load(db)).hotel_id
    turn = await convo.send_message(db, hotel_id=hotel_id, text=text)
    assert turn.intent is convo.ChatIntent.booking, text


@pytest.mark.parametrize(
    "text, expected",
    [
        ("how many people per room", True),
        ("how many can the suite sleep?", True),
        ("kati jana auna milxa", True),
        ("कति जना बस्न मिल्छ?", True),
        ("how many nights is the minimum stay?", False),
        ("how many rooms do you have?", False),
        ("2 jana ko lagi kotha chahiyo", False),
    ],
)
def test_asks_about_capacity(text, expected):
    assert intent_svc.asks_about_capacity(text) is expected
