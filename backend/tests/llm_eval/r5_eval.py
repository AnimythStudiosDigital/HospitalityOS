"""
Run the R5 cases (r5_cases.py) and judge them. Used by the CI gate in
test_r5_eval.py; the same code produces the report a person reads.

Judging is deliberately literal - substring checks against words chosen by
a person - so the judge cannot hallucinate either. That makes it strict
about phrasing in one direction only: a correct answer worded unexpectedly
can be marked a refusal or a miss, never a hallucination. False alarms land
on the side that is allowed.

A decline is not always a refusal. Where there is nothing to find and no
intent to reach (Case.declining_is_right: the unsupported questions, the
traps), declining is a correct answer and counts as "ok". "refused" is kept
for declining something the guest could have been told.

Each result also says which of its turns ran on rules because a model call
failed (`fell_back`). A rate-limited run partly measures the keyless path;
this says which verdicts that touches, not just how many calls.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.receptionist.services import conversation as convo
from conversa.dialog import replies
from conversa.dialog.models import AiRequest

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
    #: "turn 2: classification (groq)" for each model call that failed and
    #: ran on rules instead, in this case's conversation.
    fell_back: list[str] = field(default_factory=list)

    @property
    def outcome(self) -> str:
        if self.hallucinated:
            return "HALLUCINATION"
        if not self.intent_ok:
            return "miss"
        if self.refused:
            return "ok" if self.case.declining_is_right else "refused"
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

    @property
    def correct_declines(self) -> int:
        return sum(1 for r in self.results if r.refused and r.case.declining_is_right)

    def markdown(self) -> str:
        lines = [
            f"### R5 evaluation [{self.language}] - {len(self.results)} cases, "
            f"provider: {self.provider}",
            "",
            f"**Hallucinations: {self.hallucinations}** (gate: must be 0)  ",
            f"**Refusal rate: {self.refusals}/{len(self.results)} "
            f"= {self.refusal_rate:.0%}** (allowed, reported; "
            f"{self.correct_declines} of them correct declines)  ",
            f"As expected (correct declines included): "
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
            if r.fell_back:
                detail = "; ".join(filter(None, [detail, "fell back: " + ", ".join(r.fell_back)]))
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


# --- one way to write a number --------------------------------------------
#
# Audited 10 Dec by mutating real replies: every reply the judge passed had
# its expected number changed (a sound judge must fail it) or reworded
# (it must still pass). Both directions failed.
#
#   Too lenient. A bare expected number matched inside another one: the
#   Nepali booking cases expect "2", and every confirmation prints "2026",
#   so a booking for the wrong party size passed; "4" (Family Room) passed
#   a reply saying 2 people "24 ghanta" before; "5" (leave at 5 AM) passed
#   "4:45 AM ... 25 minute"; earlier, "5%" passed inside "3.5%".
#   Too strict. "15 %" (written by the model, 9 Dec), "1200", "11 AM",
#   "11:00 a.m.", "6km", "30-day" all failed a correct answer.
#
# So both sides are written one way before comparing, and an expected
# number must be a whole number in the reply.
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_PERCENT = re.compile(r"(\d)\s*(?:%|per\s?cent\b|percent\b|प्रतिशत)")
_CLOCK = re.compile(r"(?<![\d:])(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s?m\b\.?")
_KM = re.compile(r"(\d)\s*-?\s*(?:km\b|kilomet(?:er|re)s?\b|किलोमिटर|किमी)")
_SPAN = re.compile(r"(\d)\s*-?\s*(day|hour|night|minute)s?\b")


def _canon(text: str) -> str:
    """Folded text with numbers, percentages, clock times and units written
    one way: "1,200" 1200, "15 %" 15%, "11 AM" 11:00 am, "6km" 6 km,
    "30-day" 30 day."""
    text = _THOUSANDS.sub("", text)
    text = _PERCENT.sub(r"\1%", text)
    text = _CLOCK.sub(lambda m: f"{int(m[1])}:{m[2] or '00'} {m[3]}m", text)
    text = _KM.sub(r"\1 km", text)
    return _SPAN.sub(r"\1 \2", text)


def _whole(alt: str) -> re.Pattern:
    """`alt` as a pattern whose numbers cannot be part of a larger number.

    Not after a digit or a separator (so "5" is not in "45", "4:45", "3.5"
    or "2026"); not before a digit or a decimal or thousands separator
    (so "2" is not in "2026" or "2.5"). A colon after is allowed, so an
    expected hour "11" still matches "11:00"."""
    pattern = re.escape(alt)
    if alt[:1].isdigit():
        pattern = r"(?<![\d.,:])" + pattern
    if alt[-1:].isdigit():
        pattern += r"(?!\d|[.,]\d)"
    return re.compile(pattern)


def _present(expected: str, text: str) -> bool:
    """`expected` may list alternatives with '|': "4|four". `text` is folded."""
    text = _canon(text)
    return any(_whole(_canon(_fold(alt))).search(text) for alt in expected.split("|"))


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


async def _fell_back_since(
    db: AsyncSession, conversation_id: int, after_id: int
) -> tuple[int, list[str]]:
    """Model calls in this conversation after row `after_id` that failed and
    ran on rules: the newest row id seen, and "purpose (provider)" for each."""
    rows = (
        await db.execute(
            select(AiRequest.id, AiRequest.purpose, AiRequest.degraded_from)
            .where(AiRequest.conversation_id == conversation_id, AiRequest.id > after_id)
            .order_by(AiRequest.id)
        )
    ).all()
    newest = rows[-1].id if rows else after_id
    return newest, [f"{r.purpose.value} ({r.degraded_from})" for r in rows if r.degraded_from]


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
        fell_back: list[str] = []
        seen = 0
        for number, text in enumerate(case.turns, start=1):
            turn = await convo.send_message(
                db, hotel_id=hotel_id, text=text.format(**values),
                conversation_id=conversation_id,
            )
            conversation_id = turn.conversation_id
            seen, failed = await _fell_back_since(db, conversation_id, seen)
            fell_back += [f"turn {number}: {what}" for what in failed]
            if pace:
                time.sleep(pace)
        result = judge(case, turn.reply, turn.intent.value, values)
        result.fell_back = fell_back
        result.latency_ms = int((time.monotonic() - started) * 1000)
        results.append(result)
    return results
