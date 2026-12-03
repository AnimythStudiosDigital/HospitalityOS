"""
Hospitality-specific knowledge sync.

Turns the structured data staff enter at /setup - room types and policies -
into knowledge documents the assistant can retrieve. Split out of
rag/ingest.py during the conversa extraction: the chunking and embedding
machinery is domain-agnostic and moved to conversa.rag.ingest, while
everything here knows what a room and a rate are.

Moves to verticals/hospitality/ in step 5.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from conversa.rag.ingest import IngestResult, ingest_text
from conversa.rag.models import KnowledgeDocument, KnowledgeSourceType
from app.platform.models import Hotel, HotelPolicy, RoomType


def _room_type_document(room: RoomType, currency: str) -> str:
    """One room type, written the way a receptionist would say it.

    Prose rather than a field dump, because retrieval matches on meaning:
    "Deluxe Room | 10500 | 2 | AC,WiFi" scores poorly against "how much is
    a room for two people", while a sentence containing those words scores
    well.

    Only what staff actually entered. A room with no amenities listed gets
    no amenities sentence rather than an invented one.
    """
    # Thousands separators, because "NPR 10,500" is how a rate is read
    # aloud and how a guest will type it back. Paise only when the stored
    # value actually has them - no trailing ".00" on a whole-rupee rate.
    rate = (
        f"{room.base_rate:,.0f}"
        if room.base_rate == room.base_rate.to_integral_value()
        else f"{room.base_rate:,.2f}"
    )
    guests = "1 guest" if room.max_occupancy == 1 else f"{room.max_occupancy} guests"

    # "price" and "rate" spelled out next to "costs": they are the words
    # guests type ("price of the family room?"), and lexical retrieval
    # matches words. Without them the rate sentence tied with an unrelated
    # overview line on the demo corpus and lost the tie on CI's hardware.
    lines = [
        f"The {room.name} costs {currency} {rate} per night and sleeps up to "
        f"{guests}. That is the room rate: the price per night for the "
        f"{room.name}."
    ]
    if room.description:
        lines.append(room.description.strip())
    if room.amenities:
        lines.append(
            f"The {room.name} includes: " + ", ".join(room.amenities) + "."
        )
    # One paragraph per fact: chunking splits on blank lines, so this keeps
    # the rate and the amenity list separately retrievable.
    return "\n\n".join(lines)


def _rate_summary_document(rooms: list[RoomType], currency: str) -> str:
    """The rate card as a whole, including which room is cheapest.

    Every fact here is already in the per-room documents, so this looks
    redundant. It is not, and the reason is worth stating: retrieval
    matches passages, and the assistant will not do arithmetic or ranking
    across several of them. Measured with only per-room documents present,
    "What is your starting rate?" and "What is the cheapest room you have?"
    were REFUSED - the rates were all sitting in the knowledge base and no
    single passage said "cheapest", so the grounding prompt correctly
    declined rather than compare.

    The alternative was loosening the grounding instruction, which is the
    one thing holding hallucination down. Stating the comparison as a fact
    the hotel asserts is cheaper and safer.

    Derived from the same RoomType rows on every sync, so it cannot drift
    away from the per-room documents the way a hand-written summary would.
    """
    if not rooms:
        return ""

    def fmt(room: RoomType) -> str:
        return (
            f"{currency} {room.base_rate:,.0f}"
            if room.base_rate == room.base_rate.to_integral_value()
            else f"{currency} {room.base_rate:,.2f}"
        )

    by_rate = sorted(rooms, key=lambda r: r.base_rate)
    listing = "; ".join(
        f"{r.name} at {fmt(r)} per night for up to {r.max_occupancy} "
        f"{'guest' if r.max_occupancy == 1 else 'guests'}"
        for r in by_rate
    )

    lines = [f"Room types and nightly rates: {listing}."]

    cheapest, dearest = by_rate[0], by_rate[-1]
    if cheapest.name == dearest.name:
        lines.append(
            f"There is one room type, the {cheapest.name}, at "
            f"{fmt(cheapest)} per night."
        )
    else:
        # "cheapest" spelled out, not only "lowest": it is the word guests
        # type, and lexical retrieval matches words. Measured on the demo
        # corpus: without it, "What is your cheapest room?" fell out of the
        # top three behind room descriptions that merely said "room".
        lines.append(
            f"The cheapest room is the {cheapest.name} at {fmt(cheapest)} "
            f"per night; rates start from {fmt(cheapest)}. The most "
            f"expensive is the {dearest.name} at {fmt(dearest)}."
        )

    largest = max(rooms, key=lambda r: r.max_occupancy)
    lines.append(
        f"The largest room type is the {largest.name}, which sleeps up to "
        f"{largest.max_occupancy} "
        f"{'guest' if largest.max_occupancy == 1 else 'guests'}."
    )

    # Its own paragraph, so it is its own passage. The total used to exist
    # only inside a sentence about the hotel's location, where retrieval
    # could not find it: "how many rooms do you have?" pulled the room-type
    # passages instead (every one says "room") and was refused. Stated only
    # when every room type has a count - a partial sum would be a wrong
    # total, stated as fact.
    counted = [r for r in rooms if r.room_count]
    if counted and len(counted) == len(rooms):
        total = sum(r.room_count for r in rooms)
        parts = ", ".join(f"{r.room_count} {r.name}" for r in by_rate)
        lines.append(
            f"Number of rooms: the hotel has {total} "
            f"{'room' if total == 1 else 'rooms'} in total ({parts})."
        )
    return "\n\n".join(lines)


async def sync_hotel_setup(db: AsyncSession, *, hotel_id: int) -> list[IngestResult]:
    """Pull the Slice A setup data - policies AND room types - into the
    knowledge base.

    Both are structured data staff already entered at /setup; this makes
    them retrievable without asking anyone to retype them. Re-running
    replaces the previously synced documents rather than duplicating them.

    Room types were originally left out, which meant a rate card entered at
    /setup was visible in the form and invisible to guests: the assistant
    could not answer "how much is a Deluxe Room" from data the hotel had
    already given it. Syncing from the same rows keeps /setup the single
    source of truth, so editing a rate there and re-syncing updates what
    guests are told - rather than the rate living in a hand-written
    document that silently drifts.
    """
    existing = await db.execute(
        select(KnowledgeDocument).where(
            KnowledgeDocument.hotel_id == hotel_id,
            KnowledgeDocument.source_type == KnowledgeSourceType.policy,
        )
    )
    for doc in existing.scalars().all():
        await db.delete(doc)
    await db.flush()

    result = await db.execute(
        select(HotelPolicy)
        .where(HotelPolicy.hotel_id == hotel_id)
        .order_by(HotelPolicy.id)
    )
    policies = list(result.scalars().all())

    out: list[IngestResult] = []
    for policy in policies:
        label = policy.category.value.replace("_", " ").title()
        # Prefix the category so the chunk carries its own context: a bare
        # "Check-in 2 PM" retrieves far better when the passage says what
        # kind of policy it is.
        body = f"{label} policy: {policy.content_text}"
        out.append(
            await ingest_text(
                db,
                hotel_id=hotel_id,
                title=f"{label} policy",
                raw_content=body,
                source_type=KnowledgeSourceType.policy,
            )
        )

    hotel = (
        await db.execute(select(Hotel).where(Hotel.id == hotel_id))
    ).scalar_one_or_none()
    currency = (hotel.currency if hotel else None) or "NPR"

    rooms = list(
        (
            await db.execute(
                select(RoomType)
                .where(RoomType.hotel_id == hotel_id)
                .order_by(RoomType.id)
            )
        ).scalars().all()
    )
    for room in rooms:
        out.append(
            await ingest_text(
                db,
                hotel_id=hotel_id,
                title=f"{room.name} - rate and details",
                raw_content=_room_type_document(room, currency),
                source_type=KnowledgeSourceType.policy,
            )
        )

    # The rate card as a whole. See _rate_summary_document for why this
    # deliberate redundancy exists.
    if rooms:
        out.append(
            await ingest_text(
                db,
                hotel_id=hotel_id,
                title="Room types and rates overview",
                raw_content=_rate_summary_document(rooms, currency),
                source_type=KnowledgeSourceType.policy,
            )
        )

    return out


# Kept so existing callers and scripts do not break. The name understated
# what it did even before room types were added - it always replaced the
# whole synced set.
sync_hotel_policies = sync_hotel_setup


async def hotel_exists(db: AsyncSession, hotel_id: int) -> bool:
    result = await db.execute(select(Hotel.id).where(Hotel.id == hotel_id))
    return result.scalar_one_or_none() is not None
