"""
The model-free booking reader: explicit facts in, nothing guessed.

What it is for: a hotel running keyless, or whose free model quota just
ran out, can still take a booking enquiry. What it must never do: turn an
ambiguous date into a confident one. Both halves are pinned here.
"""
from __future__ import annotations

from datetime import date

import pytest

from app.modules.receptionist.services.booking import (
    extract_rules,
    looks_like_booking,
)

TODAY = date(2026, 11, 30)


def _read(*messages: str):
    return extract_rules(list(messages), today=TODAY)


@pytest.mark.parametrize(
    "text, check_in, check_out, guests",
    [
        ("A room from 14 December to 17 December for 2 guests",
         date(2026, 12, 14), date(2026, 12, 17), 2),
        ("14-17 Dec, 2 adults and 1 child", date(2026, 12, 14), date(2026, 12, 17), 3),
        ("Dec 20 to Dec 22, two people", date(2026, 12, 20), date(2026, 12, 22), 2),
        ("check out 2026-12-22, check in 2026-12-19, 2 pax",
         date(2026, 12, 19), date(2026, 12, 22), 2),
        ("arriving 3rd of January for 4 nights, party of 5",
         date(2027, 1, 3), date(2027, 1, 7), 5),
    ],
)
def test_explicit_requests_are_read(text, check_in, check_out, guests):
    slots = _read(text)
    assert (slots.check_in_date, slots.check_out_date, slots.guest_count) == (
        check_in, check_out, guests
    )


def test_a_date_without_a_year_is_the_next_one_to_come():
    slots = _read("28 December to 2 January, we are 4")
    assert slots.check_in_date == date(2026, 12, 28)
    assert slots.check_out_date == date(2027, 1, 2), "rolls into next year"


def test_the_latest_message_wins():
    slots = _read("Dec 20 for 3 nights, two people", "actually we are 3")
    assert slots.guest_count == 3
    assert slots.check_out_date == date(2026, 12, 23)


def test_a_later_message_can_move_the_check_out():
    slots = _read("14 to 17 December, 2 guests", "can we leave on 18 December instead")
    assert slots.check_in_date == date(2026, 12, 14)
    assert slots.check_out_date == date(2026, 12, 18)


def test_nights_are_not_people():
    slots = _read("a room for 2 nights from 5 Jan")
    assert slots.guest_count is None
    assert slots.check_out_date == date(2027, 1, 7)


@pytest.mark.parametrize(
    "text",
    [
        "03/04",            # 3 April or March 4 depends on who typed it
        "the 14th",         # no month
        "next weekend",     # relative: a model's job, validated after
        "31 February",      # not a date
        "what time is check-out?",
        "is breakfast available?",
    ],
)
def test_ambiguous_or_absent_dates_are_left_empty(text):
    slots = _read(text)
    assert slots.check_in_date is None and slots.check_out_date is None


@pytest.mark.parametrize(
    "text",
    [
        "I'd like to book a room",
        "Do you have availability over Christmas?",
        "Malai kotha chahiyo",
        "14 December, 2 people",          # a date and a party, unprompted
    ],
)
def test_booking_requests_are_recognised(text):
    assert looks_like_booking(text, previous_reply="", today=TODAY)


@pytest.mark.parametrize(
    "text",
    [
        "Can you book me a taxi?",
        "Is breakfast available?",
        "What time is check-out?",
        "2 people",                        # a bare count, out of context
    ],
)
def test_other_questions_are_not_bookings(text):
    assert not looks_like_booking(text, previous_reply="Breakfast is at 7.", today=TODAY)


def test_an_answer_to_our_own_prompt_stays_in_the_booking():
    prompt = "Happy to help with that. Could you tell me the number of guests?"
    assert looks_like_booking("2 people", previous_reply=prompt, today=TODAY)
    confirmation = "I have noted your request: Mon 14 Dec 2026 to ..."
    assert looks_like_booking("actually we are 3", previous_reply=confirmation, today=TODAY)
