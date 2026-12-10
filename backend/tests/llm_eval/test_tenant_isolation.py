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
        ("PUT", f"/api/platform/hotels/{b}/retention", {"transcript_retention_days": 30}),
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


def test_hotel_staff_cannot_set_their_own_ceilings(client, tenants):
    """The ceilings cap what a tenant costs the platform; not theirs to lift."""
    for hotel in (tenants["a"], tenants["b"]):
        res = client.put(
            f"/api/platform/hotels/{hotel}/limits",
            json={"daily_message_limit": 1_000_000},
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


# --- The staff side: every dashboard route, aimed at B -------------------
#
# The suites above predate the staff workflow (queue, takeover, assist,
# analytics, booking enquiries). Each of those routes reaches guest data, so
# each is tried here two ways from hotel A's session:
#
#   1. naming hotel B outright (hotel_id=B), and
#   2. naming its own hotel but B's conversation / enquiry / document id -
#      the subtler leak, where the tenant check passes and the row lookup
#      forgets to filter.
#
# Both must 404, and B's rows must be untouched afterwards.


@pytest.fixture
def b_rows(client, tenants):
    """A guest conversation and a booking enquiry belonging to B."""
    from datetime import date, timedelta

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.modules.receptionist.models import BookingInquiry

    chat = _start_chat(client, tenants["b"])
    rows = {"conv": chat["conversation_id"], "token": chat["conversation_token"]}

    async def _insert():
        engine = create_async_engine(settings.database_url)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as db:
            inq = BookingInquiry(
                conversation_id=rows["conv"], hotel_id=tenants["b"],
                check_in_date=date.today() + timedelta(days=10),
                check_out_date=date.today() + timedelta(days=12),
                guest_count=2, raw_request="Two nights for two, please.",
            )
            db.add(inq)
            # A photo B's guest sent: a row whose content must not cross.
            from sqlalchemy import select

            from conversa.dialog.models import ChannelMedia, Message, Sender
            guest_msg = (await db.execute(
                select(Message.id).where(Message.conversation_id == rows["conv"],
                                         Message.sender == Sender.guest).limit(1)
            )).scalar_one()
            media = ChannelMedia(
                hotel_id=tenants["b"], message_id=guest_msg, media_ref="b-photo",
                kind="image", mime_type="image/jpeg", content=b"B's photo",
                size_bytes=9, status="stored", attempts=1,
            )
            db.add(media)
            await db.commit()
            rows["inquiry"] = inq.id
            rows["attachment"] = media.id
        await engine.dispose()

    asyncio.run(_insert())
    return rows


S = "/api/receptionist/staff"
K = "/api/receptionist/knowledge"


def _aimed_at_b(t: dict, r: dict, *, as_hotel: int):
    """Every staff route that names a hotel or a hotel's row, with B's ids.

    `as_hotel` is the hotel_id the request claims: B itself, or A (the
    caller's own) with B's row ids. Keyed by route template, so the
    inventory test below can check nothing was left out.
    """
    h, conv, inq, doc = as_hotel, r["conv"], r["inquiry"], t["b_doc"]
    return {
        ("GET", f"{S}/metrics"): (f"{S}/metrics?hotel_id={h}", None),
        ("GET", f"{S}/analytics"): (f"{S}/analytics?hotel_id={h}&days=30", None),
        ("GET", f"{S}/conversations"): (f"{S}/conversations?hotel_id={h}", None),
        ("GET", f"{S}/conversations/{{conversation_id}}"):
            (f"{S}/conversations/{conv}?hotel_id={h}", None),
        ("PATCH", f"{S}/conversations/{{conversation_id}}"):
            (f"{S}/conversations/{conv}",
             {"hotel_id": h, "status": "resolved", "resolution": "spam"}),
        ("POST", f"{S}/conversations/{{conversation_id}}/messages"):
            (f"{S}/conversations/{conv}/messages",
             {"hotel_id": h, "content": "Hello from another hotel."}),
        ("POST", f"{S}/conversations/{{conversation_id}}/take-over"):
            (f"{S}/conversations/{conv}/take-over", {"hotel_id": h}),
        ("POST", f"{S}/conversations/{{conversation_id}}/hand-back"):
            (f"{S}/conversations/{conv}/hand-back", {"hotel_id": h}),
        ("POST", f"{S}/assist"): (f"{S}/assist", {"hotel_id": h, "query": "breakfast"}),
        ("GET", f"{S}/audit"): (f"{S}/audit?hotel_id={h}&conversation_id={conv}", None),
        ("GET", f"{S}/attachments/{{attachment_id}}"):
            (f"{S}/attachments/{r['attachment']}?hotel_id={h}", None),
        ("GET", f"{S}/booking-inquiries"): (f"{S}/booking-inquiries?hotel_id={h}", None),
        ("GET", f"{S}/booking-inquiries.csv"):
            (f"{S}/booking-inquiries.csv?hotel_id={h}", None),
        ("PATCH", f"{S}/booking-inquiries/{{inquiry_id}}"):
            (f"{S}/booking-inquiries/{inq}", {"hotel_id": h, "status": "lost"}),
        ("GET", f"{S}/knowledge/health"): (f"{S}/knowledge/health?hotel_id={h}", None),
        ("GET", f"{S}/degradation"): (f"{S}/degradation?hotel_id={h}", None),
        ("GET", f"{S}/usage"): (f"{S}/usage?hotel_id={h}", None),
        ("GET", f"{K}/documents"): (f"{K}/documents?hotel_id={h}", None),
        ("GET", f"{K}/documents/{{document_id}}"):
            (f"{K}/documents/{doc}?hotel_id={h}", None),
        ("PUT", f"{K}/documents/{{document_id}}"):
            (f"{K}/documents/{doc}",
             {"hotel_id": h, "title": "x", "raw_content": "Free rooms for all."}),
        ("DELETE", f"{K}/documents/{{document_id}}"):
            (f"{K}/documents/{doc}?hotel_id={h}", None),
        ("POST", f"{K}/documents"):
            (f"{K}/documents", {"hotel_id": h, "title": "x", "raw_content": "Free rooms."}),
        ("POST", f"{K}/sync-policies"): (f"{K}/sync-policies", {"hotel_id": h}),
        ("POST", f"{K}/search"): (f"{K}/search", {"hotel_id": h, "query": "breakfast"}),
        ("GET", "/api/platform/hotels/{hotel_id}"): (f"/api/platform/hotels/{h}", None),
        ("PUT", "/api/platform/hotels/{hotel_id}"):
            (f"/api/platform/hotels/{h}", _hotel_body()),
        ("PUT", "/api/platform/hotels/{hotel_id}/retention"):
            (f"/api/platform/hotels/{h}/retention", {"transcript_retention_days": 30}),
    }


def test_staff_of_a_naming_hotel_b_get_404_everywhere(client, tenants, b_rows):
    headers = _staff_of(tenants["a"])
    for (method, _), (path, body) in _aimed_at_b(
        tenants, b_rows, as_hotel=tenants["b"]
    ).items():
        res = client.request(method, path, json=body, headers=headers)
        assert res.status_code == 404, f"{method} {path} -> {res.status_code}"


# Routes that name only a hotel, not one of its rows. Asked as A for A they
# answer with A's own (empty) data, which is correct; the lists are checked
# for B's rows separately below.
_HOTEL_ONLY = {
    f"{S}/metrics", f"{S}/analytics", f"{S}/conversations", f"{S}/assist",
    f"{S}/audit", f"{S}/booking-inquiries", f"{S}/booking-inquiries.csv",
    f"{S}/knowledge/health", f"{S}/degradation", f"{S}/usage", f"{K}/documents",
    f"{K}/sync-policies", f"{K}/search",
    "/api/platform/hotels/{hotel_id}",
    "/api/platform/hotels/{hotel_id}/retention",
}


def test_staff_of_a_using_bs_row_ids_get_404(client, tenants, b_rows):
    """The tenant check passes (A asks about A); the row is B's."""
    headers = _staff_of(tenants["a"])
    for (method, template), (path, body) in _aimed_at_b(
        tenants, b_rows, as_hotel=tenants["a"]
    ).items():
        if template in _HOTEL_ONLY:
            continue
        res = client.request(method, path, json=body, headers=headers)
        assert res.status_code == 404, f"{method} {path} -> {res.status_code}"


def test_as_lists_never_show_bs_rows(client, tenants, b_rows):
    headers = _staff_of(tenants["a"])
    a = tenants["a"]
    convs = client.get(f"{S}/conversations?hotel_id={a}", headers=headers).json()
    assert b_rows["conv"] not in [c["id"] for c in convs]
    inqs = client.get(f"{S}/booking-inquiries?hotel_id={a}", headers=headers).json()
    assert b_rows["inquiry"] not in [i["id"] for i in inqs]
    csv = client.get(f"{S}/booking-inquiries.csv?hotel_id={a}", headers=headers).text
    assert "Two nights for two" not in csv
    docs = client.get(f"{K}/documents?hotel_id={a}", headers=headers).json()
    assert tenants["b_doc"] not in [d["id"] for d in docs]
    hits = client.post(f"{K}/search", json={"hotel_id": a, "query": "breakfast"},
                       headers=headers).json()
    assert "7 to 10" not in str(hits), "B's document must not answer A's search"


def test_bs_conversation_is_untouched_after_all_of_that(client, tenants, b_rows):
    headers = _staff_of(tenants["a"])
    for as_hotel in (tenants["a"], tenants["b"]):
        for (method, _), (path, body) in _aimed_at_b(
            tenants, b_rows, as_hotel=as_hotel
        ).items():
            client.request(method, path, json=body, headers=headers)

    b = _staff_of(tenants["b"])
    conv = client.get(
        f"{S}/conversations/{b_rows['conv']}?hotel_id={tenants['b']}", headers=b
    ).json()
    assert conv["status"] == "active"
    assert conv["resolution"] is None
    assert conv["handled_by_user_id"] is None
    assert [m["sender"] for m in conv["messages"]] == ["guest", "ai"]
    inqs = client.get(
        f"{S}/booking-inquiries?hotel_id={tenants['b']}", headers=b
    ).json()
    assert [(i["id"], i["status"]) for i in inqs] == [(b_rows["inquiry"], "new")]
    docs = client.get(f"{K}/documents?hotel_id={tenants['b']}", headers=b).json()
    assert [d["id"] for d in docs] == [tenants["b_doc"]]

    # And the guest who owns it still can read it.
    guest = client.get(
        f"/api/receptionist/conversations/{b_rows['conv']}?hotel_id={tenants['b']}",
        headers={TOKEN_HEADER: b_rows["token"]},
    )
    assert guest.status_code == 200


# --- The inventory: no route escapes classification ------------------------
#
# A test that lists routes by hand protects only the routes someone
# remembered. This one reads the app's own route table: every route must be
# either public on purpose (and say why) or covered by the cross-tenant
# matrix above. A new route fails the build until someone decides which.

PUBLIC = {
    ("GET", "/health"): "liveness probe, no data",
    ("GET", "/health/ready"): "readiness probe, no data",
    ("POST", "/api/auth/login"): "the way in; throttled, see test_login",
    ("POST", "/api/auth/logout"): "clears the caller's own cookie",
    ("GET", "/api/auth/me"): "the caller's own identity only",
    ("GET", "/api/receptionist/status"): "module heartbeat, no data",
    ("GET", "/api/receptionist/hotels/{hotel_id}/public"):
        "the hotel's public name, shown in the widget",
    ("GET", "/api/receptionist/embed-policy/{hotel_id}"):
        "which sites may embed the widget; public by design",
    ("POST", "/api/receptionist/chat"):
        "guest chat; continuing a thread needs its token (R2 tests above)",
    ("GET", "/api/receptionist/conversations/{conversation_id}"):
        "guest transcript; needs the conversation token (R2 tests above)",
    ("POST", "/api/receptionist/conversations/{conversation_id}/request-human"):
        "guest escalation; needs the conversation token (R2 tests above)",
    ("GET", "/api/channels/whatsapp/webhook"):
        "Meta registering the webhook; answers only with our verify token",
    ("POST", "/api/channels/whatsapp/webhook"):
        "Meta delivering messages; refused unless signed with the app secret, "
        "routed by the hotel's own number (test_whatsapp.py)",
    # Platform-admin only; hotel staff get 403 (tests above).
    ("GET", "/api/platform/hotels"): "lists only the caller's hotel (tested above)",
    ("POST", "/api/platform/hotels"): "platform admin only (tested above)",
    ("PUT", "/api/platform/hotels/{hotel_id}/limits"):
        "platform admin only (tested above)",
}


def test_every_route_is_public_on_purpose_or_tenant_tested():
    from fastapi.routing import APIRoute

    covered = set(_aimed_at_b(
        {"b_doc": 0}, {"conv": 0, "inquiry": 0, "attachment": 0}, as_hotel=0
    ))
    unclassified = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in route.methods - {"HEAD", "OPTIONS"}:
            key = (method, route.path)
            if key not in PUBLIC and key not in covered:
                unclassified.append(f"{method} {route.path}")
    assert not unclassified, (
        "Routes with no cross-tenant test and no reason to be public. Add "
        "each to _aimed_at_b (and make it 404 for another hotel) or to "
        f"PUBLIC with a reason: {unclassified}"
    )


def test_the_inventory_has_no_stale_entries():
    """A renamed route must not leave a dead entry that tests nothing."""
    from fastapi.routing import APIRoute

    live = {
        (m, r.path) for r in app.routes if isinstance(r, APIRoute)
        for m in r.methods
    }
    covered = set(_aimed_at_b({"b_doc": 0}, {"conv": 0, "inquiry": 0, "attachment": 0}, as_hotel=0))
    stale = sorted((set(PUBLIC) | covered) - live)
    assert not stale, f"Inventory names routes that no longer exist: {stale}"
