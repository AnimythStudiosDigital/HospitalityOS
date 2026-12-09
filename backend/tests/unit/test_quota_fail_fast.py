"""
A spent daily quota fails at once; a per-minute limit is still retried.

Measured 9 Dec on Groq's free tier: once the daily token quota was spent,
every call was retried after 1 s and 2 s before falling back, so turns took
9 s for one guest and 37 s at five, and an eval run turned into a keyless
one without stopping. The provider is faked here; the error texts are
Groq's own.
"""
from __future__ import annotations

import pytest

from conversa.core import model_router

DAILY = (
    "Groq request failed: Error code: 429 - {'error': {'message': 'Rate limit "
    "reached for model `openai/gpt-oss-20b` in organization `org_x` service tier "
    "`on_demand` on tokens per day (TPD): Limit 200000, Used 199840, Requested "
    "977. Please try again in 5m52.944s.', 'type': 'tokens', 'code': "
    "'rate_limit_exceeded'}}"
)
PER_MINUTE = (
    "Groq request failed: Error code: 429 - {'error': {'message': 'Rate limit "
    "reached for model `openai/gpt-oss-20b` ... on tokens per minute (TPM): Limit "
    "8000, Used 7900, Requested 977. Please try again in 697ms.'}}"
)


@pytest.fixture(autouse=True)
def fake_fast(monkeypatch):
    calls = []
    monkeypatch.setattr(model_router, "FAST_PROVIDER", "groq")
    monkeypatch.setattr(model_router, "_spent_until", {})
    monkeypatch.setattr(model_router.time, "sleep", lambda s: None)
    errors: list[str] = []

    def handler(system, prompt, *, max_tokens):
        calls.append(prompt)
        if errors:
            raise model_router.ChatError(errors.pop(0))
        return "ok", {}

    monkeypatch.setitem(model_router._FAST_PROVIDERS, "groq", handler)
    return calls, errors


def test_a_spent_daily_quota_is_not_retried(fake_fast):
    calls, errors = fake_fast
    errors.append(DAILY)
    with pytest.raises(model_router.QuotaExhausted) as raised:
        model_router.translate("namaste")
    assert len(calls) == 1, "a daily limit was retried"
    assert 350 < raised.value.until - model_router.time.time() < 355


def test_later_calls_fail_without_a_request(fake_fast):
    calls, errors = fake_fast
    errors.append(DAILY)
    with pytest.raises(model_router.QuotaExhausted):
        model_router.translate("namaste")
    with pytest.raises(model_router.QuotaExhausted):
        model_router.translate("namaste again")
    assert len(calls) == 1
    assert list(model_router.exhausted()) == [f"groq:{model_router.FAST_MODEL}"]


def test_usable_again_once_the_stated_wait_has_passed(fake_fast, monkeypatch):
    calls, errors = fake_fast
    errors.append(DAILY)
    with pytest.raises(model_router.QuotaExhausted):
        model_router.translate("namaste")
    later = model_router.time.time() + 400
    monkeypatch.setattr(model_router.time, "time", lambda: later)
    assert model_router.translate("namaste").text == "ok"
    assert model_router.exhausted() == {}


def test_a_per_minute_limit_is_still_retried(fake_fast):
    calls, errors = fake_fast
    errors.append(PER_MINUTE)
    assert model_router.translate("namaste").text == "ok"
    assert len(calls) == 2
    assert model_router.exhausted() == {}


def test_a_per_minute_wait_longer_than_the_retries_fails_fast(fake_fast):
    calls, errors = fake_fast
    errors.append(PER_MINUTE.replace("697ms", "5.5s"))
    with pytest.raises(model_router.QuotaExhausted):
        model_router.translate("namaste")
    assert len(calls) == 1


def test_a_daily_limit_with_no_stated_wait_is_still_spent(fake_fast):
    calls, errors = fake_fast
    errors.append("Error code: 429 - requests per day (RPD) reached")
    with pytest.raises(model_router.QuotaExhausted):
        model_router.translate("namaste")
    assert len(calls) == 1


def test_other_failures_keep_their_retries(fake_fast):
    calls, errors = fake_fast
    errors.extend(["Error code: 503 - over capacity"] * 2)
    assert model_router.translate("namaste").text == "ok"
    assert len(calls) == 3


@pytest.mark.parametrize(
    "text, seconds",
    [("try again in 5m52.944s", 352.944), ("try again in 697ms", 0.697),
     ("try again in 10h14m52.8s", 36892.8), ("try again in 1m9.12s", 69.12)],
)
def test_stated_wait(text, seconds):
    assert model_router._stated_wait(text) == pytest.approx(seconds)


def test_the_chat_model_falls_back_to_the_passages(monkeypatch):
    monkeypatch.setattr(model_router, "_spent_until", {})
    monkeypatch.setattr(model_router, "CHAT_PROVIDER", "groq")
    monkeypatch.setattr(model_router, "CHAT_FALLBACK", "extractive")
    calls = []

    def handler(system, messages, context):
        calls.append(1)
        raise model_router.ChatError(DAILY)

    monkeypatch.setitem(model_router._CHAT_PROVIDERS, "groq", handler)
    for _ in range(2):
        r = model_router.chat(
            system="s", messages=[{"role": "user", "content": "parking?"}],
            context=["Parking is free for guests."],
        )
        assert r.provider == "extractive" and r.degraded_from == "groq"
    assert len(calls) == 1, "the second turn sent a request to a spent quota"
