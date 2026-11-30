"""
Fixed-window rate limits, counted in Redis.

WHY REDIS, not an in-process dict: production runs two uvicorn workers, and
an in-process counter gives each its own allowance - the real ceiling would
be double the configured one, and every restart would reset it. Redis is
already in the stack and shared by every worker.

WHY FIXED WINDOWS: one INCR and one EXPIRE per rule, no scripts, nothing to
get subtly wrong. The cost is that a burst straddling a window boundary can
reach twice the limit for a moment. For "stop a script from running up the
model bill" that is irrelevant; the limits here are ceilings, not quotas.

FAILS OPEN. If Redis is unreachable the request is allowed and a warning is
logged. This protects a cost, not a secret: refusing every guest because a
cache is down would do the hotel more harm than an unmetered hour. The
security boundaries (staff auth, conversation tokens) do not depend on it.
"""
from __future__ import annotations

import asyncio
import logging
import time
import weakref
from dataclasses import dataclass

from fastapi import HTTPException, Request, status
from redis.asyncio import Redis, from_url

from conversa.core.config import settings

log = logging.getLogger(__name__)

#: What a guest sees. The widget shows the detail string as-is.
TOO_FAST = (
    "You're sending messages faster than we can answer. Please wait a "
    "moment and try again."
)


@dataclass(frozen=True)
class Rule:
    """At most `limit` hits per `window` seconds for one subject."""

    name: str
    subject: str
    limit: int
    window: int


# One client per event loop. A redis.asyncio connection is bound to the loop
# that opened it, and the test client runs the app on a loop of its own, so a
# single module-level client would fail there with "attached to a different
# loop". Weak keys, so a finished loop takes its client with it.
_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Redis]" = (
    weakref.WeakKeyDictionary()
)


def _client() -> Redis:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None:
        client = from_url(
            settings.redis_url, socket_timeout=0.5, socket_connect_timeout=0.5
        )
        _clients[loop] = client
    return client


def client_ip(request: Request) -> str:
    """The caller's address.

    In production uvicorn runs with --proxy-headers behind Traefik, which
    discards any X-Forwarded-For a client sends and writes the real one, so
    request.client is the visitor rather than the proxy. See
    backend/Dockerfile.prod.
    """
    return request.client.host if request.client else "unknown"


async def enforce(*rules: Rule) -> None:
    """Count one hit against every rule; 429 if any is over its limit.

    Every rule is counted even when an earlier one already failed, so a
    client hammering one conversation still uses up its per-IP allowance.
    """
    if not settings.rate_limit_enabled:
        return

    now = int(time.time())
    try:
        pipe = _client().pipeline(transaction=False)
        keys = []
        for rule in rules:
            window_start = now - now % rule.window
            key = (
                f"{settings.rate_limit_namespace}:{rule.name}:"
                f"{rule.subject}:{window_start}"
            )
            keys.append((rule, window_start))
            pipe.incr(key)
            # NX: set the expiry once, when the window's key is created.
            pipe.expire(key, rule.window + 5, nx=True)
        results = await pipe.execute()
    except Exception as exc:  # noqa: BLE001 - any Redis failure fails open
        log.warning("rate limiter unavailable, allowing request: %s", exc)
        return

    retry_after = 0
    for i, (rule, window_start) in enumerate(keys):
        count = results[i * 2]
        if count > rule.limit:
            retry_after = max(retry_after, window_start + rule.window - now)
    if retry_after:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=TOO_FAST,
            headers={"Retry-After": str(max(retry_after, 1))},
        )
