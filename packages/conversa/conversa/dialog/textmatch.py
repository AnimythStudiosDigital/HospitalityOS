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


def token_matches(listed: str, typed: str) -> bool:
    """Does the guest's word `typed` match the list word `listed`?"""
    if listed == typed:
        return True
    if len(listed) >= 2 and typed.startswith(listed):
        return True  # an inflection: बोला -> बोलाइदिनुस्
    if len(typed) >= 3 and listed.startswith(typed) and len(listed) - len(typed) <= 2:
        return True  # cut short: धुन for धुने
    return False


def phrase_span(listed: list[str], typed: list[str], max_gap: int = 1) -> tuple[int, int] | None:
    """Where the list phrase occurs in the typed words, in order, with at
    most `max_gap` extra words inside it in total. (start, end) inclusive."""
    if not listed:
        return None
    for start, word in enumerate(typed):
        if not token_matches(listed[0], word):
            continue
        pos, gaps = start, 0
        for want in listed[1:]:
            pos += 1
            while pos < len(typed) and not token_matches(want, typed[pos]):
                gaps += 1
                pos += 1
            if pos >= len(typed) or gaps > max_gap:
                break
        else:
            return start, pos
    return None


def is_whole_message(listed: list[str], typed: list[str], max_extra: int = 1) -> bool:
    """The typed message IS the phrase, give or take `max_extra` words inside
    it - never before or after, which would be a different message."""
    if not listed or not len(listed) <= len(typed) <= len(listed) + max_extra:
        return False
    span = phrase_span(listed, typed, max_gap=max_extra)
    return span == (0, len(typed) - 1)


def prepare(entries) -> list[tuple[list[str], object]]:
    """List entries tokenised once, longest first: (tokens, value)."""
    out = [(tokens(k), v) for k, v in entries]
    return sorted((e for e in out if e[0]), key=lambda e: (-len(e[0]), -len("".join(e[0]))))
