"""
Who opened which guest data, and when (NFR-7's human half).

Staff accounts made attribution possible; this records it. Every read of a
full guest transcript, and every export of booking enquiries, writes a row
naming the person - so "who looked at this guest's conversation?" has an
answer that does not depend on anyone's memory.

Platform-level on purpose: any module that shows staff personal data
records through here, and the table is the hotel's, not a module's.

DEDUPED, because the transcript page polls every 5 seconds: one row per
person, action and target per 15 minutes, not 720 an hour per open tab.
Exports are deliberate acts and are never deduped.

The actor's email is copied onto the row. If the account is later deleted
the record still says who it was - an audit trail that forgets people when
they leave is not one.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from conversa.core.db import Base

DEDUPE_MINUTES = 15


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    hotel_id: Mapped[int] = mapped_column(
        ForeignKey("hotels.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: 'staff' for a signed-in person, 'system' for automated access.
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    #: Copied, not joined: survives the account being deleted.
    actor_email: Mapped[str] = mapped_column(String(320), nullable=False)
    #: e.g. "transcript.view", "inquiries.export"
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_table: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: For a change: what it was and what it became (see record_change).
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )


async def record(
    db: AsyncSession,
    *,
    principal,
    hotel_id: int,
    action: str,
    target_table: str,
    target_id: int | None,
    request: Request | None = None,
    dedupe: bool = True,
) -> bool:
    """Write an audit row; returns False when an identical recent one exists.

    `principal` is app.core.auth.Principal (not imported, to keep platform
    free of a core.auth import cycle). Caller commits.
    """
    if dedupe:
        since = datetime.now(timezone.utc) - timedelta(minutes=DEDUPE_MINUTES)
        recent = (
            await db.execute(
                select(AuditLog.id).where(
                    AuditLog.hotel_id == hotel_id,
                    AuditLog.actor_email == principal.email,
                    AuditLog.action == action,
                    AuditLog.target_table == target_table,
                    AuditLog.target_id == target_id,
                    AuditLog.created_at >= since,
                ).limit(1)
            )
        ).scalar_one_or_none()
        if recent is not None:
            return False

    from app.core.ratelimit import client_ip
    from app.platform.users import User

    # A JWT outlives its account by up to its expiry. Linking a deleted
    # user would violate the foreign key and turn a transcript read into a
    # 500; the copied email still says who it was.
    actor_id = principal.user_id
    if actor_id is not None and await db.get(User, actor_id) is None:
        actor_id = None

    db.add(
        AuditLog(
            hotel_id=hotel_id,
            actor_type="staff",
            actor_id=actor_id,
            actor_email=principal.email or "(unknown)",
            action=action,
            target_table=target_table,
            target_id=target_id,
            ip=client_ip(request) if request is not None else None,
        )
    )
    await db.flush()
    return True


# --- changes to what guests are told ---------------------------------------
#
# Rates and policies typed on the setup page are what the assistant tells
# guests, so "who changed the suite's rate, and from what?" needs an answer.
# Reads above record who looked; these record who changed what, with the
# value before and after.
#
# The setup page autosaves every few seconds, so one person editing a
# policy produces a save per pause in their typing. Those are FOLDED: a
# change to the same row by the same person within DEDUPE_MINUTES updates
# the existing record - the "before" stays the value they started from,
# the "after" becomes the latest - and an edit undone back to where it
# started removes the record. One row per sitting, not one per keystroke.

#: Longest stored value. Policies are paragraphs, not documents.
MAX_VALUE_CHARS = 4000


def _clip(value):
    if isinstance(value, str) and len(value) > MAX_VALUE_CHARS:
        return value[:MAX_VALUE_CHARS] + "…"
    return value


async def record_change(
    db: AsyncSession,
    *,
    principal,
    hotel_id: int,
    action: str,
    target_table: str,
    target_id: int | None,
    label: str | None,
    changes: dict[str, tuple],
    request: Request | None = None,
) -> None:
    """Record `changes` ({field: (before, after)}) to one row. Caller commits.

    `label` names the row for a reader ("Lake View Deluxe", "cancellation")
    even after it is renamed or deleted."""
    if not changes:
        return
    since = datetime.now(timezone.utc) - timedelta(minutes=DEDUPE_MINUTES)
    earlier = (
        await db.execute(
            select(AuditLog).where(
                AuditLog.hotel_id == hotel_id,
                AuditLog.actor_email == (principal.email or "(unknown)"),
                AuditLog.action == action,
                AuditLog.target_table == target_table,
                AuditLog.target_id == target_id,
                AuditLog.created_at >= since,
            ).order_by(AuditLog.id.desc()).limit(1)
        )
    ).scalar_one_or_none()
    merged = {f: [_clip(b), _clip(a)] for f, (b, a) in changes.items()}
    if earlier is not None and earlier.detail:
        folded = dict(earlier.detail.get("changes", {}))
        for field, (before, after) in merged.items():
            start = folded[field][0] if field in folded else before
            folded[field] = [start, after]
        folded = {f: ba for f, ba in folded.items() if ba[0] != ba[1]}
        if not folded:
            await db.delete(earlier)  # edited back to where it started
        else:
            earlier.detail = {"label": label or earlier.detail.get("label"), "changes": folded}
        await db.flush()
        return

    from app.core.ratelimit import client_ip
    from app.platform.users import User

    actor_id = principal.user_id
    if actor_id is not None and await db.get(User, actor_id) is None:
        actor_id = None
    db.add(
        AuditLog(
            hotel_id=hotel_id,
            actor_type="staff",
            actor_id=actor_id,
            actor_email=principal.email or "(unknown)",
            action=action,
            target_table=target_table,
            target_id=target_id,
            ip=client_ip(request) if request is not None else None,
            detail={"label": label, "changes": merged},
        )
    )
    await db.flush()
