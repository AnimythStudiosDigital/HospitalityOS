"""
Finish what a push channel left unfinished.

    make channels-retry

Processes guest messages that were stored but never answered (a crash, a
deploy, the database briefly away), and resends replies that failed for a
reason worth retrying (WhatsApp down, a rate limit). Refused sends - the
24-hour window, a bad number - are not retried: they are shown to staff.

Safe to run at any time, and alongside the live webhook: rows are locked
while worked on, and a reply already sent is never sent again. On the
server, run it from cron every few minutes (see docs/01-platform/DEPLOYMENT.md).
"""
from __future__ import annotations

import asyncio
import json

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.modules.receptionist.channels import service
from conversa.core.config import settings


async def _run() -> dict:
    engine = create_async_engine(settings.database_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            return await service.retry_pending(db)
    finally:
        await engine.dispose()


def main() -> None:
    print(json.dumps(asyncio.run(_run())))


if __name__ == "__main__":
    main()
