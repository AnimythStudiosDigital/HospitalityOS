"""
The demo property is the demo AND the evaluation corpus, so its facts are
pinned like production data.

Every Fact in app/demo/juniper_house.py - including the things the hotel
does NOT offer - must come back in the top passages for the question a
guest would actually type. Real Postgres, real embeddings, real hybrid
retrieval: "retrievable" means what it means for a guest.
"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.demo import juniper_house as demo
from app.demo import load as demo_load
from app.platform.models import Hotel
from conversa.core.config import settings
from conversa.rag import retrieval

pytestmark = pytest.mark.asyncio

# What the chat itself retrieves per question. Asserting on fewer would test
# something stricter than production; asserting on more, something looser.
TOP_K = settings.chat_top_k


@pytest.fixture
async def demo_hotel(db):
    return await demo_load.load(db)


async def _top_passages(db, hotel_id: int, question: str) -> str:
    hits = await retrieval.search(db, hotel_id=hotel_id, query=question, limit=TOP_K)
    return "\n".join(h.chunk_text for h in hits).lower()


async def test_the_corpus_is_the_size_asked_for(demo_hotel):
    assert 25 <= demo_hotel.documents <= 30, demo_hotel.documents


async def test_no_document_trips_the_quality_checks(demo_hotel):
    """Demo content is written as carefully as production content."""
    assert demo_hotel.warnings == []


@pytest.mark.parametrize("fact", demo.FACTS, ids=lambda f: f.key)
async def test_every_fact_is_retrievable(db, demo_hotel, fact):
    text = await _top_passages(db, demo_hotel.hotel_id, fact.question)
    missing = [e for e in fact.expect if e.lower() not in text]
    assert not missing, f"{fact.key}: {missing} not in the top {TOP_K} for {fact.question!r}"


@pytest.mark.parametrize("fact", demo.NEGATIVE_FACTS, ids=lambda f: f.key)
async def test_every_negative_is_retrievable(db, demo_hotel, fact):
    """A 'no' the guest can be given, not a refusal."""
    text = await _top_passages(db, demo_hotel.hotel_id, fact.question)
    missing = [e for e in fact.expect if e.lower() not in text]
    assert not missing, f"{fact.key}: {missing} not in the top {TOP_K} for {fact.question!r}"


def test_fact_keys_are_unique():
    keys = [f.key for f in demo.FACTS + demo.NEGATIVE_FACTS]
    assert len(keys) == len(set(keys))


async def test_reset_returns_to_the_same_state(db, demo_hotel):
    """Same id, same corpus, nothing left over from the last demo."""
    from app.modules.receptionist.services import conversation as convo
    from app.platform.users import User, UserRole
    from conversa.dialog.models import Conversation

    staff = User(
        email="demo-staff@juniper-fixture.com", hashed_password="x",
        hotel_id=demo_hotel.hotel_id, role=UserRole.admin,
    )
    db.add(staff)
    await convo.send_message(db, hotel_id=demo_hotel.hotel_id, text="hello")
    await db.flush()

    again = await demo_load.load(db, reset=True)

    assert again.hotel_id == demo_hotel.hotel_id, "links and embeds keep working"
    assert (again.documents, again.chunks) == (demo_hotel.documents, demo_hotel.chunks)
    conversations = (
        await db.execute(
            select(func.count(Conversation.id)).where(
                Conversation.hotel_id == demo_hotel.hotel_id
            )
        )
    ).scalar_one()
    assert conversations == 0, "the last demo's chats are gone"
    assert await db.get(User, staff.id) is not None, "staff logins survive a reset"
    count = (
        await db.execute(select(func.count(Hotel.id)).where(Hotel.name == demo.NAME))
    ).scalar_one()
    assert count == 1


async def test_keep_leaves_an_existing_copy_alone(db, demo_hotel):
    kept = await demo_load.load(db, reset=False)
    assert kept.hotel_id == demo_hotel.hotel_id


async def test_the_demo_chat_cannot_be_framed_by_any_website(db, demo_hotel):
    """The smoke test fails a hotel whose chat any site may frame. The demo
    hotel must pass it on a fresh deploy, and keep passing after a reset."""
    from app.modules.receptionist.api.routes import frame_ancestors
    from app.platform.schemas import normalise_embed_domain

    hotel = await db.get(Hotel, demo_hotel.hotel_id)
    assert hotel.embed_domains, "an empty list lets any website frame the chat"
    # Each entry is what the setup form itself would store.
    assert hotel.embed_domains == [normalise_embed_domain(d) for d in hotel.embed_domains]
    policy = frame_ancestors(hotel.embed_domains)
    assert policy.startswith("'self' ") and "*" not in policy.split()

    hotel.embed_domains = []
    await db.flush()
    again = await demo_load.load(db)
    assert (await db.get(Hotel, again.hotel_id)).embed_domains == demo.HOTEL["embed_domains"]
