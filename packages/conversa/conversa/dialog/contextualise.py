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

FAILURE FALLS BACK TO THE GUEST'S OWN WORDS
-------------------------------------------
Keyless, timeout, provider error or empty output: the query becomes the
guest's previous message followed by this one (guest_context_query) -
never anything the guest did not type. A rewrite identical to the input
means the model judged it standalone, and the original is searched. A
slow rewrite must never be the reason an answer is slow.
"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

from fastapi.concurrency import run_in_threadpool

from conversa.core import model_router
from conversa.dialog import gloss, textmatch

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

# Letters, plus Devanagari letters AND vowel signs. Python's \w does not
# count a vowel sign (ि, ा, ्) as part of a word, so the plain [^\W\d_]+
# cut "कति पर्छ" into "कत / पर / छ": no Nepali word could ever be looked
# up, and "निःशुल्क हो?" counted as five tokens instead of two. The danda
# and Devanagari digits stay excluded.
_WORD = re.compile(r"(?:[^\W\d_]|[\u0900-\u0963\u0971-\u097F])+", re.UNICODE)

#: Measured 1 Dec 2026: the previous wording had only the "do not add"
#: rule and a "repeat it unchanged if it stands on its own" escape hatch.
#: Given "Guest: Do you have parking? ... Guest: is it free?" the model
#: answered "Is it free?" - unchanged, every time - because resolving "it"
#: to "parking" looked like adding words. The heuristic fired, the call
#: succeeded in ~0.5s, and the fragment was still searched with no subject.
#: Resolving a reference is now an explicit instruction, with its source
#: pinned to the GUEST's own earlier words, which keeps the original rule.
REWRITE_SYSTEM = (
    "You rewrite a hotel guest's latest message into ONE standalone "
    "question in English, using the conversation above it for context.\n"
    "\n"
    "Rules:\n"
    "- Resolve references. Replace 'it', 'that', 'they', 'the same', "
    "'one', and fill in a missing subject, with what the GUEST was asking "
    "about earlier. 'Do you have parking?' followed by 'is it free?' "
    "becomes 'Is parking free?'. 'Do you offer airport pickup?' followed "
    "by 'how much?' becomes 'How much is the airport pickup?'.\n"
    "- Use ONLY the words and constraints the GUEST used. If the guest "
    "said 'suite', write 'suite'. Do NOT replace it with a specific room "
    "name the assistant mentioned, and do not add a price, a date, a room "
    "type or a number the guest did not say themselves. Adding a "
    "constraint the guest never stated makes the search find the wrong "
    "thing, which is worse than not rewriting at all.\n"
    "- Output one short question. No preamble, no quotes, no explanation.\n"
    "- Always write the question in English, even when the conversation "
    "is in Nepali.\n"
    "- Repeat the message unchanged ONLY if it already names its own "
    "subject and contains no reference like 'it' or 'that'."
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
    #: True when `query` came from guest_context_query rather than a model:
    #: keyless, or the call failed or came back empty.
    fallback: bool = False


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
    # Longer than the token rule allows, but still names nothing.
    return _is_bare_fragment(text)


#: Words that carry no subject of their own: question words, auxiliaries,
#: articles, pronouns. A fragment made only of these ("how much?") has
#: nothing to search for without the previous question.
_NO_SUBJECT = {
    "how", "much", "many", "what", "when", "where", "which", "who", "why",
    "is", "are", "was", "were", "be", "do", "does", "did", "can", "could",
    "will", "would", "should", "there", "the", "a", "an", "and", "or", "of",
    "it", "its", "that", "this", "they", "them", "those", "these", "one",
    "same", "too", "also", "then", "please", "ok", "okay", "so",
    # romanized nepali: question words, "is", and the verbs a bare price
    # or availability question is made of ("kati parcha?" - how much does
    # it cost?)
    "kati", "ke", "kaha", "kahile", "cha", "chha", "ho", "pani", "tyo", "yo",
    "parcha", "parchha", "lagcha", "lagchha", "huncha", "hunchha", "milcha",
    "milchha", "paincha", "painchha", "ta", "ani", "ra", "ni", "hola",
    # devanagari, the same words
    "कति", "के", "कहाँ", "कहिले", "छ", "हो", "पनि", "त्यो", "यो", "पर्छ",
    "लाग्छ", "हुन्छ", "मिल्छ", "पाइन्छ", "त", "अनि", "र", "नि", "होला",
}

#: Prepositions continue the previous question ("for a single bed" is still
#: about suites). Conjunctions ("and dinner?") usually start a parallel
#: question with its own subject, so they are deliberately not here.
_CONTINUING_PREPOSITIONS = {
    "for", "with", "without", "about", "from", "to", "at", "in", "on", "by",
    "including", "excluding",
}


#: A message this short that names nothing is a follow-up. Four, so a
#: Nepali fragment with its postpositions and verb still counts:
#: "होटलमा नबस्नेलाई कति पर्छ?" (and for someone not staying, how much?).
FRAGMENT_MAX_TOKENS = 4

_NO_SUBJECT_STEMS = {s for w in _NO_SUBJECT for s in textmatch.tokens(w)}
_ATTRIBUTE_STEMS = {s for w in gloss.ATTRIBUTE_WORDS for s in textmatch.tokens(w)}


def _has_own_subject(text: str) -> bool:
    """Does the message name something to search for?

    Not "is every word on a list of empty words": that enumerated R5's own
    fragments, and a fresh set's "कति बजेसम्म?", "त्यसको कति?" and "उसको
    पैसा लाग्छ?" each had a word the list lacked. Instead:

      * A Nepali word counts only if the glossary knows it as a TOPIC - a
        room, breakfast, parking. An ATTRIBUTE (price, time, free) asks
        about something else, and a word the glossary does not know (a
        pronoun like उसको, a verb) is not evidence of a subject.
      * A Latin-script word counts unless it is a grammar word or an
        attribute: "suite", "dinner" and "parking" are subjects; "how",
        "much", "time" and "free" are not.
    """
    if gloss.topics(text):
        return True
    for word in textmatch.tokens(text):
        if textmatch.is_devanagari(word):
            continue
        if word in _NO_SUBJECT_STEMS or word in _ATTRIBUTE_STEMS:
            continue
        glossed = gloss.english_glosses(word)
        if glossed and set(glossed) <= gloss.ATTRIBUTE_WORDS:
            continue  # a Romanized attribute: "baje" (o'clock), "bhada" (rent)
        return True
    return False


def _is_bare_fragment(text: str) -> bool:
    return (
        0 < len(textmatch.tokens(text)) <= FRAGMENT_MAX_TOKENS
        and not _has_own_subject(text)
    )


def _lacks_its_own_subject(text: str) -> bool:
    words = _tokens(text)
    if not words:
        return False
    if words[0] in _CONTINUING_PREPOSITIONS:
        return True
    if any(w in _DEMONSTRATIVES for w in words):
        return True
    return _is_bare_fragment(text)


def guest_context_query(text: str, history: list[dict]) -> str:
    """The model-free version: the guest's previous message, then this one.

    "Do you have parking? is it free?" retrieves the parking passage;
    "is it free?" alone retrieves nothing. Uses only the guest's own words,
    so it cannot invent a constraint - the rule the model rewrite is held
    to. Without this a keyless deployment, or any turn where the model call
    failed, searched every follow-up fragment with no subject at all.

    ONLY when the fragment has no subject of its own. Measured on R5:
    prepending "What time is breakfast?" to "and dinner until when?" pulled
    retrieval back to breakfast and lost an answer that the fragment alone
    found. "Dinner" was already a subject.
    """
    if not _lacks_its_own_subject(text):
        return text
    previous = next(
        (
            h["content"] for h in reversed(history)
            if h.get("role") != "assistant" and h.get("content")
        ),
        None,
    )
    return f"{previous} {text}" if previous else text


def _fallback(text: str, history: list[dict], **kw) -> "Contextualisation":
    query = guest_context_query(text, history)
    return Contextualisation(query=query, fallback=query != text, **kw)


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
        return _fallback(text, history)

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
        return _fallback(text, history, degraded_from=model_router.FAST_PROVIDER)

    if not (result.text or "").strip():
        # Said nothing useful: fall back as if the call had failed.
        return _fallback(text, history, telemetry=result)
    rewritten = _clean(result.text, text)
    if rewritten is None:
        # The model judged the message standalone. Trusted: the heuristic
        # errs towards rewriting, so this is where its false positives
        # ("wifi password?") are filtered out.
        return Contextualisation(query=text, telemetry=result)
    return Contextualisation(
        query=rewritten, rewritten=rewritten, telemetry=result
    )
