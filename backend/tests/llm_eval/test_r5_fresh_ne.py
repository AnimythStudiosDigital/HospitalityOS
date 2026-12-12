"""
The fresh Devanagari set (r5_cases_ne_fresh.py): a regression gate.

Written after the keyless Nepali fixes, to check whether R5's Devanagari
number was fitted to the cases it was measured on (it was: 14/32 refused
here against R5's 7/32). Run once more after the matching fix: 10/32
refused, 22/32 as expected, 0 hallucinations. Those are the ceilings below.

It is NOT a tuning target. A change that makes these numbers worse fails
CI; a change aimed at making them better is fitting this set too - write a
third set instead.
"""
from __future__ import annotations

import os

import pytest

from app.demo import load as demo_load
from conversa.core import model_router
from tests.llm_eval import r5_cases_ne_fresh, r5_eval

pytestmark = pytest.mark.asyncio

#: Keyless, 2 Dec 2026. 10 / 22 after the matching fix; 7 / 25 after the
#: gap audit and the one-pass glossary build-out. Tighten them when a
#: general improvement beats them; never loosen them without saying why.
#: Note the 7 / 25 is partly fitted: the three cases it fixed were this
#: set's known failures, and the build-out includes their words.
#: 13 Dec: "as expected" now counts a correct decline (an unsupported
#: question declined) as ok. Same keyless run, re-counted: 25 answered plus
#: the 7 refusals, all correct declines, = 32. Under the new count the old
#: floor would have meant 30 to 32 depending on the refusals, so it is set
#: at the measured 32 rather than kept at a number that now means less.
#: MAX_REFUSED still counts every decline, correct or not.
MAX_REFUSED = 7
MIN_AS_EXPECTED = 32


async def test_fresh_devanagari_no_hallucinations(db):
    loaded = await demo_load.load(db)
    hosted = os.environ.get("RUN_HOSTED_CHAT_EVAL") == "1"
    results = await r5_eval.run(
        db, hotel_id=loaded.hotel_id, pace=2.0 if hosted else 0.0,
        cases=r5_cases_ne_fresh.CASES_NE_FRESH,
    )
    report = r5_eval.Report(
        results=results,
        provider=f"chat={model_router.CHAT_PROVIDER}, fast={model_router.FAST_PROVIDER or 'none'}",
        language="ne_devanagari (fresh set)",
    )
    text = report.markdown()
    print("\n" + text)
    for out in (os.environ.get("R5_REPORT"), os.environ.get("GITHUB_STEP_SUMMARY")):
        if out:
            with open(out, "a", encoding="utf-8") as fh:
                fh.write(text)
    bad = [
        f"{r.case.id}: said {r.hallucinated!r} in {r.reply[:160]!r}"
        for r in report.results if r.hallucinated
    ]
    assert not bad, "hallucinations:\n" + "\n".join(bad)

    if hosted:
        return  # the ceilings are keyless numbers; a hosted model differs run to run
    # The report's own definitions, so the gate and the printed table agree.
    refused = report.refusals
    as_expected = sum(1 for r in report.results if r.outcome == "ok")
    assert refused <= MAX_REFUSED, f"refused {refused}/32, ceiling {MAX_REFUSED}"
    assert as_expected >= MIN_AS_EXPECTED, (
        f"as expected {as_expected}/32, floor {MIN_AS_EXPECTED}"
    )
