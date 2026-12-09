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
    # (No separate "भाडामा" (for rent): it stems to "भाडा" above and could
    # never be reached - found by test_every_single_word_entry_glosses_only_as_itself.)
    "साइकल": "bicycle bike cycle",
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

    # --- Built out in one pass, 2 Dec 2026: what a guest would say about
    # --- a guesthouse like the demo one, not words chosen to pass a test.
    # rooms, beds, the building
    "गार्डन": "garden", "बगैंचा": "garden", "ट्विन": "twin", "क्वीन": "queen bed",
    "किङ": "king bed", "सोफा": "sofa bed", "थप ओछ्यान": "extra bed",
    "एक्स्ट्रा बेड": "extra bed", "खाट": "bed cot", "पालना": "cot crib baby",
    "क्रिब": "cot crib baby", "तला": "floor", "भुइँ तला": "ground floor",
    "माथिल्लो तला": "upper floor", "भर्याङ": "stairs", "सिँढी": "stairs",
    "लिफ्ट": "lift elevator", "ह्वीलचेयर": "wheelchair step-free",
    "बाथटब": "bathtub", "बाथरुम": "bathroom", "शौचालय": "toilet bathroom",
    "ट्वाइलेट": "toilet bathroom", "नुहाउने": "shower bathroom", "सावर": "shower",
    "साबुन": "soap toiletries", "फ्रिज": "fridge", "केतली": "kettle tea coffee",
    "तिजोरी": "safe", "सेफ": "safe", "पंखा": "fan", "झ्याल": "window view",
    "बालकोनी": "balcony", "माछापुच्छ्रे": "machhapuchhre fishtail mountain",
    "फिसटेल": "fishtail machhapuchhre", "धौलागिरी": "dhaulagiri mountain",
    "शान्त": "quiet", "हल्ला": "noise quiet hours", "छत": "rooftop terrace",
    "टेरेस": "terrace rooftop", "झोलुङ्गे": "hammock", "ह्यामक": "hammock",
    "किताब": "books book exchange", "पुस्तक": "books book exchange",
    "रिसेप्सन": "reception front desk", "रिसेप्शन": "reception front desk",
    # money, discounts, what is included
    "सहुलियत": "discount", "डिस्काउन्ट": "discount", "मोलमोलाइ": "discount",
    "लामो बसाइ": "long stay", "धेरै दिन": "long stay", "प्याकेज": "package",
    "हनिमुन": "honeymoon", "रुपैयाँ": "price npr rupees", "डलर": "dollars usd",
    "युरो": "euros", "भ्याट": "vat tax", "ट्याक्स": "tax vat",
    "सेवा शुल्क": "service charge", "बिल": "bill payment", "रसिद": "receipt bill",
    "अमेरिकन एक्सप्रेस": "american express", "पैसा साट्ने": "currency exchange money",
    "साट्न": "exchange currency", "पैसा": "money price", "समावेश": "included includes",
    # food and drink
    "बार": "bar drinks", "बियर": "beer bar", "वाइन": "wine bar", "पेय": "drinks",
    "जुस": "juice drinks", "थाली": "thali", "दाल भात": "dal bhat thali nepali",
    "मम": "momo", "मेनु": "menu", "रुम सर्भिस": "room service",
    "भेगन": "vegan", "मासु": "meat", "ग्लुटेन": "gluten", "एलर्जी": "allergy",
    "बदाम": "nuts peanuts allergy", "काजु": "cashew nuts", "केक": "cake",
    "मैनबत्ती": "candle",
    # getting here, getting around
    "किलोमिटर": "km distance", "किमी": "km distance", "मिनेट": "minutes",
    "घण्टा": "hours", "पैदल": "walk walking", "हिँड्न": "walk walking",
    "बसपार्क": "bus park", "बस पार्क": "bus park", "टुरिस्ट बस": "tourist bus",
    "काठमाडौं": "kathmandu", "उडान": "flight", "फ्लाइट": "flight", "टिकट": "ticket",
    "स्कुटर": "scooter", "मोटरसाइकल": "motorbike scooter", "बाइक": "bike motorbike",
    "लेकसाइड": "lakeside", "बैदाम": "baidam", "दमसाइड": "damside",
    "ताल बाराही": "tal barahi temple island", "बाराही": "barahi temple",
    "शान्ति स्तूपा": "world peace pagoda", "स्तूपा": "pagoda", "पगोडा": "pagoda",
    "संग्रहालय": "museum", "म्युजियम": "museum", "गुप्तेश्वर": "gupteshwor cave",
    # documents and rules
    "परमिट": "permit", "अनुमतिपत्र": "permit", "टिम्स": "tims permit",
    "एक्याप": "acap permit", "राहदानी": "passport", "पासपोर्ट": "passport",
    "नागरिकता": "citizenship card", "परिचयपत्र": "id card", "उमेर": "age",
    "बिरालो": "cat pet", "आइपुग्ने": "arrival arrive",
    # services
    "इस्त्री": "ironing", "आइरन": "ironing", "धोबी": "laundry", "बिरामी": "doctor sick",
    "अस्पताल": "hospital doctor", "बेबी": "baby", "बच्चा हेर्ने": "babysitting",
    "बेबीसिटिङ": "babysitting", "उच्च कुर्सी": "high chair",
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
    "janawar": "animal pet",

    # --- Built out in one pass, 2 Dec 2026 (see the Devanagari block). Only
    # --- native words: Romanized guests type the English ones as English.
    "sahuliyat": "discount", "dherai din": "long stay", "lamo basai": "long stay",
    "rupaiya": "price npr rupees", "paisa": "money price", "ghanta": "hours",
    "paidal": "walk walking", "hidera": "walk walking", "istri": "ironing",
    "dhobi": "laundry", "luga dhune": "laundry", "bagaincha": "garden",
    "chhat": "rooftop terrace", "talla": "floor", "bhuin talla": "ground floor",
    "bharyang": "stairs", "sidhi": "stairs", "tijori": "safe", "pankha": "fan",
    "jhyal": "window view", "machhapuchhre": "machhapuchhre fishtail mountain",
    "dal bhat": "dal bhat thali nepali", "masu": "meat", "badam": "nuts peanuts allergy",
    "kaju": "cashew nuts", "rakshi": "alcohol bar", "biyar": "beer bar",
    "rahadani": "passport", "nagarikta": "citizenship card", "barahi": "barahi temple",
    "santi stupa": "world peace pagoda", "stupa": "pagoda", "sangrahalaya": "museum",
    "gupteshwor": "gupteshwor cave", "paisa satne": "currency exchange money",
    "hawai jahaj": "flight", "biman": "airport flight", "bimansthal": "airport",
    "kilometer": "km distance", "uchai": "altitude height",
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
    "advance", "deposit", "refund", "policy", "rule", "minutes", "money",
    "npr", "rupees", "included", "includes", "exchange",
})


#: Words of three letters or fewer match only whole (after stemming).
_MIN_PREFIX = 4
_KNOWN = sorted({t for listed, _ in _ENTRIES for t in listed})


#: Words the list has as complete entries of their own. Typed exactly,
#: they mean themselves, never a longer entry they happen to begin.
_EXACT_ONLY = frozenset(listed[0] for listed, _ in _ENTRIES if len(listed) == 1)


def _is_known(word: str) -> bool:
    return any(
        textmatch.token_matches(k, word, _MIN_PREFIX, _EXACT_ONLY) for k in _KNOWN
    )


def _not_known(word: str) -> bool:
    # A phrase may skip one word inside it ("बिहानको मिठो खाना"), but never a
    # word this list knows: that is a term of its own standing next to the
    # phrase, not filler inside it. (With the question-word rule in
    # textmatch, found by auditing every gap match on 2 Dec.)
    return not _is_known(word)


def _matches(text: str) -> list[tuple[int, str, str]]:
    """(position, gloss, the list entry as matched), in order of position."""
    typed = textmatch.tokens(text)
    taken = [False] * len(typed)
    found: list[tuple[int, str, str]] = []
    for listed, gloss in _ENTRIES:
        start = 0
        while start < len(typed):
            span = textmatch.phrase_span(
                listed, typed[start:], max_gap=1, gap_ok=_not_known,
                min_prefix=_MIN_PREFIX, exact_only=_EXACT_ONLY,
            )
            if span is None:
                break
            a, b = span[0] + start, span[1] + start
            if not any(taken[a:b + 1]):
                for i in range(a, b + 1):
                    taken[i] = True
                found.append((a, gloss, " ".join(listed)))
            start = a + 1
    return sorted(found)


def english_glosses(text: str) -> list[str]:
    """The English words for the hotel vocabulary found in `text`, in order
    of first appearance, without repeats."""
    words: list[str] = []
    for _, gloss, _ in _matches(text):
        for w in gloss.split():
            if w not in words:
                words.append(w)
    return words


def topics(text: str) -> list[str]:
    """Glosses that name a thing (room, breakfast, parking), not an
    attribute of one."""
    return [g for _, g, _ in _matches(text) if not set(g.split()) <= ATTRIBUTE_WORDS]


def meanings(text: str) -> list[tuple[str, str]]:
    """The glossary entries found in `text`: (Nepali word, English meaning).

    Given to the translator as hints. Measured 3 Dec, the translator
    misread 12 of 105 Nepali questions, most often a Romanized word read as
    an English look-alike ("saman" luggage as "same", "tirna" pay as
    "transfer") or a native noun transliterated instead of translated
    ("मनसुन" as "Manasun"). This list already knew most of those words."""
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for _, gloss, listed in _matches(text):
        if listed not in seen:
            seen.add(listed)
            out.append((listed, gloss))
    return out


def expand(text: str) -> str:
    """`text` followed by its English glosses, or `text` unchanged."""
    words = english_glosses(text)
    return f"{text} {' '.join(words)}" if words else text
