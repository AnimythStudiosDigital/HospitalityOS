"""
Platform API — hotel profile, room types and policies (Slice A, US-5).

Every endpoint here requires a signed-in staff member (R1, NFR-3). These
rows are the assistant's source of truth - rates and policies typed here
are what guests are told - so an open write is a way to put words in the
hotel's mouth, not just a data leak.

  * reading or editing a property: staff of THAT property, or a
    cross-tenant caller (platform admin / the legacy shared token)
  * creating a property: platform admin only. A hotel's own staff already
    have their property; a second one would be a tenant nobody owns.

`_load_hotel` takes the principal so the tenant check cannot be skipped by
a new route that forgets to make it. A mismatch is a 404, never a 403, so
these routes cannot be used to learn which hotel ids exist.
"""
from typing import NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from conversa.core.db import get_db
from app.core.auth import Principal, require_platform_admin, require_staff
from app.platform import audit, hooks, models, schemas, setup_audit

router = APIRouter(prefix="/platform", tags=["platform"])


async def _load_hotel(
    hotel_id: int, db: AsyncSession, principal: Principal
) -> models.Hotel:
    """Fetch a hotel the caller may see, with children eagerly loaded, or 404.

    The tenant check runs before the query, so a hotel that exists but
    belongs to someone else is indistinguishable from one that does not.

    Children are eager-loaded because the async session cannot lazy-load
    on attribute access — serialising the response would raise otherwise.
    """
    principal.assert_may_access(hotel_id)
    result = await db.execute(
        select(models.Hotel)
        .where(models.Hotel.id == hotel_id)
        .options(
            selectinload(models.Hotel.room_types),
            selectinload(models.Hotel.policies),
        )
    )
    hotel = result.scalar_one_or_none()
    if hotel is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Hotel {hotel_id} not found",
        )
    return hotel


def _reject_unknown(kind: str, row_id: int) -> NoReturn:
    """Refuse an id the caller does not own.

    Deliberately says only that the row is not part of THIS hotel. It never
    reveals whether the id exists on another property, so this cannot be
    used to enumerate other tenants' rows (NFR-3).

    A stale form is the honest reason to see this: someone else deleted the
    room type while this tab had it open. Failing is better than silently
    re-creating it under a new id, which is what the previous
    replace-everything save did to every row on every keystroke-triggered
    save.
    """
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=(
            f"{kind} {row_id} is not part of this hotel. Reload the setup "
            f"page - it was probably changed or removed elsewhere."
        ),
    )


def _apply_children(hotel: models.Hotel, payload: schemas.HotelIn) -> None:
    """Upsert room types and policies, keyed on the row id.

    NOT a wholesale replace, which is what this did until autosave made the
    difference matter. The old version reassigned both collections with
    freshly constructed objects, so delete-orphan deleted every existing row
    and INSERTed a replacement with a new primary key. Two consequences:
    ids churned on every save, and any row the form failed to submit was
    gone for good - a payload that lost a room type to a client-side
    validation slip deleted it silently.

    Saving every ten seconds turns both of those from "unlikely" into
    "several times a minute", so the save is now a diff:

      * a row WITH an id is updated in place and keeps that id
      * a row WITHOUT one is inserted
      * a row absent from the payload is deleted, because the form does
        submit the whole list and absence is a real deletion

    Rebuilding the list from the same instances is what makes that work:
    SQLAlchemy orphans only the objects no longer in the collection.
    """
    existing_rooms = {rt.id: rt for rt in hotel.room_types}
    rooms: list[models.RoomType] = []
    for rt in payload.room_types:
        if rt.id is None:
            room = models.RoomType()
        else:
            room = existing_rooms.get(rt.id)
            if room is None:
                _reject_unknown("Room type", rt.id)
        room.name = rt.name
        room.description = rt.description
        room.base_rate = rt.base_rate
        room.max_occupancy = rt.max_occupancy
        room.room_count = rt.room_count
        room.amenities = rt.amenities
        rooms.append(room)
    hotel.room_types = rooms

    existing_policies = {p.id: p for p in hotel.policies}
    policies: list[models.HotelPolicy] = []
    for p in payload.policies:
        if p.id is None:
            policy = models.HotelPolicy()
        else:
            policy = existing_policies.get(p.id)
            if policy is None:
                _reject_unknown("Policy", p.id)
        policy.category = p.category
        policy.content_text = p.content_text
        policies.append(policy)
    hotel.policies = policies


@router.post(
    "/hotels",
    response_model=schemas.HotelOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_hotel(
    payload: schemas.HotelIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_platform_admin),
    # Last, and optional, so the setup tests can call the route directly.
    request: Request = None,  # type: ignore[assignment]
):
    """Create a property with its room types and policies in one transaction.

    A payload carrying child ids is rejected here - there is nothing to
    upsert against on a property that does not exist yet.
    """
    hotel = models.Hotel(
        **payload.model_dump(exclude={"room_types", "policies"})
    )
    _apply_children(hotel, payload)

    db.add(hotel)
    await db.flush()
    await setup_audit.record(
        db, principal=principal, hotel_id=hotel.id, request=request,
        before={"hotel": {}, "rooms": {}, "policies": {}},
        after=setup_audit.snapshot(hotel),
    )
    # Before the commit, so the knowledge base and the profile land in one
    # transaction. See app/platform/hooks.py for why a failure here is
    # allowed to take the save down with it.
    await hooks.hotel_saved(db, hotel.id)
    await db.commit()
    return await _load_hotel(hotel.id, db, principal)


@router.get("/hotels", response_model=list[schemas.HotelSummary])
async def list_hotels(
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    """The properties this caller may see: their own, or all of them for a
    cross-tenant caller. The setup page opens the first one in this list."""
    stmt = select(models.Hotel).order_by(models.Hotel.id)
    if not principal.is_cross_tenant:
        stmt = stmt.where(models.Hotel.id == principal.hotel_id)
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.get("/hotels/{hotel_id}", response_model=schemas.HotelOut)
async def get_hotel(
    hotel_id: int,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
):
    return await _load_hotel(hotel_id, db, principal)


@router.put("/hotels/{hotel_id}", response_model=schemas.HotelOut)
async def update_hotel(
    hotel_id: int,
    payload: schemas.HotelIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
    # Last, and optional, so the setup tests can call the route directly.
    request: Request = None,  # type: ignore[assignment]
):
    """Update the profile, upserting room types and policies.

    Safe to call repeatedly, which autosave does: an unchanged payload
    leaves every id where it was.
    """
    hotel = await _load_hotel(hotel_id, db, principal)
    before = setup_audit.snapshot(hotel)

    for field, value in payload.model_dump(
        exclude={"room_types", "policies"}
    ).items():
        setattr(hotel, field, value)
    _apply_children(hotel, payload)
    await db.flush()
    # Who changed what guests are told: a rate, a policy, the hours.
    await setup_audit.record(
        db, principal=principal, hotel_id=hotel_id, request=request,
        before=before, after=setup_audit.snapshot(hotel),
    )
    # Staff editing a policy here expect guests to hear the new wording.
    # Before this fired, /setup wrote the row and nothing else, so the
    # assistant kept quoting whatever was last synced by hand.
    await hooks.hotel_saved(db, hotel_id)

    await db.commit()
    return await _load_hotel(hotel_id, db, principal)


#: Roles that may change how long guests' words are kept. Retention
#: deletes guest data, so it is the first setting that is not open to
#: every role at the hotel.
RETENTION_ROLES = frozenset({"admin", "platform_admin"})


@router.put("/hotels/{hotel_id}/retention", response_model=schemas.HotelOut)
async def set_transcript_retention(
    hotel_id: int,
    payload: schemas.RetentionIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_staff),
    request: Request = None,  # type: ignore[assignment]
):
    """How many days closed transcripts are kept (None = keep them).

    Its own route, not a field of the setup form: the form autosaves the
    whole hotel every few seconds, and a field it does not show would be
    reset to its default on every save. Takes effect at the next
    `make transcripts-purge`. Audited like a rate change."""
    hotel = await _load_hotel(hotel_id, db, principal)
    if principal.role not in RETENTION_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only a hotel admin can change how long transcripts are kept.",
        )
    before = hotel.transcript_retention_days
    hotel.transcript_retention_days = payload.transcript_retention_days
    await audit.record_change(
        db, principal=principal, hotel_id=hotel_id,
        action="hotel.retention", target_table="hotels", target_id=hotel_id,
        label=hotel.name,
        changes={"transcript_retention_days": (before, payload.transcript_retention_days)}
        if before != payload.transcript_retention_days else {},
        request=request,
    )
    await db.commit()
    return await _load_hotel(hotel_id, db, principal)


@router.put("/hotels/{hotel_id}/limits", response_model=schemas.HotelOut)
async def set_limits(
    hotel_id: int,
    payload: schemas.LimitsIn,
    db: AsyncSession = Depends(get_db),
    principal: Principal = Depends(require_platform_admin),
    request: Request = None,  # type: ignore[assignment]
):
    """A hotel's message and model-spend ceilings. Platform admin only:
    these cap what one tenant can cost the platform, so the tenant does not
    set them. Audited."""
    hotel = await _load_hotel(hotel_id, db, principal)
    changes = {}
    for field in ("daily_message_limit", "monthly_ai_cost_limit"):
        before, after = getattr(hotel, field), getattr(payload, field)
        if before != after:
            changes[field] = (before, after)
            setattr(hotel, field, after)
    await audit.record_change(
        db, principal=principal, hotel_id=hotel_id, action="hotel.limits",
        target_table="hotels", target_id=hotel_id, label=hotel.name,
        changes=changes, request=request,
    )
    await db.commit()
    return await _load_hotel(hotel_id, db, principal)
