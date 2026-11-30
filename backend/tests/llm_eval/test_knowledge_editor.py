"""
The knowledge-base editor's API (US-6): staff fix an answer in the browser.

What matters is not that a row changes but that GUESTS stop hearing the old
wording the moment the edit is saved, and that a failed edit leaves the
working answer in place. Real Postgres and the real embedding model, so
"retrievable" means what it means in production.
"""
from __future__ import annotations

import asyncio

import pytest

from conversa.core import model_router
from conversa.core.config import settings
from conversa.rag.models import KnowledgeDocument, KnowledgeSourceType

# Same fixtures as the isolation suite: committed hotels A and B, a TestClient
# on its own session, tokens minted per hotel.
from tests.llm_eval.test_tenant_isolation import (  # noqa: F401
    _configured,
    _staff_of,
    client,
    tenants,
)

DOCS = "/api/receptionist/knowledge/documents"


def _create(client, hotel_id: int, content: str, title: str = "Guest FAQ") -> int:
    res = client.post(
        DOCS,
        json={"hotel_id": hotel_id, "title": title, "source_type": "faq",
              "raw_content": content},
        headers=_staff_of(hotel_id),
    )
    assert res.status_code == 201, res.text
    return res.json()["document_id"]


def _search(client, hotel_id: int, query: str) -> list[str]:
    res = client.post(
        "/api/receptionist/knowledge/search",
        json={"hotel_id": hotel_id, "query": query, "limit": 5},
        headers=_staff_of(hotel_id),
    )
    assert res.status_code == 200, res.text
    return [h["chunk_text"] for h in res.json()["hits"]]


def _put(client, hotel_id: int, doc_id: int, content: str, **extra):
    body = {"hotel_id": hotel_id, "title": "Guest FAQ", "source_type": "faq",
            "raw_content": content, **extra}
    return client.put(f"{DOCS}/{doc_id}", json=body, headers=_staff_of(hotel_id))


def test_the_editor_can_load_the_full_text(client, tenants):
    a = tenants["a"]
    doc_id = _create(client, a, "Breakfast is served from 7 to 10 AM.")
    res = client.get(f"{DOCS}/{doc_id}", headers=_staff_of(a))
    assert res.status_code == 200
    body = res.json()
    assert body["raw_content"] == "Breakfast is served from 7 to 10 AM."
    assert body["chunk_count"] == 1
    assert body["managed_by_setup"] is False


def test_an_edit_keeps_the_id_and_replaces_what_guests_hear(client, tenants):
    a = tenants["a"]
    doc_id = _create(client, a, "Breakfast is served from 7 to 10 AM.")

    res = _put(client, a, doc_id, "Breakfast is served from 6:30 to 9:30 AM.")
    assert res.status_code == 200, res.text
    assert res.json()["document_id"] == doc_id

    hits = " ".join(_search(client, a, "what time is breakfast"))
    assert "6:30" in hits
    assert "7 to 10" not in hits, "the corrected wording must stop being retrievable"


def test_an_edit_does_not_duplicate_documents(client, tenants):
    a = tenants["a"]
    doc_id = _create(client, a, "The pool opens at 8 AM.")
    for hour in (9, 10, 11):
        assert _put(client, a, doc_id, f"The pool opens at {hour} AM.").status_code == 200
    listed = client.get(f"{DOCS}?hotel_id={a}", headers=_staff_of(a)).json()
    assert [d["id"] for d in listed] == [doc_id]
    assert listed[0]["chunk_count"] == 1


def test_a_failed_embedding_leaves_the_old_answer_in_place(
    client, tenants, monkeypatch
):
    a = tenants["a"]
    doc_id = _create(client, a, "Airport pickup costs NPR 1,500.")

    def _boom(texts):
        raise model_router.EmbeddingError("embedding service unavailable")

    # A scoped context, not monkeypatch.undo(): undo() would also roll back
    # the autouse fixture's JWT_SECRET, which only passes on a machine whose
    # .env happens to set one.
    with monkeypatch.context() as m:
        m.setattr(model_router, "embed_documents", _boom)
        res = _put(client, a, doc_id, "Airport pickup is free.")
    assert res.status_code == 422

    assert client.get(f"{DOCS}/{doc_id}", headers=_staff_of(a)).json()[
        "raw_content"
    ] == "Airport pickup costs NPR 1,500."
    assert any("1,500" in t for t in _search(client, a, "airport pickup price"))


def test_an_empty_edit_is_refused(client, tenants):
    a = tenants["a"]
    doc_id = _create(client, a, "Parking is free for guests.")
    assert _put(client, a, doc_id, "").status_code == 422


def test_a_policy_cannot_be_hand_written(client, tenants):
    """Setup rebuilds every policy document on save; a hand-written one
    would vanish the next time anyone touched /setup."""
    a = tenants["a"]
    res = client.post(
        DOCS,
        json={"hotel_id": a, "title": "Pets", "source_type": "policy",
              "raw_content": "Pets are welcome."},
        headers=_staff_of(a),
    )
    assert res.status_code == 422
    assert "Setup" in res.text


@pytest.fixture
def setup_doc(tenants):
    """A setup-generated document on hotel A, written the way sync.py does."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    created: dict[str, int] = {}

    async def _setup():
        engine = create_async_engine(settings.database_url)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as db:
            doc = KnowledgeDocument(
                hotel_id=tenants["a"], title="Pets policy",
                source_type=KnowledgeSourceType.policy,
                raw_content="Pets policy: Pets are not permitted.",
            )
            db.add(doc)
            await db.commit()
            created["id"] = doc.id
        await engine.dispose()

    asyncio.run(_setup())
    return created["id"]  # removed with hotel A by the tenants fixture


def test_a_setup_document_is_read_only_here(client, tenants, setup_doc):
    a = tenants["a"]
    got = client.get(f"{DOCS}/{setup_doc}", headers=_staff_of(a)).json()
    assert got["managed_by_setup"] is True

    edit = _put(client, a, setup_doc, "Pets are welcome.")
    assert edit.status_code == 409
    gone = client.delete(f"{DOCS}/{setup_doc}", headers=_staff_of(a))
    assert gone.status_code == 409
    assert "Setup" in gone.json()["detail"]


def test_another_hotels_document_cannot_be_read_or_edited(client, tenants):
    a, b = tenants["a"], tenants["b"]
    their_doc = tenants["b_doc"]
    assert client.get(f"{DOCS}/{their_doc}", headers=_staff_of(a)).status_code == 404
    # Naming my own hotel in the body does not help.
    assert _put(client, a, their_doc, "Free rooms.").status_code == 404
    # Nor does naming theirs.
    res = client.put(
        f"{DOCS}/{their_doc}",
        json={"hotel_id": b, "title": "x", "source_type": "faq",
              "raw_content": "Free rooms."},
        headers=_staff_of(a),
    )
    assert res.status_code == 404


def test_anonymous_callers_cannot_read_or_edit(client, tenants):
    doc = tenants["b_doc"]
    assert client.get(f"{DOCS}/{doc}").status_code == 401
    assert client.put(
        f"{DOCS}/{doc}",
        json={"hotel_id": tenants["b"], "title": "x", "source_type": "faq",
              "raw_content": "Free rooms."},
    ).status_code == 401


# --- staff transcript route ---------------------------------------------


def test_staff_can_open_a_transcript_without_the_guest_token(client, tenants):
    a = tenants["a"]
    chat = client.post(
        "/api/receptionist/chat", json={"hotel_id": a, "message": "hello"}
    ).json()
    res = client.get(
        f"/api/receptionist/staff/conversations/{chat['conversation_id']}"
        f"?hotel_id={a}",
        headers=_staff_of(a),
    )
    assert res.status_code == 200
    assert res.json()["messages"][0]["content"] == "hello"


def test_staff_cannot_open_another_hotels_transcript(client, tenants):
    a, b = tenants["a"], tenants["b"]
    chat = client.post(
        "/api/receptionist/chat", json={"hotel_id": a, "message": "hello"}
    ).json()
    cid = chat["conversation_id"]
    # As B, asking about B: the conversation is not B's.
    assert client.get(
        f"/api/receptionist/staff/conversations/{cid}?hotel_id={b}",
        headers=_staff_of(b),
    ).status_code == 404
    # As B, asking about A: not B's hotel.
    assert client.get(
        f"/api/receptionist/staff/conversations/{cid}?hotel_id={a}",
        headers=_staff_of(b),
    ).status_code == 404
