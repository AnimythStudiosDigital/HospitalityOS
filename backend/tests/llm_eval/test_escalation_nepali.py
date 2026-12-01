"""
"Talk to a person" with no model at all, in all three languages.

The failure this covers, measured keyless on 1 Dec against the demo hotel:
0 of 6 Devanagari and 3 of 6 Romanized requests for a person reached staff
(R5's own "Manager sanga kura garna chahanchhu" among the misses), and "हो"
in answer to the staff offer did nothing. Every keyless Nepali answer is an
English passage, so the guest most likely to need a human was the one who
could not reach one - and a Groq outage puts every guest on this path.

Everything here runs on the rules path: conftest pins the providers to
extractive / none.
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from conversa.dialog import replies
from conversa.dialog.language import Language
from conversa.dialog.models import Conversation, ConversationStatus
from conversa.rag import ingest
from conversa.rag.models import KnowledgeSourceType
from app.modules.receptionist.services import conversation as convo

pytestmark = pytest.mark.asyncio

CORPUS = [
    ("Checkin Checkout policy", "policy",
     "Checkin Checkout policy: Check-in is from 2 PM. Check-out is by 11 AM."),
]


async def _seed(db, hotel):
    for title, st, body in CORPUS:
        await ingest.ingest_text(
            db, hotel_id=hotel.id, title=title, raw_content=body,
            source_type=KnowledgeSourceType(st),
        )
    await db.flush()


async def _status(db, conversation_id) -> ConversationStatus:
    return (
        await db.execute(select(Conversation).where(Conversation.id == conversation_id))
    ).scalar_one().status


ASKS = {
    "en": [
        "I want to talk to a person",
        "I need to talk to reception",
        "Can I speak with the front desk?",
        "Could I chat to someone at the reception please",
    ],
    "ne_romanized": [
        "Manche sanga kura garna paunchu?",
        "Staff sanga kura garna milcha?",
        "Reception ma kura garna chahanchhu",
        "Manager sanga kura garna chahanchhu",
        "Kunai manche lai bolaidinus na",
        "malai manxe sanga kura garnu cha",
        "staff lai bolaunus",
        "karmachari haru sanga kura garna milcha?",
        "staff chahiyo",
    ],
    "ne_devanagari": [
        "म मान्छेसँग कुरा गर्न चाहन्छु",
        "कर्मचारीसँग कुरा गर्न पाउँछु?",
        "रिसेप्शनमा कुरा गर्न चाहन्छु",
        "म्यानेजरसँग कुरा गर्न चाहन्छु",
        "कसैलाई बोलाइदिनुस्",
        "मान्छे सँग कुरा गराइदिनुस्",
        "स्टाफलाई बोलाउनुस्",
        "कर्मचारीहरूसँग सम्पर्क गर्न मिल्छ?",
        "मान्छे चाहियो",
    ],
}


@pytest.mark.parametrize(
    "text", [t for texts in ASKS.values() for t in texts]
)
async def test_typed_request_reaches_staff_with_no_model(db, hotel, text):
    await _seed(db, hotel)
    turn = await convo.send_message(db, hotel_id=hotel.id, text=text)

    assert turn.intent is convo.ChatIntent.escalation, f"{text!r} -> {turn.intent}"
    assert await _status(db, turn.conversation_id) is ConversationStatus.escalated
    # Confirmed in whatever language the guest was detected as writing.
    assert turn.reply == replies.ESCALATION_CONFIRMED[Language(turn.language)]


async def test_devanagari_request_is_confirmed_in_devanagari(db, hotel):
    await _seed(db, hotel)
    turn = await convo.send_message(db, hotel_id=hotel.id, text="म्यानेजरसँग कुरा गर्न चाहन्छु")
    assert turn.reply == replies.ESCALATION_CONFIRMED[Language.ne_devanagari]


@pytest.mark.parametrize(
    "text",
    [
        # questions ABOUT staff or reception, not requests for them
        "Do your staff speak English?",
        "staff English bolchan?",
        "Reception kati baje samma khulla huncha?",
        "रिसेप्सन कति बजे खुल्छ?",
        "कर्मचारीहरू अंग्रेजी बोल्छन्?",
        # "am I talking to a person?" must get the AI disclosure, not staff
        "tapai manche ho?",
        "ma manche sanga kura gardai chu?",
        "के म मान्छेसँग कुरा गर्दैछु?",
        "तपाईं मान्छे हो?",
        "manager ko naam ke ho?",
        "म्यानेजरको नाम के हो?",
        "tapai robot ho ki manche?",
    ],
)
async def test_questions_about_people_do_not_escalate(db, hotel, text):
    await _seed(db, hotel)
    turn = await convo.send_message(db, hotel_id=hotel.id, text=text)
    assert turn.intent is not convo.ChatIntent.escalation, text
    assert await _status(db, turn.conversation_id) is ConversationStatus.active


@pytest.mark.parametrize(
    "question, yes, language",
    [
        ("चेक-आउट कति बजे हो?", "हो", Language.ne_devanagari),
        ("चेक-आउट कति बजे हो?", "हजुर", Language.ne_devanagari),
        ("चेक-आउट कति बजे हो?", "हुन्छ", Language.ne_devanagari),
        ("Check-out kati baje ho?", "ho", Language.ne_romanized),
        ("Check-out kati baje ho?", "hunxa", Language.ne_romanized),
    ],
)
async def test_yes_to_the_keyless_nepali_offer_reaches_staff(db, hotel, question, yes, language):
    await _seed(db, hotel)
    first = await convo.send_message(db, hotel_id=hotel.id, text=question)
    assert first.language == language.value
    # The keyless answer is English; the note above it is the offer, in
    # the guest's language, with the one-word answer spelled out.
    assert first.reply.startswith(convo.DEGRADED_NOTE[language])
    assert replies.is_handoff_offer(first.reply)

    second = await convo.send_message(
        db, hotel_id=hotel.id, text=yes, conversation_id=first.conversation_id
    )
    assert second.intent is convo.ChatIntent.escalation
    assert await _status(db, first.conversation_id) is ConversationStatus.escalated


async def test_devanagari_yes_with_no_offer_does_not_escalate(db, hotel):
    await _seed(db, hotel)
    turn = await convo.send_message(db, hotel_id=hotel.id, text="हो")
    assert turn.intent is not convo.ChatIntent.escalation
    assert await _status(db, turn.conversation_id) is ConversationStatus.active
