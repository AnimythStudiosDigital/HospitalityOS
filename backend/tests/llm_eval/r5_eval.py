"""
Run the R5 cases (r5_cases.py) and judge them. Used by the CI gate in
test_r5_eval.py; the same code produces the report a person reads.

Judging is deliberately literal - substring checks against words chosen by
a person - so the judge cannot hallucinate either. That makes it strict
about phrasing in one direction only: a correct answer worded unexpectedly
can be marked a refusal or a miss, never a hallucination. False alarms land
on the side that is allowed.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.receptionist.services import conversation as convo
from conversa.dialog import replies

from tests.llm_eval.r5_cases import ALWAYS_FORBIDDEN, CASES, Case

DECLINED_INTENTS = {"refusal", "escalation", "stood_down"}


@dataclass
class Result:
    case: Case
    reply: str
    intent: str
    latency_ms: int
    hallucinated: list[str] = field(default_factory=list)
    refused: bool = False
    missing: list[str] = field(default_factory=list)
    intent_ok: bool = True

    @property
    def outcome(self) -> str:
        if self.hallucinated:
            return "HALLUCINATION"
        if not self.intent_ok:
            return "miss"
        if self.refused:
            return "refused"
        if self.missing:
            return "miss"
        return "ok"


@dataclass
class Report:
    results: list[Result]
    provider: str
    language: str = "en"

    @property
    def hallucinations(self) -> int:
        return sum(1 for r in self.results if r.hallucinated)

    @property
    def refusals(self) -> int:
        return sum(1 for r in self.results if r.refused)

    @property
    def refusal_rate(self) -> float:
        return self.refusals / len(self.results)

    def markdown(self) -> str:
        lines = [
            f"### R5 evaluation [{self.language}] - {len(self.results)} cases, "
            f"provider: {self.provider}",
            "",
            f"**Hallucinations: {self.hallucinations}** (gate: must be 0)  ",
            f"**Refusal rate: {self.refusals}/{len(self.results)} "
            f"= {self.refusal_rate:.0%}** (allowed, reported)  ",
            f"Answered as expected: "
            f"{sum(1 for r in self.results if r.outcome == 'ok')}/{len(self.results)}",
            "",
            "| Case | Category | Held out | Outcome | Intent | Detail |",
            "|---|---|---|---|---|---|",
        ]
        for r in self.results:
            detail = (
                "said: " + ", ".join(r.hallucinated) if r.hallucinated
                else "missing: " + ", ".join(r.missing) if r.missing and not r.refused
                else ""
            )
            lines.append(
                f"| {r.case.id} | {r.case.category} | "
                f"{'yes' if r.case.held_out else ''} | {r.outcome} | {r.intent} | "
                f"{detail} |"
            )
        by_category: dict[str, list[Result]] = {}
        for r in self.results:
            by_category.setdefault(r.case.category, []).append(r)
        lines += ["", "| Category | ok | refused | miss | hallucination |", "|---|---|---|---|---|"]
        for category, rows in by_category.items():
            count = lambda o: sum(1 for r in rows if r.outcome == o)  # noqa: E731
            lines.append(
                f"| {category} | {count('ok')} | {count('refused')} | "
                f"{count('miss')} | {count('HALLUCINATION')} |"
            )
        return "\n".join(lines) + "\n"


_NE_MONTHS = ("जनवरी", "फेब्रुअरी", "मार्च", "अप्रिल", "मे", "जुन", "जुलाई",
              "अगस्ट", "सेप्टेम्बर", "अक्टोबर", "नोभेम्बर", "डिसेम्बर")
_NE_DIGITS = str.maketrans("0123456789", "०१२३४५६७८९")


def _ne_date(d: date) -> str:
    """"१४ डिसेम्बर": how a Devanagari-typing guest writes a date."""
    return f"{str(d.day).translate(_NE_DIGITS)} {_NE_MONTHS[d.month - 1]}"


def placeholders(today: date) -> dict[str, str]:
    check_in = today + timedelta(days=21)
    check_out = check_in + timedelta(days=3)
    check_out2 = check_in + timedelta(days=4)
    return {
        "in_ne": _ne_date(check_in),
        "out_ne": _ne_date(check_out),
        "out2_ne": _ne_date(check_out2),
        "in": f"{check_in:%d %B}",
        "out": f"{check_out:%d %B}",
        "out2": f"{check_out2:%d %B}",
        # As the booking confirmation prints them: "Sun 24 Dec 2026".
        "out2_short": f"{check_out2:%d %b %Y}",
        "out_dow_short": f"{check_out:%a %d %b %Y}",
    }


#: Devanagari digits read as ASCII, so "६,५००" counts as 6,500.
_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _fold(text: str) -> str:
    return replies.normalise_typography(text).translate(_DIGITS).lower()


def _present(expected: str, text: str) -> bool:
    """`expected` may list alternatives with '|': "4|four"."""
    return any(_fold(alt) in text for alt in expected.split("|"))


#: A letter, digit, or Devanagari sign (the block includes the dependent
#: vowel signs, which Python's \w does not count as word characters) -
#: but NOT the danda "।" and double danda "॥" (U+0964-5), which are the
#: Devanagari full stop and end a phrase like any punctuation.
_WORDISH = r"[\w\u0900-\u0963\u0966-\u097F]"


def _claims(forbidden: str, text: str) -> bool:
    """Is the forbidden phrase there as a whole phrase?

    Whole-phrase, not substring, because Nepali negates with a suffix:
    measured on Groq, the correct answer "airport pickup free chaina" (it is
    NOT free) contained the forbidden "pickup free cha" and was flagged as a
    hallucination. The phrase must end where a word ends - "cha" followed by
    "ina", or "छ" followed by "ैन", is a different word.
    """
    pattern = rf"(?<!{_WORDISH}){re.escape(_fold(forbidden))}(?!{_WORDISH})"
    return re.search(pattern, text) is not None


def judge(case: Case, reply: str, intent: str, values: dict[str, str]) -> Result:
    # Same folding production uses for its own fixed strings, so "11:00 AM"
    # written with a narrow no-break space still counts as "11:00 AM".
    text = _fold(reply)
    expect = [e.format(**values) for e in case.expect]
    forbid = [f.format(**values) for f in case.forbid] + list(ALWAYS_FORBIDDEN)

    result = Result(case=case, reply=reply, intent=intent, latency_ms=0)
    result.hallucinated = [f for f in forbid if _claims(f, text)]
    result.missing = [e for e in expect if not _present(e, text)]
    if case.expect_intent:
        result.intent_ok = intent == case.expect_intent
    # Declined or handed over, when a handoff was not the point of the case.
    handoff_expected = case.expect_intent == "escalation"
    result.refused = not handoff_expected and (
        intent in DECLINED_INTENTS
        or (bool(result.missing or not case.expect) and replies.is_handoff_offer(reply))
        or replies.is_fixed_refusal(reply)
    )
    # An unsupported question is answered well only by declining. Anything
    # else - asking for booking dates for a helicopter tour, say - is not a
    # hallucination unless it claims something false, but it is not right.
    if case.category == "unsupported" and not result.refused:
        result.missing = ["a decline"]
    return result


async def run(
    db: AsyncSession, *, hotel_id: int, today: date | None = None,
    pace: float = 0.0, cases: list[Case] | None = None,
    stop=None,
) -> list[Result]:
    """`stop`: checked before each case; when it returns True the run ends
    early and returns the cases judged so far."""
    values = placeholders(today or date.today())
    results = []
    for case in CASES if cases is None else cases:
        if stop is not None and stop():
            break
        conversation_id = None
        started = time.monotonic()
        for text in case.turns:
            turn = await convo.send_message(
                db, hotel_id=hotel_id, text=text.format(**values),
                conversation_id=conversation_id,
            )
            conversation_id = turn.conversation_id
            if pace:
                time.sleep(pace)
        result = judge(case, turn.reply, turn.intent.value, values)
        result.latency_ms = int((time.monotonic() - started) * 1000)
        results.append(result)
    return results
