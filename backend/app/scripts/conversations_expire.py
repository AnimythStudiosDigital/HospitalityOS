"""
Close conversations that have gone stale.

    make conversations-expire

Waiting on the guest for 7 days: resolved as no_reply. A guest waiting on
a person for 14 days: resolved as unanswered, and counted as a miss. See
app/modules/receptionist/services/expiry.py. Safe to run at any time and
to repeat. On the server, run it daily from cron
(docs/01-platform/DEPLOYMENT.md).
"""
from __future__ import annotations

import asyncio
import json

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.modules.receptionist.services import expiry
from conversa.core.config import settings


async def _run() -> dict:
    engine = create_async_engine(settings.database_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            return await expiry.expire(db)
    finally:
        await engine.dispose()


def main() -> None:
    print(json.dumps({"closed": asyncio.run(_run())}))


if __name__ == "__main__":
    main()
