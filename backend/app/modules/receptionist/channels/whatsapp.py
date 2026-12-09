"""
WhatsApp Cloud API: the transport, and nothing else.

What Meta sends us, and what this module does with each:

  GET  webhook ?hub.mode=subscribe&hub.verify_token=..&hub.challenge=..
       Once, when the webhook is registered. Echo the challenge if the
       token is ours.
  POST webhook  signed with the app secret (X-Hub-Signature-256).
       `messages`  guest messages     -> InboundMessage, one per message
       `statuses`  delivery callbacks -> DeliveryUpdate (sent, delivered,
                                         read, failed) for OUR messages
       Meta retries a POST it did not get a 200 for, for days, and may
       deliver the same message twice anyway: every message carries an id
       (wamid) and the service stores each id once.

What we send Meta: POST {graph}/{phone_number_id}/messages with a text
body. Free-form text is only allowed within 24 hours of the guest's last
message (the "customer service window"); outside it Meta refuses with
error 131047 and only a pre-approved template may be sent. can_send checks
the window first, so we do not make a call we know will be refused.

Outside the window, if a template is configured, ask_to_reopen sends it:
"{hotel} has replied to your message - tap below or send any message to
see it", with a quick-reply button. The reply itself is held until the
guest writes back (service.py). The button carries REOPEN_PAYLOAD, so a
tap is recognised as "show me", not a question for the assistant.

Nothing here reads hotel data or calls the pipeline: see service.py.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from datetime import datetime, timedelta, timezone

import httpx

from conversa.channels.base import (
    ChannelAdapter,
    DeliveryStatus,
    DeliveryUpdate,
    InboundKind,
    SendCheck,
    SendResult,
)
from conversa.core.config import settings
from conversa.dialog.models import Channel, Conversation

log = logging.getLogger(__name__)

WINDOW = timedelta(hours=24)
#: WhatsApp's limit on one text message body.
MAX_BODY = 4096
#: Seconds before retry n is base * 2**n. A module constant so the tests,
#: which point at a mocked Meta, do not sleep.
BACKOFF_S = 0.5
#: Meta error codes worth retrying: rate limits and temporary trouble.
#: Everything else in 4xx is a refusal that will not change on retry.
_RETRYABLE_CODES = {4, 80007, 130429, 131000, 131016, 131048, 131056, 133004}
_STATUS = {
    "sent": DeliveryStatus.sent,
    "delivered": DeliveryStatus.delivered,
    "read": DeliveryStatus.read,
    "failed": DeliveryStatus.failed,
}
#: Message types with readable text, and where the text is.
_TEXT_OF = {
    "text": lambda m: (m.get("text") or {}).get("body"),
    "button": lambda m: (m.get("button") or {}).get("text"),
    "interactive": lambda m: (
        ((m.get("interactive") or {}).get("button_reply") or {}).get("title")
        or ((m.get("interactive") or {}).get("list_reply") or {}).get("title")
    ),
}
#: A reaction (an emoji on one of our messages) is not a guest asking
#: anything. Stored, not answered, not escalated.
IGNORED_TYPES = {"reaction"}
#: Set on the reopen template's quick-reply button when we send it, and
#: sent back by Meta when the guest taps it.
REOPEN_PAYLOAD = "guestfold:reopen"

#: Tests replace this with httpx.MockTransport: a mocked Meta. Production
#: leaves it None and httpx uses the network.
transport: httpx.AsyncBaseTransport | None = None


def configured() -> bool:
    return bool(
        settings.whatsapp_verify_token and settings.whatsapp_app_secret
        and settings.whatsapp_access_token
    )


def verify_challenge(mode: str | None, token: str | None, challenge: str | None) -> str | None:
    """The challenge to echo, or None when this is not Meta registering us."""
    if (
        mode == "subscribe" and challenge is not None and token
        and hmac.compare_digest(token, settings.whatsapp_verify_token)
    ):
        return challenge
    return None


def signature_valid(body: bytes, header: str | None) -> bool:
    """X-Hub-Signature-256 is "sha256=" + HMAC-SHA256(app secret, raw body).

    Computed over the bytes as received: re-serialising parsed JSON changes
    spacing and key order, and the signature with it.
    """
    if not header or not header.startswith("sha256=") or not settings.whatsapp_app_secret:
        return False
    expected = hmac.new(
        settings.whatsapp_app_secret.encode(), body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(header[len("sha256="):], expected)


def _when(timestamp) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(timestamp), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def parse(payload: dict) -> tuple[list[dict], list[DeliveryUpdate]]:
    """Meta's webhook body -> (guest messages, delivery updates).

    Guest messages come back as plain dicts ready for the channel_inbound
    table, because the hotel is not known here: the service maps
    `channel_account` (the phone_number_id they were sent to) to a hotel.
    Anything malformed is skipped with a log line rather than failing the
    whole delivery - one bad entry must not cost the guest messages beside
    it, and a 4xx would make Meta resend the lot.
    """
    messages: list[dict] = []
    updates: list[DeliveryUpdate] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            account = (value.get("metadata") or {}).get("phone_number_id")
            names = {
                c.get("wa_id"): ((c.get("profile") or {}).get("name"))
                for c in value.get("contacts") or []
            }
            for m in value.get("messages") or []:
                wamid, sender = m.get("id"), m.get("from")
                if not wamid or not sender:
                    log.warning("whatsapp: message without id or sender skipped: %r", m)
                    continue
                kind_name = m.get("type") or "unknown"
                read = _TEXT_OF.get(kind_name)
                text = (read(m) if read else None) or ""
                caption = ""
                if not read:
                    media = m.get(kind_name) or {}
                    caption = media.get("caption") or "" if isinstance(media, dict) else ""
                readable = bool(read and text.strip())
                kind = InboundKind.text if readable else InboundKind.unsupported
                if kind_name == "button" and (
                    (m.get("button") or {}).get("payload") == REOPEN_PAYLOAD
                ):
                    kind = InboundKind.reopen
                messages.append({
                    "external_id": wamid,
                    "channel_account": account,
                    "sender_ref": sender,
                    "profile_name": names.get(sender),
                    "kind": kind.value,
                    "original_type": None if readable else kind_name,
                    "text": text.strip() if readable else caption.strip(),
                    "reply_to": (m.get("context") or {}).get("id"),
                    "sent_at": _when(m.get("timestamp")),
                })
            for st in value.get("statuses") or []:
                status = _STATUS.get(st.get("status"))
                if not st.get("id") or status is None:
                    continue
                errors = st.get("errors") or []
                updates.append(DeliveryUpdate(
                    external_id=st["id"], status=status, at=_when(st.get("timestamp")),
                    error=_describe_error(errors[0]) if errors else None,
                    raw_errors=errors,
                ))
    return messages, updates


def _describe_error(error: dict) -> str:
    code = error.get("code")
    title = error.get("title") or error.get("message") or "error"
    detail = ((error.get("error_data") or {}).get("details")) or ""
    return f"WhatsApp {code}: {title}" + (f" - {detail}" if detail else "")


def _param(text: str) -> str:
    """A template variable as Meta accepts one: no newlines or tabs, no
    more than four spaces in a row, not empty."""
    flat = " ".join(text.split())
    return flat[:200] or "-"


def _parts(text: str) -> list[str]:
    """Split a body longer than WhatsApp allows, at paragraph or line ends
    where possible. Nothing is cut off."""
    parts, rest = [], text
    while len(rest) > MAX_BODY:
        cut = max(rest.rfind("\n\n", 0, MAX_BODY), rest.rfind("\n", 0, MAX_BODY))
        if cut <= 0:
            cut = rest.rfind(" ", 0, MAX_BODY)
        if cut <= 0:
            cut = MAX_BODY
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    parts.append(rest)
    return [p for p in parts if p]


class WhatsAppAdapter(ChannelAdapter):
    channel = Channel.whatsapp
    push = True

    def can_send(self, conversation: Conversation, *, now: datetime) -> SendCheck:
        if not conversation.external_ref:
            return SendCheck(False, "this conversation has no WhatsApp number")
        last = conversation.last_inbound_at
        if last is None or now - last >= WINDOW:
            return SendCheck(
                False,
                "outside WhatsApp's 24-hour window: the guest last wrote more than "
                "24 hours ago, so only an approved template message can be sent",
                reopenable=bool(settings.whatsapp_reopen_template),
            )
        return SendCheck(True)

    async def ask_to_reopen(
        self, *, account: str | None, to: str, hotel_name: str, language: str
    ) -> SendResult:
        """Send the reopen template. `language` is the guest's (Language
        value); the template's own code comes from settings."""
        if not account:
            return SendResult(False, error="this hotel has no WhatsApp number set up")
        if not configured() or not settings.whatsapp_reopen_template:
            return SendResult(False, error="no WhatsApp reopen template is configured")
        codes = settings.whatsapp_reopen_template_languages
        code = codes.get(language) or codes.get("en") or "en"
        return await self._deliver({
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "template",
            "template": {
                "name": settings.whatsapp_reopen_template,
                "language": {"code": code},
                "components": [
                    {"type": "body",
                     "parameters": [{"type": "text", "text": _param(hotel_name)}]},
                    {"type": "button", "sub_type": "quick_reply", "index": "0",
                     "parameters": [{"type": "payload", "payload": REOPEN_PAYLOAD}]},
                ],
            },
        }, account=account)

    async def send(self, *, account: str | None, to: str, text: str) -> SendResult:
        if not account:
            return SendResult(False, error="this hotel has no WhatsApp number set up")
        if not configured():
            return SendResult(False, error="WhatsApp is not configured on this server")
        last: SendResult | None = None
        for part in _parts(text):
            last = await self._send_one(account=account, to=to, body=part)
            if not last.ok:
                return last
        return last or SendResult(False, error="nothing to send")

    async def _send_one(self, *, account: str, to: str, body: str) -> SendResult:
        return await self._deliver({
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            "type": "text",
            "text": {"preview_url": False, "body": body},
        }, account=account)

    async def _deliver(self, payload: dict, *, account: str) -> SendResult:
        """POST one message, retrying what is worth retrying."""
        url = f"{settings.whatsapp_graph_url.rstrip('/')}/{account}/messages"
        headers = {"Authorization": f"Bearer {settings.whatsapp_access_token}"}
        attempts = 0
        result = SendResult(False, error="not sent")
        for attempt in range(settings.whatsapp_send_retries + 1):
            attempts += 1
            result = await self._post(url, payload, headers)
            if result.ok or not result.retryable:
                break
            if attempt < settings.whatsapp_send_retries:
                await asyncio.sleep(BACKOFF_S * 2 ** attempt)
        return SendResult(
            result.ok, external_id=result.external_id, error=result.error,
            retryable=result.retryable, attempts=attempts,
        )

    async def _post(self, url: str, payload: dict, headers: dict) -> SendResult:
        try:
            async with httpx.AsyncClient(
                transport=transport, timeout=settings.whatsapp_send_timeout_s
            ) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            return SendResult(False, error=f"could not reach WhatsApp: {exc!r}", retryable=True)
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code == 200:
            wamid = ((data.get("messages") or [{}])[0]).get("id")
            if wamid:
                return SendResult(True, external_id=wamid)
            return SendResult(False, error="WhatsApp accepted the message but returned no id",
                              retryable=False)
        error = data.get("error") or {}
        retryable = response.status_code >= 500 or response.status_code == 429 or (
            error.get("code") in _RETRYABLE_CODES
        )
        return SendResult(
            False, retryable=retryable,
            error=_describe_error(error) if error else f"WhatsApp HTTP {response.status_code}",
        )
