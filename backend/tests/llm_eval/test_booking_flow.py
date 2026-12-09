"""
Booking collection through the conversation loop.

The model is stubbed here on purpose. These assert the *flow* — that an
incomplete request asks AND is kept as an incomplete enquiry, that a
complete one persists exactly what was extracted, and that inquiries stay
inside their tenant.
Whether a real model resolves "next weekend" correctly is a separate,
provider-dependent question measured in test_booking_extraction_live.py.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.modules.receptionist.models import BookingInquiry, InquiryStatus
from app.modules.receptionist.services import booking, conversation as convo
from conversa.dialog import intent as intent_svc
from conversa.dialog.intent import GuestIntent, IntentResult
from conversa.dialog.language import Language
from app.platform.models import Hotel

pytestmark = pytest.mark.asyncio

TOMORROW = date.today() + timedelta(days=1)
LATER = date.today() + timedelta(days=4)


@pytest.fixture
def force_booking_intent(monkeypatch):
    """Route every message down the booking branch."""
    monkeypatch.setattr(
        intent_svc,
        "classify",
        lambda *a, **k: IntentResult(GuestIntent.booking_request, method="stub"),
    )


def _stub_extraction(monkeypatch, slots, follow_up=None, problems=None):
    monkeypatch.setattr(
        booking,
        "extract",
        lambda *a, **k: booking.Extraction(
            slots=slots, problems=problems or [], follow_up=follow_up
        ),
    )


async def _inquiries(db, hotel) -> list[BookingInquiry]:
    return list((
        await db.execute(
            select(BookingInquiry).where(BookingInquiry.hotel_id == hotel.id)
            .order_by(BookingInquiry.id)
        )
    ).scalars())


async def test_incomplete_request_asks_and_keeps_what_it_has(
    db, hotel, monkeypatch, force_booking_intent
):
    """A guest who gives some details and then goes quiet is still a lead.
    (Until Batch 3 nothing was saved here, so they never reached staff.)"""
    _stub_extraction(
        monkeypatch,
        booking.BookingSlots(guest_count=2),
        follow_up="Which dates were you thinking of?",
    )
    turn = await convo.send_message(db, hotel_id=hotel.id, text="a room for 2")

    assert turn.intent is convo.ChatIntent.booking
    assert turn.booking_inquiry_id is None, "not reported as passed on yet"
    assert "dates" in turn.reply.lower()
    [row] = await _inquiries(db, hotel)
    assert row.guest_count == 2 and row.check_in_date is None
    assert row.complete is False
    assert row.missing == ["check_in_date", "check_out_date"]
    assert row.raw_request == "a room for 2"


async def test_an_incomplete_enquiry_is_completed_in_place(
    db, hotel, monkeypatch, force_booking_intent
):
    _stub_extraction(monkeypatch, booking.BookingSlots(
        check_in_date=TOMORROW, check_out_date=LATER))
    first = await convo.send_message(db, hotel_id=hotel.id, text="tomorrow for 3 nights")
    _stub_extraction(monkeypatch, booking.BookingSlots(
        check_in_date=TOMORROW, check_out_date=LATER, guest_count=2))
    second = await convo.send_message(
        db, hotel_id=hotel.id, text="2 of us", conversation_id=first.conversation_id)

    [row] = await _inquiries(db, hotel)
    assert second.booking_inquiry_id == row.id
    assert row.complete and row.guest_count == 2 and row.check_in_date == TOMORROW


async def test_a_later_partial_reading_adds_details_and_loses_none(
    db, hotel, monkeypatch, force_booking_intent
):
    """Each turn re-extracts from the whole transcript; one that misses a
    detail found earlier must not erase it from the enquiry."""
    _stub_extraction(monkeypatch, booking.BookingSlots(
        check_in_date=TOMORROW, check_out_date=LATER))
    first = await convo.send_message(db, hotel_id=hotel.id, text="tomorrow for 3 nights")
    _stub_extraction(monkeypatch, booking.BookingSlots(room_type_preference="Garden Double"))
    await convo.send_message(
        db, hotel_id=hotel.id, text="the garden double", conversation_id=first.conversation_id)

    [row] = await _inquiries(db, hotel)
    assert row.check_in_date == TOMORROW and row.check_out_date == LATER
    assert row.room_type_preference == "Garden Double"
    assert row.guest_count is None


async def test_a_partial_reading_never_overwrites_a_complete_enquiry(
    db, hotel, monkeypatch, force_booking_intent
):
    _stub_extraction(monkeypatch, booking.BookingSlots(
        check_in_date=TOMORROW, check_out_date=LATER, guest_count=2))
    first = await convo.send_message(db, hotel_id=hotel.id, text="2 of us, tomorrow, 3 nights")
    _stub_extraction(monkeypatch, booking.BookingSlots(guest_count=5))
    await convo.send_message(
        db, hotel_id=hotel.id, text="hmm, can I change it?",
        conversation_id=first.conversation_id)

    [row] = await _inquiries(db, hotel)
    assert row.guest_count == 2 and row.raw_request == "2 of us, tomorrow, 3 nights"


async def test_a_booking_turn_with_no_details_saves_nothing(
    db, hotel, monkeypatch, force_booking_intent
):
    _stub_extraction(monkeypatch, booking.BookingSlots(), follow_up="Which dates?")
    await convo.send_message(db, hotel_id=hotel.id, text="I want to book")
    assert await _inquiries(db, hotel) == []


async def test_keyless_dates_without_a_guest_count_are_kept(db, hotel):
    """End to end with no stubs: the real intent check and the keyless
    booking rules, as a hotel with no model key runs them."""
    year = date.today().year + 1
    turn = await convo.send_message(
        db, hotel_id=hotel.id,
        text=f"I'd like to book a room from 20 January {year} to 22 January {year}",
    )
    assert turn.intent is convo.ChatIntent.booking
    [row] = await _inquiries(db, hotel)
    assert row.check_in_date == date(year, 1, 20)
    assert row.check_out_date == date(year, 1, 22)
    assert row.missing == ["guest_count"]


async def test_complete_request_saves_exactly_what_was_extracted(
    db, hotel, monkeypatch, force_booking_intent
):
    _stub_extraction(
        monkeypatch,
        booking.BookingSlots(
            check_in_date=TOMORROW,
            check_out_date=LATER,
            guest_count=3,
            room_type_preference="lake view",
        ),
    )
    turn = await convo.send_message(
        db, hotel_id=hotel.id, text="3 of us, arriving tomorrow for 3 nights"
    )

    assert turn.booking_inquiry_id is not None
    row = (
        await db.execute(
            select(BookingInquiry).where(BookingInquiry.hotel_id == hotel.id)
        )
    ).scalar_one()
    assert row.check_in_date == TOMORROW
    assert row.check_out_date == LATER
    assert row.guest_count == 3
    assert row.room_type_preference == "lake view"
    assert row.status is InquiryStatus.new
    assert row.hotel_id == hotel.id
    # The guest's own words are kept so staff can sanity-check the parse.
    assert row.raw_request == "3 of us, arriving tomorrow for 3 nights"


async def test_confirmation_matches_the_saved_row(
    db, hotel, monkeypatch, force_booking_intent
):
    _stub_extraction(
        monkeypatch,
        booking.BookingSlots(
            check_in_date=date(2026, 9, 12),
            check_out_date=date(2026, 9, 15),
            guest_count=2,
        ),
    )
    turn = await convo.send_message(db, hotel_id=hotel.id, text="book it")
    row = (
        await db.execute(
            select(BookingInquiry).where(BookingInquiry.hotel_id == hotel.id)
        )
    ).scalar_one()

    assert f"{row.check_in_date:%d %b %Y}" in turn.reply
    assert f"{row.check_out_date:%d %b %Y}" in turn.reply
    assert str(row.guest_count) in turn.reply


async def test_rejected_dates_do_not_reach_the_database(
    db, hotel, monkeypatch, force_booking_intent
):
    """Validation clears bad values, so the turn asks instead of saving."""
    slots, problems = booking.validate(
        booking.BookingSlots(
            check_in_date=date(2020, 1, 1),  # in the past
            check_out_date=LATER,
            guest_count=2,
        ),
        today=date.today(),
    )
    _stub_extraction(monkeypatch, slots, problems=problems)

    turn = await convo.send_message(db, hotel_id=hotel.id, text="last January")
    assert turn.booking_inquiry_id is None
    # The guest count survives as an incomplete enquiry; the bad date not.
    for row in await _inquiries(db, hotel):
        assert row.check_in_date != date(2020, 1, 1)
        assert row.complete is False


async def test_booking_turn_persists_the_transcript(
    db, hotel, monkeypatch, force_booking_intent
):
    _stub_extraction(
        monkeypatch, booking.BookingSlots(guest_count=2), follow_up="Which dates?"
    )
    turn = await convo.send_message(db, hotel_id=hotel.id, text="a room please")
    messages = await convo.get_messages(db, turn.conversation_id)
    assert len(messages) == 2
    assert messages[-1].content == turn.reply


async def test_inquiries_are_scoped_to_their_hotel(
    db, hotel, monkeypatch, force_booking_intent
):
    _stub_extraction(
        monkeypatch,
        booking.BookingSlots(
            check_in_date=TOMORROW, check_out_date=LATER, guest_count=2
        ),
    )
    await convo.send_message(db, hotel_id=hotel.id, text="book it")

    other = Hotel(name="Someone Else's Property")
    db.add(other)
    await db.flush()

    rows = (
        await db.execute(
            select(BookingInquiry).where(BookingInquiry.hotel_id == other.id)
        )
    ).scalars().all()
    assert rows == [], "an inquiry leaked into another hotel"


async def test_no_model_still_asks_rather_than_failing(db, hotel, force_booking_intent):
    """With the fast tier disabled the guest gets a plain question, not an error."""
    turn = await convo.send_message(db, hotel_id=hotel.id, text="I want a room")
    assert turn.intent is convo.ChatIntent.booking
    assert turn.booking_inquiry_id is None
    assert turn.reply.strip()
    assert "check-in date" in turn.reply


def test_fallback_question_names_every_missing_slot():
    text = booking._fallback_follow_up(list(booking.REQUIRED_SLOTS))
    assert "check-in date" in text
    assert "check-out date" in text
    assert "number of guests" in text


async def test_a_correction_updates_the_open_enquiry(
    db, hotel, monkeypatch, force_booking_intent
):
    """Two complete turns used to leave two "new" rows that disagreed."""
    _stub_extraction(monkeypatch, booking.BookingSlots(
        check_in_date=TOMORROW, check_out_date=LATER, guest_count=2))
    first = await convo.send_message(db, hotel_id=hotel.id, text="2 of us")
    _stub_extraction(monkeypatch, booking.BookingSlots(
        check_in_date=TOMORROW, check_out_date=LATER, guest_count=3))
    second = await convo.send_message(
        db, hotel_id=hotel.id, text="actually 3",
        conversation_id=first.conversation_id,
    )
    assert second.booking_inquiry_id == first.booking_inquiry_id
    rows = (
        await db.execute(
            select(BookingInquiry).where(
                BookingInquiry.conversation_id == first.conversation_id
            )
        )
    ).scalars().all()
    assert [r.guest_count for r in rows] == [3]


async def test_once_staff_act_a_new_request_is_a_new_enquiry(
    db, hotel, monkeypatch, force_booking_intent
):
    """Staff may already have phoned about the first one; do not rewrite it."""
    _stub_extraction(monkeypatch, booking.BookingSlots(
        check_in_date=TOMORROW, check_out_date=LATER, guest_count=2))
    first = await convo.send_message(db, hotel_id=hotel.id, text="2 of us")
    row = await db.get(BookingInquiry, first.booking_inquiry_id)
    row.status = InquiryStatus.contacted
    await db.flush()

    _stub_extraction(monkeypatch, booking.BookingSlots(
        check_in_date=LATER, check_out_date=LATER + timedelta(days=2), guest_count=2))
    second = await convo.send_message(
        db, hotel_id=hotel.id, text="and another stay later",
        conversation_id=first.conversation_id,
    )
    assert second.booking_inquiry_id != first.booking_inquiry_id
    assert (await db.get(BookingInquiry, first.booking_inquiry_id)).check_in_date == TOMORROW
