"""
Matching what a guest typed against short hand-written vocabulary.

The keyless rules - asking for a person, spotting a follow-up fragment,
"are you a person?", the retrieval glossary - each matched exact strings
against their own short list. On a fresh Devanagari set (2 Dec 2026, run
once) that was the common failure: "लुगा धुन" missed the entry "लुगा धुने",
"मान्छे बोलाइदिनुस्" missed because the list wanted "मान्छेसँग", and one
extra word ("साँच्चैको") broke "तपाईं मान्छे हो". The lists were not short of
words; the matching was too literal for how Nepali is written.

So every list now goes through the same three steps, applied identically
to the list entry and to the guest's text:

  1. FOLD spellings that guests use interchangeably. Devanagari: long and
     short vowels (ी/ि, ू/ु), the nasal marks (ँ, ं), श/ष/स, nukta and
     visarga. Romanized: chh/ch, x/ch ("xa" = "cha"), doubled vowels.
  2. STEM: Nepali attaches postpositions to the noun ("कोठामा", "manchelai")
     or writes them apart ("kotha ma"). Both reduce to the noun, and a
     postposition standing alone is dropped. The plural हरू/haru likewise.
  3. MATCH a list token against a text token when they are equal, when the
     text word starts with the list word (an inflection: "बोलाइदिनुस्" is
     "बोला" + ending), or when the text word is the list word with up to two
     final letters missing ("धुन" for "धुने"). A phrase matches with at most
     one extra word inside it.

Nothing here is a vocabulary: it is how vocabulary is compared.
"""
from __future__ import annotations

import re
import unicodedata

# Letters, plus Devanagari letters and vowel signs (Python's \w drops the
# signs). Danda and Devanagari digits are not part of a word.
_WORD = re.compile(r"(?:[^\W\d_]|[ऀ-ॣॱ-ॿ])+", re.UNICODE)
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")

_DEV_FOLD = str.maketrans({
    "ी": "ि", "ू": "ु", "ई": "इ", "ऊ": "उ",
    "श": "स", "ष": "स",
    "ँ": None, "ं": None, "़": None, "ः": None, "ऽ": None,
})
_ROM_FOLDS = (("chh", "ch"), ("x", "ch"), ("aa", "a"), ("ee", "i"), ("oo", "u"),
              ("sh", "s"))

# Postpositions and the plural, longest first. Devanagari after folding.
_DEV_SUFFIXES = tuple(sorted((
    "सम्म", "देखि", "बाट", "सग", "सङ्ग", "सित", "लाइ", "ले", "को", "का", "कि",
    "मा", "हरु", "तिर", "भन्दा",
), key=len, reverse=True))
_ROM_SUFFIXES = ("sanga", "samma", "dekhi", "sang", "bata", "haru", "sita",
                 "lai", "le", "ko", "ka", "ki", "ma")
_ROM_POSTPOSITIONS = set(_ROM_SUFFIXES) | {"sangha"}


def is_devanagari(token: str) -> bool:
    return bool(_DEVANAGARI.search(token))


def fold(text: str) -> str:
    """Lowercase, NFKC, and the spelling folds above. Punctuation stays; the
    tokeniser drops it."""
    text = unicodedata.normalize("NFKC", text or "").lower().translate(_DEV_FOLD)
    for a, b in _ROM_FOLDS:
        text = text.replace(a, b)
    return text


def stem(token: str) -> str:
    if is_devanagari(token):
        if token in _DEV_SUFFIXES:
            return ""
        for _ in range(2):  # "कर्मचारीहरूसँग": सँग, then हरू
            for suffix in _DEV_SUFFIXES:
                if token.endswith(suffix) and len(token) - len(suffix) >= 2:
                    token = token[: -len(suffix)]
                    break
            else:
                break
        return token
    if token in _ROM_POSTPOSITIONS:
        return ""
    for suffix in _ROM_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            return token[: -len(suffix)]
    return token


def raw_tokens(text: str) -> list[str]:
    """Folded words, before stemming."""
    return _WORD.findall(fold(text))


def tokens(text: str) -> list[str]:
    """Folded, stemmed words, with standalone postpositions removed."""
    return [s for s in (stem(t) for t in raw_tokens(text)) if s]


def token_matches(listed: str, typed: str, min_prefix: int = 2,
                  exact_only: frozenset = frozenset()) -> bool:
    """Does the guest's word `typed` match the list word `listed`?

    `min_prefix`: list words shorter than this match only whole (after
    stemming). A short noun needs no prefix match - stemming has already
    removed its postpositions - and a prefix match would fire inside longer
    words: "बार" (bar) inside "बारे" (about)."""
    if listed == typed:
        return True
    if typed in exact_only or typed in GRAMMAR_WORDS:
        # A complete word in its own right - one the list knows ("जना",
        # people) or a grammar word ("cha", is) - is not a shortened form of
        # a longer one. Without this, "cha" read as "chhat" (roof) and
        # glossed every Romanized "...cha?" question as "rooftop terrace";
        # "जना" read as "जनावर" (animal); "फ्री" (free) as "फ्रिज" (fridge).
        # Found by auditing every cut-short match, 3 Dec.
        return False
    if len(listed) >= max(2, min_prefix) and typed.startswith(listed):
        return True  # an inflection: बोला -> बोलाइदिनुस्
    if len(typed) >= 3 and listed.startswith(typed) and len(listed) - len(typed) <= 2:
        return True  # cut short: धुन for धुने
    return False


#: Question words. The word right after one is what is being asked about -
#: "कति किलोमिटर" (how many km), "कति बजे" (what time) - so a phrase never
#: skips it: "कति पर्छ" (how much does it cost) must not read "कति किलोमिटर
#: पर्छ" as a price. Found by auditing every gap match (2 Dec): the gap had
#: also turned "चेक-आउट कति बजे हो?" into the price phrase "कति हो".
QUESTION_WORDS = frozenset(
    t for w in ("कति", "के", "कहाँ", "कहिले", "कसरी", "कुन", "कस्तो", "किन",
                "kati", "ke", "kaha", "kahile", "kasari", "kun", "kasto", "kina",
                "how", "what", "when", "where", "which", "who", "why")
    for t in tokens(w)  # folded and stemmed exactly as list entries are
)


#: Grammar words: copulas, negations, particles, conjunctions. A closed
#: class, so a list is the right tool here. They are never a shortened
#: form of a vocabulary word. (Question words are listed above.)
GRAMMAR_WORDS = QUESTION_WORDS | frozenset(
    t for w in ("cha", "chha", "chan", "chhan", "chau", "chhau", "chaina",
                "chhaina", "ho", "hoina", "hola", "ni", "ta", "ra", "ani",
                "ki", "pani", "ma", "le",
                "छ", "छन्", "छौं", "छैन", "हो", "होइन", "होला", "नि", "त", "र",
                "अनि", "कि", "पनि",
                "is", "are", "the", "and", "or", "of", "to", "in", "a", "an")
    for t in tokens(w)
)


def phrase_span(listed: list[str], typed: list[str], max_gap: int = 1,
                gap_ok=None, min_prefix: int = 2,
                exact_only: frozenset = frozenset()) -> tuple[int, int] | None:
    """Where the list phrase occurs in the typed words, in order, with at
    most `max_gap` extra words inside it in total. (start, end) inclusive.

    A skipped word must pass `gap_ok` (callers pass "not a word my own list
    knows": a known word is a term of its own, not filler), and nothing is
    ever skipped right after a question word."""
    if not listed:
        return None
    for start, word in enumerate(typed):
        if not token_matches(listed[0], word, min_prefix, exact_only):
            continue
        pos, gaps, ok = start, 0, True
        for prev, want in zip(listed, listed[1:]):
            pos += 1
            while pos < len(typed) and not token_matches(want, typed[pos], min_prefix, exact_only):
                if prev in QUESTION_WORDS or (gap_ok and not gap_ok(typed[pos])):
                    ok = False
                    break
                gaps += 1
                pos += 1
            if not ok or pos >= len(typed) or gaps > max_gap:
                ok = False
                break
        if ok:
            return start, pos
    return None


def is_whole_message(listed: list[str], typed: list[str], max_extra: int = 1,
                     gap_ok=None) -> bool:
    """The typed message IS the phrase, give or take `max_extra` words inside
    it - never before or after, which would be a different message."""
    if not listed or not len(listed) <= len(typed) <= len(listed) + max_extra:
        return False
    span = phrase_span(listed, typed, max_gap=max_extra, gap_ok=gap_ok)
    return span == (0, len(typed) - 1)


def prepare(entries) -> list[tuple[list[str], object]]:
    """List entries tokenised once, longest first: (tokens, value)."""
    out = [(tokens(k), v) for k, v in entries]
    return sorted((e for e in out if e[0]), key=lambda e: (-len(e[0]), -len("".join(e[0]))))
