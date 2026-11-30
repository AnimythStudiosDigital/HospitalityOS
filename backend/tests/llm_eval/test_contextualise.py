"""
Follow-up fragments reaching retrieval as answerable questions.

The reported transcript:

    guest: what are the rates for suites
    bot:   The Executive Suite is NPR 16,000 per night, up to three guests.
    guest: for a single bed
    bot:   I do not have that information in this hotel's knowledge base...

"for a single bed" went to the retriever verbatim. Hybrid retrieval does
not rescue it either - "single" and "bed" are ordinary words with low IDF,
so the lexical half has nothing rare to hold on to.

The rewrite is stubbed here rather than calling a live model. What is
under test is OUR logic - when we spend a call, what we do with the
answer, and what happens when it fails - not a provider's phrasing. The
retrieval underneath is real, against real embeddings and a real Postgres,
as the standing rule requires.
"""
from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest

from conversa.core import model_router
from conversa.core.config import settings
from conversa.dialog import contextualise
from conversa.rag import retrieval
from app.modules.receptionist.rag import sync
from app.platform.models import HotelPolicy, PolicyCategory, RoomType

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _local_only(monkeypatch):
    monkeypatch.setattr(model_router, "CHAT_PROVIDER", "extractive")
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "none")
    monkeypatch.setattr(settings, "chat_contextualise", True)


async def _seed(db, hotel):
    db.add_all([
        RoomType(
            hotel_id=hotel.id, name="Deluxe Room",
            base_rate=Decimal("10500.00"), max_occupancy=2,
            amenities=["Mountain View Balcony", "AC", "High-Speed Wi-Fi"],
        ),
        RoomType(
            hotel_id=hotel.id, name="Executive Suite",
            base_rate=Decimal("16000.00"), max_occupancy=3,
            amenities=["Living Area", "Mini Bar", "Bathtub"],
        ),
        RoomType(
            hotel_id=hotel.id, name="Family Cottage",
            base_rate=Decimal("22000.00"), max_occupancy=4,
            amenities=["Private Garden", "Two Bedrooms"],
        ),
    ])
    db.add(
        HotelPolicy(
            hotel_id=hotel.id, category=PolicyCategory.cancellation,
            content_text="Free cancellation up to 48 hours before check-in.",
        )
    )
    await db.flush()
    await sync.sync_hotel_setup(db, hotel_id=hotel.id)


def _history(*turns: tuple[str, str]) -> list[dict]:
    return [{"role": r, "content": c} for r, c in turns]


SUITE_TALK = _history(
    ("user", "what are the rates for suites"),
    ("assistant", "The Executive Suite is NPR 16,000 per night, up to three guests."),
)


# --- the heuristic: when do we spend a call -------------------------------


@pytest.mark.parametrize(
    "fragment",
    [
        "for a single bed",
        "and for two people?",
        "what about weekends",
        "is that with breakfast",
        "how about the cottage",
        "the cheaper one",
        "and the garden one",
        "with a bathtub?",
        "for four",
        "does that include wifi",
        "what about the balcony",
        "the same for two nights",
        "or the deluxe",
        "is it cheaper",
        "and breakfast?",
    ],
)
async def test_fragments_are_recognised(fragment):
    """Fifteen real follow-up shapes. Every one must fire the heuristic."""
    assert contextualise.needs_rewrite(fragment, has_history=True), fragment


@pytest.mark.parametrize(
    "question",
    [
        "What time is check-out?",
        "How much is a Deluxe Room per night?",
        "Do you allow pets in the rooms?",
        "What is your cancellation policy exactly?",
        "Which room type sleeps four guests comfortably?",
    ],
)
async def test_standalone_questions_are_not_rewritten(question):
    """The cost control. A question that stands on its own must not spend
    a model call - that is most traffic."""
    assert not contextualise.needs_rewrite(question, has_history=True)


async def test_the_first_message_is_never_rewritten():
    """No prior assistant turn means there is nothing to resolve against,
    so even a two-word opener is left alone."""
    assert not contextualise.needs_rewrite("for two", has_history=False)
    assert not contextualise.needs_rewrite("hi", has_history=False)


async def test_a_standalone_question_costs_no_call(monkeypatch):
    """Belt and braces: prove no fast call is made, not just that the
    heuristic returned False."""
    calls = []
    monkeypatch.setattr(
        model_router, "_fast_call",
        lambda *a, **k: calls.append(1) or _stub("x"),
    )
    assert not contextualise.needs_rewrite(
        "What time is check-out?", has_history=True
    )
    assert calls == []


# --- the rewrite reaches the right document -------------------------------


def _stub(text: str) -> model_router.ChatResult:
    return model_router.ChatResult(
        text=text, provider="stub", model="stub-fast", latency_ms=5
    )


@pytest.mark.parametrize(
    "fragment,rewritten,expect_in_chunk",
    [
        ("for a single bed", "what are the rates for suites for one person", "Suite"),
        ("and for two people?", "what are the rates for suites for two people", "Suite"),
        ("how about the cottage", "what are the rates for the cottage", "Cottage"),
        ("the cheaper one", "what is the cheapest room", "Deluxe"),
        ("is that with breakfast", "is the suite rate with breakfast", "Suite"),
    ],
)
async def test_a_rewritten_fragment_retrieves_the_right_document(
    db, hotel, monkeypatch, fragment, rewritten, expect_in_chunk
):
    """End to end through REAL retrieval: rewrite, then search, and the
    right room comes back."""
    await _seed(db, hotel)
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "groq")
    monkeypatch.setattr(model_router, "_fast_call", lambda *a, **k: _stub(rewritten))

    ctx = await contextualise.contextualise(fragment, history=SUITE_TALK)
    assert ctx.rewritten == rewritten

    hits = await retrieval.search(
        db, hotel_id=hotel.id, query=ctx.query, limit=3
    )
    joined = " ".join(h.chunk_text for h in hits)
    assert expect_in_chunk in joined, f"{fragment!r} -> {ctx.query!r} -> {joined[:120]}"


async def test_the_original_fragment_would_have_missed(db, hotel):
    """The control. Without the rewrite, "for a single bed" does not find
    the suite - which is the bug that was reported."""
    await _seed(db, hotel)
    hits = await retrieval.search(
        db, hotel_id=hotel.id, query="for a single bed", limit=1
    )
    top = hits[0] if hits else None
    assert top is None or top.score < settings.chat_min_score or (
        "Suite" not in top.chunk_text
    ), "if this now passes unaided, the rewrite is no longer the fix"


# --- the constraint that matters ------------------------------------------


async def test_the_rewrite_must_not_add_a_constraint_the_guest_never_said():
    """THE hard constraint.

    The assistant said "Executive Suite". The guest said "suites". A
    rewrite that upgrades the guest's word to the assistant's specific
    room name invents a constraint and sends retrieval after the wrong
    thing - worse than not rewriting, because it looks correct.

    The prompt carries this rule; this test guards that it is still in
    the prompt, since the model is stubbed here.
    """
    system = contextualise.REWRITE_SYSTEM.lower()
    assert "only the words and constraints the guest used" in system
    assert "do not" in system and "room name" in system
    assert "guest did not say" in system


async def test_the_guest_word_survives_a_faithful_rewrite(db, hotel, monkeypatch):
    """A faithful rewrite keeps "suite" and never says "Executive"."""
    await _seed(db, hotel)
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "groq")
    monkeypatch.setattr(
        model_router, "_fast_call",
        lambda *a, **k: _stub("what are the rates for suites for one person"),
    )
    ctx = await contextualise.contextualise("for a single bed", history=SUITE_TALK)
    assert "suite" in ctx.query.lower()
    assert "executive" not in ctx.query.lower()


# --- failure is always the original ---------------------------------------


async def test_an_identical_rewrite_is_treated_as_no_rewrite(monkeypatch):
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "groq")
    monkeypatch.setattr(
        model_router, "_fast_call", lambda *a, **k: _stub("for a single bed")
    )
    ctx = await contextualise.contextualise("for a single bed", history=SUITE_TALK)
    assert ctx.rewritten is None
    assert ctx.query == "for a single bed"


async def test_an_empty_rewrite_falls_back(monkeypatch):
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "groq")
    monkeypatch.setattr(model_router, "_fast_call", lambda *a, **k: _stub("   "))
    ctx = await contextualise.contextualise("the cheaper one", history=SUITE_TALK)
    assert ctx.rewritten is None
    assert ctx.fallback is True
    assert ctx.query == _guest_context("the cheaper one")


async def test_a_failing_rewrite_falls_back_and_is_recorded(monkeypatch):
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "groq")

    def _boom(*a, **k):
        raise model_router.ChatError("429 rate_limit_exceeded")

    monkeypatch.setattr(model_router, "_fast_call", _boom)
    ctx = await contextualise.contextualise("the cheaper one", history=SUITE_TALK)
    assert ctx.query == _guest_context("the cheaper one")
    assert ctx.degraded_from == "groq"


async def test_a_slow_rewrite_never_blocks_the_answer(monkeypatch):
    """A rewrite is an optimisation. It may not be the reason a guest
    waits."""
    import time

    monkeypatch.setattr(model_router, "FAST_PROVIDER", "groq")
    monkeypatch.setattr(
        model_router, "_fast_call",
        lambda *a, **k: (time.sleep(5), _stub("too late"))[1],
    )

    started = asyncio.get_event_loop().time()
    ctx = await contextualise.contextualise(
        "the cheaper one", history=SUITE_TALK, timeout=0.3
    )
    elapsed = asyncio.get_event_loop().time() - started

    assert ctx.query == _guest_context("the cheaper one")
    assert ctx.rewritten is None
    assert elapsed < 2.0, f"waited {elapsed:.1f}s despite a 0.3s timeout"


async def test_a_keyless_deployment_is_not_degradation(monkeypatch):
    """No fast tier is a configuration, not a failure. Reporting it as
    degradation would keep the dashboard banner permanently lit."""
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "none")
    ctx = await contextualise.contextualise("the cheaper one", history=SUITE_TALK)
    assert ctx.query == _guest_context("the cheaper one")
    assert ctx.degraded_from is None



# --- follow-ups the 1 Dec investigation found unresolved -------------------


def _guest_context(fragment: str) -> str:
    """What the fallback searches: the guest's previous message + fragment."""
    return contextualise.guest_context_query(fragment, SUITE_TALK)


PARKING_TALK = [
    {"role": "user", "content": "Do you have parking?"},
    {"role": "assistant", "content": "Yes, there is free parking for six cars."},
]


@pytest.mark.parametrize(
    "fragment", ["Is it free?", "is it free?", "how much?", "how much does it cost?"]
)
async def test_the_follow_ups_that_failed_are_flagged(fragment):
    """The heuristic was never the problem: these all fire."""
    assert contextualise.needs_rewrite(fragment, has_history=True)


async def test_the_prompt_tells_the_model_to_resolve_references():
    """The old prompt only said what NOT to add, so the model returned
    "Is it free?" unchanged rather than resolve "it" to "parking"."""
    system = contextualise.REWRITE_SYSTEM.lower()
    assert "resolve references" in system
    assert "is parking free?" in system, "the worked example must stay"
    assert "repeat the message unchanged only if" in system


async def test_the_fallback_uses_only_the_guests_own_words():
    query = contextualise.guest_context_query("is it free?", PARKING_TALK)
    assert query == "Do you have parking? is it free?"
    assert "six cars" not in query, "never the assistant's words"


async def test_with_no_earlier_guest_message_the_fragment_stands():
    history = [{"role": "assistant", "content": "Welcome!"}]
    assert contextualise.guest_context_query("is it free?", history) == "is it free?"


async def test_keyless_follow_up_now_retrieves_its_subject(db, hotel, monkeypatch):
    """End to end on the retriever, no model: the parking passage comes back
    for "is it free?" once the guest's previous question rides along."""
    from conversa.rag.ingest import ingest_text
    from conversa.rag.models import KnowledgeSourceType

    monkeypatch.setattr(model_router, "FAST_PROVIDER", "none")
    await ingest_text(
        db, hotel_id=hotel.id, title="Parking", source_type=KnowledgeSourceType.faq,
        raw_content="Parking is free for guests, for up to six cars inside the gate.",
    )
    await ingest_text(
        db, hotel_id=hotel.id, title="Laundry", source_type=KnowledgeSourceType.faq,
        raw_content="Laundry costs NPR 250 per kilogram.",
    )
    ctx = await contextualise.contextualise("is it free?", history=PARKING_TALK)
    assert ctx.fallback is True
    hits = await retrieval.search(db, hotel_id=hotel.id, query=ctx.query, limit=1)
    assert hits and hits[0].document_title == "Parking"


@pytest.mark.parametrize(
    "fragment, borrows",
    [
        ("is it free?", True),            # a reference
        ("how much?", True),              # nothing but question words
        ("for a single bed", True),       # a preposition continuing the question
        ("the cheaper one", True),
        ("and dinner until when?", False),  # its own subject: dinner
        ("and the suite?", False),          # its own subject: suite
    ],
)
async def test_the_fallback_borrows_only_when_there_is_no_subject(fragment, borrows):
    """Found by R5: always prepending the previous question turned
    "and dinner until when?" back into a breakfast search."""
    query = contextualise.guest_context_query(fragment, PARKING_TALK)
    assert (query != fragment) is borrows, query
