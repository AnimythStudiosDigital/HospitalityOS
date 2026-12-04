"""
R3: the release contract, end to end (docs/product/PROJECT_MANAGEMENT.txt §1).

One test, one hotel, one guest, in order, over real HTTP, real Postgres,
real embeddings and real Redis - and WITHOUT a model. Keyless is not a toy
configuration: it is what production degrades to when the free model quota
runs out, so the journey must hold there first.

  1. Staff signs in.
  2. Staff edits a hotel policy and saves it.
  3. A guest asks about that policy and gets the new wording, with sources.
  4. The guest gives dates and a guest count, corrects one value, and ONE
     booking enquiry is recorded - a lead, never a reservation.
  5. The guest asks for a person.
  6. The enquiry and the conversation reach the staff queue; staff reply;
     the assistant stands down until staff hand the conversation back.

Each step is asserted from the outside - what the guest sees, what staff
see - not by peeking at the database.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import date, timedelta

import pytest

from app.core.security import hash_password, issue_token
from app.platform.models import Hotel
from app.platform.users import User, UserRole
from conversa.core.config import settings
from conversa.dialog.access import TOKEN_HEADER

from tests.llm_eval.test_tenant_isolation import _configured, client  # noqa: F401

PASSWORD = "release-contract-password-42"


@pytest.fixture
def property_and_staff(client):  # noqa: F811
    """A hotel created through the API, and a staff account for it."""
    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    admin, _ = issue_token(
        user_id=0, email="root@contract-fixture.com", role="platform_admin",
        hotel_id=None,
    )
    created = client.post(
        "/api/platform/hotels",
        headers={"Authorization": f"Bearer {admin}"},
        json={
            "name": f"Rupakot Contract {uuid.uuid4().hex[:6]}",
            "city": "Pokhara",
            "room_types": [{"name": "Lake View Double", "base_rate": "4500",
                            "max_occupancy": 2, "amenities": ["WiFi"]}],
            "policies": [{
                "category": "checkin_checkout",
                "content_text": "Check-in is from 2 PM. Check-out is by 11 AM.",
            }],
        },
    )
    assert created.status_code == 201, created.text
    hotel_id = created.json()["id"]
    email = f"frontdesk-{uuid.uuid4().hex[:8]}@contract-fixture.com"
    ids: dict[str, int] = {}

    async def _db(work):
        engine = create_async_engine(settings.database_url)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as db:
            await work(db)
            await db.commit()
        await engine.dispose()

    async def _add_user(db):
        user = User(
            email=email, hashed_password=hash_password(PASSWORD),
            full_name="Front Desk", hotel_id=hotel_id, role=UserRole.admin,
        )
        db.add(user)
        await db.flush()
        ids["user"] = user.id

    async def _cleanup(db):
        await db.execute(delete(User).where(User.id == ids["user"]))
        await db.execute(delete(Hotel).where(Hotel.id == hotel_id))

    asyncio.run(_db(_add_user))
    yield {"hotel_id": hotel_id, "email": email}
    asyncio.run(_db(_cleanup))


def test_the_release_contract(client, property_and_staff):  # noqa: F811
    hotel_id = property_and_staff["hotel_id"]

    # --- 1. staff signs in ------------------------------------------------
    login = client.post(
        "/api/auth/login",
        json={"email": property_and_staff["email"], "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    staff = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # --- 2. staff edits a policy and saves --------------------------------
    hotel = client.get(f"/api/platform/hotels/{hotel_id}", headers=staff).json()
    policy = hotel["policies"][0]
    policy["content_text"] = "Check-in is from 1 PM. Check-out is by 12 noon."
    saved = client.put(
        f"/api/platform/hotels/{hotel_id}", headers=staff,
        json={k: v for k, v in hotel.items() if k != "id"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["policies"][0]["id"] == policy["id"], "edited in place"

    # --- 3. a guest asks about it and hears the new wording, with sources --
    def say(text: str, chat: dict | None = None) -> dict:
        body = {"hotel_id": hotel_id, "message": text}
        headers = {}
        if chat:
            body["conversation_id"] = chat["conversation_id"]
            headers[TOKEN_HEADER] = chat["token"]
        res = client.post("/api/receptionist/chat", json=body, headers=headers)
        assert res.status_code == 200, res.text
        return res.json()

    first = say("What time is check-out?")
    chat = {"conversation_id": first["conversation_id"],
            "token": first["conversation_token"]}
    assert first["intent"] == "answer", first
    assert "12 noon" in first["reply"]
    assert "11 AM" not in first["reply"], "the old wording must be gone"
    assert any("Checkin Checkout" in c["document_title"] for c in first["citations"])

    # --- 4. dates and a guest count, one correction, ONE enquiry ----------
    arrive = date.today() + timedelta(days=20)
    leave = arrive + timedelta(days=3)
    asked = say(
        f"I'd like to book a room from {arrive:%d %B} to {leave:%d %B} "
        "for 2 guests",
        chat,
    )
    assert asked["intent"] == "booking", asked
    inquiry_id = asked["booking_inquiry_id"]
    assert inquiry_id is not None
    assert "2 guests" in asked["reply"]

    corrected = say("Actually we are 3", chat)
    assert corrected["intent"] == "booking", corrected
    assert corrected["booking_inquiry_id"] == inquiry_id, "updated, not duplicated"
    assert "3 guests" in corrected["reply"]
    # A lead, never a reservation: the guest is told staff will confirm.
    assert "contact you shortly to confirm" in corrected["reply"]
    for claim in ("is confirmed", "has been booked", "booking is complete"):
        assert claim not in corrected["reply"].lower()

    # --- 5. the guest asks for a person -----------------------------------
    handed = client.post(
        f"/api/receptionist/conversations/{chat['conversation_id']}/request-human",
        json={"hotel_id": hotel_id}, headers={TOKEN_HEADER: chat["token"]},
    )
    assert handed.status_code == 200
    assert handed.json()["status"] == "escalated"

    # --- 6. staff see it, reply, and the assistant stands down ------------
    queue = client.get(
        f"/api/receptionist/staff/conversations?hotel_id={hotel_id}", headers=staff
    ).json()
    assert queue[0]["id"] == chat["conversation_id"], "escalated goes to the top"
    assert queue[0]["awaiting_staff"] is True

    inquiries = client.get(
        f"/api/receptionist/staff/booking-inquiries?hotel_id={hotel_id}",
        headers=staff,
    ).json()
    assert len(inquiries) == 1, "one enquiry, however many corrections"
    assert inquiries[0]["id"] == inquiry_id
    assert inquiries[0]["guest_count"] == 3
    assert inquiries[0]["check_in_date"] == arrive.isoformat()
    assert inquiries[0]["check_out_date"] == leave.isoformat()
    assert inquiries[0]["status"] == "new"

    reply = client.post(
        f"/api/receptionist/staff/conversations/{chat['conversation_id']}/messages",
        json={"hotel_id": hotel_id,
              "content": "Hi, this is the front desk - 3 guests is fine."},
        headers=staff,
    )
    assert reply.status_code == 201

    # The guest's widget, polling with its token, sees the staff reply.
    seen = client.get(
        f"/api/receptionist/conversations/{chat['conversation_id']}"
        f"?hotel_id={hotel_id}",
        headers={TOKEN_HEADER: chat["token"]},
    ).json()
    assert any(m["sender"] == "staff" for m in seen["messages"])
    queue = client.get(
        f"/api/receptionist/staff/conversations?hotel_id={hotel_id}", headers=staff
    ).json()
    assert queue[0]["awaiting_staff"] is False, "a human has replied"

    # While a person has it, the assistant records but sends NOTHING - not
    # even a stand-down note, which would talk over the staff member. Their
    # reply took the conversation over (4 Dec).
    waiting = say("Is breakfast included?", chat)
    assert waiting["intent"] == "staff", waiting
    assert waiting["reply"] == "", waiting

    # Staff hand it back; the assistant answers again.
    back = client.patch(
        f"/api/receptionist/staff/conversations/{chat['conversation_id']}",
        json={"hotel_id": hotel_id, "status": "resolved", "resolution": "answered"},
        headers=staff,
    )
    assert back.status_code == 200
    resumed = say("What time is check-in?", chat)
    assert resumed["intent"] == "answer", resumed
    assert "1 PM" in resumed["reply"]
