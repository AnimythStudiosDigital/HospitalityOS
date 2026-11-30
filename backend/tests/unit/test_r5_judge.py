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
