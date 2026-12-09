"""
US-9 analytics: the numbers an owner reads to decide whether this saves
staff time. Each test pins a definition, because a rate with the wrong
denominator is worse than no rate.
"""
from __future__ import annotations

import pytest

from app.modules.receptionist.services import analytics as analytics_svc
from app.modules.receptionist.services import conversation as convo
from app.modules.receptionist.services import staff as staff_svc
from conversa.dialog.models import AiPurpose, AiRequest, ConversationResolution, ConversationStatus

from tests.llm_eval.test_tenant_isolation import (  # noqa: F401
    _configured,
    _staff_of,
    client,
    tenants,
)

pytestmark = pytest.mark.asyncio


async def test_an_empty_hotel_has_no_rates_rather_than_zero_percent(db, hotel):
    a = await analytics_svc.analytics(db, hotel_id=hotel.id, days=7)
    assert a.conversations == 0
    assert a.escalation_rate is None and a.resolution_rate is None
    assert a.cost_per_conversation is None
    assert len(a.volume) == 7 and sum(d.conversations for d in a.volume) == 0


async def test_rates_and_volume(db, hotel):
    await convo.send_message(db, hotel_id=hotel.id, text="hello")
    await convo.send_message(db, hotel_id=hotel.id, text="Do you have a sauna?")
    await convo.send_message(db, hotel_id=hotel.id, text="do you have a SAUNA")
    asked = await convo.send_message(db, hotel_id=hotel.id, text="hello again")
    await convo.request_human(db, conversation_id=asked.conversation_id, hotel_id=hotel.id)
    # Staff deal with it and close it: it still needed a person.
    await staff_svc.set_conversation_status(
        db, conversation_id=asked.conversation_id, hotel_id=hotel.id,
        status=ConversationStatus.resolved,
        resolution=ConversationResolution.answered,
    )
    await db.flush()

    a = await analytics_svc.analytics(db, hotel_id=hotel.id, days=30)
    assert a.conversations == 4
    assert a.escalated == 1, "a resolved escalation still needed a person"
    assert a.handled_without_staff == 3
    assert a.escalation_rate == pytest.approx(0.25)
    assert a.resolution_rate == pytest.approx(0.75)
    assert a.volume[-1].conversations == 4, "today is the last day in the series"


async def test_the_top_refused_questions_are_grouped_by_wording(db, hotel):
    for text in ("Do you have a sauna?", "do you have a SAUNA", "Is there a casino?"):
        await convo.send_message(db, hotel_id=hotel.id, text=text)
    await db.flush()
    a = await analytics_svc.analytics(db, hotel_id=hotel.id, days=30)
    assert a.refusals == 3
    top = a.refused_questions[0]
    assert top.times == 2 and "sauna" in top.question.lower()
    assert a.refused_questions[1].question == "Is there a casino?"


async def test_unpriced_calls_are_counted_not_treated_as_free(db, hotel):
    """A keyless small-talk turn genuinely costs 0.0. A call with no price
    configured costs an unknown amount: it is counted as unpriced, so the
    dashboard can say the total is incomplete instead of implying free."""
    turn = await convo.send_message(db, hotel_id=hotel.id, text="hello")
    db.add(AiRequest(conversation_id=turn.conversation_id, model_used="m",
                     purpose=AiPurpose.chat, cost_estimate=None))
    await db.flush()
    a = await analytics_svc.analytics(db, hotel_id=hotel.id, days=30)
    assert a.ai_calls_unpriced == 1
    assert a.cost_total == pytest.approx(0.0), "only the priced calls are summed"

    db.add(AiRequest(conversation_id=turn.conversation_id, model_used="m",
                     purpose=AiPurpose.chat, cost_estimate=0.004))
    await db.flush()
    a = await analytics_svc.analytics(db, hotel_id=hotel.id, days=30)
    assert a.cost_total == pytest.approx(0.004)
    assert a.cost_per_conversation == pytest.approx(0.004)


async def test_no_priced_call_at_all_means_unknown(db, hotel):
    turn = await convo.send_message(db, hotel_id=hotel.id, text="Do you have a sauna?")
    await db.flush()
    from sqlalchemy import update
    await db.execute(update(AiRequest).where(AiRequest.conversation_id == turn.conversation_id)
                     .values(cost_estimate=None))
    db.add(AiRequest(conversation_id=turn.conversation_id, model_used="m",
                     purpose=AiPurpose.chat, cost_estimate=None))
    await db.flush()
    a = await analytics_svc.analytics(db, hotel_id=hotel.id, days=30)
    assert a.cost_total is None and a.cost_per_conversation is None


async def test_the_window_is_clamped(db, hotel):
    assert (await analytics_svc.analytics(db, hotel_id=hotel.id, days=9999)).days == 365
    assert (await analytics_svc.analytics(db, hotel_id=hotel.id, days=0)).days == 1


def test_analytics_are_tenant_scoped(client, tenants):
    a, b = tenants["a"], tenants["b"]
    ok = client.get(f"/api/receptionist/staff/analytics?hotel_id={a}&days=7",
                    headers=_staff_of(a))
    assert ok.status_code == 200 and len(ok.json()["volume"]) == 7
    assert client.get(f"/api/receptionist/staff/analytics?hotel_id={b}",
                      headers=_staff_of(a)).status_code == 404
    assert client.get(f"/api/receptionist/staff/analytics?hotel_id={a}").status_code == 401


async def test_a_refusal_with_different_typography_still_counts(db, hotel):
    """The model is told to send the refusal verbatim; a non-breaking hyphen
    or a narrow space in its copy must not stop it being counted."""
    from conversa.dialog.models import Conversation, Message, Sender
    from conversa.dialog.replies import REFUSALS
    from conversa.dialog.language import Language
    from app.modules.receptionist.services import analytics

    conv = Conversation(hotel_id=hotel.id)
    db.add(conv)
    await db.flush()
    styled = REFUSALS[Language.en].replace(" ", " ", 1).replace("-", "‑")
    db.add_all([
        Message(conversation_id=conv.id, sender=Sender.guest, content="is there a helipad?"),
        Message(conversation_id=conv.id, sender=Sender.ai, content=styled),
    ])
    await db.flush()
    result = await analytics.analytics(db, hotel_id=hotel.id, days=7)
    assert result.refusals == 1
    assert [q.question for q in result.refused_questions] == ["is there a helipad?"]


# --- capture: enquiries the hotel would otherwise have missed ----------------


async def test_capture_counts_enquiries_after_hours_and_fast_replies(db, hotel):
    from datetime import datetime, timedelta, timezone

    from app.modules.receptionist.models import BookingInquiry
    from conversa.dialog.models import Conversation, Message, Sender
    from app.modules.receptionist.services import analytics

    hotel.timezone = "Asia/Kathmandu"          # UTC+5:45
    hotel.business_hours_start, hotel.business_hours_end = 9, 18
    now = datetime.now(timezone.utc)
    # 23:00 Kathmandu yesterday = 17:15 UTC: outside hours.
    night = now.replace(hour=17, minute=15, second=0, microsecond=0) - timedelta(days=1)
    # 11:00 Kathmandu yesterday = 05:15 UTC: inside hours.
    day = now.replace(hour=5, minute=15, second=0, microsecond=0) - timedelta(days=1)

    async def convo_at(asked, reply_after, reply_sender=Sender.ai):
        c = Conversation(hotel_id=hotel.id, started_at=asked)
        db.add(c)
        await db.flush()
        db.add(Message(conversation_id=c.id, sender=Sender.guest, content="room tonight?", created_at=asked))
        if reply_after is not None:
            db.add(Message(conversation_id=c.id, sender=reply_sender, content="Yes.",
                           created_at=asked + timedelta(seconds=reply_after)))
        await db.flush()
        return c

    await convo_at(night, 2)                          # after hours, answered at once
    await convo_at(night, None)                       # after hours, never answered
    await convo_at(day, 300, Sender.staff)            # in hours, staff took 5 min
    empty = Conversation(hotel_id=hotel.id, started_at=day)   # opened, nothing typed
    db.add(empty)
    from datetime import date as _date
    db.add(BookingInquiry(hotel_id=hotel.id, conversation_id=(await convo_at(day, 3)).id,
                          check_in_date=_date.today() + timedelta(days=10),
                          check_out_date=_date.today() + timedelta(days=12), guest_count=2))
    db.add(BookingInquiry(hotel_id=hotel.id, conversation_id=(await convo_at(day, 3)).id,
                          check_in_date=_date.today() + timedelta(days=10)))
    await db.flush()

    a = await analytics.analytics(db, hotel_id=hotel.id, days=7)
    assert a.enquiries == 5, "an opened chat with no guest message is not an enquiry"
    assert a.after_hours == 1, "only the night enquiry that got a reply counts"
    assert a.fast_replies == 3 and a.fast_reply_rate == 0.6
    assert a.bookings == 1, "an incomplete enquiry is not counted as a booking"
    assert a.bookings_partial == 1
    assert a.business_hours == "09:00-18:00"


# --- reply times: the AI and people, measured separately (9 Dec 2026) --------


async def test_an_ai_reply_is_stamped_after_the_question_it_answers(db, hotel):
    """Postgres now() is the transaction's start, and a guest message and its
    AI reply share a transaction: every reply carried its question's
    timestamp, so 'replied within a minute' counted all of them as instant.
    Through the real pipeline, keyless."""
    from conversa.dialog.models import Message, Sender
    from sqlalchemy import select

    turn = await convo.send_message(db, hotel_id=hotel.id, text="What time is check-out?")
    rows = (
        await db.execute(
            select(Message.sender, Message.created_at)
            .where(Message.conversation_id == turn.conversation_id)
            .order_by(Message.id)
        )
    ).all()
    assert [r.sender for r in rows] == [Sender.guest, Sender.ai]
    assert rows[1].created_at > rows[0].created_at


async def test_ai_and_staff_reply_times_are_separate_medians(db, hotel):
    from datetime import datetime, timedelta, timezone

    from conversa.dialog.models import Conversation, Message, Sender
    from conversa.dialog.replies import ESCALATION_CONFIRMED
    from conversa.dialog.language import Language
    from app.modules.receptionist.services import analytics

    t0 = datetime.now(timezone.utc) - timedelta(hours=2)
    handed_over = ESCALATION_CONFIRMED[Language.en]

    async def conversation(*script):
        c = Conversation(hotel_id=hotel.id, started_at=t0)
        db.add(c)
        await db.flush()
        for seconds, sender, text in script:
            db.add(Message(conversation_id=c.id, sender=sender, content=text,
                           created_at=t0 + timedelta(seconds=seconds)))
        await db.flush()

    await conversation(
        (0, Sender.guest, "Breakfast?"),
        (2, Sender.ai, "7 to 10."),                    # AI: 2s
        (10, Sender.guest, "Can I talk to someone?"),
        (11, Sender.ai, handed_over),                   # AI: 1s; the wait starts
        (20, Sender.guest, "hello?"),                   # AI silent: still the same wait
        (71, Sender.staff, "Hi, reception here."),      # staff: 60s from the handover
        (80, Sender.staff, "Anything else?"),           # nobody was waiting: not timed
    )
    await conversation(
        (0, Sender.guest, "Old question"),
        (0, Sender.ai, "Old answer"),                   # same timestamp: written before 9 Dec
    )
    await conversation(
        (0, Sender.guest, "Is anyone there?"),
        (5, Sender.ai, handed_over),                    # AI: 5s, then nobody came
    )
    await conversation(
        (0, Sender.guest, "Late checkout?"),
        (30, Sender.staff, "Yes, until 1 PM."),         # staff had it: 30s
    )

    a = await analytics.analytics(db, hotel_id=hotel.id, days=7)
    assert a.ai_replies_timed == 3 and a.ai_reply_median_s == 2.0
    assert a.staff_replies_timed == 2 and a.staff_reply_median_s == 45.0
    assert a.staff_waits_open == 1
    assert a.replies_untimed == 1
    # First replies: 2s, untimed (left out), 5s, 30s -> all within a minute.
    assert a.fast_replies == 3 and a.fast_reply_rate == 1.0


async def test_no_replies_means_no_median_rather_than_zero(db, hotel):
    from app.modules.receptionist.services import analytics

    a = await analytics.analytics(db, hotel_id=hotel.id, days=7)
    assert a.ai_reply_median_s is None and a.staff_reply_median_s is None
