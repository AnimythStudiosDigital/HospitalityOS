"""
Remove transcripts older than each hotel's retention setting.

    make transcripts-purge

Only hotels that set `transcript_retention_days` are touched; see
app/modules/receptionist/services/retention.py for what is removed and what is kept. Safe to
run at any time and to repeat. On the server, run it nightly from cron
(docs/01-platform/DEPLOYMENT.md).
"""
from __future__ import annotations

import asyncio
import json

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.modules.receptionist.services import retention
from conversa.core.config import settings


async def _run() -> dict:
    engine = create_async_engine(settings.database_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            return await retention.purge(db)
    finally:
        await engine.dispose()


def main() -> None:
    print(json.dumps({"redacted": asyncio.run(_run())}))


if __name__ == "__main__":
    main()
