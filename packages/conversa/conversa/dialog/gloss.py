"""
English glosses for a Nepali question, with no model.

When no model is available to translate (keyless, or the provider is down),
a Nepali question goes to retrieval as typed. Measured 1 Dec on the demo
hotel, keyless:

  * Devanagari scored ZERO on the keyword half of hybrid search for 32 of
    32 questions. The corpus is English and is indexed with the English
    stemmer, so no Devanagari word can ever match it. Only the vector half
    was working.
  * The vector half alone mostly cleared the 0.20 floor (30 of 32), but
    brought back the passage the English question gets in only 9 of 32.
    The reply then quoted the wrong passage, and the guest got a refusal
    in practice.

So this is not a translation. It appends the English words for the hotel
vocabulary it recognises - "चेक-आउट कति बजे हो?" gains "check-out time" -
which gives the keyword half something to match and pulls the embedding
toward the English passage. Unknown words are left alone, and the original
text is kept, so a word missing here costs nothing beyond what was already
lost.

The vocabulary is general hotel and travel language, the way guests write
it: native Nepali words, and the English loanwords written in Devanagari
("डिलक्स", "पिकअप"). It is deliberately not built from any hotel's
knowledge base. Matching is textmatch's (spelling folds, stems, a word
inflected or cut short), always anchored at the START of a word, because
Nepali attaches postpositions to the end of the noun: कोठाको, कोठामा and
कोठालाई all start with कोठा. Anywhere-in-a-word would be wrong: "बार" (bar) is
inside "बारेमा" (about), "ताल" (lake) inside "अस्पताल" (hospital). Short
words that begin many unrelated ones - "बस" (bus) begins "बस्छु" (I stay),
"दर" (rate) begins "दरबार" (palace) - are left out.
"""
from __future__ import annotations

from conversa.dialog import textmatch

#: Devanagari -> English. Longer keys are tried first, so "बिहानको खाना"
#: (breakfast) wins over "खाना" (food).
_DEVANAGARI: dict[str, str] = {
    # rooms and staying
    "कोठा": "room", "रुम": "room", "डिलक्स": "deluxe", "सुइट": "suite",
    "स्ट्यान्डर्ड": "standard", "फेमिली": "family", "परिवार": "family",
    "डबल": "double", "सिंगल": "single", "बेड": "bed", "ओछ्यान": "bed",
    "लेक": "lake", "ताल": "lake", "भ्यू": "view", "दृश्य": "view",
    "ब्यालकोनी": "balcony", "बार्दली": "balcony", "रात": "night",
    "बस्न": "stay occupancy", "जना": "guests people", "बच्चा": "child children kids",
    "वयस्क": "adult",
    # prices
    "कति पर्छ": "price cost rate", "कति हो": "price", "मूल्य": "price",
    "भाडा": "rent rate price", "शुल्क": "fee charge",
    "छुट": "discount", "अफर": "offer", "सस्तो": "cheap price",
    # times
    "चेक-आउट": "check-out checkout time", "चेकआउट": "check-out checkout time",
    "चेक-इन": "check-in checkin time", "चेकइन": "check-in checkin time",
    "बजे": "time", "समय": "time hours", "ढिलो": "late", "चाँडो": "early",
    # food
    "बिहानको खाना": "breakfast", "बिहानको नास्ता": "breakfast",
    "ब्रेकफास्ट": "breakfast", "नास्ता": "breakfast snack",
    "दिउँसोको खाना": "lunch", "लन्च": "lunch",
    "बेलुकाको खाना": "dinner", "बेलुकीको खाना": "dinner", "राति खाना": "dinner",
    "डिनर": "dinner", "खाना": "food meal restaurant", "रेस्टुरेन्ट": "restaurant",
    "शाकाहारी": "vegetarian", "कफी": "coffee", "चिया": "tea",
    # getting there and around
    "एयरपोर्ट": "airport", "विमानस्थल": "airport", "पिकअप": "pickup transfer",
    "ड्रप": "drop transfer", "ट्याक्सी": "taxi", "गाडी": "car vehicle",
    "पार्किङ": "parking", "टाढा": "distance far km",
    "दूरी": "distance km", "नजिक": "near nearby", "हिँडेर": "walk walking",
    "साइकल": "bicycle bike cycle", "भाडामा": "rent hire",
    # payment
    "इसेवा": "esewa", "ई-सेवा": "esewa", "खल्ती": "khalti",
    "फोनपे": "fonepay", "भिसा": "visa", "मास्टरकार्ड": "mastercard",
    "कार्ड": "card", "नगद": "cash", "तिर्न": "pay payment",
    "भुक्तानी": "payment", "अग्रिम": "advance deposit", "डिपोजिट": "deposit",
    # bookings and policies
    "बुकिङ": "booking reservation", "बुक": "book booking", "आरक्षण": "reservation booking",
    "रद्द": "cancel cancellation", "क्यान्सिल": "cancel cancellation",
    "नियम": "policy rule", "नीति": "policy", "फिर्ता": "refund",
    # luggage and trekking
    "सामान": "luggage baggage", "झोला": "bag luggage", "राख्न": "store keep",
    "लकर": "locker", "ट्रेक": "trek trekking", "ट्रेकिङ": "trek trekking",
    "पदयात्रा": "trek trekking", "गाइड": "guide", "पोर्टर": "porter",
    "अन्नपूर्ण": "annapurna", "पोखरा": "pokhara", "फेवा": "phewa",
    "सारङकोट": "sarangkot", "डेभिस फल्स": "davis falls", "फल्स": "falls",
    "झरना": "waterfall falls", "गुफा": "cave", "मन्दिर": "temple",
    "सूर्योदय": "sunrise", "सूर्यास्त": "sunset", "हिमाल": "mountain himalaya",
    "डुंगा": "boat boating", "बोटिङ": "boat boating", "प्याराग्लाइडिङ": "paragliding",
    "टुर": "tour", "हेलिकप्टर": "helicopter", "मनसुन": "monsoon", "बर्खा": "monsoon rainy",
    "जाडो": "winter", "गर्मी": "summer",
    # facilities
    "निःशुल्क": "free", "नि:शुल्क": "free", "सित्तैं": "free", "फ्री": "free",
    "वाइफाइ": "wifi internet", "वाईफाई": "wifi internet", "इन्टरनेट": "internet wifi",
    "पौडी": "swimming pool", "स्विमिङ": "swimming pool", "पोखरी": "pool",
    "स्पा": "spa", "मसाज": "massage", "जिम": "gym", "योग": "yoga",
    "सौना": "sauna", "क्यासिनो": "casino", "क्लब": "club", "किड्स": "kids",
    "लन्ड्री": "laundry", "लुगा धुने": "laundry", "तातो पानी": "hot water",
    "पानी": "water", "बिजुली": "electricity power", "चार्ज": "charge charging",
    "इलेक्ट्रिक": "electric ev", "हिटर": "heater heating", "एसी": "air conditioning",
    "तौलिया": "towel", "एटीएम": "atm", "डाक्टर": "doctor", "औषधि": "medicine",
    "पाल्तु": "pet pets", "घरपालुवा": "pet pets", "कुकुर": "dog pet",
    "धुम्रपान": "smoking", "चुरोट": "smoking cigarette", "रक्सी": "alcohol bar",
    # Longer words that start like a short key above and mean something
    # else: "जनावर" (animal) is not "जना" (people).
    "जनावर": "animal pet",
}

#: Romanized Nepali -> English, matched at the start of a word. Guests
#: writing Romanized already use the English hotel words ("room",
#: "booking"), so only the native ones are needed.
_ROMANIZED: dict[str, str] = {
    "kotha": "room", "khana": "food meal", "bihanako khana": "breakfast",
    "bihana ko khana": "breakfast", "nasta": "breakfast snack",
    "beluka ko khana": "dinner", "belukako khana": "dinner",
    "kati parcha": "price cost rate", "kati parchha": "price cost rate",
    "bhada": "rent rate price", "sulka": "fee charge", "shulka": "fee charge",
    "chhut": "discount", "chut": "discount", "rakhna": "store keep",
    "saman": "luggage baggage", "jhola": "bag luggage", "radda": "cancel",
    "rad garne": "cancel", "niyam": "policy rule", "firta": "refund",
    "tada": "distance far km", "tadha": "distance far km", "najik": "near nearby",
    "manasun": "monsoon", "barkha": "monsoon rainy", "nishulk": "free",
    "nishulka": "free", "sittai": "free", "jana": "guests people",
    "basna": "stay occupancy", "bachha": "child children kids",
    "tirna": "pay payment", "bhuktani": "payment", "nagad": "cash",
    "baje": "time", "samaya": "time hours", "pani": "water",
    "tato pani": "hot water", "paudi": "swimming pool", "suryodaya": "sunrise",
    "suryasta": "sunset", "dunga": "boat boating", "jharna": "waterfall falls",
    "gufa": "cave", "mandir": "temple", "himal": "mountain himalaya",
    # English as it is used in Nepal: "cycle" is a bicycle.
    "cycle": "bicycle bike", "saikal": "bicycle bike cycle",
}

# Matched through textmatch: folded spellings, stems, and an inflected or
# cut-short word in either direction ("लुगा धुन" hits "लुगा धुने"). Longer
# entries claim their words first, so "बिहानको खाना" (breakfast) wins over
# "खाना" (food).
_ENTRIES = textmatch.prepare(list(_DEVANAGARI.items()) + list(_ROMANIZED.items()))

#: Glosses that describe ANOTHER thing - its price, time, distance, whether
#: it is free - rather than naming a thing. "कति बजेसम्म?" (until what
#: time?) has only these, so it is about whatever was asked before;
#: "अनि सुइटको?" names the suite and stands on its own. contextualise.py
#: uses this to tell a follow-up from a new question.
ATTRIBUTE_WORDS = frozenset({
    "price", "cost", "rate", "fee", "charge", "cheap", "discount", "offer",
    "time", "hours", "late", "early", "free", "distance", "far", "km",
    "near", "nearby", "walk", "walking", "stay", "occupancy", "guests",
    "people", "night", "rent", "hire", "store", "keep", "pay", "payment",
    "advance", "deposit", "refund", "policy", "rule",
})


def _matches(text: str) -> list[tuple[int, str]]:
    typed = textmatch.tokens(text)
    taken = [False] * len(typed)
    found: list[tuple[int, str]] = []
    for listed, gloss in _ENTRIES:
        start = 0
        while start < len(typed):
            span = textmatch.phrase_span(listed, typed[start:], max_gap=1)
            if span is None:
                break
            a, b = span[0] + start, span[1] + start
            if not any(taken[a:b + 1]):
                for i in range(a, b + 1):
                    taken[i] = True
                found.append((a, gloss))
            start = a + 1
    return sorted(found)


def english_glosses(text: str) -> list[str]:
    """The English words for the hotel vocabulary found in `text`, in order
    of first appearance, without repeats."""
    words: list[str] = []
    for _, gloss in _matches(text):
        for w in gloss.split():
            if w not in words:
                words.append(w)
    return words


def topics(text: str) -> list[str]:
    """Glosses that name a thing (room, breakfast, parking), not an
    attribute of one."""
    return [g for _, g in _matches(text) if not set(g.split()) <= ATTRIBUTE_WORDS]


def expand(text: str) -> str:
    """`text` followed by its English glosses, or `text` unchanged."""
    words = english_glosses(text)
    return f"{text} {' '.join(words)}" if words else text
