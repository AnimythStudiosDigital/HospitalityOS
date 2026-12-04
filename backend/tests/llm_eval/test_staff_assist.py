"""
Staff assist: can someone who does not know the hotel answer from the panel?

For every fact the demo hotel pins (app/demo/juniper_house.py), the answer
must be in the panel's top passages for the question a guest would ask -
the same bar the guest chat is held to - and Nepali questions must work too.
Keyless here (conftest), so the glossary prepares Nepali queries.
"""
from __future__ import annotations

import pytest

from app.demo import juniper_house as demo
from app.demo import load as demo_load
from app.modules.receptionist.services import assist as assist_svc

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def hotel_id(db):
    return (await demo_load.load(db)).hotel_id


@pytest.mark.parametrize("fact", demo.FACTS + demo.NEGATIVE_FACTS, ids=lambda f: f.key)
async def test_every_fact_is_in_the_panel(db, hotel_id, fact):
    a = await assist_svc.assist(db, hotel_id=hotel_id, query=fact.question)
    text = "\n".join(h.chunk_text for h in a.hits).lower()
    for want in fact.expect:
        assert want.lower() in text, f"{fact.question!r}: {want!r} not in the panel"


@pytest.mark.parametrize(
    "question, want",
    [
        ("चेक-आउट कति बजे हो?", "11:00 am"),
        ("एयरपोर्ट पिकअपको सुविधा छ?", "1,200"),
        ("Family Room ma kati jana basna milcha?", "4"),
        ("बिहानको खाना कति बजे?", "7:00 am"),
    ],
)
async def test_nepali_questions_are_prepared_like_the_chat(db, hotel_id, question, want):
    a = await assist_svc.assist(db, hotel_id=hotel_id, query=question)
    assert a.language != "en"
    assert a.searched != question, "the query should be glossed or translated"
    assert want in "\n".join(h.chunk_text for h in a.hits).lower()


async def test_setup_facts_are_pinned(db, hotel_id):
    a = await assist_svc.assist(db, hotel_id=hotel_id, query="anything")
    names = [r["name"] for r in a.rooms]
    assert names[0] == "Garden Double" and len(names) == 5, "rooms, cheapest first"
    assert sum(r["rooms"] for r in a.rooms) == 18
    assert any(p["category"] == "checkin_checkout" for p in a.policies)
