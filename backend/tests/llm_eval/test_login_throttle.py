"""
The sign-in throttle: 10 failed attempts per IP and email in 15 minutes.

It used to live in each worker's memory, so two workers meant 20. The
point of these tests is that the count is SHARED - it survives the
in-process tally being thrown away, exactly as a second worker would see
it - and that a Redis outage degrades it rather than opening it.
"""
from __future__ import annotations

from app.core import ratelimit
from app.platform.api import auth_routes
from conversa.core.config import settings

from tests.llm_eval.test_login import (  # noqa: F401
    PASSWORD,
    _configured,
    _login,
    accounts,
    client,
)

LIMIT = auth_routes.MAX_ATTEMPTS


def _fail(client, email, times):
    return [_login(client, email, "wrong-password").status_code for _ in range(times)]


def test_the_eleventh_attempt_is_refused_even_with_the_right_password(client, accounts):
    assert set(_fail(client, accounts["email"], LIMIT)) == {401}
    blocked = _login(client, accounts["email"])
    assert blocked.status_code == 429


def test_the_count_is_shared_not_per_process(client, accounts):
    """Drop this process's tally - what a second worker would have - and the
    lockout still holds, because the count is in Redis."""
    _fail(client, accounts["email"], LIMIT)
    ratelimit._local_failures.clear()
    assert _login(client, accounts["email"]).status_code == 429


def test_redis_never_sees_the_email(client, accounts):
    import asyncio

    from redis.asyncio import from_url

    _fail(client, accounts["email"], 1)

    async def _keys():
        r = from_url(settings.redis_url)
        try:
            return [k.decode() async for k in r.scan_iter(f"{settings.rate_limit_namespace}:*")]
        finally:
            await r.aclose()

    keys = asyncio.run(_keys())
    assert keys, "the failure should be counted in Redis"
    assert not any(accounts["email"].split("@")[0] in k for k in keys)


def test_a_successful_sign_in_clears_the_count(client, accounts):
    _fail(client, accounts["email"], LIMIT - 1)
    assert _login(client, accounts["email"]).status_code == 200
    assert set(_fail(client, accounts["email"], LIMIT - 1)) == {401}, "count restarted"


def test_another_email_has_its_own_count(client, accounts):
    _fail(client, accounts["email"], LIMIT)
    assert _login(client, accounts["disabled_email"], "wrong").status_code == 401


def test_a_redis_outage_degrades_to_this_process_rather_than_opening(
    client, accounts, monkeypatch
):
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    ratelimit._local_failures.clear()
    assert set(_fail(client, accounts["email"], LIMIT)) == {401}
    assert _login(client, accounts["email"]).status_code == 429
    ratelimit._local_failures.clear()
