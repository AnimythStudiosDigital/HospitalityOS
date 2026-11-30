"""
Turn a follow-up fragment into a question retrieval can actually use.

THE FAILURE THIS FIXES, from a real transcript:

    guest: what are the rates for suites
    bot:   The Executive Suite is NPR 16,000 per night, up to three guests.
    guest: for a single bed
    bot:   I do not have that information in this hotel's knowledge base...

The guest is still asking about suites. We sent the literal string "for a
single bed" to the retriever - three words, no subject, and an embedding
that means almost nothing. Hybrid retrieval does not save this either:
"single" and "bed" are ordinary words with low IDF, so the lexical half
has nothing rare to grab.

WHEN IT RUNS
------------
Heuristics first, a model only if they fire. Most turns are standalone
questions and must not pay for this. The cheap tests, in order:

  * no prior assistant turn        -> never rewrite, there is no context
  * a fragment opener              -> "what about", "is that", "and for"
  * opens with a preposition or
    conjunction                    -> "for a single bed", "and breakfast?"
  * three tokens or fewer          -> "the cheaper one", "is it cheaper"
  * a demonstrative in a short
    message                        -> "the same for two nights"

Length alone cannot do this: "what time is check out" is five tokens and
standalone, while "do you allow pets" is four and also standalone. The
leading-word and demonstrative rules carry the distinction, and the word
lists cover English and romanized Nepali well and Devanagari less well -
see _DEMONSTRATIVES.

IT REWRITES INTO ENGLISH, AND THAT IS THE POINT
-----------------------------------------------
Retrieval expects English (Slice B measured a native Devanagari question
at 0.17 untranslated against 0.52 translated). The obvious pipeline is
rewrite -> translate -> retrieve, which spends TWO fast-tier calls before
a single passage is fetched, on top of the chat call. That is the version
that breaks NFR-1.

So the rewrite emits English directly. On a Nepali turn it REPLACES the
translate step rather than preceding it:

    English fragment   1 call today -> 2   (+~0.5-0.9s)
    Nepali  fragment   2 calls today -> 2  (no change)

Translating first would also be lossy in exactly the wrong way: rendering
"एक जनाको लागि" as "for one person" produces three contextless English
words, so you would spend a call and still need a second one to fix what
the first could not.

FAILURE IS ALWAYS THE ORIGINAL
------------------------------
Timeout, provider error, empty output, or a rewrite identical to the
input - every one of them falls back to the guest's own words, silently.
A slow rewrite must never be the reason an answer is slow, and when this
degrades it degrades to exactly the behaviour that shipped before it
existed.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from fastapi.concurrency import run_in_threadpool

from conversa.core import model_router

#: Opening words that mean "this continues the previous sentence".
#:
#: Prepositions and conjunctions ONLY. Question words are deliberately
#: absent: "what", "how", "is" and "do" START standalone questions, and an
#: earlier version that included them fired on "What time is check-out?"
#: and "Do you allow pets in the rooms?" - most of the traffic, each one a
#: wasted call. The fragment forms of those words are two-word openers and
#: live in _LEADING_PHRASES instead.
_LEADING = {
    # english
    "for", "and", "or", "but", "with", "without", "about", "from", "to",
    "at", "in", "on", "by", "plus", "also", "then", "including", "excluding",
    # romanized nepali
    "ra", "ani", "ta", "vane", "bhane",
}

#: Multi-word openers that are fragments even when longer than the token
#: limit. "what about the cottage for four people" is eight tokens and
#: still a follow-up.
_LEADING_PHRASES = (
    "what about", "how about", "is that", "are those", "does that",
    "and for", "and what", "what if", "and the", "or the",
)

#: Words that point at something said earlier. Present with no other
#: subject, the message cannot be searched on its own.
#:
#: The Devanagari entries are the common ones and the coverage here is
#: honestly weaker than for English - the token-count rule is what catches
#: most Devanagari fragments, not this list.
_DEMONSTRATIVES = {
    # english
    "that", "this", "those", "these", "it", "them", "same", "one", "ones",
    "cheaper", "bigger", "smaller", "other", "another",
    # romanized nepali
    "tyo", "yo", "tyahi", "uhi", "tini",
    # devanagari
    "त्यो", "यो", "त्यही", "उही", "तिनी", "तेस्तै",
}

#: At or below this many tokens a message is a fragment whatever its
#: words. Three, not five: "what time is check out" is five tokens and
#: perfectly standalone, while "the cheaper one" and "is it cheaper" are
#: three and are not. Length alone cannot separate "do you allow pets"
#: (four, standalone) from "for a single bed" (four, fragment) - the
#: leading-word and demonstrative rules carry that distinction.
SHORT_FRAGMENT_TOKENS = 3

#: A demonstrative only implies a fragment in a SHORT message. "Is that
#: with breakfast" is a follow-up; a long sentence that happens to contain
#: "that" usually is not.
DEMONSTRATIVE_MAX_TOKENS = 8

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)

REWRITE_SYSTEM = (
    "You rewrite a hotel guest's latest message into ONE standalone "
    "question in English, using the conversation above it for context.\n"
    "\n"
    "Rules:\n"
    "- Use ONLY the words and constraints the GUEST used. If the guest "
    "said 'suite', write 'suite'. Do NOT replace it with a specific room "
    "name the assistant mentioned, and do not add a price, a date, a room "
    "type or a number the guest did not say themselves. Adding a "
    "constraint the guest never stated makes the search find the wrong "
    "thing, which is worse than not rewriting at all.\n"
    "- Output one short question. No preamble, no quotes, no explanation.\n"
    "- Always write the question in English, even when the conversation "
    "is in Nepali.\n"
    "- If the guest's message already stands on its own, repeat it "
    "unchanged."
)


@dataclass(frozen=True)
class Contextualisation:
    """What to search with, and how we got there."""

    #: The text to hand to retrieval. The original when nothing was done.
    query: str
    #: The rewritten standalone question, or None when the original stands.
    #: None is also what a failure looks like - deliberately indistinguishable
    #: to the caller, which has nothing different to do either way.
    rewritten: str | None = None
    telemetry: model_router.ChatResult | None = None
    #: Names the provider when a call was attempted and failed. None when
    #: no call was made, so a keyless deployment is not reported as degraded.
    degraded_from: str | None = None


def _tokens(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def needs_rewrite(text: str, *, has_history: bool) -> bool:
    """Cheap test for "this cannot be searched on its own".

    Deliberately errs towards rewriting: a needless rewrite of a standalone
    question costs one fast call and returns the question unchanged, while
    a missed fragment costs the guest a wrong answer.
    """
    if not has_history:
        # Nothing to resolve a reference against. The first message in a
        # conversation is standalone by definition.
        return False

    stripped = text.strip().lower()
    if not stripped:
        return False

    if any(stripped.startswith(p) for p in _LEADING_PHRASES):
        return True

    words = _tokens(stripped)
    if not words:
        return False
    if words[0] in _LEADING:
        return True
    if len(words) <= SHORT_FRAGMENT_TOKENS:
        return True
    if (
        any(w in _DEMONSTRATIVES for w in words)
        and len(words) <= DEMONSTRATIVE_MAX_TOKENS
    ):
        return True
    return False


def _format_history(history: list[dict], turns: int) -> str:
    recent = [h for h in history if h.get("content")][-turns:]
    lines = []
    for turn in recent:
        who = "Assistant" if turn.get("role") == "assistant" else "Guest"
        lines.append(f"{who}: {turn['content']}")
    return "\n".join(lines)


def _clean(raw: str, original: str) -> str | None:
    """Take the first line, strip quoting, reject the useless answers."""
    text = (raw or "").strip()
    if not text:
        return None
    text = text.split("\n", 1)[0].strip()
    text = text.strip('"').strip("'").strip()
    if not text:
        return None
    if text.lower() == original.strip().lower():
        # The model decided it already stood alone. Same outcome as not
        # rewriting, so say so rather than storing a redundant copy.
        return None
    return text


async def contextualise(
    text: str,
    *,
    history: list[dict],
    turns: int = 4,
    timeout: float = 2.0,
) -> Contextualisation:
    """Rewrite `text` into a standalone English question, or give up.

    Never raises. Every failure path returns the original.
    """
    if not model_router.fast_available():
        # Keyless deployment. Not degradation - it is configured this way.
        return Contextualisation(query=text)

    prompt = (
        "Conversation so far:\n"
        f"{_format_history(history, turns)}\n\n"
        f"Guest's latest message: {text}\n\n"
        "Standalone question in English:"
    )

    try:
        # wait_for bounds how long WE wait. It cannot cancel the blocking
        # SDK call underneath, which finishes into a thread nobody reads -
        # the alternative is no timeout at all, and _fast_call sleeps
        # between retries, so an unbounded wait is a real risk.
        result = await asyncio.wait_for(
            run_in_threadpool(
                model_router._fast_call,
                REWRITE_SYSTEM,
                prompt,
                # 160, not 64. A reasoning model spends its budget on
                # thinking before it emits anything, and the rewrite
                # prompt measured at ~84 completion tokens at low effort -
                # so 64 truncated to empty on every call while looking
                # like "no rewrite needed".
                max_tokens=160,
            ),
            timeout=timeout,
        )
    except Exception:  # noqa: BLE001
        # Deliberately everything: TimeoutError, ChatError, a provider SDK
        # raising something undocumented. This step is an optimisation, and
        # no failure of an optimisation may cost the guest their answer.
        return Contextualisation(
            query=text, degraded_from=model_router.FAST_PROVIDER
        )

    rewritten = _clean(result.text, text)
    if rewritten is None:
        return Contextualisation(query=text, telemetry=result)
    return Contextualisation(
        query=rewritten, rewritten=rewritten, telemetry=result
    )
