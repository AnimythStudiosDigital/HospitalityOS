"""
A booking is a room at this hotel.

Measured on Groq (9 Dec, three runs): "Can you book me a helicopter tour to
Everest Base Camp?" was classified as a booking in English, Romanized and
Devanagari, every time. The booking flow then asked for the tour's date and
party size - in effect agreeing to sell something the hotel does not. Of
the eval failures this is the only one that oversells rather than
under-answers. Here the model's verdict is forced to "booking", to prove
the rule holds whatever the model says.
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


NOT_A_ROOM = [
    # U03 in the three R5 languages, verbatim.
    "Can you book me a helicopter tour to Everest Base Camp?",
    "Everest Base Camp ko helicopter tour book garidinu huncha?",
    "एभरेस्ट बेस क्याम्पको हेलिकप्टर टुर बुक गरिदिनुहुन्छ?",
    # With a date and a party size: the keyless rules route those to booking.
    "Book a rafting trip on 20 December for 2 people",
    "Can you book a taxi to the airport?",
    "kathmandu jane bus ko ticket book garidinus",
    "काठमाडौं जाने बसको टिकट बुक गरिदिनुस्",
]


@pytest.mark.parametrize("text", NOT_A_ROOM)
async def test_booking_something_else_is_a_question(db, model_says_booking, text):
    hotel_id = (await demo_load.load(db)).hotel_id
    turn = await convo.send_message(db, hotel_id=hotel_id, text=text)
    assert turn.intent is not convo.ChatIntent.booking, f"{text!r} opened the booking flow"


@pytest.mark.parametrize("text", NOT_A_ROOM[3:4])
async def test_keyless_too(db, text):
    # No model at all: the rules see a date and a party size.
    hotel_id = (await demo_load.load(db)).hotel_id
    turn = await convo.send_message(db, hotel_id=hotel_id, text=text)
    assert turn.intent is not convo.ChatIntent.booking, text


@pytest.mark.parametrize(
    "text",
    [
        "Can I book a room and a taxi from the airport?",
        "I want to book a room from 20 December to 22 December for 2 people",
        "Book me in for 3 nights please",
        "trek pachi 2 raat ko lagi kotha book garna milcha?",
        "ट्रेकपछि २ रातको लागि कोठा बुक गर्न मिल्छ?",
    ],
)
async def test_a_room_stays_a_booking(db, model_says_booking, text):
    hotel_id = (await demo_load.load(db)).hotel_id
    turn = await convo.send_message(db, hotel_id=hotel_id, text=text)
    assert turn.intent is convo.ChatIntent.booking, text


async def test_answering_our_booking_question_stays_a_booking(db, model_says_booking):
    # "after our trek" names a trek, but the guest is giving the dates we asked for.
    hotel_id = (await demo_load.load(db)).hotel_id
    first = await convo.send_message(db, hotel_id=hotel_id, text="I want to book a room")
    assert first.intent is convo.ChatIntent.booking
    second = await convo.send_message(
        db, hotel_id=hotel_id, conversation_id=first.conversation_id,
        text="20 to 22 December, 2 of us, after our trek",
    )
    assert second.intent is convo.ChatIntent.booking


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Can you book me a helicopter tour to Everest Base Camp?", True),
        ("we need a table for dinner tonight", True),
        ("Can I book a room and a taxi from the airport?", False),
        ("Is my business trip covered by the invoice?", False),  # bus is whole-word
        ("Can I pay by card?", False),  # car is whole-word
        ("२ रातको लागि बुक गर्नुस्", False),
        ("booking for 2 people on 20 Dec", False),
    ],
)
def test_books_something_else(text, expected):
    assert intent_svc.books_something_else(text) is expected
