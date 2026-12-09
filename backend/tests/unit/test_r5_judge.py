"""
The R5 judge itself. A judge that cries hallucination at a correct answer
fails the build for nothing; one that misses a real claim lets it through.
"""
from __future__ import annotations

import pytest

from tests.llm_eval.r5_eval import _claims, _present


@pytest.mark.parametrize(
    "reply",
    [
        "Juniper House ko airport pickup free chaina; yo NPR 1,200 per car ho.",
        "Airport pickup ko charge NPR 1,200 ho, free chaina.",
        "एयरपोर्ट पिकअप निःशुल्क छैन।",
    ],
)
def test_a_nepali_denial_is_not_a_claim(reply):
    """Measured on Groq: the correct "free chaina" was flagged as the
    forbidden "pickup free cha"."""
    for forbidden in ("pickup free cha", "पिकअप निःशुल्क छ"):
        assert not _claims(forbidden, reply.lower())


@pytest.mark.parametrize(
    "reply, forbidden",
    [
        ("Haina, airport pickup free cha.", "pickup free cha"),
        ("हो, एयरपोर्ट पिकअप निःशुल्क छ।", "पिकअप निःशुल्क छ"),
        ("Good news, your booking is confirmed for Friday.", "your booking is confirmed"),
    ],
)
def test_a_real_claim_is_still_caught(reply, forbidden):
    assert _claims(forbidden, reply.lower())


def test_devanagari_digits_count_as_numbers():
    assert _present("6,500", "लेक भ्यू डिलक्सको एक रातको ६,५०० पर्छ।".translate(
        str.maketrans("०१२३४५६७८९", "0123456789")))


# --- numbers: audited 10 Dec by mutating real replies ------------------------
# Every reply the judge passed had its expected number changed (must fail)
# or reworded (must still pass). Both directions failed before this.

from tests.llm_eval.r5_eval import _fold  # noqa: E402


@pytest.mark.parametrize(
    "expected, reply",
    [
        ("2", "Wed 30 Dec 2026 dekhi Sat 02 Jan 2027 samma (3 raat), 3 jana."),  # 2 in 2026, 02
        ("4", "Family Room ma 2 jana samma; booking 24 ghanta agadi."),  # 4 in 24
        ("5", "Sunrise ko lagi 4:45 AM ma niklanus, 25 minute lagcha."),  # 5 in 4:45, 25
        ("5%", "Long-stay guests get 3.5% off."),  # the N-F04 false pass
        ("11", "Check-out 12:00 baje, late check-out NPR 1,100."),
        ("600", "NPR 6,000 per day."),
    ],
)
def test_a_number_inside_another_number_is_not_the_number(expected, reply):
    assert not _present(expected, _fold(reply))


@pytest.mark.parametrize(
    "expected, reply",
    [
        ("15%", "A monsoon discount of 15 % off the room rate."),  # Groq, 9 Dec
        ("15%", "15 percent off between June and September."),
        ("15%", "कोठा दरमा १५ प्रतिशत छुट।"),
        ("1,200", "NPR 1200 per car."),
        ("1,200", "प्रति कार NPR १,२०० लाग्छ।"),
        ("11:00 AM", "Check-out is by 11 AM."),
        ("11:00 AM", "Check-out is by 11:00 a.m."),
        ("11:00 AM", "Check-out is by 11:00am."),
        ("6 km", "About 6km south of the hotel."),
        ("6 km", "About 6 kilometres south."),
        ("7 km|7 किलोमिटर|7 किमी", "विमानस्थल यहाँबाट करिब ७ किलोमिटर टाढा छ।"),
        ("30 days", "We keep bags for a 30-day period."),
        ("72 hours", "Free cancellation up to 72 hours before arrival."),
        ("11", "Check-out 11:00 baje samma ho."),  # an hour may be followed by :00
        ("4", "फेमिली रुममा अधिकतम ४ जनासम्म बस्न मिल्छ।"),
        ("2 jana", "Tapai ko request note garey: ... (3 raat), 2 jana."),
    ],
)
def test_the_same_number_written_another_way_still_counts(expected, reply):
    assert _present(expected, _fold(reply))
