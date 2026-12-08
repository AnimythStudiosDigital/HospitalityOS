"""
The website chat widget, as a channel.

A pull channel: the AI's reply goes back on the HTTP response to the
guest's own message, and staff replies are fetched by the widget's polling
(GET /receptionist/conversations/{id}). Nothing is ever pushed, so there is
no delivery to fail and `send` is never called.

The guest is identified by the conversation's access token, checked by the
route before anything reaches here - not by an address on the channel.
"""
from __future__ import annotations

from datetime import datetime, timezone

from conversa.channels.base import ChannelAdapter, InboundMessage, SendResult
from conversa.dialog.models import Channel


class WebAdapter(ChannelAdapter):
    channel = Channel.website
    push = False

    def normalise(
        self, *, hotel_id: int, text: str, conversation_id: int | None
    ) -> InboundMessage:
        return InboundMessage(
            channel=Channel.website,
            hotel_id=hotel_id,
            external_id=None,
            sender_ref=None,
            text=text,
            conversation_id=conversation_id,
            received_at=datetime.now(timezone.utc),
        )

    async def send(self, *, account: str | None, to: str, text: str) -> SendResult:
        # Unreachable by design (push is False); say so if it ever is.
        return SendResult(False, error="the web widget fetches its own messages")
