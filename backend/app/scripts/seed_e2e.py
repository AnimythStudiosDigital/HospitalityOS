"""
The browser tests' own hotel and login. Run by e2e/global-setup.ts.

    E2E_STAFF_PASSWORD=... python -m app.scripts.seed_e2e

Loads the demo content as a separate hotel, "Juniper House (e2e)", reset to
its known state on every run, so the tests never touch the demo hotel
someone is about to show. Creates or resets one staff login for it, with
the password the caller passes in the environment: generated fresh by the
test runner each run, never printed, never stored in readable form.

Prints one line of JSON: {"hotel_id": ..., "email": ...}.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.security import hash_password
from app.demo import load as demo_load
from app.platform.users import User, UserRole
from conversa.core.config import settings

NAME = "Juniper House (e2e)"
# .example is reserved (RFC 2606): never a real mailbox. Not .test, which
# the login's email validation rejects as a special-use domain.
EMAIL = "e2e-staff@guestfold.example"
# What a guest sees when this person takes over: "Asha from reception
# has joined the chat". The tests assert that line.
FULL_NAME = "Asha Test"


async def _run(password: str) -> dict:
    engine = create_async_engine(settings.database_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        loaded = await demo_load.load(db, reset=True, name=NAME)
        user = (
            await db.execute(select(User).where(User.email == EMAIL))
        ).scalar_one_or_none()
        if user is None:
            user = User(email=EMAIL, hotel_id=loaded.hotel_id,
                        role=UserRole.admin, hashed_password="")
            db.add(user)
        user.hotel_id = loaded.hotel_id
        user.role = UserRole.admin
        user.is_active = True
        user.full_name = FULL_NAME
        user.hashed_password = hash_password(password)
        await db.commit()
    await engine.dispose()
    return {"hotel_id": loaded.hotel_id, "email": EMAIL}


def main() -> int:
    password = os.environ.get("E2E_STAFF_PASSWORD", "")
    if len(password) < 16:
        print("error: set E2E_STAFF_PASSWORD (16+ characters).", file=sys.stderr)
        return 2
    print(json.dumps(asyncio.run(_run(password))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
