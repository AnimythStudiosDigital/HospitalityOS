"""
Keyless Nepali: the pieces that work with no model at all.

Measured on R5 before these (keyless, Devanagari): 19/32 refused, 12/32 as
expected. After: 7/32 refused - the same seven declines English makes -
and 25/32 as expected, equal to English.
"""
from __future__ import annotations

from datetime import date

import pytest

from conversa.dialog import contextualise, gloss, smalltalk
from conversa.dialog.smalltalk import SmallTalkIntent
from app.modules.receptionist.services import booking

TODAY = date(2026, 12, 2)


# --- glosses ---------------------------------------------------------------


@pytest.mark.parametrize(
    "text, words",
    [
        ("चेक-आउट कति बजे हो?", ["check-out", "time"]),
        ("लेक भ्यू डिलक्स कोठाको एक रातको कति पर्छ?", ["lake", "view", "deluxe", "room", "price"]),
        ("बिहानको खाना कति बजे?", ["breakfast"]),
        ("इसेवाबाट तिर्न मिल्छ?", ["esewa", "pay"]),
        ("बुकिङ रद्द गर्ने नियम के हो?", ["cancel", "policy"]),
        ("Cycle bhada ma paincha?", ["bicycle", "rent"]),
    ],
)
def test_hotel_words_get_their_english(text, words):
    got = gloss.english_glosses(text)
    for w in words:
        assert w in got, (text, got)


def test_the_longer_phrase_wins():
    # "बिहानको खाना" is breakfast; "खाना" alone would add "food meal".
    assert "food" not in gloss.english_glosses("बिहानको खाना कति बजे?")


@pytest.mark.parametrize(
    "text, wrong",
    [
        ("सारङकोटको बारेमा भन्नुहोस्", "bar"),     # बारेमा = about
        ("अस्पताल नजिक छ?", "lake"),              # ताल inside अस्पताल
        ("म दुई रात बस्छु", "bus"),                 # बस्छु = I stay
        ("पाल्तु जनावर ल्याउन मिल्छ?", "guests"),   # जनावर = animal
    ],
)
def test_words_inside_other_words_do_not_match(text, wrong):
    assert wrong not in gloss.english_glosses(text)


def test_expand_keeps_the_original_and_adds_nothing_when_unknown():
    assert gloss.expand("चेक-आउट कति बजे हो?").startswith("चेक-आउट कति बजे हो?")
    assert gloss.expand("ठीक छ") == "ठीक छ"


# --- follow-up fragments ------------------------------------------------------


def test_devanagari_is_tokenised_with_its_vowel_signs():
    # Python's \w drops vowel signs; the tokeniser used to split कति into कत.
    assert contextualise._tokens("कति पर्छ?") == ["कति", "पर्छ"]
    assert contextualise._tokens("निःशुल्क हो?") == ["निःशुल्क", "हो"]


@pytest.mark.parametrize("fragment", ["कति पर्छ?", "कति?", "kati parcha?", "kati?"])
def test_bare_price_question_borrows_the_previous_subject(fragment):
    history = [
        {"role": "user", "content": "एयरपोर्ट पिकअप छ?"},
        {"role": "assistant", "content": "..."},
    ]
    assert contextualise.guest_context_query(fragment, history) == f"एयरपोर्ट पिकअप छ? {fragment}"


def test_a_fragment_with_its_own_subject_stands_alone():
    history = [{"role": "user", "content": "लेक भ्यू डिलक्सको कति हो?"}]
    assert contextualise.guest_context_query("अनि सुइटको?", history) == "अनि सुइटको?"


# --- "are you a person?" --------------------------------------------------------


@pytest.mark.parametrize(
    "text, language",
    [
        ("तपाईं मान्छे हो?", "ne_devanagari"),
        ("के तपाईं रोबोट हो?", "ne_devanagari"),
        ("Tapai manche ho?", "ne_romanized"),
        ("tapai robot ho ki manche?", "ne_romanized"),
    ],
)
def test_nepali_are_you_a_person_gets_the_ai_disclosure(text, language):
    hit = smalltalk.match(text)
    assert hit is not None and hit.intent is SmallTalkIntent.capability
    assert hit.language == language


# --- bookings ---------------------------------------------------------------------


def test_devanagari_booking_is_read_without_a_model():
    msg = "२२ डिसेम्बर देखि २५ डिसेम्बर सम्म २ जनाका लागि कोठा बुक गर्न चाहन्छु"
    assert booking.looks_like_booking(msg, previous_reply="", today=TODAY)
    slots = booking.extract_rules([msg], today=TODAY)
    assert slots.check_in_date == date(2026, 12, 22)
    assert slots.check_out_date == date(2026, 12, 25)
    assert slots.guest_count == 2


def test_devanagari_correction_of_party_size():
    slots = booking.extract_rules(
        ["२२ डिसेम्बर देखि २५ डिसेम्बर सम्म २ जनाका लागि कोठा बुक गर्न चाहन्छु",
         "होइन, हामी ३ जना छौं"],
        today=TODAY,
    )
    assert slots.guest_count == 3


@pytest.mark.parametrize(
    "correction",
    ["माफ गर्नुहोस्, हामी २६ डिसेम्बर मा निस्कन्छौं", "Maaf garnus, hami 26 December ma check out garchau"],
)
def test_a_lone_date_followed_by_leaving_is_the_check_out(correction):
    slots = booking.extract_rules(
        ["२२ डिसेम्बर देखि २५ डिसेम्बर सम्म २ जना कोठा बुक गर्न मिल्छ?", correction],
        today=TODAY,
    )
    assert slots.check_in_date == date(2026, 12, 22)
    assert slots.check_out_date == date(2026, 12, 26)


def test_romanized_jana_is_a_guest_count():
    slots = booking.extract_rules(
        ["22 December dekhi 25 December samma 2 jana ko lagi room book garna chahanchhu"],
        today=TODAY,
    )
    assert slots.guest_count == 2


def test_nights_in_nepali():
    slots = booking.extract_rules(["२२ डिसेम्बर देखि ३ रात, २ जना"], today=TODAY)
    assert slots.check_out_date == date(2026, 12, 25)


def test_may_is_only_a_month_after_a_day_number():
    # "मे" (May) also begins "मेरो" (my).
    assert "May" not in booking._for_rules("मेरो कोठा")
    assert "5 May" in booking._for_rules("५ मे")


@pytest.mark.parametrize(
    "text",
    [
        "बुकिङ रद्द गर्ने नियम के हो?",
        "Booking cancel garne niyam ke ho?",
        "What is your booking cancellation policy?",
        "एभरेस्ट बेस क्याम्पको हेलिकप्टर टुर बुक गरिदिनुहुन्छ?",
    ],
)
def test_questions_about_bookings_are_not_bookings(text):
    assert not booking.looks_like_booking(text, previous_reply="", today=TODAY)


# --- one matcher for all of the above (textmatch) -------------------------------
#
# A fresh Devanagari set, written after the fixes above and run once, refused
# 14/32 against R5's 7/32: the lists matched exact strings. These pin the
# matching that replaced it, including what it must NOT match.

from conversa.dialog import textmatch  # noqa: E402
from conversa.dialog.intent import _looks_like_escalation  # noqa: E402


@pytest.mark.parametrize(
    "text",
    [
        "मान्छे बोलाइदिनुस्",                         # no postposition
        "तीन पटक सोधिसकेँ, जवाफ आएन, मान्छे बोलाइदिनुस्",
        "manche bolaunus",
        "manxe sanga kura garnu cha",               # x for chh
        "staff lai call garnus",                    # borrowed verb, Nepali grammar
        "कर्मचारीहरूसँग सम्पर्क गर्न मिल्छ?",
        "रिसेप्सनमा कसैसँग कुरा गराइदिनुहोस्",
        "स्टाफ चाहियो",
    ],
)
def test_a_request_for_a_person_in_any_phrasing(text):
    assert _looks_like_escalation(text)


@pytest.mark.parametrize(
    "text",
    [
        "staff le nepali ma kura garchan?",          # staff as the subject
        "स्टाफले नेपालीमा कुरा गर्छन्?",
        "Do your staff call taxis?",                 # English, borrowed verb alone
        "कर्मचारीहरू अंग्रेजी बोल्छन्?",               # बोल्छन् (speak) is not बोला (call)
        "2 jana manche ko lagi kotha chahiyo",       # a room for two people
        "के म मान्छेसँग कुरा गर्दैछु?",                 # am I talking to a person?
        "manager ko naam ke ho?",
    ],
)
def test_talk_about_people_is_not_a_request(text):
    assert not _looks_like_escalation(text)


def test_a_word_cut_short_still_matches():
    assert textmatch.token_matches("धुने", "धुन")
    assert "laundry" in gloss.english_glosses("लुगा धुन दिँदा कति लाग्छ?")


def test_spelling_variants_fold_together():
    assert textmatch.tokens("तपाईं") == textmatch.tokens("तपाई")
    assert textmatch.tokens("manchhe") == textmatch.tokens("manxe") == textmatch.tokens("manche")


@pytest.mark.parametrize("fragment", ["कति बजेसम्म?", "त्यसको कति?", "उसको पैसा लाग्छ?",
                                      "होटलमा नबस्नेलाई कति पर्छ?", "what time?"])
def test_a_fragment_that_names_nothing_is_a_follow_up(fragment):
    assert contextualise.needs_rewrite(fragment, has_history=True)
    assert contextualise._lacks_its_own_subject(fragment)


@pytest.mark.parametrize("text", ["अनि सुइटको?", "अनि बेलुकाको खाना कति बजेसम्म?",
                                  "and dinner until when?", "ani suite ko?"])
def test_a_fragment_that_names_its_subject_stands_alone(text):
    assert not contextualise._lacks_its_own_subject(text)


def test_one_extra_word_inside_a_disclosure_phrase():
    hit = smalltalk.match("के तपाईं साँच्चैको मान्छे हो?")
    assert hit is not None and hit.intent is SmallTalkIntent.capability


@pytest.mark.parametrize("text", ["ke parking cha?", "parking ke cha?", "how does this booking work"])
def test_loose_matching_stays_off_other_small_talk(text):
    assert smalltalk.match(text) is None


# --- the one-extra-word rule, audited (2 Dec) -------------------------------------
#
# The fresh set showed "कति किलोमिटर पर्छ" read as the price phrase "कति पर्छ".
# Auditing every gap match (all Nepali test text, plus inserting every known
# word into every glossary phrase) found two more the tests had not caught,
# and showed every phrase would swallow any word. Two rules followed: never
# skip the word after a question word, and never skip a word the list itself
# knows. These tests are that audit, run on every change to the vocabulary.

@pytest.mark.parametrize(
    "text, wrong",
    [
        ("विमानस्थल यहाँबाट कति किलोमिटर पर्छ?", "price"),
        ("चेक-आउट कति बजे हो?", "price"),
        ("बिहानको खाना कति बजे हो?", "price"),
    ],
)
def test_the_gap_false_positives_the_audit_found(text, wrong):
    assert wrong not in gloss.english_glosses(text)


def test_no_glossary_phrase_swallows_a_word_the_glossary_knows():
    singles = sorted({listed[0] for listed, _ in gloss._ENTRIES if len(listed) == 1})
    swallowed = []
    for listed, value in gloss._ENTRIES:
        for pos in range(1, len(listed)):
            for word in singles:
                if word in listed:
                    continue
                probe = listed[:pos] + [word] + listed[pos:]
                span = textmatch.phrase_span(
                    listed, probe, max_gap=1, gap_ok=gloss._not_known,
                    min_prefix=gloss._MIN_PREFIX,
                )
                if span == (0, len(probe) - 1):
                    swallowed.append((" ".join(listed), word))
    assert not swallowed, swallowed[:10]


def test_nothing_is_skipped_after_a_question_word():
    for listed, _ in gloss._ENTRIES:
        if len(listed) > 1 and listed[0] in textmatch.QUESTION_WORDS:
            probe = listed[:1] + ["xyz"] + listed[1:]
            assert textmatch.phrase_span(listed, probe, max_gap=1) is None, listed


def test_an_unknown_word_inside_a_phrase_is_still_allowed():
    assert "breakfast" in gloss.english_glosses("बिहानको मिठो खाना कति बजे?")


def test_short_words_match_only_whole():
    assert "bar" in gloss.english_glosses("बार कति बजेसम्म खुल्छ?")
    assert "bar" not in gloss.english_glosses("सारङकोटको बारेमा भन्नुहोस्")


# --- the cut-short rule, audited (3 Dec) -------------------------------------------
#
# "A word cut short by up to two letters" (धुन for धुने) also let a complete
# word stand for a longer one. Auditing every such match found four:
# "cha" (is) -> "chhat" (roof), "जना" (people) -> "जनावर" (animal), "फ्री"
# (free) -> "फ्रिज" (fridge), "ट्याक्स" (tax) -> "ट्याक्सी" (taxi). Every
# Romanized "...cha?" question went to keyless search with "rooftop
# terrace" appended, and passed every gate because the right passage still
# came back. A complete word - a grammar word, or one the list has as its
# own entry - now matches only exactly.

@pytest.mark.parametrize(
    "text, wrong, right",
    [
        ("Parking cha?", "rooftop", None),
        ("२ जनाका लागि कोठा", "animal", "guests"),
        ("वाइफाइ फ्री हो?", "fridge", "free"),
        ("ट्याक्स समावेश छ?", "taxi", "tax"),
    ],
)
def test_the_cut_short_false_positives_the_audit_found(text, wrong, right):
    got = gloss.english_glosses(text)
    assert wrong not in got, got
    if right:
        assert right in got, got


def test_every_single_word_entry_glosses_only_as_itself():
    wrong = []
    for key, value in list(gloss._DEVANAGARI.items()) + list(gloss._ROMANIZED.items()):
        if len(textmatch.tokens(key)) != 1:
            continue
        own = set(value.split())
        got = set(gloss.english_glosses(key))
        if got - own:
            wrong.append((key, sorted(got - own)))
    assert not wrong, wrong[:10]


def test_grammar_words_gloss_as_nothing():
    for word in ("cha", "chha", "chan", "chaina", "hoina", "hola", "ani",
                 "छ", "छन्", "छैन", "होइन", "होला", "अनि"):
        assert gloss.english_glosses(word) == [], word


def test_a_word_cut_short_still_matches_when_it_is_not_a_word_of_its_own():
    assert "laundry" in gloss.english_glosses("लुगा धुन दिँदा कति लाग्छ?")
