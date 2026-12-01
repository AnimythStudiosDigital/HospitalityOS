"""
audit_logs: who opened which guest transcript, and who exported enquiries.

Over HTTP with real staff tokens: the record has to name the person whose
session made the request, survive the page's 5-second polling without
flooding, and stay inside the hotel.
"""
from __future__ import annotations

import pytest

from app.core.security import issue_token
from app.platform import audit

from tests.llm_eval.test_tenant_isolation import (  # noqa: F401
    _configured,
    client,
    tenants,
)


_USERS: dict[tuple[str, int], int] = {}


@pytest.fixture(autouse=True)
def staff_rows(tenants):
    """Real users, so actor_id is a real foreign key. Removed with their
    hotel by the tenants fixture (users.hotel_id cascades)."""
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.platform.users import User, UserRole
    from conversa.core.config import settings

    people = [("maya@audit-fixture.com", tenants["a"]), ("ram@audit-fixture.com", tenants["a"]),
              ("x@audit-fixture.com", tenants["a"]), ("intruder@audit-fixture.com", tenants["b"]),
              ("other@audit-fixture.com", tenants["b"])]

    async def _create():
        engine = create_async_engine(settings.database_url)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as db:
            rows = [User(email=e, hashed_password="!unusable", hotel_id=h, role=UserRole.admin)
                    for e, h in people]
            db.add_all(rows)
            await db.commit()
            _USERS.clear()
            _USERS.update({(r.email, r.hotel_id): r.id for r in rows})
        await engine.dispose()

    asyncio.run(_create())


def _as(email: str, hotel_id: int) -> dict[str, str]:
    token, _ = issue_token(
        user_id=_USERS[(email, hotel_id)], email=email, role="admin", hotel_id=hotel_id
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def conversation(client, tenants):
    return client.post(
        "/api/receptionist/chat", json={"hotel_id": tenants["a"], "message": "hello"}
    ).json()["conversation_id"]


def _log(client, hotel_id, headers, **params):
    query = "&".join(f"{k}={v}" for k, v in params.items())
    res = client.get(f"/api/receptionist/staff/audit?hotel_id={hotel_id}&{query}", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def test_opening_a_transcript_records_who(client, tenants, conversation):
    a = tenants["a"]
    maya = _as("maya@audit-fixture.com", a)
    client.get(f"/api/receptionist/staff/conversations/{conversation}?hotel_id={a}", headers=maya)

    rows = _log(client, a, maya, conversation_id=conversation)
    assert [(r["actor_email"], r["action"], r["target_id"]) for r in rows] == [
        ("maya@audit-fixture.com", "transcript.view", conversation)
    ]


def test_polling_does_not_flood_the_log(client, tenants, conversation):
    """The transcript page polls every 5 seconds."""
    a = tenants["a"]
    maya = _as("maya@audit-fixture.com", a)
    for _ in range(5):
        client.get(f"/api/receptionist/staff/conversations/{conversation}?hotel_id={a}", headers=maya)
    assert len(_log(client, a, maya, conversation_id=conversation)) == 1


def test_each_person_is_recorded(client, tenants, conversation):
    a = tenants["a"]
    for email in ("maya@audit-fixture.com", "ram@audit-fixture.com"):
        client.get(f"/api/receptionist/staff/conversations/{conversation}?hotel_id={a}",
                   headers=_as(email, a))
    emails = {r["actor_email"] for r in _log(client, a, _as("x@audit-fixture.com", a),
                                             conversation_id=conversation)}
    assert emails == {"maya@audit-fixture.com", "ram@audit-fixture.com"}


def test_every_export_is_recorded(client, tenants):
    a = tenants["a"]
    maya = _as("maya@audit-fixture.com", a)
    for _ in range(2):
        assert client.get(f"/api/receptionist/staff/booking-inquiries.csv?hotel_id={a}",
                          headers=maya).status_code == 200
    exports = [r for r in _log(client, a, maya) if r["action"] == "inquiries.export"]
    assert len(exports) == 2, "exports are deliberate acts and are never deduped"


def test_a_refused_read_is_not_recorded_as_a_view(client, tenants, conversation):
    """Staff of B asking for A's transcript get a 404 - nothing was opened."""
    a, b = tenants["a"], tenants["b"]
    res = client.get(f"/api/receptionist/staff/conversations/{conversation}?hotel_id={b}",
                     headers=_as("intruder@audit-fixture.com", b))
    assert res.status_code == 404
    assert _log(client, a, _as("maya@audit-fixture.com", a), conversation_id=conversation) == []


def test_the_log_is_tenant_scoped(client, tenants):
    res = client.get(f"/api/receptionist/staff/audit?hotel_id={tenants['a']}",
                     headers=_as("other@audit-fixture.com", tenants["b"]))
    assert res.status_code == 404


def test_dedupe_window_is_what_the_docs_say():
    assert audit.DEDUPE_MINUTES == 15


def test_a_token_that_outlived_its_account_still_reads_and_is_recorded(
    client, tenants, conversation
):
    """A JWT stays valid until it expires even if the account is deleted.
    Reading must not 500 on the actor_id foreign key; the email still
    attributes the read."""
    a = tenants["a"]
    token, _ = issue_token(user_id=987654321, email="gone@audit-fixture.com",
                           role="admin", hotel_id=a)
    res = client.get(f"/api/receptionist/staff/conversations/{conversation}?hotel_id={a}",
                     headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    rows = _log(client, a, _as("maya@audit-fixture.com", a), conversation_id=conversation)
    assert [r["actor_email"] for r in rows] == ["gone@audit-fixture.com"]
