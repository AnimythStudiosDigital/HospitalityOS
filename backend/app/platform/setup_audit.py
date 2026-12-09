"""
Who changed a rate, a policy or the hotel's details, and from what.

The setup page saves the whole hotel at once (PUT /platform/hotels/{id},
autosaved), so a change is found by comparing the hotel before and after
the save, field by field, and recorded per row through audit.record_change:

    hotel.update        the hotel's own fields (name, currency, hours ...)
    room_type.create / .update / .delete     a rate is room_type base_rate
    policy.create / .update / .delete

An unchanged autosave records nothing.
"""
from __future__ import annotations

import enum
from decimal import Decimal

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform import audit, models, schemas

HOTEL_FIELDS = tuple(
    f for f in schemas.HotelIn.model_fields if f not in ("room_types", "policies")
)
ROOM_FIELDS = ("name", "description", "base_rate", "max_occupancy", "room_count", "amenities")
POLICY_FIELDS = ("category", "content_text")


def _plain(value):
    if isinstance(value, Decimal):
        return f"{value:.2f}"  # 6500 and 6500.00 are the same rate
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, (list, tuple)):
        return list(value)
    return value


def snapshot(hotel: models.Hotel) -> dict:
    return {
        "hotel": {f: _plain(getattr(hotel, f)) for f in HOTEL_FIELDS},
        "rooms": {r.id: {f: _plain(getattr(r, f)) for f in ROOM_FIELDS} for r in hotel.room_types},
        "policies": {p.id: {f: _plain(getattr(p, f)) for f in POLICY_FIELDS} for p in hotel.policies},
    }


def _diff(before: dict | None, after: dict | None, fields) -> dict[str, tuple]:
    before, after = before or {}, after or {}
    return {
        f: (before.get(f), after.get(f))
        for f in fields
        if before.get(f) != after.get(f)
    }


async def record(
    db: AsyncSession, *, principal, hotel_id: int, before: dict, after: dict,
    request: Request | None = None,
) -> None:
    async def write(action, table, target_id, label, changes):
        await audit.record_change(
            db, principal=principal, hotel_id=hotel_id, action=action,
            target_table=table, target_id=target_id, label=label,
            changes=changes, request=request,
        )

    await write("hotel.update", "hotels", hotel_id, after["hotel"].get("name"),
                _diff(before["hotel"], after["hotel"], HOTEL_FIELDS))
    for kind, table, fields, label_of in (
        ("room_type", "room_types", ROOM_FIELDS, lambda row: row.get("name")),
        ("policy", "hotel_policies", POLICY_FIELDS, lambda row: row.get("category")),
    ):
        was, now = before["rooms" if kind == "room_type" else "policies"], \
            after["rooms" if kind == "room_type" else "policies"]
        for row_id in sorted(set(was) | set(now)):
            old, new = was.get(row_id), now.get(row_id)
            action = (f"{kind}.create" if old is None else
                      f"{kind}.delete" if new is None else f"{kind}.update")
            await write(action, table, row_id, label_of(new or old), _diff(old, new, fields))
