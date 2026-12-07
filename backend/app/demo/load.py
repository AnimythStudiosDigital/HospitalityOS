"""
Load the demo property into a database, or put it back to a known state.

The same function serves the one-command seed (app/scripts/seed_demo.py)
and the tests, so what the tests assert is exactly what a demo shows.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.demo import juniper_house as demo
from app.modules.receptionist.rag import sync
from app.modules.receptionist.models import BookingInquiry
from app.platform.audit import AuditLog
from app.platform.models import Hotel, HotelPolicy, RoomType
from conversa.dialog.models import Conversation
from conversa.rag.ingest import ingest_text
from conversa.rag.models import KnowledgeChunk, KnowledgeDocument, KnowledgeSourceType


@dataclass
class Loaded:
    hotel_id: int
    documents: int
    chunks: int
    warnings: list[str]


async def find(db: AsyncSession, name: str = demo.NAME) -> Hotel | None:
    return (
        await db.execute(select(Hotel).where(Hotel.name == name))
    ).scalars().first()


async def load(
    db: AsyncSession, *, reset: bool = True, name: str = demo.NAME
) -> Loaded:
    """Create the demo hotel, or put an existing one back to its known state.

    A reset keeps the hotel ROW - same id, so widget links, embed snippets
    and bookmarks keep working - and keeps its staff accounts. Deleting the
    row would be simpler and wrong: users.hotel_id cascades, so it would
    silently delete every demo login. Instead everything a demo changes is
    cleared (conversations, enquiries, knowledge, rooms, policies, and the
    audit entries those demos created) and the
    profile is rewritten from the source. Caller commits.

    `name` loads the same content as a separate hotel - the browser tests
    use their own copy, so a run never wipes the demo someone is showing.
    """
    hotel = await find(db, name)
    if hotel is not None and not reset:
        return await _summary(db, hotel.id, [])

    profile = {**demo.HOTEL, "name": name}
    if hotel is None:
        hotel = Hotel(**profile)
        db.add(hotel)
        await db.flush()
    else:
        for model in (Conversation, BookingInquiry, KnowledgeDocument,
                      RoomType, HotelPolicy, AuditLog):
            await db.execute(delete(model).where(model.hotel_id == hotel.id))
        for field, value in profile.items():
            setattr(hotel, field, value)
        await db.flush()

    db.add_all(RoomType(hotel_id=hotel.id, **room) for room in demo.ROOM_TYPES)
    db.add_all(
        HotelPolicy(hotel_id=hotel.id, category=category, content_text=text)
        for category, text in demo.POLICIES
    )
    await db.flush()

    # Setup-managed documents (rooms, rates overview, policies), exactly as
    # a save at /setup would produce them.
    warnings: list[str] = []
    for result in await sync.sync_hotel_setup(db, hotel_id=hotel.id):
        warnings += [f"{result.title}: {w['message']}" for w in result.warnings]
    for document in demo.DOCUMENTS:
        result = await ingest_text(
            db,
            hotel_id=hotel.id,
            title=document.title,
            raw_content=document.content,
            source_type=KnowledgeSourceType(document.source_type),
        )
        warnings += [f"{result.title}: {w['message']}" for w in result.warnings]
    return await _summary(db, hotel.id, warnings)


async def _summary(db: AsyncSession, hotel_id: int, warnings: list[str]) -> Loaded:
    documents = (
        await db.execute(
            select(func.count(KnowledgeDocument.id)).where(
                KnowledgeDocument.hotel_id == hotel_id
            )
        )
    ).scalar_one()
    chunks = (
        await db.execute(
            select(func.count(KnowledgeChunk.id)).where(
                KnowledgeChunk.hotel_id == hotel_id
            )
        )
    ).scalar_one()
    return Loaded(hotel_id=hotel_id, documents=documents, chunks=chunks, warnings=warnings)
