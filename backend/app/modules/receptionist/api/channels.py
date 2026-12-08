"""
Push-channel webhooks. Public by necessity - Meta calls them - and gated
instead by what only Meta can produce: the verify token at registration,
and an HMAC signature over every POST, made with the app secret.

POST answers 200 once every guest message in the delivery is STORED, even
if answering one failed afterwards: the stored row is retried here and by
`make channels-retry`, and a non-200 would make Meta resend messages we
already have. It answers 500 only when nothing could be stored, which is
exactly when Meta's own retry is the right recovery.
"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from conversa.core.db import get_db
from conversa.dialog.models import Channel
from app.modules.receptionist.channels import service, whatsapp

log = logging.getLogger(__name__)

channels_router = APIRouter(prefix="/channels", tags=["channels"])


def _require_configured() -> None:
    if not whatsapp.configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WhatsApp is not configured on this server.",
        )


@channels_router.get("/whatsapp/webhook", response_class=PlainTextResponse)
async def whatsapp_verify(
    mode: str | None = Query(default=None, alias="hub.mode"),
    token: str | None = Query(default=None, alias="hub.verify_token"),
    challenge: str | None = Query(default=None, alias="hub.challenge"),
):
    """Meta registering the webhook: echo the challenge if the token is ours."""
    _require_configured()
    answer = whatsapp.verify_challenge(mode, token, challenge)
    if answer is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Verification failed.")
    return answer


@channels_router.post("/whatsapp/webhook")
async def whatsapp_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    _require_configured()
    body = await request.body()
    if not whatsapp.signature_valid(body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Bad signature.")
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Not JSON.") from exc

    messages, updates = whatsapp.parse(payload if isinstance(payload, dict) else {})

    # 1. Store. Nothing below runs until this is committed.
    pending = await service.store_inbound(db, Channel.whatsapp, messages)
    applied = await service.apply_delivery_updates(db, updates)
    await db.commit()

    # 2. Answer and deliver, one message at a time, each in its own
    #    transaction. A failure here is recorded on the stored row or the
    #    message, never raised to Meta: the guest's message is safe.
    answered = 0
    for inbound_id in pending:
        try:
            reply_id = await service.process_inbound(db, inbound_id)
            if reply_id is not None:
                await service.deliver(db, reply_id)
            answered += 1
        except Exception:  # noqa: BLE001 - stored; retried later
            log.exception("whatsapp: inbound %s stored but not answered", inbound_id)
            await db.rollback()
    return {"stored": len(messages), "answered": answered, "statuses": applied}
