"""
The public chat is metered, and the meter cannot be turned against a guest.

Over real HTTP against real Redis. Limits are shrunk per test so each one
trips in a handful of requests; conftest gives every test its own Redis key
namespace, so nothing here leaks into another test's counts.
"""
from __future__ import annotations

from app.core.ratelimit import TOO_FAST
from conversa.core.config import settings
from conversa.dialog.access import TOKEN_HEADER

from tests.llm_eval.test_tenant_isolation import (  # noqa: F401
    _configured,
    client,
    tenants,
)

CHAT = "/api/receptionist/chat"


def _start(client, hotel_id: int):
    return client.post(CHAT, json={"hotel_id": hotel_id, "message": "hello"})


def _continue(client, hotel_id: int, chat: dict, token: str | None = None):
    return client.post(
        CHAT,
        json={"hotel_id": hotel_id, "message": "thanks",
              "conversation_id": chat["conversation_id"]},
        headers={TOKEN_HEADER: token if token is not None
                 else chat["conversation_token"]},
    )


def test_one_visitor_is_limited_per_minute(client, tenants, monkeypatch):
    monkeypatch.setattr(settings, "chat_per_ip_per_minute", 3)
    a = tenants["a"]
    assert [_start(client, a).status_code for _ in range(3)] == [200, 200, 200]

    blocked = _start(client, a)
    assert blocked.status_code == 429
    assert blocked.json()["detail"] == TOO_FAST, "the widget shows this to the guest"
    assert 1 <= int(blocked.headers["Retry-After"]) <= 60


def test_one_conversation_is_limited_per_minute(client, tenants, monkeypatch):
    monkeypatch.setattr(settings, "chat_per_conversation_per_minute", 2)
    a = tenants["a"]
    chat = _start(client, a).json()
    assert _continue(client, a, chat).status_code == 200
    assert _continue(client, a, chat).status_code == 200
    assert _continue(client, a, chat).status_code == 429

    # A different conversation from the same visitor is unaffected.
    other = _start(client, a).json()
    assert _continue(client, a, other).status_code == 200


def test_bad_tokens_do_not_use_up_a_guests_allowance(client, tenants, monkeypatch):
    """Naming someone's conversation id must not let you throttle them."""
    monkeypatch.setattr(settings, "chat_per_conversation_per_minute", 1)
    a = tenants["a"]
    chat = _start(client, a).json()
    for _ in range(3):
        assert _continue(client, a, chat, token="guessed").status_code == 404
    assert _continue(client, a, chat).status_code == 200


def test_one_hotel_has_a_ceiling_the_other_does_not_share(
    client, tenants, monkeypatch
):
    monkeypatch.setattr(settings, "chat_per_hotel_per_hour", 2)
    a, b = tenants["a"], tenants["b"]
    assert _start(client, a).status_code == 200
    assert _start(client, a).status_code == 200
    assert _start(client, a).status_code == 429
    assert _start(client, b).status_code == 200


def test_asking_for_a_person_is_limited(client, tenants, monkeypatch):
    monkeypatch.setattr(settings, "human_requests_per_ip_per_10min", 2)
    a = tenants["a"]
    codes = []
    for _ in range(3):
        chat = _start(client, a).json()
        codes.append(
            client.post(
                f"/api/receptionist/conversations/{chat['conversation_id']}"
                "/request-human",
                json={"hotel_id": a},
                headers={TOKEN_HEADER: chat["conversation_token"]},
            ).status_code
        )
    assert codes == [200, 200, 429]


def test_a_redis_outage_does_not_lock_guests_out(client, tenants, monkeypatch):
    """Fails open: the limiter protects a cost, not a secret."""
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(settings, "chat_per_ip_per_minute", 1)
    a = tenants["a"]
    assert [_start(client, a).status_code for _ in range(3)] == [200, 200, 200]


def test_the_switch_turns_it_off(client, tenants, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    monkeypatch.setattr(settings, "chat_per_ip_per_minute", 1)
    a = tenants["a"]
    assert [_start(client, a).status_code for _ in range(3)] == [200, 200, 200]


def test_staff_routes_are_not_metered(client, tenants, monkeypatch):
    """The dashboard polls every 5 seconds; it must never meet a 429."""
    from tests.llm_eval.test_tenant_isolation import _staff_of

    monkeypatch.setattr(settings, "chat_per_ip_per_minute", 1)
    a = tenants["a"]
    for _ in range(5):
        res = client.get(
            f"/api/receptionist/staff/conversations?hotel_id={a}",
            headers=_staff_of(a),
        )
        assert res.status_code == 200
