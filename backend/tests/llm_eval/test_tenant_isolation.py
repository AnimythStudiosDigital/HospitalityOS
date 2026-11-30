"""
Two properties, one server: nothing of B's is reachable as A, or as nobody.

Release gates R1, R2 and R4 (docs/01-platform/ROADMAP.md), over real HTTP
against real Postgres:

  R1  the setup and knowledge-base routes refuse an anonymous caller and
      scope a signed-in one to their own property. These rows are what the
      assistant tells guests, so an open write puts words in a hotel's mouth.
  R2  a guest conversation is reachable only with the token issued when it
      started. Ids are sequential; before this, counting read every
      transcript on the server.
  R4  every refusal of another tenant's resource is the same 404 a missing
      one gets, so the API cannot be used to learn which ids exist.

Tokens are minted directly with issue_token rather than through /login:
the login flow has its own suite (test_login.py), and the gate verifies a
signature, not a users row.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.security import issue_token
from app.main import app
from app.platform.models import Hotel
from conversa.core.config import settings
from conversa.core.db import get_db
from conversa.dialog.access import TOKEN_HEADER
from conversa.rag.models import KnowledgeDocument, KnowledgeSourceType

JWT_SECRET = "test-jwt-secret-for-the-isolation-suite"


@pytest.fixture
def client():
    """TestClient with its own session per request (see test_login.py)."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    async def _override():
        engine = create_async_engine(settings.database_url)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with maker() as session:
                yield session
        finally:
            await engine.dispose()

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture(autouse=True)
def _configured(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", JWT_SECRET)
    monkeypatch.setattr(settings, "jwt_expire_minutes", 60)
    # The shared token is cross-tenant by construction; leaving it on would
    # let a test pass through the wrong door.
    monkeypatch.setattr(settings, "staff_api_token", "")


@pytest.fixture
def tenants():
    """Hotels A and B, B owning one knowledge document. Committed, then removed.

    Committed because the request under test runs on the TestClient's own
    session. Conversations and documents cascade with their hotel.
    """
    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    suffix = uuid.uuid4().hex[:8]
    created: dict[str, int] = {}

    async def _setup():
        engine = create_async_engine(settings.database_url)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as db:
            a = Hotel(name=f"Isolation A {suffix}", city="Pokhara")
            b = Hotel(name=f"Isolation B {suffix}", city="Pokhara")
            db.add_all([a, b])
            await db.flush()
            doc = KnowledgeDocument(
                hotel_id=b.id,
                title="B's private FAQ",
                source_type=KnowledgeSourceType.upload,
                raw_content="Breakfast is from 7 to 10.",
            )
            db.add(doc)
            await db.commit()
            created.update(a=a.id, b=b.id, b_doc=doc.id)
        await engine.dispose()

    async def _teardown():
        engine = create_async_engine(settings.database_url)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as db:
            await db.execute(
                delete(Hotel).where(Hotel.id.in_([created["a"], created["b"]]))
            )
            await db.commit()
        await engine.dispose()

    asyncio.run(_setup())
    yield created
    asyncio.run(_teardown())


def _staff_of(hotel_id: int) -> dict[str, str]:
    token, _ = issue_token(
        user_id=1, email="staff@isolation-fixture.com", role="admin",
        hotel_id=hotel_id,
    )
    return {"Authorization": f"Bearer {token}"}


def _platform_admin() -> dict[str, str]:
    token, _ = issue_token(
        user_id=1, email="root@isolation-fixture.com", role="platform_admin",
        hotel_id=None,
    )
    return {"Authorization": f"Bearer {token}"}


def _hotel_body(name: str = "Renamed") -> dict:
    return {"name": name, "room_types": [], "policies": []}


def _setup_and_knowledge_routes(t: dict[str, int]):
    """Every R1 route, aimed at hotel B."""
    b = t["b"]
    return [
        ("GET", "/api/platform/hotels", None),
        ("GET", f"/api/platform/hotels/{b}", None),
        ("PUT", f"/api/platform/hotels/{b}", _hotel_body()),
        ("POST", "/api/platform/hotels", _hotel_body("Squatter")),
        ("GET", f"/api/receptionist/knowledge/documents?hotel_id={b}", None),
        ("POST", "/api/receptionist/knowledge/documents",
         {"hotel_id": b, "title": "x", "raw_content": "Free rooms for all."}),
        ("DELETE", f"/api/receptionist/knowledge/documents/{t['b_doc']}", None),
        ("POST", "/api/receptionist/knowledge/sync-policies", {"hotel_id": b}),
        ("POST", "/api/receptionist/knowledge/search",
         {"hotel_id": b, "query": "breakfast"}),
    ]


# --- R1: anonymous callers ------------------------------------------------


def test_anonymous_callers_reach_no_setup_or_knowledge_route(client, tenants):
    for method, path, body in _setup_and_knowledge_routes(tenants):
        res = client.request(method, path, json=body)
        assert res.status_code == 401, f"{method} {path} -> {res.status_code}"


# --- R1 + R4: staff of A, aimed at B ---------------------------------------


def test_staff_of_a_cannot_read_or_edit_b(client, tenants):
    headers = _staff_of(tenants["a"])
    b = tenants["b"]
    for method, path, body in [
        ("GET", f"/api/platform/hotels/{b}", None),
        ("PUT", f"/api/platform/hotels/{b}", _hotel_body()),
        ("GET", f"/api/receptionist/knowledge/documents?hotel_id={b}", None),
        ("POST", "/api/receptionist/knowledge/documents",
         {"hotel_id": b, "title": "x", "raw_content": "Free rooms for all."}),
        ("DELETE", f"/api/receptionist/knowledge/documents/{tenants['b_doc']}",
         None),
        ("POST", "/api/receptionist/knowledge/sync-policies", {"hotel_id": b}),
        ("POST", "/api/receptionist/knowledge/search",
         {"hotel_id": b, "query": "breakfast"}),
    ]:
        res = client.request(method, path, json=body, headers=headers)
        assert res.status_code == 404, f"{method} {path} -> {res.status_code}"


def test_the_refusal_looks_exactly_like_a_missing_hotel(client, tenants):
    headers = _staff_of(tenants["a"])
    theirs = client.get(f"/api/platform/hotels/{tenants['b']}", headers=headers)
    nobody = client.get("/api/platform/hotels/987654321", headers=headers)
    assert theirs.status_code == nobody.status_code == 404
    assert theirs.json()["detail"].replace(str(tenants["b"]), "N") == (
        nobody.json()["detail"].replace("987654321", "N")
    )


def test_bs_document_survives_a_delete_from_a(client, tenants):
    headers = _staff_of(tenants["a"])
    client.delete(
        f"/api/receptionist/knowledge/documents/{tenants['b_doc']}",
        headers=headers,
    )
    listed = client.get(
        f"/api/receptionist/knowledge/documents?hotel_id={tenants['b']}",
        headers=_staff_of(tenants["b"]),
    )
    assert [d["id"] for d in listed.json()] == [tenants["b_doc"]]


def test_the_hotel_list_shows_only_my_property(client, tenants):
    res = client.get("/api/platform/hotels", headers=_staff_of(tenants["a"]))
    assert res.status_code == 200
    assert [h["id"] for h in res.json()] == [tenants["a"]]


def test_hotel_staff_cannot_create_a_property(client, tenants):
    res = client.post(
        "/api/platform/hotels", json=_hotel_body("Squatter"),
        headers=_staff_of(tenants["a"]),
    )
    assert res.status_code == 403


def test_staff_of_b_can_still_do_their_job(client, tenants):
    """The gate must not lock the right person out."""
    headers = _staff_of(tenants["b"])
    assert client.get(
        f"/api/platform/hotels/{tenants['b']}", headers=headers
    ).status_code == 200
    assert client.get(
        f"/api/receptionist/knowledge/documents?hotel_id={tenants['b']}",
        headers=headers,
    ).status_code == 200


def test_a_platform_admin_sees_both(client, tenants):
    res = client.get("/api/platform/hotels", headers=_platform_admin())
    ids = {h["id"] for h in res.json()}
    assert {tenants["a"], tenants["b"]} <= ids


# --- R2: guest conversations ----------------------------------------------


def _start_chat(client, hotel_id: int) -> dict:
    res = client.post(
        "/api/receptionist/chat", json={"hotel_id": hotel_id, "message": "hello"}
    )
    assert res.status_code == 200, res.text
    return res.json()


def test_starting_a_chat_issues_a_token_once(client, tenants):
    first = _start_chat(client, tenants["a"])
    assert first["conversation_token"]
    again = client.post(
        "/api/receptionist/chat",
        json={"hotel_id": tenants["a"], "message": "hello again",
              "conversation_id": first["conversation_id"]},
        headers={TOKEN_HEADER: first["conversation_token"]},
    )
    assert again.status_code == 200
    assert again.json()["conversation_token"] is None, (
        "the token must never be handed out a second time"
    )


def test_the_token_holder_can_read_their_transcript(client, tenants):
    chat = _start_chat(client, tenants["a"])
    res = client.get(
        f"/api/receptionist/conversations/{chat['conversation_id']}"
        f"?hotel_id={tenants['a']}",
        headers={TOKEN_HEADER: chat["conversation_token"]},
    )
    assert res.status_code == 200
    assert res.json()["messages"][0]["content"] == "hello"


def test_knowing_the_id_is_not_enough(client, tenants):
    """The leak this closes: ids are sequential, so they are not secrets."""
    chat = _start_chat(client, tenants["a"])
    cid, hid = chat["conversation_id"], tenants["a"]
    url = f"/api/receptionist/conversations/{cid}?hotel_id={hid}"

    assert client.get(url).status_code == 404
    assert client.get(url, headers={TOKEN_HEADER: "guessed"}).status_code == 404
    other = _start_chat(client, hid)
    assert client.get(
        url, headers={TOKEN_HEADER: other["conversation_token"]}
    ).status_code == 404, "one guest's token must not open another's thread"


def test_a_stranger_cannot_write_into_a_conversation(client, tenants):
    chat = _start_chat(client, tenants["a"])
    res = client.post(
        "/api/receptionist/chat",
        json={"hotel_id": tenants["a"], "message": "what did they ask?",
              "conversation_id": chat["conversation_id"]},
    )
    assert res.status_code == 404


def test_a_stranger_cannot_escalate_a_conversation(client, tenants):
    chat = _start_chat(client, tenants["a"])
    path = f"/api/receptionist/conversations/{chat['conversation_id']}/request-human"
    assert client.post(path, json={"hotel_id": tenants["a"]}).status_code == 404
    ok = client.post(
        path, json={"hotel_id": tenants["a"]},
        headers={TOKEN_HEADER: chat["conversation_token"]},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "escalated"


def test_a_token_does_not_cross_hotels(client, tenants):
    chat = _start_chat(client, tenants["a"])
    res = client.get(
        f"/api/receptionist/conversations/{chat['conversation_id']}"
        f"?hotel_id={tenants['b']}",
        headers={TOKEN_HEADER: chat["conversation_token"]},
    )
    assert res.status_code == 404


def test_staff_still_see_the_transcript_without_a_token(client, tenants):
    """The token is the guest's key, not a second lock on the dashboard."""
    chat = _start_chat(client, tenants["a"])
    res = client.get(
        f"/api/receptionist/staff/conversations?hotel_id={tenants['a']}",
        headers=_staff_of(tenants["a"]),
    )
    assert chat["conversation_id"] in [c["id"] for c in res.json()]
