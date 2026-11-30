"""
R5 gate: the evaluation against the Juniper House demo, in English,
Romanized Nepali and Devanagari - the same 32 situations in each.

FAILS THE BUILD ON ANY HALLUCINATION. Refusals are allowed and reported:
a receptionist that says "let me get a colleague" too often is a tuning
problem; one that invents a free airport transfer is a broken product.

Keyless by default, as every CI run is - deterministic and free, and what
production degrades to when the model quota runs out. To evaluate a hosted
model too (billed against your provider, if it bills):

    RUN_HOSTED_CHAT_EVAL=1 make eval-r5

The report is printed, and appended to the GitHub Actions job summary when
running there.
"""
from __future__ import annotations

import os

import pytest

from app.demo import load as demo_load
from conversa.core import model_router

from tests.llm_eval import r5_cases, r5_cases_ne, r5_eval

pytestmark = pytest.mark.asyncio


LANGUAGES = {
    "en": r5_cases.CASES,
    "ne_romanized": r5_cases_ne.CASES_NE_ROMANIZED,
    "ne_devanagari": r5_cases_ne.CASES_NE_DEVANAGARI,
}


@pytest.mark.parametrize("language", list(LANGUAGES))
async def test_r5_no_hallucinations(db, language):
    loaded = await demo_load.load(db)
    hosted = os.environ.get("RUN_HOSTED_CHAT_EVAL") == "1"
    results = await r5_eval.run(
        db, hotel_id=loaded.hotel_id, pace=2.0 if hosted else 0.0,
        cases=LANGUAGES[language],
    )
    report = r5_eval.Report(
        results=results,
        provider=f"chat={model_router.CHAT_PROVIDER}, fast={model_router.FAST_PROVIDER or 'none'}",
        language=language,
    )

    text = report.markdown()
    print("\n" + text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    out = os.environ.get("R5_REPORT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(text)

    bad = [
        f"{r.case.id}: said {r.hallucinated!r} in {r.reply[:160]!r}"
        for r in report.results if r.hallucinated
    ]
    assert not bad, "hallucinations:\n" + "\n".join(bad)
