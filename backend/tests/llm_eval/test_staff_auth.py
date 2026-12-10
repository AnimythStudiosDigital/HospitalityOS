"""
The staff gate, exercised over HTTP.

These matter more than most tests here: behind this gate sit complete guest
conversation transcripts. A gate that fails open is worse than no gate,
because it looks like protection.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conversa.core.config import settings
from conversa.core.db import get_db
from app.main import app

GATED = [
    ("GET", "/api/receptionist/staff/metrics?hotel_id=1", None),
    ("GET", "/api/receptionist/staff/conversations?hotel_id=1", None),
    ("GET", "/api/receptionist/staff/booking-inquiries?hotel_id=1", None),
    ("PATCH", "/api/receptionist/staff/conversations/1",
     {"hotel_id": 1, "status": "resolved"}),
    ("POST", "/api/receptionist/staff/conversations/1/messages",
     {"hotel_id": 1, "content": "hello"}),
    ("PATCH", "/api/receptionist/staff/booking-inquiries/1",
     {"hotel_id": 1, "status": "contacted"}),
]


@pytest.fixture
def client():
    """TestClient with its own database session per request.

    It cannot share the `db` fixture's session: TestClient drives the app on
    its own event loop, and an asyncpg connection created on pytest-asyncio's
    loop blows up when awaited from another one. So these tests assert gate
    behaviour and never depend on fixture rows.
    """
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from conversa.core.config import settings as app_settings

    async def _override():
        engine = create_async_engine(app_settings.database_url)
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


JWT_SECRET = "test-jwt-secret-for-the-staff-auth-suite"


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret", JWT_SECRET)
    monkeypatch.setattr(settings, "jwt_expire_minutes", 60)


def _staff_token(hotel_id: int = 987654) -> str:
    from app.core.security import issue_token

    token, _ = issue_token(
        user_id=1, email="staff@auth-fixture.com", role="admin", hotel_id=hotel_id
    )
    return token


def _call(client, method, path, body, headers=None):
    return client.request(method, path, json=body, headers=headers or {})


@pytest.mark.parametrize("method,path,body", GATED)
def test_no_credential_is_rejected(client, configured, method, path, body):
    assert _call(client, method, path, body).status_code == 401


@pytest.mark.parametrize("method,path,body", GATED)
def test_a_forged_token_is_rejected(client, configured, method, path, body):
    res = _call(client, method, path, body,
                {"Authorization": "Bearer not.a.real-token"})
    assert res.status_code == 401


@pytest.mark.parametrize("method,path,body", GATED)
def test_the_old_shared_token_header_opens_nothing(
    client, configured, method, path, body
):
    """X-Staff-Token was a cross-tenant shared secret. It is gone: sending
    one is the same as sending nothing."""
    res = _call(client, method, path, body, {"X-Staff-Token": "anything"})
    assert res.status_code == 401


@pytest.mark.parametrize("method,path,body", GATED)
def test_unconfigured_server_disables_the_api(
    client, monkeypatch, method, path, body
):
    """No JWT_SECRET must disable the endpoints, never open them."""
    monkeypatch.setattr(settings, "jwt_secret", "")
    res = _call(client, method, path, body, {"X-Staff-Token": "anything"})
    assert res.status_code == 503, "an unconfigured gate must fail closed"


def test_a_valid_session_is_accepted(client, configured):
    # Metrics over a hotel with no rows is zeros, which is enough to prove
    # the request passed the gate and reached the handler.
    res = client.get(
        "/api/receptionist/staff/metrics?hotel_id=987654",
        headers={"Authorization": f"Bearer {_staff_token()}"},
    )
    assert res.status_code == 200
    assert set(res.json()) == {
        "conversations_total",
        "escalated",
        "resolved",
        "inquiries_new",
        "inquiries_partial",
        "needs_you",
        "waiting_on_guest",
        "done",
        "overdue",
    }


def test_the_session_cookie_alone_is_accepted(client, configured):
    """The browser sends the httpOnly cookie and no header at all."""
    from app.core.auth import COOKIE_NAME

    client.cookies.set(COOKIE_NAME, _staff_token())
    res = client.get("/api/receptionist/staff/metrics?hotel_id=987654")
    assert res.status_code == 200


def test_guest_chat_is_not_gated(client, configured):
    """The gate must not lock guests out of the widget."""
    res = client.post(
        "/api/receptionist/chat",
        json={"hotel_id": 999999, "message": "hello"},
    )
    # 404 for the unknown hotel - reached the handler, was not rejected at
    # the gate.
    assert res.status_code == 404
