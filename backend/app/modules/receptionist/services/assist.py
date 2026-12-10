"""
Staff assist: the hotel's own knowledge, searched for a staff member.

The same engine the guest chat uses, pointed at staff instead of guests. A
receptionist who has never worked at the property replies from this panel:
the passages that answer the guest's question, and the hotel's setup facts
(rates, room sizes, policies) pinned beside them.

The query is prepared exactly as the chat prepares a guest's: a Nepali
question is translated to English when a model is available and glossed
when it is not (conversa/dialog/gloss.py), because the knowledge base is
English and raw Nepali retrieves poorly. The English actually searched is
returned, so staff can see what was looked up.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.platform.models import Hotel
from conversa.core import model_router
from conversa.dialog import gloss
from conversa.dialog.language import detect
from conversa.rag import retrieval


@dataclass
class Assist:
    query: str
    searched: str
    language: str
    hits: list = field(default_factory=list)
    rooms: list[dict] = field(default_factory=list)
    policies: list[dict] = field(default_factory=list)
    currency: str = "NPR"


async def assist(db: AsyncSession, *, hotel_id: int, query: str, limit: int = 5) -> Assist:
    language = detect(query).language
    searched = query
    if language is not None and language.is_nepali:
        searched = gloss.expand(query)
        if model_router.fast_available():
            try:
                tr = await run_in_threadpool(
                    lambda: model_router.translate(query, hints=gloss.meanings(query))
                )
                searched = tr.text.strip() or searched
            except model_router.ChatError:
                pass  # the glossed query stands
    hits = await retrieval.search(db, hotel_id=hotel_id, query=searched, limit=limit)

    hotel = (
        await db.execute(
            select(Hotel)
            .options(selectinload(Hotel.room_types), selectinload(Hotel.policies))
            .where(Hotel.id == hotel_id)
        )
    ).scalar_one_or_none()
    rooms = [
        {"name": r.name, "rate": float(r.base_rate), "max_guests": r.max_occupancy,
         "rooms": r.room_count}
        for r in sorted(hotel.room_types, key=lambda r: r.base_rate)
    ] if hotel else []
    policies = [
        {"category": p.category.value, "text": p.content_text}
        for p in (hotel.policies if hotel else [])
    ]
    return Assist(
        query=query, searched=searched,
        language=(language.value if language else "en"),
        hits=hits, rooms=rooms, policies=policies,
        currency=(hotel.currency if hotel else "NPR") or "NPR",
    )
