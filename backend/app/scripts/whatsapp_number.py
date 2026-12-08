"""
Connect a hotel to its WhatsApp business number.

    make whatsapp-number HOTEL=1 NUMBER_ID=123456789012345
    make whatsapp-number HOTEL=1 NUMBER_ID=          # disconnect

NUMBER_ID is Meta's phone_number_id for the number (WhatsApp Manager, or
the API setup page of the Meta app) - not the phone number itself. Inbound
messages to that number are answered as this hotel. A platform-admin
action: it decides which hotel receives which guests' messages.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.platform.models import Hotel
from conversa.core.config import settings


async def _run(hotel_id: int, number_id: str | None) -> int:
    engine = create_async_engine(settings.database_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            hotel = await db.get(Hotel, hotel_id)
            if hotel is None:
                print(f"No hotel {hotel_id}.", file=sys.stderr)
                return 1
            if number_id:
                owner = (
                    await db.execute(
                        select(Hotel).where(Hotel.whatsapp_phone_number_id == number_id)
                    )
                ).scalar_one_or_none()
                if owner is not None and owner.id != hotel_id:
                    print(f"{number_id} already belongs to hotel {owner.id} ({owner.name}).",
                          file=sys.stderr)
                    return 1
            hotel.whatsapp_phone_number_id = number_id or None
            await db.commit()
            print(f"Hotel {hotel_id} ({hotel.name}): WhatsApp phone_number_id "
                  f"= {hotel.whatsapp_phone_number_id or 'none'}")
            return 0
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    parser.add_argument("--hotel-id", type=int, required=True)
    parser.add_argument("--number-id", default="")
    args = parser.parse_args()
    sys.exit(asyncio.run(_run(args.hotel_id, args.number_id.strip() or None)))


if __name__ == "__main__":
    main()
