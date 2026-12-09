"""
What is the guest actually asking for?

This runs BEFORE retrieval, because the answer decides whether retrieval
should happen at all. Three outcomes:

    smalltalk        greetings, thanks, "how are you", "what is your name"
                     -> the model writes the reply here and now. No vector
                        search, no knowledge base, no refusal.
    booking_request  the guest wants to reserve or enquire about staying
                     -> slot filling (Slice E)
    hotel_query      anything factual about the property
                     -> retrieval, grounding floor, grounded answer

The earlier deterministic phrase list could only recognise pleasantries it
had been told about, so "how are you" and "what is your name" fell through
to retrieval, scored near zero and got the strict refusal. A guest asking a
polite question does not deserve to be told the knowledge base has no entry
for it.

The rules module survives as a fallback. When the provider is down or no key
is configured, a greeting still gets a greeting rather than an error - the
widget degrades, it does not break.

Failure defaults to `hotel_query`. That direction matters: misrouting small
talk into retrieval produces an awkward refusal, while misrouting a real
question into small talk produces a confidently wrong answer with no
grounding at all.
"""
from __future__ import annotations

import enum
import json
import re
from dataclasses import dataclass

from conversa.core import model_router
from conversa.dialog import replies, smalltalk, textmatch
from conversa.dialog.language import Language

_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


class GuestIntent(str, enum.Enum):
    smalltalk = "smalltalk"
    hotel_query = "hotel_query"
    booking_request = "booking_request"
    escalation = "escalation"


@dataclass
class IntentResult:
    intent: GuestIntent
    # Only populated for smalltalk: the reply the model already wrote.
    reply: str | None = None
    method: str = "model"  # model | rules | rules-override
    telemetry: model_router.ChatResult | None = None
    # Names the provider that failed, when rules ran because a model call
    # did not succeed. Crucially NOT set when no provider is configured:
    # running keyless is a deliberate setting, and reporting it as
    # degradation would leave a permanent alarm on the dashboard that staff
    # would learn to ignore.
    degraded_from: str | None = None


SYSTEM = """You are the intent classifier for {hotel_name}'s AI receptionist.

Classify the guest's latest message into exactly one intent:

- "smalltalk": greetings, farewells, thanks, apologies, and questions about
  YOU (how are you, what is your name, are you a bot, what can you do).
  Anything social rather than informational.
- "booking_request": the guest wants to reserve, book or check availability
  of a ROOM at this hotel for THEIR stay, or is giving their own dates or
  their own party size ("we are 3", "from 14 to 16 December"). Booking
  anything else - a tour, a helicopter or flight, a taxi or bus, a guide,
  a trek, a table, a ticket, a massage - is NOT a booking_request: it is a
  "hotel_query", even when the guest says "book".
- "hotel_query": any factual question about the property - rooms, rates,
  room capacity and occupancy, check-in times, food, policies, facilities,
  directions, nearby places. A question about how many people a room or
  the hotel takes ("how many people per room", "kati jana basna milcha?")
  is a hotel_query, not a booking: the guest is asking, not booking.
- "escalation": the guest wants a human. Either they ask directly ("talk to
  a person", "contact real staff", "get me a manager", "I want to speak to
  someone"), OR they are agreeing to a handoff you just offered.

About that second case: if YOUR previous message offered to pass the
question to a staff member, then a bare "yes", "ok", "please", "sure",
"hajur" or "ho" is an escalation. If your previous message asked about
anything else - a room type, dates, a preference - the same "yes" is NOT an
escalation. Decide from what was actually asked, never from the word alone.

The same rule governs short replies generally. A bare "yes", "no", a number,
or a date is a CONTINUATION of whatever you last asked, not a fresh topic:
- you asked for booking details -> "booking_request"
- you offered a staff member    -> "escalation"
- you asked a factual follow-up -> "hotel_query"
Never classify a short answer as a new subject just because it is short.

Rules:
- If the message contains a factual hotel question, it is "hotel_query" or
  "booking_request", even if it also contains a greeting.
- Only "smalltalk" gets a reply from you. For every other intent, reply
  must be null - another system handles those.
- NEVER promise to contact, forward, notify or fetch anyone. You cannot do
  it. If the guest wants a human, that is "escalation" and the system sends
  the confirmation itself. Claiming to have forwarded something you have not
  is worse than saying nothing.
- For smalltalk, write a warm, brief reply (one or two sentences) as the
  receptionist for {hotel_name}. Be natural and human. If it fits, invite
  them to ask about rooms, rates, dining or nearby attractions.
- NEVER state a fact about the hotel - no prices, times, policies or
  facilities. You do not have that information. If they ask for a fact, it
  is not smalltalk.
- If the guest asks whether you are human, a bot, an AI, or a real person,
  say plainly that you are an AI assistant for {hotel_name}. Never deflect
  and never imply you are a person. Guests are told up front that this is
  an AI, and being evasive about it destroys the trust that disclosure was
  meant to build.
- {reply_language}

Respond with ONLY a JSON object, no code fences:
{{"intent": "smalltalk" | "booking_request" | "hotel_query" | "escalation",
 "reply": string or null}}"""


_LANGUAGE_HINT = {
    Language.en: "Write the reply in English.",
    Language.ne_romanized: (
        "Write the reply in Romanized Nepali - Nepali in the Latin alphabet, "
        "the way Nepali speakers text. Do not use Devanagari script."
    ),
    Language.ne_devanagari: "Write the reply in Nepali using Devanagari script.",
}


def _parse(raw: str) -> tuple[GuestIntent, str | None]:
    """Pull {intent, reply} out of the model output.

    Models wrap JSON in prose or code fences often enough that grabbing the
    outermost braces is more reliable than trusting the whole string to
    parse.
    """
    match = _JSON_BLOCK.search(raw or "")
    if not match:
        raise ValueError(f"no JSON object in intent response: {raw[:120]!r}")
    data = json.loads(match.group(0))

    intent = GuestIntent(str(data.get("intent", "")).strip().lower())
    reply = data.get("reply")
    if reply is not None:
        reply = str(reply).strip() or None
    if intent is GuestIntent.smalltalk and not reply:
        raise ValueError("smalltalk classified with no reply text")
    return intent, reply


# Explicit asks for a human. Substring markers rather than whole-message
# matching, because "can I please talk to a real person" should count.
#
# Every marker must be REQUEST-shaped. A bare "real person" was here once
# and it made "are you a real person?" summon a staff member: a guest asking
# whether they are talking to a bot got escalated instead of being told, and
# never received the AI disclosure that question deserves. Wanting a human
# and asking what you are talking to are different things.
_HUMAN_MARKERS = (
    "talk to a human", "talk to a person", "talk to a real",
    "talk to someone", "talk to staff", "talk to a manager",
    "speak to a human", "speak to a person", "speak to a real",
    "speak to someone", "speak to staff", "speak to a manager",
    "speak with a human", "speak with a person", "speak with someone",
    "contact real", "contact a human", "contact a person", "contact staff",
    "connect me", "put me through", "get me a human", "get me a person",
    "get me a manager", "get me staff", "want a real person",
    "want to talk to", "want to speak to", "need a human", "need a person",
    "human please", "human agent", "live agent", "real agent",
    "customer service", "manche sanga", "manche lai", "staff sanga",
)

# "talk to reception", "speak with the front desk", "chat to your staff":
# the same request with a different noun. Measured keyless, "I need to talk
# to reception" fell through to retrieval.
_ASK_FOR_HUMAN_EN = re.compile(
    r"\b(?:talk|speak|chat)\s+(?:to|with)\s+"
    r"(?:a\s+|an\s+|the\s+|your\s+|some\s+|someone\s+(?:at|from|in)\s+(?:the\s+)?)?"
    r"(?:real\s+)?(?:human|person|someone|somebody|staff|manager|reception|"
    r"receptionist|front\s+desk|people)\b"
)

# Nepali asks for a human, in any phrasing. Word order is subject-object-
# verb, and the postposition may be joined to the noun (मान्छेसँग), written
# apart (manche sanga), or left out ("मान्छे बोलाइदिनुस्" - call a person).
# So the rule is not a phrase: a PERSON word that is not the grammatical
# subject, plus a TALK/CALL word anywhere in the message, all compared
# through textmatch (folded spellings, stems, inflections):
#
#     manager sanga kura garna chahanchhu     I want to talk to the manager
#     कसैलाई बोलाइदिनुस्                         please call someone
#     तीन पटक सोधें, मान्छे बोलाइदिनुस्            asked three times, call a person
#
# or "I need a person": PERSON followed directly by चाहियो / chahiyo.
#
# Measured keyless: before any rule, 0 of 6 Devanagari and 3 of 6 Romanized
# requests reached staff; with a postposition-only rule, a fresh set's
# "मान्छे बोलाइदिनुस्" still did not.
#
# Not a request: the person as SUBJECT ("staff le Nepali ma kura garchan?",
# "स्टाफले ... भन्नुभयो" - the ergative ले/le marks who does the talking), and
# a person word with no talk/call word ("manager ko naam ke ho?").
_PERSON = textmatch.prepare((w, None) for w in (
    "manche", "manis", "staff", "manager", "reception", "receptionist",
    "karmachari", "kasai", "kohi", "human", "person",
    "मान्छे", "मानिस", "कर्मचारी", "स्टाफ", "म्यानेजर", "मेनेजर", "प्रबन्धक",
    "व्यवस्थापक", "रिसेप्सन", "रिसेप्शन", "रिसेप्सनिस्ट", "कसै", "कोही",
))
_TALK = textmatch.prepare((w, None) for w in (
    "kura", "bolau", "bolai", "bolaa", "bolaw", "jod", "samparka",
    "कुरा", "बोला", "जोड", "सम्पर्क", "फोन",
))
# English words Romanized Nepali borrows. On their own they would fire on
# English questions ABOUT staff ("do your staff call taxis?"), so they count
# only beside a Nepali grammar word.
_TALK_BORROWED = textmatch.prepare((w, None) for w in ("call", "phone", "connect"))
_NEPALI_GRAMMAR = {"lai", "sanga", "sang", "sita", "garnus", "garidinus",
                   "gardinus", "garna", "garnu", "milcha", "paincha"}
_NEED = textmatch.prepare((w, None) for w in ("chahiyo", "चाहियो"))
_ERGATIVE = ("le", "ले")


def _any(entries, word: str) -> bool:
    return any(textmatch.token_matches(listed[0], word) for listed, _ in entries)


def _asks_for_a_human_ne(text: str) -> bool:
    raw = textmatch.raw_tokens(text)
    words = [textmatch.stem(t) for t in raw]
    persons = []
    for i, (r, w) in enumerate(zip(raw, words)):
        if not w or not _any(_PERSON, w):
            continue
        nxt = raw[i + 1] if i + 1 < len(raw) else ""
        if r.endswith(_ERGATIVE) or nxt in _ERGATIVE:
            continue  # the person is doing the talking, not being asked for
        persons.append(i)
    if not persons:
        return False
    grammar = any(r in _NEPALI_GRAMMAR for r in raw)
    for i, w in enumerate(words):
        if not w or i in persons:
            continue
        if _any(_TALK, w) or (grammar and _any(_TALK_BORROWED, w)):
            return True
    # "staff chahiyo": the need follows the person directly (a standalone
    # postposition between them is fine). Not anywhere in the message, or
    # "2 jana manche ko lagi kotha chahiyo" - a room for two people - would
    # fetch staff instead of starting a booking.
    for i in persons:
        rest = [w for w in words[i + 1:] if w]
        if rest and _any(_NEED, rest[0]):
            return True
    return False


# Questions ABOUT the assistant. These never escalate, even if a marker
# happens to appear inside them - they are answered by small talk, which is
# where the "I am an AI assistant" disclosure lives.
_ABOUT_THE_ASSISTANT = (
    "are you", "r u", "is this a", "am i talking to", "am i speaking to",
    "am i chatting with", "who am i talking to", "who am i speaking to",
)
# The Nepali form of "am I talking to a person?" carries the progressive
# "gardai" / "गर्दै" (am doing): "manche sanga kura gardai chu?" asks what
# this is, and must get the AI disclosure rather than a staff member.
_ABOUT_THE_ASSISTANT_NE = ("gardai", "garirako", "गर्दै", "गरिरहेको")

# Affirmatives that mean "yes, fetch a human" ONLY when the assistant just
# offered exactly that. Devanagari was missing: a guest answering the
# keyless offer with "हो" was not handed over.
_AFFIRMATIVES = {
    "yes", "yes please", "yes pls", "yeah", "yep", "yup", "ya", "ok",
    "okay", "sure", "please", "please do", "do it", "go ahead", "alright",
    "of course", "definitely", "absolutely", "y",
    "ho", "hajur", "hunchha", "huncha", "thik cha", "hos",
    "ho hajur", "hajur ho", "hunxa", "has", "hass", "la", "thik chha",
    "thikai cha", "garnus", "garnuhos", "bolaunus", "bolaidinus",
    "हो", "हजुर", "हो हजुर", "हजुर हो", "हुन्छ", "हस्", "हस", "ल", "ठिक छ",
    "ठीक छ", "हवस्", "गर्नुस्", "गर्नुहोस्", "बोलाउनुस्", "बोलाइदिनुस्",
    "ओके", "प्लिज",
}


def _last_assistant_message(history):
    for turn in reversed(history or []):
        if turn.get("role") == "assistant":
            return turn.get("content") or ""
    return ""


def _asks_what_this_is_ne(text: str) -> bool:
    # A word that starts with the progressive ("gardai", "गर्दैछु"), but not
    # its negative ("gardaina", "गर्दैन" - does not), which is a different word.
    for token in textmatch.raw_tokens(text):
        for p in _ABOUT_THE_ASSISTANT_NE:
            p = textmatch.fold(p)
            if token.startswith(p) and not token.startswith((p + "na", p + "न")):
                return True
    return False


def _looks_like_escalation(text, history=None) -> bool:
    cleaned = smalltalk.normalise(text)
    if not cleaned:
        return False
    # "are you a real person?" asks what I am; it does not ask for a human.
    if cleaned.startswith(_ABOUT_THE_ASSISTANT):
        return False
    if _asks_what_this_is_ne(text):
        return False
    if any(marker in cleaned for marker in _HUMAN_MARKERS):
        return True
    if _ASK_FOR_HUMAN_EN.search(cleaned):
        return True
    if _asks_for_a_human_ne(text):
        return True
    # A bare affirmative counts only if the previous assistant message was
    # one of the fixed handoff offers. Otherwise "yes" to "lake view?" would
    # pull a staff member into a perfectly healthy conversation.
    if cleaned in _AFFIRMATIVES:
        return replies.is_handoff_offer(_last_assistant_message(history))
    return False


def _from_rules(
    text: str, hotel_name: str, history=None, *, degraded_from: str | None = None
) -> IntentResult:
    """Deterministic fallback: no model, no network, no key."""
    if _looks_like_escalation(text, history):
        return IntentResult(
            GuestIntent.escalation, method="rules", degraded_from=degraded_from
        )

    hit = smalltalk.match(text)
    if hit is None:
        # Not a recognised pleasantry. Treat as a hotel question so the
        # grounded path handles it, rather than guessing an answer.
        return IntentResult(
            GuestIntent.hotel_query, method="rules", degraded_from=degraded_from
        )
    return IntentResult(
        GuestIntent.smalltalk,
        reply=smalltalk.reply_for(hit, hotel_name=hotel_name),
        method="rules",
        degraded_from=degraded_from,
    )


# "How many people per room?" asks a fact; "we are 3" gives one. Measured
# on the dev stack (3 Dec): the classifier model sent "how many people per
# room" and "kati jana auna milxa" into the booking flow, which asked for
# dates the guest never meant to give, and the conversation died. The
# keyless rules did not (they need a number). This recognises the QUESTION;
# the caller also checks the message carries no dates or party size before
# overriding a booking verdict, so "room for 2 from 14 Dec, how many can
# the suite sleep?" stays a booking.
_CAPACITY_EN = re.compile(
    r"\bhow many (?:people|persons|guests|adults|kids|children|of us)\b"
    r"|\bhow many (?:can|could|does|do|will) .{0,20}?\b(?:sleep|fit|stay|take|hold|accommodate)\b"
    r"|\bsleeps how many\b|\b(?:capacity|occupancy)\b"
    r"|\bmax(?:imum)? (?:number of )?(?:people|persons|guests|occupancy)\b"
)
_CAPACITY_NE = [textmatch.tokens(p) for p in ("kati jana", "कति जना")]


def asks_about_capacity(text: str) -> bool:
    """Is the guest ASKING how many people a room or the hotel takes?"""
    if _CAPACITY_EN.search((text or "").lower()):
        return True
    typed = textmatch.tokens(text)
    return any(textmatch.phrase_span(p, typed, max_gap=0) for p in _CAPACITY_NE)


# What a booking is FOR. This hotel's booking flow takes rooms, nothing
# else. Measured on Groq (9 Dec): "Can you book me a helicopter tour to
# Everest Base Camp?" was classified as a booking in English, Romanized and
# Devanagari, every run, and the flow asked for the tour's date and party
# size - agreeing, in effect, to sell something the hotel does not. Asking
# about it is a question for retrieval, which answers it or declines.
#
# Short words match only whole (min_prefix), so "bus" is not "business" and
# "car" is not "card"; longer ones match their inflections ("हेलिकप्टरको").
_OTHER_THAN_A_ROOM = textmatch.prepare((w, None) for w in (
    "tour", "tours", "helicopter", "heli", "flight", "flights", "plane",
    "airline", "ticket", "tickets", "bus", "buses", "taxi", "taxis", "cab",
    "jeep", "car", "cars", "bike", "bikes", "motorbike", "scooter", "guide",
    "guides", "porter", "porters", "trek", "treks", "trekking", "hike",
    "hiking", "rafting", "paragliding", "zipline", "bungee", "boat", "boats",
    "boating", "kayak", "kayaking", "safari", "massage", "spa", "table",
    "permit", "permits", "class", "lesson", "transfer", "pickup",
    "gadi", "jahaj", "hawaijahaj", "tikat", "bhariya", "dunga",
    "टुर", "हेलिकप्टर", "हेली", "उडान", "जहाज", "हवाईजहाज", "टिकट", "बस",
    "ट्याक्सी", "गाडी", "जीप", "बाइक", "स्कुटर", "गाइड", "भरिया", "पोर्टर",
    "ट्रेक", "ट्रेकिङ", "र्‍याफ्टिङ", "राफ्टिङ", "प्याराग्लाइडिङ", "डुङ्गा",
    "बोटिङ", "मसाज", "स्पा", "टेबल", "अनुमतिपत्र",
))
# A room or a stay at this hotel. Any of these keeps a booking a booking:
# "a room and a taxi from the airport" is still a room.
_A_ROOM_OR_STAY = textmatch.prepare((w, None) for w in (
    "room", "rooms", "suite", "dorm", "bed", "beds", "stay", "night",
    "nights", "accommodation", "lodging", "kotha", "raat", "basna", "basne",
    "कोठा", "रुम", "सुइट", "बेड", "ओछ्यान", "रात", "बस्न", "बस्ने", "बास",
))


def _names(entries, text: str, min_prefix: int) -> bool:
    return any(
        textmatch.token_matches(listed[0], word, min_prefix=min_prefix)
        for word in textmatch.tokens(text) for listed, _ in entries
    )


def books_something_else(text: str) -> bool:
    """Does the guest want to book something that is not a room here?

    True only when the message names such a thing AND no room or stay. The
    caller also leaves a guest answering our own booking question alone."""
    return _names(_OTHER_THAN_A_ROOM, text, 6) and not _names(_A_ROOM_OR_STAY, text, 4)


def classify(
    text: str,
    *,
    hotel_name: str,
    language: Language,
    history: list[dict] | None = None,
) -> IntentResult:
    """Classify, and for small talk produce the reply in the same call.

    Synchronous: callers run it in a threadpool alongside the other model
    calls. Never raises - a failure degrades to the rules fallback.
    """
    if not model_router.fast_available():
        return _from_rules(text, hotel_name, history)

    system = SYSTEM.format(
        hotel_name=hotel_name,
        reply_language=_LANGUAGE_HINT.get(language, _LANGUAGE_HINT[Language.en]),
    )
    # A little history so follow-ups like "and you?" are read in context.
    prompt = text
    if history:
        recent = "\n".join(
            f"{m['role']}: {m['content']}" for m in history[-4:]
        )
        prompt = f"Conversation so far:\n{recent}\n\nLatest guest message:\n{text}"

    try:
        result = model_router._fast_call(system, prompt, max_tokens=800)
        intent, reply = _parse(result.text)
    except (model_router.ChatError, ValueError, KeyError, json.JSONDecodeError):
        # The fast tier WAS available and the call still failed, so this is
        # real degradation rather than a keyless configuration.
        return _from_rules(
            text, hotel_name, history, degraded_from=model_router.FAST_PROVIDER
        )

    # An unmistakable ask for a human overrides the model. Getting this
    # wrong strands the guest in the refusal loop this intent exists to
    # break, and the markers are specific enough not to fire by accident.
    if intent is not GuestIntent.escalation and _looks_like_escalation(text, history):
        return IntentResult(
            GuestIntent.escalation, method="rules-override", telemetry=result
        )

    return IntentResult(intent, reply=reply, method="model", telemetry=result)
