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
from collections import defaultdict, deque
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


async def close_client() -> None:
    """Close this event loop's Redis client. Called at app shutdown, so its
    sockets are not left for garbage collection to close on a dead loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    client = _clients.pop(loop, None)
    if client is not None:
        await client.aclose()


def client_ip(request: Request) -> str:
    """The caller's address.

    In production uvicorn runs with --proxy-headers behind Traefik, which
    discards any X-Forwarded-For a client sends and writes the real one, so
    request.client is the visitor rather than the proxy. See
    backend/Dockerfile.prod.
    """
    return request.client.host if request.client else "unknown"


def _now() -> int:
    """The limiter's clock. A function so tests can stop it: a test that
    sends N requests and expects the N+1th refused fails whenever the
    requests straddle a window boundary, because the count starts again."""
    return int(time.time())


@dataclass(frozen=True)
class Verdict:
    """What counting one hit found."""

    #: Seconds until every rule that refused has a fresh window; 0 = allowed.
    retry_after: int = 0
    #: This hit is the first one some rule refused in its current window.
    #: Lets a caller that cannot answer 429 (a webhook) tell the sender
    #: once rather than on every message.
    first_refusal: bool = False

    @property
    def allowed(self) -> bool:
        return self.retry_after == 0


async def enforce(*rules: Rule) -> None:
    """Count one hit against every rule; 429 if any is over its limit.

    Every rule is counted even when an earlier one already failed, so a
    client hammering one conversation still uses up its per-IP allowance.
    """
    verdict = await check(*rules)
    if not verdict.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=TOO_FAST,
            headers={"Retry-After": str(verdict.retry_after)},
        )


async def check(*rules: Rule) -> Verdict:
    """Count one hit against every rule and say whether it is allowed.
    Same counting as `enforce`, for callers that must not raise."""
    if not settings.rate_limit_enabled:
        return Verdict()

    now = _now()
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
        return Verdict()

    retry_after = 0
    first = False
    for i, (rule, window_start) in enumerate(keys):
        count = results[i * 2]
        if count > rule.limit:
            retry_after = max(retry_after, window_start + rule.window - now, 1)
            first = first or count == rule.limit + 1
    return Verdict(retry_after=retry_after, first_refusal=first)


# --- failure counters (the login throttle) ----------------------------------
#
# Unlike the chat limits above, these protect a password, so a Redis outage
# must not switch them off. It falls back to a per-process count instead -
# the old behaviour, weaker with two workers (each keeps its own), but never
# open. Counts made during an outage stay in that process.

_local_failures: dict[str, deque[float]] = defaultdict(deque)


def _failure_key(name: str, subject: str) -> str:
    return f"{settings.rate_limit_namespace}:{name}:{subject}"


async def failures(name: str, subject: str, *, window: int) -> int:
    """Failures for `subject` in the current window."""
    try:
        value = await _client().get(_failure_key(name, subject))
        return int(value or 0)
    except Exception as exc:  # noqa: BLE001
        log.warning("failure counter on Redis unavailable, using this process: %s", exc)
        bucket = _local_failures[_failure_key(name, subject)]
        cutoff = time.monotonic() - window
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return len(bucket)


async def record_failure(name: str, subject: str, *, window: int) -> None:
    """Count one failure. The window starts at the first failure."""
    key = _failure_key(name, subject)
    try:
        pipe = _client().pipeline(transaction=False)
        pipe.incr(key)
        pipe.expire(key, window, nx=True)
        await pipe.execute()
    except Exception as exc:  # noqa: BLE001
        log.warning("failure counter on Redis unavailable, using this process: %s", exc)
        _local_failures[key].append(time.monotonic())


async def clear_failures(name: str, subject: str) -> None:
    key = _failure_key(name, subject)
    _local_failures.pop(key, None)
    try:
        await _client().delete(key)
    except Exception:  # noqa: BLE001
        pass
