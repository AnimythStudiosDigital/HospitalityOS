"""
The WhatsApp transport on its own: reading Meta's payloads, checking
signatures, splitting long replies. No network, no database.
"""
from __future__ import annotations

import hashlib
import hmac

import pytest

from app.modules.receptionist.channels import whatsapp
from conversa.channels.base import DeliveryStatus
from conversa.core.config import settings


def _value(**value):
    return {"entry": [{"changes": [{"value": {
        "metadata": {"phone_number_id": "pn-1"},
        "contacts": [{"wa_id": "977980", "profile": {"name": "Maya"}}], **value,
    }}]}]}


def _msg(kind, **body):
    return {"from": "977980", "id": f"wamid.{kind}", "timestamp": "1765260000",
            "type": kind, **body}


def test_text_buttons_and_list_replies_are_read_as_text():
    messages, _ = whatsapp.parse(_value(messages=[
        _msg("text", text={"body": "  What time is breakfast? "}),
        _msg("button", button={"text": "Yes please"}),
        _msg("interactive", interactive={"type": "list_reply",
                                         "list_reply": {"id": "1", "title": "Lake View"}}),
    ]))
    assert [(m["kind"], m["text"]) for m in messages] == [
        ("text", "What time is breakfast?"), ("text", "Yes please"), ("text", "Lake View"),
    ]
    first = messages[0]
    assert first["channel_account"] == "pn-1" and first["sender_ref"] == "977980"
    assert first["profile_name"] == "Maya" and first["sent_at"].year == 2025


def test_media_location_and_unknown_types_are_kept_as_unsupported():
    messages, _ = whatsapp.parse(_value(messages=[
        _msg("image", image={"id": "m1", "caption": "this one?"}),
        _msg("audio", audio={"id": "m2"}),
        _msg("location", location={"latitude": 28.2, "longitude": 83.9}),
        _msg("unknown", errors=[{"code": 131051}]),
    ]))
    assert [(m["kind"], m["original_type"], m["text"]) for m in messages] == [
        ("unsupported", "image", "this one?"),
        ("unsupported", "audio", ""),
        ("unsupported", "location", ""),
        ("unsupported", "unknown", ""),
    ]


def test_a_malformed_message_is_skipped_without_losing_its_neighbours():
    messages, _ = whatsapp.parse(_value(messages=[
        {"type": "text", "text": {"body": "no id or sender"}},
        _msg("text", text={"body": "fine"}),
    ]))
    assert [m["text"] for m in messages] == ["fine"]


def test_delivery_statuses_are_read_with_their_errors():
    _, updates = whatsapp.parse(_value(statuses=[
        {"id": "wamid.a", "status": "read", "timestamp": "1765260000"},
        {"id": "wamid.b", "status": "failed", "timestamp": "1765260000",
         "errors": [{"code": 131047, "title": "Re-engagement message",
                     "error_data": {"details": "more than 24 hours"}}]},
        {"id": "wamid.c", "status": "deleted"},          # not one we track
    ]))
    assert [(u.external_id, u.status) for u in updates] == [
        ("wamid.a", DeliveryStatus.read), ("wamid.b", DeliveryStatus.failed),
    ]
    assert updates[1].error == "WhatsApp 131047: Re-engagement message - more than 24 hours"


def test_signature_is_checked_over_the_raw_bytes(monkeypatch):
    monkeypatch.setattr(settings, "whatsapp_app_secret", "s3cret")
    body = b'{"entry": []}'
    good = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert whatsapp.signature_valid(body, good)
    assert not whatsapp.signature_valid(body + b" ", good)
    assert not whatsapp.signature_valid(body, good.replace("sha256=", "sha1="))
    assert not whatsapp.signature_valid(body, None)
    monkeypatch.setattr(settings, "whatsapp_app_secret", "")
    assert not whatsapp.signature_valid(body, good), "no secret configured: nothing is valid"


@pytest.mark.parametrize("length", [10, 4096, 4097, 9000])
def test_long_replies_are_split_never_cut(length):
    text = ("A sentence about the hotel. " * 400)[:length]
    parts = whatsapp._parts(text)
    assert all(len(p) <= whatsapp.MAX_BODY for p in parts)
    assert "".join(parts).replace(" ", "") == text.replace(" ", "").strip()
