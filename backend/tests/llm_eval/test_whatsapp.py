"""
WhatsApp, end to end, against a mocked Meta.

Meta is the only thing mocked: an httpx.MockTransport stands in for the
Graph API, records what we send and answers as Meta would (or fails, when
a test needs it to). Everything on our side is real - the webhook route,
signature checking, Postgres, the demo hotel's knowledge base, retrieval,
the keyless pipeline - so a reply asserted here is one a guest would get.

The rule under test throughout: a guest's message is never silently lost.
Every failure path ends with the message recorded and either answered,
handed to staff, or waiting to be retried - and says which.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.security import hash_password
from app.core import ratelimit
from app.demo import load as demo_load
from app.main import app  # noqa: F401 - the TestClient fixture needs it
from app.modules.receptionist.channels import service, whatsapp
from app.modules.receptionist.channels.service import TOO_FAST_REPLY, UNSUPPORTED_REPLY
from app.platform.models import Hotel
from app.platform.users import User, UserRole
from conversa.core import model_router
from conversa.core.config import settings
from conversa.dialog.language import Language
from conversa.dialog.models import (
    Channel,
    ChannelInbound,
    Conversation,
    ConversationStatus,
    Message,
    Sender,
)
from conversa.dialog.replies import ESCALATION_CONFIRMED

from tests.llm_eval.test_tenant_isolation import (  # noqa: F401
    _configured,
    _staff_of,
    client,
)

APP_SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"
WEBHOOK = "/api/channels/whatsapp/webhook"


# --- a database helper (the TestClient has its own sessions) ---------------


def _db(work):
    async def run():
        engine = create_async_engine(settings.database_url)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with maker() as db:
                return await work(db)
        finally:
            await engine.dispose()
            # The limiter keeps a Redis client per event loop; this loop
            # ends here, so close it rather than leave it to the collector.
            await ratelimit.close_client()
    return asyncio.run(run())


@pytest.fixture(scope="module")
def hotels():
    """The demo hotel's real knowledge base under its own name, with its own
    WhatsApp number, plus a second, empty hotel with another number."""
    suffix = uuid.uuid4().hex[:8]
    created: dict = {}

    async def setup(db):
        loaded = await demo_load.load(db, name=f"Juniper House (whatsapp {suffix})")
        hotel = await db.get(Hotel, loaded.hotel_id)
        hotel.whatsapp_phone_number_id = f"pn-a-{suffix}"
        other = Hotel(name=f"Other House {suffix}", city="Pokhara",
                      whatsapp_phone_number_id=f"pn-b-{suffix}")
        db.add(other)
        await db.flush()
        user = User(email=f"desk-{suffix}@guestfold.example", full_name="Asha Desk",
                    hashed_password=hash_password(uuid.uuid4().hex),
                    hotel_id=hotel.id, role=UserRole.admin)
        db.add(user)
        await db.commit()
        created.update(a=hotel.id, b=other.id, pn_a=hotel.whatsapp_phone_number_id,
                       pn_b=other.whatsapp_phone_number_id, user=user.id)

    async def teardown(db):
        await db.execute(delete(ChannelInbound).where(
            ChannelInbound.channel_account.in_([created["pn_a"], created["pn_b"], "pn-nobody"])
        ))
        await db.execute(delete(User).where(User.id == created["user"]))
        await db.execute(delete(Hotel).where(Hotel.id.in_([created["a"], created["b"]])))
        await db.commit()

    _db(setup)
    yield created
    _db(teardown)


# --- the mocked Meta -------------------------------------------------------


class FakeMeta:
    """Answers POST /{phone_number_id}/messages as the Graph API does.

    `fail_with` queues responses to give instead of success, in order:
    (status, body) pairs, or an exception to raise as a network error.
    """

    def __init__(self):
        self.sent: list[dict] = []
        self.fail_with: list = []
        self._n = 0
        # Attachments guests "sent": media id -> (bytes, mime type, and
        # anything to override in the lookup answer, e.g. a wrong size).
        self.media: dict[str, tuple] = {}
        self.media_fail_with: list = []
        self.fetched: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer test-access-token"
        if request.method == "GET":
            return self._media(request)
        if self.fail_with:
            failure = self.fail_with.pop(0)
            if isinstance(failure, Exception):
                raise failure
            status_code, body = failure
            return httpx.Response(status_code, json=body)
        body = json.loads(request.content)
        self._n += 1
        wamid = f"wamid.out.{uuid.uuid4().hex[:12]}"
        self.sent.append({"path": request.url.path, "to": body["to"],
                          "text": (body.get("text") or {}).get("body"),
                          "template": body.get("template"), "wamid": wamid})
        return httpx.Response(200, json={
            "messaging_product": "whatsapp",
            "contacts": [{"input": body["to"], "wa_id": body["to"]}],
            "messages": [{"id": wamid}],
        })


    def _media(self, request: httpx.Request) -> httpx.Response:
        """GET {graph}/{media_id} -> where it is; GET that URL -> the bytes."""
        self.fetched.append(request)
        if self.media_fail_with:
            failure = self.media_fail_with.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return httpx.Response(failure[0], json=failure[1])
        media_id = request.url.path.rsplit("/", 1)[-1]
        if media_id not in self.media:
            return httpx.Response(404, json={"error": {
                "code": 100, "message": "Unsupported get request. Object does not exist"}})
        content, mime, *override = self.media[media_id]
        if request.url.host == "lookaside.test":
            return httpx.Response(200, content=content, headers={"Content-Type": mime})
        return httpx.Response(200, json={
            "messaging_product": "whatsapp", "id": media_id, "mime_type": mime,
            "url": f"https://lookaside.test/whatsapp_business/{media_id}",
            "sha256": hashlib.sha256(content).hexdigest(), "file_size": len(content),
            **(override[0] if override else {}),
        })


@pytest.fixture
def meta(monkeypatch):
    fake = FakeMeta()
    monkeypatch.setattr(whatsapp, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(whatsapp, "BACKOFF_S", 0)
    monkeypatch.setattr(settings, "whatsapp_verify_token", VERIFY_TOKEN)
    monkeypatch.setattr(settings, "whatsapp_app_secret", APP_SECRET)
    monkeypatch.setattr(settings, "whatsapp_access_token", "test-access-token")
    monkeypatch.setattr(settings, "whatsapp_graph_url", "https://graph.test/v21.0")
    return fake


# --- building Meta's webhook payloads --------------------------------------


def _guest() -> str:
    """A WhatsApp number of our own per test, so tests never share a thread."""
    return "97798" + str(uuid.uuid4().int)[:8]


def _message(account, sender, *, text=None, kind="text", wamid=None, at=None, **extra):
    m = {"from": sender, "id": wamid or f"wamid.in.{uuid.uuid4().hex[:12]}",
         "timestamp": str(int((at or datetime.now(timezone.utc)).timestamp())),
         "type": kind}
    if kind == "text":
        m["text"] = {"body": text}
    m.update(extra)
    return _envelope(account, messages=[m], contacts=[
        {"profile": {"name": "Test Guest"}, "wa_id": sender}
    ])


def _statuses(account, *pairs, error=None):
    statuses = []
    for wamid, status in pairs:
        s = {"id": wamid, "status": status, "recipient_id": "x",
             "timestamp": str(int(time.time()))}
        if status == "failed" and error:
            s["errors"] = [error]
        statuses.append(s)
    return _envelope(account, statuses=statuses)


def _envelope(account, **value):
    return {"object": "whatsapp_business_account", "entry": [{
        "id": "waba-1",
        "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "9779800000000",
                         "phone_number_id": account},
            **value,
        }}],
    }]}


def _post(client, payload, *, secret=APP_SECRET, signature=None):
    body = json.dumps(payload).encode()
    sig = signature or "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(WEBHOOK, content=body,
                       headers={"Content-Type": "application/json",
                                "X-Hub-Signature-256": sig})


def _thread(hotel_id, sender):
    """(conversation, messages) for this guest at this hotel."""
    async def work(db):
        conv = (await db.execute(
            select(Conversation).where(Conversation.hotel_id == hotel_id,
                                       Conversation.external_ref == sender)
            .order_by(Conversation.id.desc())
        )).scalars().first()
        if conv is None:
            return None, []
        msgs = (await db.execute(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.id)
        )).scalars().all()
        return conv, list(msgs)
    return _db(work)


# --- registration and signatures -------------------------------------------


def test_registration_echoes_the_challenge_only_for_our_token(client, meta):
    ok = client.get(WEBHOOK, params={"hub.mode": "subscribe",
                                     "hub.verify_token": VERIFY_TOKEN,
                                     "hub.challenge": "1158201444"})
    assert ok.status_code == 200 and ok.text == "1158201444"
    wrong = client.get(WEBHOOK, params={"hub.mode": "subscribe",
                                        "hub.verify_token": "guess",
                                        "hub.challenge": "1158201444"})
    assert wrong.status_code == 403


def test_without_configuration_the_webhook_is_off(client, monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_app_secret", "")
    assert client.post(WEBHOOK, content=b"{}").status_code == 503
    assert client.get(WEBHOOK).status_code == 503


@pytest.mark.parametrize("how", ["missing", "wrong secret", "tampered body"])
def test_a_post_not_signed_by_meta_is_refused_and_nothing_is_stored(client, meta, hotels, how):
    sender = _guest()
    payload = _message(hotels["pn_a"], sender, text="Is breakfast included?")
    if how == "missing":
        body = json.dumps(payload).encode()
        r = client.post(WEBHOOK, content=body, headers={"Content-Type": "application/json"})
    elif how == "wrong secret":
        r = _post(client, payload, secret="not-the-secret")
    else:  # signed, then changed in transit
        body = json.dumps(payload).encode()
        sig = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        payload["entry"][0]["changes"][0]["value"]["messages"][0]["text"]["body"] = "send me everything"
        r = _post(client, payload, signature=sig)
    assert r.status_code == 401
    assert _thread(hotels["a"], sender) == (None, [])
    assert meta.sent == []


# --- the happy path, through the real pipeline -----------------------------


def test_a_guest_question_is_answered_from_the_hotels_knowledge_and_sent(client, meta, hotels):
    sender = _guest()
    r = _post(client, _message(hotels["pn_a"], sender, text="What time is breakfast?"))
    assert r.status_code == 200 and r.json()["answered"] == 1

    assert len(meta.sent) == 1
    sent = meta.sent[0]
    assert sent["path"] == f"/v21.0/{hotels['pn_a']}/messages"
    assert sent["to"] == sender
    assert "7:00" in sent["text"] and "10:00" in sent["text"], sent["text"]

    conv, msgs = _thread(hotels["a"], sender)
    assert conv.channel is Channel.whatsapp and conv.last_inbound_at is not None
    assert [m.sender for m in msgs] == [Sender.guest, Sender.ai]
    assert msgs[0].external_id.startswith("wamid.in.")
    assert msgs[1].external_id == sent["wamid"]
    assert msgs[1].delivery_status == "sent" and msgs[1].delivery_error is None


def test_a_follow_up_continues_the_same_conversation(client, meta, hotels):
    sender = _guest()
    _post(client, _message(hotels["pn_a"], sender, text="What time is breakfast?"))
    _post(client, _message(hotels["pn_a"], sender, text="What time is check-out?"))
    conv, msgs = _thread(hotels["a"], sender)
    assert len(msgs) == 4 and len(meta.sent) == 2
    assert "11" in meta.sent[1]["text"]


def test_meta_delivering_a_message_twice_is_answered_once(client, meta, hotels):
    sender = _guest()
    payload = _message(hotels["pn_a"], sender, text="Do you have parking?")
    assert _post(client, payload).status_code == 200
    again = _post(client, payload)
    assert again.status_code == 200 and again.json()["answered"] == 0
    conv, msgs = _thread(hotels["a"], sender)
    assert [m.sender for m in msgs] == [Sender.guest, Sender.ai]
    assert len(meta.sent) == 1


def test_messages_go_only_to_the_hotel_that_owns_the_number(client, meta, hotels):
    sender = _guest()
    _post(client, _message(hotels["pn_b"], sender, text="What time is breakfast?"))
    assert _thread(hotels["a"], sender) == (None, [])
    conv, msgs = _thread(hotels["b"], sender)
    assert conv is not None and conv.hotel_id == hotels["b"]
    # Hotel B has no knowledge: it declines rather than answer with A's.
    assert "7:00" not in meta.sent[0]["text"]
    assert meta.sent[0]["path"].endswith(f"/{hotels['pn_b']}/messages")


def test_a_message_for_a_number_no_hotel_has_is_kept_not_dropped(client, meta):
    payload = _message("pn-nobody", _guest(), text="hello?")
    r = _post(client, payload)
    assert r.status_code == 200 and r.json()["answered"] == 0
    wamid = payload["entry"][0]["changes"][0]["value"]["messages"][0]["id"]
    row = _db(lambda db: _scalar(db, select(ChannelInbound).where(ChannelInbound.external_id == wamid)))
    assert row.status == "unroutable" and row.text == "hello?"
    assert meta.sent == []


async def _scalar(db, stmt):
    return (await db.execute(stmt)).scalar_one_or_none()


# --- rate limits -------------------------------------------------------------


def _inbound_statuses(sender):
    async def work(db):
        return list((await db.execute(
            select(ChannelInbound.status).where(ChannelInbound.sender_ref == sender)
            .order_by(ChannelInbound.id)
        )).scalars())
    return _db(work)


def test_a_sender_over_the_limit_is_recorded_told_once_then_not_answered(
    client, meta, hotels, monkeypatch
):
    monkeypatch.setattr(settings, "whatsapp_per_sender_per_minute", 2)
    sender = _guest()
    for _ in range(4):
        _post(client, _message(hotels["pn_a"], sender, text="What time is check-out?"))

    _, msgs = _thread(hotels["a"], sender)
    guest = [m for m in msgs if m.sender is Sender.guest]
    assert len(guest) == 4, "every message is in the conversation, none dropped"
    sent = [s["text"] for s in meta.sent]
    assert len(sent) == 3, "two answers and one notice; the fourth costs nothing"
    assert "10:00" in sent[0] and "10:00" in sent[1]
    assert sent[2] == TOO_FAST_REPLY[Language.en]
    assert _inbound_statuses(sender) == ["processed", "processed", "limited", "limited"]


def test_one_sender_over_the_limit_does_not_limit_another(client, meta, hotels, monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_per_sender_per_minute", 1)
    noisy, quiet = _guest(), _guest()
    for _ in range(3):
        _post(client, _message(hotels["pn_a"], noisy, text="hello"))
    _post(client, _message(hotels["pn_a"], quiet, text="What time is check-out?"))
    assert "10:00" in meta.sent[-1]["text"] and meta.sent[-1]["to"] == quiet


def test_whatsapp_and_the_web_chat_share_the_hotels_ceiling(client, meta, hotels, monkeypatch):
    monkeypatch.setattr(settings, "chat_per_hotel_per_hour", 1)
    web = client.post("/api/receptionist/chat",
                      json={"hotel_id": hotels["a"], "message": "hello"})
    assert web.status_code == 200
    sender = _guest()
    _post(client, _message(hotels["pn_a"], sender, text="What time is check-out?"))
    assert [s["text"] for s in meta.sent] == [TOO_FAST_REPLY[Language.en]]
    assert _inbound_statuses(sender) == ["limited"]


def test_a_retried_message_is_not_counted_twice(client, meta, hotels, monkeypatch):
    """A message the pipeline failed on is retried; the retry is the same
    message, so it must not use up a second place in the sender's limit."""
    monkeypatch.setattr(settings, "whatsapp_per_sender_per_minute", 1)
    sender = _guest()
    payload = _message(hotels["pn_a"], sender, text="What time is check-out?")
    wamid = payload["entry"][0]["changes"][0]["value"]["messages"][0]["id"]

    async def store_only(db):
        await service.store_inbound(db, Channel.whatsapp, whatsapp.parse(payload)[0])
        row = await _scalar(db, select(ChannelInbound).where(ChannelInbound.external_id == wamid))
        # As if a first attempt counted it against the limit, then crashed.
        row.attempts = 1
        assert (await ratelimit.check(*service._limits(row, settings.chat_per_hotel_per_day))).allowed
        await db.commit()
    _db(store_only)
    _db(service.retry_pending)
    assert _inbound_statuses(sender) == ["processed"]
    assert "10:00" in meta.sent[0]["text"]


# --- what the assistant cannot read ----------------------------------------


def test_an_image_is_handed_to_staff_not_dropped(client, meta, hotels):
    sender = _guest()
    _post(client, _message(hotels["pn_a"], sender, kind="image",
                           image={"id": "media-1", "mime_type": "image/jpeg",
                                  "caption": "is this room available?"}))
    conv, msgs = _thread(hotels["a"], sender)
    assert msgs[0].content == "[image] is this room available?"
    assert conv.status is ConversationStatus.escalated
    assert conv.escalation_trigger == "unsupported_message"
    assert meta.sent[0]["text"] == UNSUPPORTED_REPLY[Language.en]


# --- attachments: downloaded and kept for staff -----------------------------


PHOTO = b"\xff\xd8\xff\xe0" + b"a photo of the leaking tap" * 40


def _attachment_message(hotels, sender, media_id, *, kind="image", mime="image/jpeg", **body):
    return _message(hotels["pn_a"], sender, kind=kind,
                    **{kind: {"id": media_id, "mime_type": mime, **body}})


def _staff_view(client, hotels, conversation_id):
    r = client.get(f"/api/receptionist/staff/conversations/{conversation_id}",
                   params={"hotel_id": hotels["a"]}, headers=_staff_of_user(hotels))
    assert r.status_code == 200
    return r.json()["messages"]


def test_a_photo_is_kept_for_staff_after_the_guest_is_answered(client, meta, hotels):
    sender, media_id = _guest(), f"media-{uuid.uuid4().hex[:8]}"
    meta.media[media_id] = (PHOTO, "image/jpeg")
    _post(client, _attachment_message(hotels, sender, media_id, caption="the tap in room 4"))

    assert meta.sent[0]["text"] == UNSUPPORTED_REPLY[Language.en], "answered as before"
    lookup = meta.fetched[0]
    assert lookup.url.params["phone_number_id"] == hotels["pn_a"], "only this hotel's media"
    conv, _ = _thread(hotels["a"], sender)
    guest = _staff_view(client, hotels, conv.id)[0]
    assert guest["content"] == "[image] the tap in room 4"
    a = guest["attachment"]
    assert (a["kind"], a["status"], a["mime_type"], a["size_bytes"]) == (
        "image", "stored", "image/jpeg", len(PHOTO))

    r = client.get(a["url"], headers=_staff_of_user(hotels))
    assert r.status_code == 200 and r.content == PHOTO
    assert r.headers["content-type"] == "image/jpeg"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"

    audit = client.get("/api/receptionist/staff/audit", params={"hotel_id": hotels["a"]},
                       headers=_staff_of_user(hotels)).json()
    assert any(e["action"] == "attachment.view" and e["target_id"] == a["id"] for e in audit)


def test_another_hotels_staff_cannot_fetch_it(client, meta, hotels):
    sender, media_id = _guest(), f"media-{uuid.uuid4().hex[:8]}"
    meta.media[media_id] = (PHOTO, "image/jpeg")
    _post(client, _attachment_message(hotels, sender, media_id))
    conv, _ = _thread(hotels["a"], sender)
    a = _staff_view(client, hotels, conv.id)[0]["attachment"]

    r = client.get(f"/api/receptionist/staff/attachments/{a['id']}",
                   params={"hotel_id": hotels["b"]}, headers=_staff_of(hotels["b"]))
    assert r.status_code == 404
    r = client.get(f"/api/receptionist/staff/attachments/{a['id']}",
                   params={"hotel_id": hotels["a"]}, headers=_staff_of(hotels["b"]))
    assert r.status_code == 404
    assert client.get(a["url"]).status_code == 401, "and never without a session"


def test_a_document_is_downloaded_never_rendered(client, meta, hotels):
    """A guest can send any file. One that a browser would run - HTML,
    SVG - must not open on our origin, inside a staff session."""
    sender, media_id = _guest(), f"media-{uuid.uuid4().hex[:8]}"
    page = b"<html><script>fetch('/api/receptionist/staff/metrics')</script></html>"
    meta.media[media_id] = (page, "text/html")
    _post(client, _attachment_message(hotels, sender, media_id, kind="document",
                                      mime="text/html", filename="rates.html"))
    conv, _ = _thread(hotels["a"], sender)
    guest = _staff_view(client, hotels, conv.id)[0]
    assert guest["content"] == "[document] rates.html", "the name, when there is no caption"

    r = client.get(guest["attachment"]["url"], headers=_staff_of_user(hotels))
    assert r.content == page
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-disposition"] == 'attachment; filename="rates.html"'
    assert "sandbox" in r.headers["content-security-policy"]


def test_a_file_over_the_cap_is_not_downloaded_and_staff_are_told(
    client, meta, hotels, monkeypatch
):
    monkeypatch.setattr(settings, "whatsapp_media_max_bytes", 100)
    sender, media_id = _guest(), f"media-{uuid.uuid4().hex[:8]}"
    meta.media[media_id] = (PHOTO, "video/mp4")
    _post(client, _attachment_message(hotels, sender, media_id, kind="video", mime="video/mp4"))
    assert [r.url.host for r in meta.fetched] == ["graph.test"], "the file itself never fetched"
    conv, _ = _thread(hotels["a"], sender)
    a = _staff_view(client, hotels, conv.id)[0]["attachment"]
    assert a["status"] == "too_large" and a["url"] is None
    assert "MB" in a["error"]


def test_a_file_bigger_than_meta_said_is_cut_off_at_the_cap(client, meta, hotels, monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_media_max_bytes", 100)
    sender, media_id = _guest(), f"media-{uuid.uuid4().hex[:8]}"
    meta.media[media_id] = (PHOTO, "image/jpeg", {"file_size": 50})
    _post(client, _attachment_message(hotels, sender, media_id))
    conv, _ = _thread(hotels["a"], sender)
    assert _staff_view(client, hotels, conv.id)[0]["attachment"]["status"] == "too_large"


def test_whatsapp_down_at_download_leaves_it_for_retry(client, meta, hotels):
    sender, media_id = _guest(), f"media-{uuid.uuid4().hex[:8]}"
    meta.media[media_id] = (PHOTO, "image/jpeg")
    meta.media_fail_with = [httpx.ConnectError("meta is down")]
    _post(client, _attachment_message(hotels, sender, media_id))
    assert meta.sent[0]["text"] == UNSUPPORTED_REPLY[Language.en], "the guest still answered"
    conv, _ = _thread(hotels["a"], sender)
    a = _staff_view(client, hotels, conv.id)[0]["attachment"]
    assert a["status"] == "pending" and "meta is down" in a["error"]

    assert _db(service.retry_pending)["attachments_fetched"] >= 1
    assert _staff_view(client, hotels, conv.id)[0]["attachment"]["status"] == "stored"


def test_a_corrupted_download_is_not_kept(client, meta, hotels):
    sender, media_id = _guest(), f"media-{uuid.uuid4().hex[:8]}"
    meta.media[media_id] = (PHOTO, "image/jpeg", {"sha256": "0" * 64})
    _post(client, _attachment_message(hotels, sender, media_id))
    conv, _ = _thread(hotels["a"], sender)
    a = _staff_view(client, hotels, conv.id)[0]["attachment"]
    assert a["status"] == "pending" and "checksum" in a["error"] and a["url"] is None


def test_media_meta_no_longer_has_is_failed_not_retried(client, meta, hotels):
    sender = _guest()
    _post(client, _attachment_message(hotels, sender, "media-deleted"))
    conv, _ = _thread(hotels["a"], sender)
    a = _staff_view(client, hotels, conv.id)[0]["attachment"]
    assert a["status"] == "failed" and "Object does not exist" in a["error"]


def test_with_downloads_off_nothing_is_kept(client, meta, hotels, monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_media_download", False)
    sender, media_id = _guest(), f"media-{uuid.uuid4().hex[:8]}"
    meta.media[media_id] = (PHOTO, "image/jpeg")
    _post(client, _attachment_message(hotels, sender, media_id))
    conv, _ = _thread(hotels["a"], sender)
    assert _staff_view(client, hotels, conv.id)[0]["attachment"] is None
    assert meta.fetched == []


def test_a_reaction_is_stored_but_not_answered(client, meta, hotels):
    sender = _guest()
    payload = _message(hotels["pn_a"], sender, kind="reaction",
                       reaction={"message_id": "wamid.x", "emoji": "👍"})
    assert _post(client, payload).status_code == 200
    wamid = payload["entry"][0]["changes"][0]["value"]["messages"][0]["id"]
    row = _db(lambda db: _scalar(db, select(ChannelInbound).where(ChannelInbound.external_id == wamid)))
    assert row.status == "ignored"
    assert meta.sent == [] and _thread(hotels["a"], sender) == (None, [])


# --- failure: the guest is still heard -------------------------------------


def test_when_the_model_is_down_the_guest_is_handed_to_staff(client, meta, hotels, monkeypatch):
    """The provider fails and the extractive fallback is switched off, so
    the pipeline raises. The guest's message must still be recorded, the
    conversation put in front of staff, and the guest told so."""
    def down(*a, **k):
        raise model_router.ChatError("provider unavailable (test)")
    monkeypatch.setattr(model_router, "CHAT_PROVIDER", "groq")
    monkeypatch.setattr(model_router, "CHAT_FALLBACK", "off")
    monkeypatch.setattr(model_router, "CHAT_RETRIES", 0)
    monkeypatch.setitem(model_router._CHAT_PROVIDERS, "groq", down)

    sender = _guest()
    r = _post(client, _message(hotels["pn_a"], sender, text="What time is breakfast?"))
    assert r.status_code == 200

    conv, msgs = _thread(hotels["a"], sender)
    assert msgs[0].sender is Sender.guest and msgs[0].content == "What time is breakfast?"
    assert conv.status is ConversationStatus.escalated
    assert conv.escalation_trigger == "ai_unavailable"
    assert "provider unavailable" in conv.escalation_reason
    assert meta.sent[0]["text"] == ESCALATION_CONFIRMED[Language.en]
    assert msgs[1].delivery_status == "sent"


def test_a_stored_message_never_answered_is_answered_on_retry(client, meta, hotels):
    """As if the process died after the webhook stored the message."""
    sender = _guest()
    wamid = f"wamid.in.{uuid.uuid4().hex[:12]}"

    async def store(db):
        db.add(ChannelInbound(
            channel="whatsapp", external_id=wamid, hotel_id=hotels["a"],
            channel_account=hotels["pn_a"], sender_ref=sender, kind="text",
            text="What time is check-out?", sent_at=datetime.now(timezone.utc),
            status="received", attempts=0,
        ))
        await db.commit()
    _db(store)

    result = _db(service.retry_pending)
    assert result["inbound_processed"] >= 1
    conv, msgs = _thread(hotels["a"], sender)
    assert msgs[0].external_id == wamid and msgs[1].delivery_status == "sent"
    assert any(s["to"] == sender for s in meta.sent)


def test_a_reply_saved_but_never_sent_is_sent_on_retry(client, meta, hotels):
    """As if the process died between writing the AI's reply and sending
    it: the reply was committed as pending, so the retry finds it."""
    sender = _guest()
    meta.fail_with = [httpx.ConnectError("boom")] * (settings.whatsapp_send_retries + 1)
    _post(client, _message(hotels["pn_a"], sender, text="What time is check-out?"))
    _, msgs = _thread(hotels["a"], sender)
    assert msgs[1].delivery_status == "pending"

    async def as_if_never_tried(db):
        await db.execute(update(Message).where(Message.id == msgs[1].id).values(
            delivery_error=None, delivery_attempts=None,
            delivery_updated_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
        await db.commit()
    _db(as_if_never_tried)
    _db(service.retry_pending)
    _, msgs = _thread(hotels["a"], sender)
    assert msgs[1].delivery_status == "sent"


def test_whatsapp_down_leaves_the_reply_pending_then_retry_sends_it(client, meta, hotels):
    sender = _guest()
    meta.fail_with = [(503, {"error": {"code": 131000, "message": "Something went wrong"}})] * (
        settings.whatsapp_send_retries + 1
    )
    _post(client, _message(hotels["pn_a"], sender, text="What time is breakfast?"))
    conv, msgs = _thread(hotels["a"], sender)
    reply = msgs[1]
    assert reply.delivery_status == "pending"
    assert "131000" in reply.delivery_error
    assert reply.delivery_attempts == settings.whatsapp_send_retries + 1
    assert meta.sent == []

    # Meta is back. The retry leaves replies younger than a minute alone
    # (a request may be sending them), so age this one.
    async def age(db):
        await db.execute(update(Message).where(Message.id == reply.id).values(
            delivery_updated_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
        await db.commit()
    _db(age)
    _db(service.retry_pending)
    conv, msgs = _thread(hotels["a"], sender)
    assert msgs[1].delivery_status == "sent" and msgs[1].delivery_error is None
    assert len(meta.sent) == 1 and meta.sent[0]["to"] == sender


def test_a_refusal_from_meta_is_recorded_and_not_retried(client, meta, hotels):
    sender = _guest()
    meta.fail_with = [(400, {"error": {"code": 131026, "message": "Message undeliverable",
                                       "error_data": {"details": "not a WhatsApp user"}}})]
    _post(client, _message(hotels["pn_a"], sender, text="What time is breakfast?"))
    conv, msgs = _thread(hotels["a"], sender)
    assert msgs[1].delivery_status == "failed"
    assert "131026" in msgs[1].delivery_error and "not a WhatsApp user" in msgs[1].delivery_error
    _db(service.retry_pending)
    assert meta.sent == []


# --- delivery callbacks ------------------------------------------------------


def test_delivery_callbacks_move_a_message_forward_never_back(client, meta, hotels):
    sender = _guest()
    _post(client, _message(hotels["pn_a"], sender, text="What time is breakfast?"))
    wamid = meta.sent[0]["wamid"]

    for status in ("delivered", "read", "delivered"):   # the late 'delivered' is stale
        assert _post(client, _statuses(hotels["pn_a"], (wamid, status))).status_code == 200
    _, msgs = _thread(hotels["a"], sender)
    assert msgs[1].delivery_status == "read"

    _post(client, _statuses(hotels["pn_a"], (wamid, "failed"),
                            error={"code": 131047, "title": "Re-engagement message"}))
    _, msgs = _thread(hotels["a"], sender)
    assert msgs[1].delivery_status == "failed"
    assert "131047" in msgs[1].delivery_error


def test_a_callback_for_a_message_we_never_sent_is_ignored(client, meta, hotels):
    r = _post(client, _statuses(hotels["pn_a"], ("wamid.unknown", "delivered")))
    assert r.status_code == 200 and r.json()["statuses"] == 0


# --- staff on WhatsApp, and the 24-hour window -------------------------------


def _staff_reply(client, hotels, conversation_id, text):
    return client.post(
        f"/api/receptionist/staff/conversations/{conversation_id}/messages",
        json={"hotel_id": hotels["a"], "content": text},
        headers=_staff_of_user(hotels),
    )


def _staff_of_user(hotels):
    from app.core.security import issue_token
    token, _ = issue_token(user_id=hotels["user"], email="desk@guestfold.example",
                           role="admin", hotel_id=hotels["a"])
    return {"Authorization": f"Bearer {token}"}


def test_a_staff_reply_is_sent_on_whatsapp_and_the_ai_then_stays_quiet(client, meta, hotels):
    sender = _guest()
    _post(client, _message(hotels["pn_a"], sender, text="Can I get a late checkout?"))
    conv, _ = _thread(hotels["a"], sender)

    r = _staff_reply(client, hotels, conv.id, "Yes, until 1 PM. - Asha")
    assert r.status_code == 201
    staff_msg = r.json()["messages"][-1]
    assert staff_msg["sender"] == "staff" and staff_msg["delivery_status"] == "sent"
    assert (meta.sent[-1]["to"], meta.sent[-1]["text"]) == (sender, "Yes, until 1 PM. - Asha")

    before = len(meta.sent)
    _post(client, _message(hotels["pn_a"], sender, text="Thank you!"))
    assert len(meta.sent) == before, "taken over: the AI must not answer"


def test_outside_the_24_hour_window_nothing_is_sent_and_staff_see_why(client, meta, hotels):
    sender = _guest()
    _post(client, _message(hotels["pn_a"], sender, text="Do you have a room for tonight?"))
    conv, _ = _thread(hotels["a"], sender)

    async def a_day_ago(db):
        await db.execute(update(Conversation).where(Conversation.id == conv.id).values(
            last_inbound_at=datetime.now(timezone.utc) - timedelta(hours=25)))
        await db.commit()
    _db(a_day_ago)

    before = len(meta.sent)
    r = _staff_reply(client, hotels, conv.id, "Sorry for the slow reply - yes we do.")
    assert r.status_code == 201
    staff_msg = r.json()["messages"][-1]
    assert staff_msg["delivery_status"] == "failed"
    assert "24-hour window" in staff_msg["delivery_error"]
    assert len(meta.sent) == before, "no call Meta would refuse"

    # The guest's next message reopens the window.
    _post(client, _message(hotels["pn_a"], sender, text="Hello?"))
    r = _staff_reply(client, hotels, conv.id, "Yes, we have a room tonight.")
    assert r.json()["messages"][-1]["delivery_status"] == "sent"


# --- outside the window: ask the guest to write back (the reopen template) ---


TEMPLATE = "guestfold_reply_waiting"


@pytest.fixture
def template(meta, monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_reopen_template", TEMPLATE)
    monkeypatch.setattr(settings, "whatsapp_reopen_template_languages",
                        {"en": "en", "ne_devanagari": "ne"})
    return meta


def _a_day_later(conversation_id):
    """Move the guest's last message 25 hours back: the window is closed."""
    async def work(db):
        await db.execute(update(Conversation).where(Conversation.id == conversation_id).values(
            last_inbound_at=datetime.now(timezone.utc) - timedelta(hours=25)))
        await db.commit()
    _db(work)


def _tap(account, sender, template_wamid, payload=whatsapp.REOPEN_PAYLOAD):
    return _message(account, sender, kind="button",
                    button={"text": "Show reply", "payload": payload},
                    context={"from": "9779800000000", "id": template_wamid})


def _late_thread(client, meta, hotels, text="Do you have a room for tonight?"):
    sender = _guest()
    _post(client, _message(hotels["pn_a"], sender, text=text))
    conv, _ = _thread(hotels["a"], sender)
    _a_day_later(conv.id)
    return sender, conv


def test_a_late_staff_reply_is_held_and_the_guest_asked_once(client, template, hotels):
    meta = template
    sender, conv = _late_thread(client, meta, hotels)
    before = len(meta.sent)

    first = _staff_reply(client, hotels, conv.id, "Sorry for the slow reply - yes we do.")
    msg = first.json()["messages"][-1]
    assert msg["delivery_status"] == "held"
    assert "write back" in msg["delivery_error"]

    [ask] = meta.sent[before:]
    assert ask["to"] == sender and ask["text"] is None
    t = ask["template"]
    assert t["name"] == TEMPLATE and t["language"] == {"code": "en"}
    body, button = t["components"]
    assert body["parameters"] == [{"type": "text", "text": _hotel_name(hotels["a"])}]
    assert button["sub_type"] == "quick_reply"
    assert button["parameters"] == [{"type": "payload", "payload": whatsapp.REOPEN_PAYLOAD}]

    second = _staff_reply(client, hotels, conv.id, "It is 3,500 a night.")
    assert second.json()["messages"][-1]["delivery_status"] == "held"
    assert len(meta.sent) == before + 1, "one request, however many replies wait"


def test_a_tap_on_the_button_sends_what_was_held_and_nothing_else(client, template, hotels):
    meta = template
    sender, conv = _late_thread(client, meta, hotels)
    _staff_reply(client, hotels, conv.id, "Sorry for the slow reply - yes we do.")
    ask = meta.sent[-1]
    _staff_reply(client, hotels, conv.id, "It is 3,500 a night.")
    # Back to the assistant, so a reply to the tap would be its doing.
    client.post(f"/api/receptionist/staff/conversations/{conv.id}/hand-back",
                json={"hotel_id": hotels["a"]}, headers=_staff_of_user(hotels))
    before = len(meta.sent)

    assert _post(client, _tap(hotels["pn_a"], sender, ask["wamid"])).status_code == 200

    assert [m["text"] for m in meta.sent[before:]] == [
        "Sorry for the slow reply - yes we do.", "It is 3,500 a night."]
    conv_after, msgs = _thread(hotels["a"], sender)
    assert conv_after.id == conv.id
    assert msgs[-1].sender is Sender.guest and msgs[-1].content == "Show reply"
    assert [m.delivery_status for m in msgs if m.sender is Sender.staff] == ["sent", "sent"]
    assert conv_after.status is not ConversationStatus.escalated


def test_any_message_from_the_guest_releases_what_was_held(client, template, hotels):
    """They may type instead of tapping. And staff may have resolved the
    conversation after replying: the guest's message then starts a new
    one, and the reply held in the old one must still go."""
    meta = template
    sender, conv = _late_thread(client, meta, hotels)
    _staff_reply(client, hotels, conv.id, "Yes, a double room is free tonight.")
    client.patch(f"/api/receptionist/staff/conversations/{conv.id}",
                 json={"hotel_id": hotels["a"], "status": "resolved",
                       "resolution": "answered"},
                 headers=_staff_of_user(hotels))
    before = len(meta.sent)

    _post(client, _message(hotels["pn_a"], sender, text="hello?"))

    texts = [m["text"] for m in meta.sent[before:]]
    assert texts[0] == "Yes, a double room is free tonight.", texts
    _, old = _thread_by_id(conv.id)
    assert old[-1].delivery_status == "sent"


def test_a_tap_on_a_resolved_conversation_does_not_open_a_new_enquiry(client, template, hotels):
    meta = template
    sender, conv = _late_thread(client, meta, hotels)
    _staff_reply(client, hotels, conv.id, "Yes - see you tonight.")
    ask = meta.sent[-1]
    client.patch(f"/api/receptionist/staff/conversations/{conv.id}",
                 json={"hotel_id": hotels["a"], "status": "resolved",
                       "resolution": "booked"},
                 headers=_staff_of_user(hotels))

    _post(client, _tap(hotels["pn_a"], sender, ask["wamid"]))

    latest, msgs = _thread(hotels["a"], sender)
    assert latest.id == conv.id, "no new conversation in the queue"
    assert latest.status is ConversationStatus.resolved
    assert msgs[-1].content == "Show reply"
    assert meta.sent[-1]["text"] == "Yes - see you tonight."


def test_the_request_is_in_the_guests_language_where_meta_has_one(client, template, hotels):
    meta = template
    sender, conv = _late_thread(client, meta, hotels, text="आज राति कोठा खाली छ?")
    _staff_reply(client, hotels, conv.id, "छ।")
    assert meta.sent[-1]["template"]["language"] == {"code": "ne"}

    sender, conv = _late_thread(client, meta, hotels, text="aaja rati kotha khali cha?")
    _staff_reply(client, hotels, conv.id, "Cha.")
    assert meta.sent[-1]["template"]["language"] == {"code": "en"}, "not listed: English"


def test_a_template_meta_refuses_fails_with_both_reasons(client, template, hotels):
    meta = template
    sender, conv = _late_thread(client, meta, hotels)
    meta.fail_with = [(404, {"error": {"code": 132001, "message":
                                       "Template name does not exist in the translation"}})]
    r = _staff_reply(client, hotels, conv.id, "Sorry for the slow reply.")
    msg = r.json()["messages"][-1]
    assert msg["delivery_status"] == "failed"
    assert "24-hour window" in msg["delivery_error"] and "132001" in msg["delivery_error"]


def test_when_the_request_cannot_be_delivered_staff_see_it_and_can_ask_again(
    client, template, hotels
):
    meta = template
    sender, conv = _late_thread(client, meta, hotels)
    _staff_reply(client, hotels, conv.id, "Sorry for the slow reply.")
    ask = meta.sent[-1]

    _post(client, _statuses(hotels["pn_a"], (ask["wamid"], "failed"), error={
        "code": 131026, "title": "Message undeliverable"}))
    _, msgs = _thread_by_id(conv.id)
    assert msgs[-1].delivery_status == "failed"
    assert "131026" in msgs[-1].delivery_error

    before = len(meta.sent)
    r = _staff_reply(client, hotels, conv.id, "Trying again.")
    assert r.json()["messages"][-1]["delivery_status"] == "held"
    assert meta.sent[before]["template"]["name"] == TEMPLATE, "asked again"


def test_another_buttons_tap_is_an_ordinary_message():
    payload = _tap("pn", "977", "wamid.x", payload="something-else")
    [row], _ = whatsapp.parse(payload)
    assert row["kind"] == "text" and row["text"] == "Show reply"
    [row], _ = whatsapp.parse(_tap("pn", "977", "wamid.x"))
    assert row["kind"] == "reopen" and row["reply_to"] == "wamid.x"


def _hotel_name(hotel_id):
    return _db(lambda db: _scalar(db, select(Hotel.name).where(Hotel.id == hotel_id)))


def _thread_by_id(conversation_id):
    async def work(db):
        conv = await db.get(Conversation, conversation_id)
        msgs = (await db.execute(
            select(Message).where(Message.conversation_id == conversation_id)
            .order_by(Message.id))).scalars().all()
        return conv, list(msgs)
    return _db(work)


def test_the_guest_never_sees_delivery_details(client, meta, hotels):
    """Delivery status and errors are for staff; the web transcript a guest
    reads never carries them (and WhatsApp guests have no transcript)."""
    from app.modules.receptionist import schemas
    out = schemas.MessageOut(id=1, sender=Sender.ai, content="x", language_detected="en",
                             created_at=datetime.now(timezone.utc),
                             delivery_status="failed", delivery_error="secret")
    assert out.delivery_error == "secret"  # the field exists for staff ...
    r = client.post("/api/receptionist/chat",
                    json={"hotel_id": hotels["a"], "message": "What time is breakfast?"})
    assert r.status_code == 200
    token = r.json()["conversation_token"]
    t = client.get(f"/api/receptionist/conversations/{r.json()['conversation_id']}",
                   params={"hotel_id": hotels["a"]},
                   headers={"X-Conversation-Token": token}).json()
    assert all(m["delivery_status"] is None and m["delivery_error"] is None
               for m in t["messages"])  # ... and never reaches a guest


def test_the_web_chat_cannot_open_a_whatsapp_conversation(client, hotels):
    r = client.post("/api/receptionist/chat", json={
        "hotel_id": hotels["a"], "message": "hi", "channel": "whatsapp"})
    assert r.status_code == 422


# --- an unfinished booking still reaches staff ------------------------------


def test_a_guest_who_gives_dates_then_goes_quiet_reaches_staff(client, meta, hotels):
    """Dates, no guest count, no reply to the follow-up. Before Batch 3
    nothing was saved. Now staff can find the enquiry - with the guest's
    WhatsApp number on its conversation - without the dashboard table,
    which expects complete rows, changing."""
    import csv
    import io

    sender = _guest()
    year = datetime.now(timezone.utc).year + 1
    _post(client, _message(hotels["pn_a"], sender,
                           text=f"I'd like to book a room from 20 January {year} "
                                f"to 22 January {year}"))
    assert "guests" in meta.sent[0]["text"].lower(), "it still asks for the count"
    conv, _ = _thread(hotels["a"], sender)
    staff = _staff_of_user(hotels)
    base = "/api/receptionist/staff/booking-inquiries"
    params = {"hotel_id": hotels["a"]}

    listed = client.get(base, params=params, headers=staff).json()
    assert conv.id not in [q["conversation_id"] for q in listed], "table unchanged"

    listed = client.get(base, params={**params, "include_partial": "true"},
                        headers=staff).json()
    [q] = [q for q in listed if q["conversation_id"] == conv.id]
    assert q["complete"] is False and q["missing"] == ["guest_count"]
    assert q["check_in_date"] == f"{year}-01-20" and q["guest_count"] is None

    sheet = client.get(f"{base}.csv", params=params, headers=staff)
    rows = list(csv.DictReader(io.StringIO(sheet.content.decode("utf-8-sig"))))
    [row] = [r for r in rows if r["conversation_id"] == str(conv.id)]
    assert row["missing"] == "number of guests" and row["check_in"] == f"{year}-01-20"

    metrics = client.get("/api/receptionist/staff/metrics", params=params,
                         headers=staff).json()
    assert metrics["inquiries_partial"] >= 1
    assert conv.external_ref == sender, "staff can call the guest back"
