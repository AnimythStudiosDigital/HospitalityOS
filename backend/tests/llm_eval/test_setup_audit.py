"""
Who changed a rate or a policy, and from what (security batch, 10 Dec).

Over real HTTP against real Postgres, through the setup page's own save
(PUT /api/platform/hotels/{id}, which the page autosaves every few
seconds):

  * a changed rate records room_type.update with the rate before and after
  * an unchanged autosave records nothing
  * repeated autosaves of one edit fold into one record whose "before" is
    where the editor started, and an edit undone removes the record
  * created and deleted policies are recorded, with their wording
  * staff of the hotel can read it at /api/receptionist/staff/audit
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.core.security import issue_token
from app.main import app
from app.platform import audit
from app.platform.models import Hotel
from conversa.core.config import settings
from conversa.core.db import get_db

JWT_SECRET = "test-jwt-secret-for-the-setup-audit-suite"


def _run(coro_fn):
    async def wrapped():
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        engine = create_async_engine(settings.database_url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                return await coro_fn(db)
        finally:
            await engine.dispose()
    return asyncio.run(wrapped())


@pytest.fixture
def client(monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    monkeypatch.setattr(settings, "jwt_secret", JWT_SECRET)
    monkeypatch.setattr(settings, "jwt_expire_minutes", 60)

    async def _override():
        engine = create_async_engine(settings.database_url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as s:
                yield s
        finally:
            await engine.dispose()

    app.dependency_overrides[get_db] = _override
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def hotel_id():
    async def setup(db):
        h = Hotel(name=f"Audit {uuid.uuid4().hex[:8]}", city="Pokhara")
        db.add(h)
        await db.commit()
        return h.id
    hid = _run(setup)
    yield hid

    async def teardown(db):
        await db.execute(delete(audit.AuditLog).where(audit.AuditLog.hotel_id == hid))
        await db.execute(delete(Hotel).where(Hotel.id == hid))
        await db.commit()
    _run(teardown)


def _staff(hotel_id: int, email: str = "owner@audit-fixture.com") -> dict:
    token, _ = issue_token(user_id=987654, email=email, role="admin", hotel_id=hotel_id)
    return {"Authorization": f"Bearer {token}"}


def _changes(hotel_id: int) -> list[audit.AuditLog]:
    async def q(db):
        rows = await db.execute(
            select(audit.AuditLog)
            .where(audit.AuditLog.hotel_id == hotel_id, audit.AuditLog.detail.is_not(None))
            .order_by(audit.AuditLog.id)
        )
        return list(rows.scalars())
    return _run(q)


def _save(client, hotel_id, body, headers):
    res = client.put(f"/api/platform/hotels/{hotel_id}", json=body, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def _body(name, rooms=(), policies=()):
    return {"name": name, "city": "Pokhara", "room_types": list(rooms), "policies": list(policies)}


def test_a_rate_change_is_recorded_with_before_and_after(client, hotel_id):
    who = _staff(hotel_id)
    name = client.get(f"/api/platform/hotels/{hotel_id}", headers=who).json()["name"]
    saved = _save(client, hotel_id, _body(name, rooms=[
        {"name": "Lake View Deluxe", "base_rate": "6500", "max_occupancy": 2}]), who)
    room = saved["room_types"][0]
    created = [r for r in _changes(hotel_id) if r.action == "room_type.create"]
    assert len(created) == 1
    assert created[0].detail["changes"]["base_rate"] == [None, "6500.00"]
    assert created[0].actor_email == "owner@audit-fixture.com"
    assert created[0].ip  # FastAPI still injects the request over HTTP

    _save(client, hotel_id, _body(name, rooms=[{**room, "base_rate": "7200"}]), who)
    updated = [r for r in _changes(hotel_id) if r.action == "room_type.update"]
    assert len(updated) == 1
    assert updated[0].target_id == room["id"]
    assert updated[0].detail == {
        "label": "Lake View Deluxe", "changes": {"base_rate": ["6500.00", "7200.00"]},
    }


def test_an_unchanged_autosave_records_nothing(client, hotel_id):
    who = _staff(hotel_id)
    name = client.get(f"/api/platform/hotels/{hotel_id}", headers=who).json()["name"]
    saved = _save(client, hotel_id, _body(name, rooms=[
        {"name": "Garden Twin", "base_rate": "4000", "max_occupancy": 2}]), who)
    before = len(_changes(hotel_id))
    for _ in range(3):
        _save(client, hotel_id, _body(name, rooms=saved["room_types"]), who)
    assert len(_changes(hotel_id)) == before


def test_autosaves_of_one_edit_fold_into_one_record(client, hotel_id):
    who = _staff(hotel_id)
    name = client.get(f"/api/platform/hotels/{hotel_id}", headers=who).json()["name"]
    saved = _save(client, hotel_id, _body(name, policies=[
        {"category": "cancellation", "content_text": "Free cancellation up to 48 hours."}]), who)
    policy = saved["policies"][0]
    for text in ("Free cancellation up to 24", "Free cancellation up to 24 hours.",
                 "Free cancellation up to 24 hours before arrival."):
        _save(client, hotel_id, _body(name, policies=[{**policy, "content_text": text}]), who)
    updates = [r for r in _changes(hotel_id) if r.action == "policy.update"]
    assert len(updates) == 1
    assert updates[0].detail["changes"]["content_text"] == [
        "Free cancellation up to 48 hours.",
        "Free cancellation up to 24 hours before arrival.",
    ]

    # Typed back to where it started: nothing changed, so nothing to show.
    _save(client, hotel_id, _body(name, policies=[policy]), who)
    assert not [r for r in _changes(hotel_id) if r.action == "policy.update"]


def test_someone_else_editing_gets_their_own_record(client, hotel_id):
    owner, manager = _staff(hotel_id), _staff(hotel_id, "manager@audit-fixture.com")
    name = client.get(f"/api/platform/hotels/{hotel_id}", headers=owner).json()["name"]
    room = _save(client, hotel_id, _body(name, rooms=[
        {"name": "Suite", "base_rate": "9000", "max_occupancy": 3}]), owner)["room_types"][0]
    _save(client, hotel_id, _body(name, rooms=[{**room, "base_rate": "9500"}]), owner)
    _save(client, hotel_id, _body(name, rooms=[{**room, "base_rate": "8000"}]), manager)
    updates = [(r.actor_email, r.detail["changes"]["base_rate"])
               for r in _changes(hotel_id) if r.action == "room_type.update"]
    assert updates == [
        ("owner@audit-fixture.com", ["9000.00", "9500.00"]),
        ("manager@audit-fixture.com", ["9500.00", "8000.00"]),
    ]


def test_deleting_a_policy_keeps_its_wording(client, hotel_id):
    who = _staff(hotel_id)
    name = client.get(f"/api/platform/hotels/{hotel_id}", headers=who).json()["name"]
    _save(client, hotel_id, _body(name, policies=[
        {"category": "pets", "content_text": "Small dogs welcome."}]), who)
    _save(client, hotel_id, _body(name), who)
    deleted = [r for r in _changes(hotel_id) if r.action == "policy.delete"]
    assert len(deleted) == 1
    assert deleted[0].detail["changes"]["content_text"] == ["Small dogs welcome.", None]


def test_hotel_fields_and_the_staff_audit_route(client, hotel_id):
    who = _staff(hotel_id)
    name = client.get(f"/api/platform/hotels/{hotel_id}", headers=who).json()["name"]
    _save(client, hotel_id, {**_body(name), "business_hours_end": 20}, who)
    res = client.get(f"/api/receptionist/staff/audit?hotel_id={hotel_id}", headers=who)
    assert res.status_code == 200, res.text
    hotel_rows = [r for r in res.json() if r["action"] == "hotel.update"]
    assert hotel_rows and hotel_rows[0]["detail"]["changes"]["business_hours_end"] == [18, 20]
