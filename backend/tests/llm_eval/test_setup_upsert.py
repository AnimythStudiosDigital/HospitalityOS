"""
Saving the setup form is a diff, not a demolition.

WHY THIS EXISTS

`_apply_children` used to rebuild both child collections from scratch:

    hotel.room_types = [models.RoomType(...) for rt in payload.room_types]

With cascade="all, delete-orphan" that DELETEs every existing row and
INSERTs a replacement carrying a new primary key. It passed every test,
because nothing asserted on ids and the resulting rows held the right
values.

Two things made it unsafe as soon as the setup page started autosaving
every ten seconds:

  * ids churned constantly, so anything holding a room_type id - a future
    availability row, a rate override, a booking - would point at a
    deleted row several times a minute
  * a row missing from the payload was deleted permanently, with no diff
    and no soft delete, so one client-side validation slip during an
    autosave silently destroyed a room type the hotel had entered

Absence still means deletion: the form submits the whole list, so a room
type the staff member removed must go. What changed is that a row PRESENT
in the payload with its id keeps that id instead of being reincarnated.

Real Postgres and real ingestion throughout, per the standing rule - what
the database ends up holding is the entire point.
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from conversa.core import model_router
from conversa.rag.models import KnowledgeDocument
from app.platform import hooks
from app.core.auth import Principal
from app.platform.api import routes as platform_routes
from app.platform.models import PolicyCategory
from app.platform.schemas import HotelIn, PolicyIn, RoomTypeIn

pytestmark = pytest.mark.asyncio


#: These tests call the route functions directly, so FastAPI's dependency
#: injection never runs. A cross-tenant admin stands in for the signed-in
#: caller; the gate itself is exercised over HTTP in test_tenant_isolation.
ADMIN = Principal(
    user_id=None, email="", role="platform_admin", hotel_id=None, method="jwt"
)


@pytest.fixture(autouse=True)
def _local_only(monkeypatch):
    monkeypatch.setattr(model_router, "CHAT_PROVIDER", "extractive")
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "none")


@pytest.fixture(autouse=True)
def _listeners_registered():
    import app.modules.receptionist.hooks  # noqa: F401

    assert hooks._hotel_saved, "the receptionist listener should be registered"


def _payload(**overrides) -> HotelIn:
    data = {
        "name": "Rupakot Upsert",
        "city": "Pokhara",
        "room_types": [
            RoomTypeIn(
                name="Deluxe Room", base_rate="10500.00", max_occupancy=2,
                amenities=["Mountain View Balcony"],
            ),
            RoomTypeIn(
                name="Family Cottage", base_rate="22000.00", max_occupancy=4,
                amenities=["Private Garden"],
            ),
        ],
        "policies": [
            PolicyIn(
                category=PolicyCategory.cancellation,
                content_text="Free cancellation up to 48 hours before check-in.",
            )
        ],
    }
    data.update(overrides)
    return HotelIn(**data)


def _echo(hotel) -> HotelIn:
    """The payload a loaded form sends back: same content, ids carried.

    This is what the frontend does after a GET, and what autosave repeats
    every ten seconds while nobody is typing.
    """
    return HotelIn(
        name=hotel.name,
        city=hotel.city,
        room_types=[
            RoomTypeIn(
                id=rt.id, name=rt.name, description=rt.description,
                base_rate=rt.base_rate, max_occupancy=rt.max_occupancy,
                amenities=rt.amenities,
            )
            for rt in hotel.room_types
        ],
        policies=[
            PolicyIn(id=p.id, category=p.category, content_text=p.content_text)
            for p in hotel.policies
        ],
    )


async def _documents(db, hotel_id) -> dict[str, str]:
    rows = await db.execute(
        select(KnowledgeDocument.title, KnowledgeDocument.raw_content).where(
            KnowledgeDocument.hotel_id == hotel_id
        )
    )
    return {title: content for title, content in rows.all()}


# --- ids survive a save --------------------------------------------------


async def test_an_unchanged_save_keeps_every_id(db):
    """THE regression. Autosave fires on a form nobody has touched; the
    rows afterwards must be the rows that were already there."""
    hotel = await platform_routes.create_hotel(_payload(), db, principal=ADMIN)
    room_ids = [rt.id for rt in hotel.room_types]
    policy_ids = [p.id for p in hotel.policies]

    again = await platform_routes.update_hotel(hotel.id, _echo(hotel), db, principal=ADMIN)

    assert [rt.id for rt in again.room_types] == room_ids
    assert [p.id for p in again.policies] == policy_ids


async def test_ten_saves_do_not_churn_ids(db):
    """Ten seconds apart, an editing session is dozens of saves. The old
    behaviour produced dozens of generations of dead rows."""
    hotel = await platform_routes.create_hotel(_payload(), db, principal=ADMIN)
    first = [rt.id for rt in hotel.room_types]

    for _ in range(10):
        hotel = await platform_routes.update_hotel(hotel.id, _echo(hotel), db, principal=ADMIN)

    assert [rt.id for rt in hotel.room_types] == first


async def test_editing_one_room_leaves_the_other_alone(db):
    hotel = await platform_routes.create_hotel(_payload(), db, principal=ADMIN)
    cottage_id = hotel.room_types[1].id

    payload = _echo(hotel)
    # Decimal, not str: pydantic does not validate on assignment,
    # so a bare string would reach the document generator raw.
    payload.room_types[0].base_rate = Decimal("12750.00")
    updated = await platform_routes.update_hotel(hotel.id, payload, db, principal=ADMIN)

    assert updated.room_types[1].id == cottage_id, "untouched row was replaced"
    assert str(updated.room_types[0].base_rate) == "12750.00"

    joined = " ".join((await _documents(db, hotel.id)).values())
    assert "12,750" in joined and "10,500" not in joined


async def test_an_edited_row_is_updated_not_recreated(db):
    hotel = await platform_routes.create_hotel(_payload(), db, principal=ADMIN)
    deluxe_id = hotel.room_types[0].id

    payload = _echo(hotel)
    payload.room_types[0].name = "Deluxe Room (Lake Facing)"
    updated = await platform_routes.update_hotel(hotel.id, payload, db, principal=ADMIN)

    assert updated.room_types[0].id == deluxe_id
    assert updated.room_types[0].name == "Deluxe Room (Lake Facing)"


# --- absence still means deletion ----------------------------------------


async def test_a_row_left_out_of_the_payload_is_deleted(db):
    """The form submits the whole list, so a room type the staff member
    removed has to go. Keeping it would be the opposite bug."""
    hotel = await platform_routes.create_hotel(_payload(), db, principal=ADMIN)
    keep = hotel.room_types[0].id

    payload = _echo(hotel)
    del payload.room_types[1]
    updated = await platform_routes.update_hotel(hotel.id, payload, db, principal=ADMIN)

    assert [rt.id for rt in updated.room_types] == [keep]
    assert not any("Family Cottage" in t for t in await _documents(db, hotel.id))


async def test_a_new_row_is_inserted_alongside_existing_ones(db):
    hotel = await platform_routes.create_hotel(_payload(), db, principal=ADMIN)
    existing = [rt.id for rt in hotel.room_types]

    payload = _echo(hotel)
    payload.room_types.append(
        RoomTypeIn(name="Executive Suite", base_rate="16000.00", max_occupancy=3)
    )
    updated = await platform_routes.update_hotel(hotel.id, payload, db, principal=ADMIN)

    ids = [rt.id for rt in updated.room_types]
    assert ids[: len(existing)] == existing
    assert len(ids) == len(existing) + 1
    assert any("Executive Suite" in t for t in await _documents(db, hotel.id))


# --- the knowledge base still tracks the form ----------------------------


async def test_repeated_saves_do_not_duplicate_documents(db):
    """Stable ids must not stop the sync refreshing. The knowledge base is
    still rebuilt from the rows on every save."""
    hotel = await platform_routes.create_hotel(_payload(), db, principal=ADMIN)
    before = await _documents(db, hotel.id)

    for _ in range(3):
        hotel = await platform_routes.update_hotel(hotel.id, _echo(hotel), db, principal=ADMIN)

    after = await _documents(db, hotel.id)
    assert set(after) == set(before)

    rows = await db.execute(
        select(KnowledgeDocument.id).where(
            KnowledgeDocument.hotel_id == hotel.id
        )
    )
    assert len(rows.all()) == len(after), "a title appears more than once"


# --- an id you do not own ------------------------------------------------


async def test_another_hotels_room_id_is_refused(db):
    """Tenant isolation. The message must not confirm the row exists
    somewhere else, or this becomes an enumeration oracle (NFR-3)."""
    mine = await platform_routes.create_hotel(_payload(), db, principal=ADMIN)
    theirs = await platform_routes.create_hotel(
        _payload(name="A Different Lodge"), db, principal=ADMIN
    )

    payload = _echo(mine)
    payload.room_types[0].id = theirs.room_types[0].id

    with pytest.raises(HTTPException) as caught:
        await platform_routes.update_hotel(mine.id, payload, db, principal=ADMIN)

    assert caught.value.status_code == 400
    detail = caught.value.detail.lower()
    assert "not part of this hotel" in detail
    assert "different lodge" not in detail


async def test_a_stale_id_is_refused_rather_than_resurrected(db):
    """A tab held the form open while the row was deleted elsewhere.
    Silently re-creating it under a new id would resurrect a room type the
    hotel deliberately removed."""
    hotel = await platform_routes.create_hotel(_payload(), db, principal=ADMIN)
    stale = _echo(hotel)

    trimmed = _echo(hotel)
    del trimmed.room_types[1]
    await platform_routes.update_hotel(hotel.id, trimmed, db, principal=ADMIN)

    with pytest.raises(HTTPException) as caught:
        await platform_routes.update_hotel(hotel.id, stale, db, principal=ADMIN)
    assert caught.value.status_code == 400


async def test_creating_a_hotel_rejects_child_ids(db):
    """Nothing to upsert against on a property that does not exist yet."""
    payload = _payload()
    payload.room_types[0].id = 1

    with pytest.raises(HTTPException) as caught:
        await platform_routes.create_hotel(payload, db, principal=ADMIN)
    assert caught.value.status_code == 400
