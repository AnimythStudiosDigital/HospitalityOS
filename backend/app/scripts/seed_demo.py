"""
Load the demo property, Juniper House, in one command.

    make seed-demo            # create it, or reset it to the known state
    make seed-demo ARGS=--keep  # create it only if it is not there yet

Juniper House is fictional (see app/demo/juniper_house.py). It is the
property used for demos and the corpus the R5 evaluation runs against, so
resetting it before a demo means every demo starts from the same facts,
with no conversations or enquiries left over from the last one.

Prints the hotel id, the guest chat URL, and the command that creates a
staff login for it. Creates no account itself: an account means a
password, and those are made deliberately with make seed-admin.
"""
from __future__ import annotations

import argparse
import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.demo import load as demo_load
from conversa.core.config import settings


async def _run(reset: bool) -> int:
    engine = create_async_engine(settings.database_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        loaded = await demo_load.load(db, reset=reset)
        await db.commit()
    await engine.dispose()

    print(f"Juniper House (demo) is hotel {loaded.hotel_id}: "
          f"{loaded.documents} documents, {loaded.chunks} passages.")
    for warning in loaded.warnings:
        print(f"  quality warning - {warning}")
    print(f"Guest chat:   /widget?hotel={loaded.hotel_id}")
    print(f"Staff login:  make seed-admin ARGS=\"--email you@example.com "
          f"--hotel-id {loaded.hotel_id}\"")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--keep", action="store_true",
        help="leave an existing demo hotel untouched instead of resetting it",
    )
    args = parser.parse_args()
    return asyncio.run(_run(reset=not args.keep))


if __name__ == "__main__":
    raise SystemExit(main())
