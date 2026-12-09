"""
The translator is told what the glossary knows about the guest's words.

Measured 3 Dec: Groq's translation step misread 12 of 105 Nepali questions,
most often a Romanized word read as an English look-alike ("saman" luggage
as "same", "wota" as "words", "tirna" pay as "transfer") or a native noun
transliterated ("मनसुन" as "Manasun"). The glossary already knew most of
those words. These tests pin the plumbing; whether the model listens is
measured on the 105, not here.
"""
from __future__ import annotations

from conversa.core import model_router
from conversa.dialog import gloss


def test_meanings_names_the_words_found():
    found = dict(gloss.meanings("Annapurna trek janda mero saman yaha rakhna milcha?"))
    assert "luggage" in found.get("saman", "")


def test_meanings_devanagari():
    words = {w for w, _ in gloss.meanings("मनसुनमा कुनै छुट छ?")}
    assert any("मनसुन" in w for w in words)


def test_meanings_empty_for_english():
    assert gloss.meanings("What time is check-out?") == []


def test_meanings_lists_each_word_once():
    pairs = gloss.meanings("kotha ko bhada, kotha ma wifi")
    words = [w for w, _ in pairs]
    assert len(words) == len(set(words))


def test_hints_reach_the_prompt(monkeypatch):
    seen = {}

    def fake(system, prompt, **kw):
        seen["prompt"] = prompt
        return model_router.ChatResult(text="ok", provider="x", model="x", latency_ms=0)

    monkeypatch.setattr(model_router, "_fast_call", fake)
    model_router.translate("kati wota kotha chan?", hints=[("kotha", "room")])
    assert "kotha: room" in seen["prompt"]
    model_router.translate("kati wota kotha chan?")
    assert "glossary" not in seen["prompt"]
