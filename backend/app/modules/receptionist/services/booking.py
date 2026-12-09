"""
Booking request collection (Slice E, US-2).

The guest describes a trip in their own words ("2 people, next weekend") and
the system fills in check-in, check-out, guest count and room preference
across however many turns it takes - no form.

Two rules shape the design:

1. RE-EXTRACT FROM THE WHOLE CONVERSATION every turn, rather than keeping a
   partially-filled draft. Guests change their minds ("actually make it
   Friday"), and a running slot machine has to detect and unwind that. Re-
   reading the transcript gets corrections for free.

2. NEVER TRUST THE MODEL'S ARITHMETIC. It proposes dates; this module
   validates them. "Next weekend" resolved to a Tuesday, a check-out before
   check-in, or a date in the past is caught here, not stored. A wrong date
   in a booking record is worse than no record: staff act on it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from conversa.core import model_router
from conversa.dialog.language import Language

_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)

REQUIRED_SLOTS = ("check_in_date", "check_out_date", "guest_count")

# Sanity bounds. Not business rules - just limits beyond which the value is
# certainly an extraction error rather than a real request.
MAX_GUESTS = 30
MAX_NIGHTS = 365
MAX_MONTHS_AHEAD = 24


@dataclass
class BookingSlots:
    check_in_date: date | None = None
    check_out_date: date | None = None
    guest_count: int | None = None
    room_type_preference: str | None = None

    @property
    def missing(self) -> list[str]:
        return [s for s in REQUIRED_SLOTS if getattr(self, s) is None]

    @property
    def complete(self) -> bool:
        return not self.missing


@dataclass
class Extraction:
    slots: BookingSlots
    # Guest-facing descriptions of values that failed validation.
    problems: list[str] = field(default_factory=list)
    follow_up: str | None = None
    telemetry: model_router.ChatResult | None = None
    # Set when slot extraction fell back because a model call failed.
    degraded_from: str | None = None


SYSTEM = """You extract booking details from a hotel conversation.

Today is {today} ({weekday}). The hotel is in timezone {timezone}.

Read the whole conversation and return the guest's CURRENT intent. If they
changed their mind, use the latest value, not the first.

Return ONLY a JSON object, no code fences:
{{
  "check_in_date": "YYYY-MM-DD" or null,
  "check_out_date": "YYYY-MM-DD" or null,
  "guest_count": integer or null,
  "room_type_preference": string or null,
  "follow_up": string or null
}}

Rules:
- Resolve relative dates against today. "This weekend" means the coming
  Saturday to Sunday. "Next weekend" means the Saturday after that.
- A date given without a year is the NEXT time that date comes round,
  which is often next year: in December, "14 January" means January of
  next year, never a January that has already passed.
- If the guest gives a number of nights, compute check_out from check_in.
- Only fill a field if the guest actually indicated it. Never invent dates
  or guest counts to be helpful - null is the correct answer when unknown.
- room_type_preference is free text as the guest described it ("lake view",
  "family room"), or null.
- "follow_up": if anything required is still missing, write one short, warm
  question asking ONLY for what is missing. If everything is present, null.
- {reply_language}"""

_LANGUAGE_HINT = {
    Language.en: "Write follow_up in English.",
    Language.ne_romanized: (
        "Write follow_up in Romanized Nepali - Latin alphabet, no Devanagari."
    ),
    Language.ne_devanagari: "Write follow_up in Nepali using Devanagari script.",
}

_SLOT_LABELS = {
    "check_in_date": "check-in date",
    "check_out_date": "check-out date",
    "guest_count": "number of guests",
}


_WEEKDAYS = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
    "mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3,
    "thurs": 3, "fri": 4, "sat": 5, "sun": 6,
}
# Lookarounds instead of word boundaries: same effect for these
# all-letter tokens, and no backslash escape to survive. Without a
# boundary, "sun" matches inside "sunrise" and "sat" inside "satisfied",
# which would fire on transcripts that never named a weekday.
_WEEKDAY_RE = re.compile(
    "(?<![a-zA-Z])(" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + ")(?![a-zA-Z])",
    re.IGNORECASE,
)


def weekday_check(
    transcript: str, slots: BookingSlots
) -> tuple[BookingSlots, list[str]]:
    """Verify extracted dates land on the weekday the guest actually named.

    Measured failure this exists to catch: on Sunday 23 Aug 2026, "next
    Friday to next Sunday" was extracted as Wed 26 -> Fri 28. Both dates are
    in the future and correctly ordered, so every other check passed while
    the answer was simply wrong.

    Deliberately conservative - it only fires when the guest named weekdays
    at all, and only clears a date whose weekday matches none of them. A
    guest who gives explicit calendar dates is never second-guessed.
    """
    named = {
        _WEEKDAYS[m.group(1).lower()] for m in _WEEKDAY_RE.finditer(transcript or "")
    }
    if not named:
        return _weekend_check(transcript, slots)

    # One weekday names ONE end of the stay. "From Friday, 2 nights" puts
    # the check-out on a Sunday the guest never said, and is right; "leaving
    # Sunday" does the same to the check-in. So with a single weekday, the
    # dates stand when either of them falls on it. Measured 9 Dec: the old
    # per-date check rejected that Friday enquiry outright.
    dates = [d for d in (slots.check_in_date, slots.check_out_date) if d]
    if len(named) == 1 and any(d.weekday() in named for d in dates):
        return slots, []

    problems: list[str] = []
    for field_name, label in (
        ("check_in_date", "check-in"),
        ("check_out_date", "check-out"),
    ):
        value = getattr(slots, field_name)
        if value is not None and value.weekday() not in named:
            problems.append(
                f"the {label} date I worked out ({value:%A %d %b}) does not "
                "fall on the day you mentioned"
            )
            setattr(slots, field_name, None)
    return slots, problems


_WEEKEND_RE = re.compile(r"(?<![a-zA-Z])week-?ends?(?![a-zA-Z])", re.IGNORECASE)


def _weekend_check(
    transcript: str, slots: BookingSlots
) -> tuple[BookingSlots, list[str]]:
    """A "weekend" stay must begin on a Friday or a Saturday.

    Measured 9 Dec 2026 (a Wednesday) with Groq: "is there availability
    next weekend?" came back as Thu 10 -> Fri 11 Dec and was saved, because
    the guest named no weekday for weekday_check to compare against.
    """
    if not _WEEKEND_RE.search(transcript or "") or slots.check_in_date is None:
        return slots, []
    if slots.check_in_date.weekday() in (4, 5):
        return slots, []
    problem = (
        f"the check-in date I worked out ({slots.check_in_date:%A %d %b}) "
        "is not at a weekend"
    )
    slots.check_in_date = None
    slots.check_out_date = None
    return slots, [problem]


def _parse_date(value) -> date | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def validate(slots: BookingSlots, *, today: date) -> tuple[BookingSlots, list[str]]:
    """Drop values that cannot be right, and say why in guest-facing terms.

    Rejected values are cleared rather than corrected, so the guest is asked
    again instead of being silently booked into a guessed date.
    """
    problems: list[str] = []

    if slots.check_in_date and slots.check_in_date < today:
        problems.append(
            f"the check-in date I understood ({slots.check_in_date:%d %b %Y}) "
            "is in the past"
        )
        slots.check_in_date = None

    if slots.check_in_date and slots.check_in_date > today + timedelta(
        days=31 * MAX_MONTHS_AHEAD
    ):
        problems.append(
            f"the check-in date I understood ({slots.check_in_date:%d %b %Y}) "
            "is unusually far ahead"
        )
        slots.check_in_date = None

    if slots.check_in_date and slots.check_out_date:
        if slots.check_out_date <= slots.check_in_date:
            problems.append(
                "the check-out date is not after the check-in date"
            )
            slots.check_out_date = None
        elif (slots.check_out_date - slots.check_in_date).days > MAX_NIGHTS:
            problems.append("that stay is longer than a year")
            slots.check_out_date = None
    elif slots.check_out_date and not slots.check_in_date:
        # A check-out with no check-in cannot be range-checked; keep it, the
        # guest will be asked for check-in next.
        pass

    if slots.guest_count is not None:
        if slots.guest_count < 1 or slots.guest_count > MAX_GUESTS:
            problems.append(
                f"a party of {slots.guest_count} does not look right"
            )
            slots.guest_count = None

    if slots.room_type_preference:
        slots.room_type_preference = slots.room_type_preference.strip()[:120] or None

    return slots, problems


# --- deterministic extraction (no model) ------------------------------------
#
# Used when the fast tier is absent (keyless) or its call failed. Without
# it, a hotel whose free model quota ran out could not take a single booking
# enquiry: every reply was "could you tell me the dates?", forever.
#
# It reads ONLY what is unambiguous - a day with a month name, an ISO date,
# a number with a unit ("2 guests", "3 nights"). It does not resolve
# "next weekend" or "the 14th", and it never reads 03/04 (March 4 or 3
# April depends on who typed it). Anything it cannot read is left empty,
# and the guest is asked for it, exactly as the model path does.

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
    r"aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    r"(?![a-z])"
)
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
_YEAR = r"(?:,?\s*(20\d\d))?"
_DASH = r"\s*(?:-|–|—|to|until|till)\s*"

_RANGE_DAY_MONTH = re.compile(rf"(?<!\d){_DAY}{_DASH}{_DAY}\s+(?:of\s+)?{_MONTH}{_YEAR}", re.I)
_RANGE_MONTH_DAY = re.compile(rf"{_MONTH}\s+{_DAY}{_DASH}{_DAY}(?!\d){_YEAR}", re.I)
_DAY_MONTH = re.compile(rf"(?<!\d){_DAY}\s+(?:of\s+)?{_MONTH}{_YEAR}", re.I)
_MONTH_DAY = re.compile(rf"{_MONTH}\s+{_DAY}(?!\d){_YEAR}", re.I)
_ISO = re.compile(r"(?<!\d)(20\d\d)-(\d{1,2})-(\d{1,2})(?!\d)")

_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_N = r"(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
_ADULTS = re.compile(
    rf"(?<![\w-]){_N}\s+(?:adults?|guests?|people|persons?|pax|of us)(?![a-z])", re.I
)
_CHILDREN = re.compile(rf"(?<![\w-]){_N}\s+(?:child(?:ren)?|kids?)(?![a-z])", re.I)
_PARTY = re.compile(
    rf"(?:we are|we're|party of|group of|family of)\s+{_N}(?![\w:])", re.I
)
#: "for a couple", "we are a couple": two guests. Not "a couple of nights".
_COUPLE = re.compile(r"(?<![a-z])(?:a|as a|for a)\s+couple(?![a-z])(?!\s+of\b)", re.I)
_NIGHTS = re.compile(rf"(?<![\w-]){_N}\s+nights?(?![a-z])", re.I)

_OUT_WORDS = ("check-out", "check out", "checkout", "leave", "leaving",
              "depart", "until", "till", " to ")
_IN_WORDS = ("check-in", "check in", "checkin", "arriv", "from")


# --- Nepali, for the rules path ----------------------------------------
# With no model, booking details are read by the English patterns above.
# A Nepali guest writes the same facts in a different shape - "२२ डिसेम्बर
# देखि २५ डिसेम्बर सम्म २ जना" - so the message is first rewritten into the
# shape those patterns read: ASCII digits, English month names, "2 guests",
# "3 nights". Measured keyless on R5 before this: 0 of 5 Devanagari booking
# cases worked, and Romanized "2 jana" was never read as a guest count.
# Gregorian month names only; Bikram Sambat months (पुस, माघ...) are not
# converted and still need a model.
_NE_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_NE_MONTHS = {
    "जनवरी": "January", "फेब्रुअरी": "February", "फेब्रुवरी": "February",
    "मार्च": "March", "अप्रिल": "April", "एप्रिल": "April", "मे": "May",
    "जुन": "June", "जुलाई": "July", "अगस्ट": "August", "अगष्ट": "August",
    "सेप्टेम्बर": "September", "सेप्टेम्भर": "September",
    "अक्टोबर": "October", "अक्टुबर": "October", "नोभेम्बर": "November",
    "डिसेम्बर": "December",
}
# Only right after a day number: "मे" alone also begins "मेरो" (my).
_NE_DATE = re.compile(
    r"(\d{1,2})\s*(" + "|".join(sorted(_NE_MONTHS, key=len, reverse=True)) + r")"
)
_NE_GUESTS = re.compile(r"(\d{1,2})\s*(?:जना|jana)(?![a-z])", re.I)
_NE_NIGHTS = re.compile(r"(\d{1,2})\s*(?:रात|raat|rat)(?![a-zऀ-ॿ])", re.I)

#: The postposition comes AFTER the date in Nepali: "२५ डिसेम्बर सम्म"
#: (until the 25th), "२७ डिसेम्बर मा निस्कन्छौं" (we leave on the 27th).
#: _label() reads the words before a date, so these are read after it.
#: Nepali words only: the English " to " after "14 Dec to 17 Dec" belongs
#: to the second date, not the first.
_NE_AFTER_OUT = ("सम्म", "samma", "निस्क", "nisk", "छोड", "chhod",
                 "मा चेक आउट", "मा चेक-आउट", "ma check out", "ma checkout")
_NE_AFTER_IN = ("देखि", "dekhi", "आउने", "aaune", "आइपुग", "aaipug",
                "मा चेक इन", "मा चेक-इन", "ma check in", "ma checkin")


def _for_rules(text: str) -> str:
    """A Nepali booking message in the shape the English patterns read."""
    text = (text or "").translate(_NE_DIGITS)
    text = _NE_DATE.sub(lambda m: f"{m.group(1)} {_NE_MONTHS[m.group(2)]}", text)
    text = _NE_GUESTS.sub(r"\1 guests", text)
    text = _COUPLE.sub("2 guests", text)
    return _NE_NIGHTS.sub(r"\1 nights", text)


def _label_after(text: str, end: int) -> str | None:
    after = text[end:end + 24].lower()
    best, label = len(after) + 1, None
    for words, value in ((_NE_AFTER_OUT, "out"), (_NE_AFTER_IN, "in")):
        for word in words:
            pos = after.find(word)
            if 0 <= pos < best:
                best, label = pos, value
    return label


def _number(token: str) -> int:
    token = token.lower()
    return _NUMBER_WORDS[token] if token in _NUMBER_WORDS else int(token)


def _month(token: str) -> int:
    return _MONTHS[token.lower()[:3]]


def _resolve(day: int, month: int, year: str | None, today: date) -> date | None:
    """A calendar date; with no year, the next time that day comes round."""
    try:
        if year:
            return date(int(year), month, day)
        candidate = date(today.year, month, day)
        return candidate if candidate >= today else date(today.year + 1, month, day)
    except ValueError:
        return None  # 31 February and the like: unreadable, so ask


def _label(text: str, start: int) -> str | None:
    """'in' or 'out' from the words just before a date, else None."""
    before = " " + text[max(0, start - 32):start].lower()
    best, label = -1, None
    for word in _OUT_WORDS:
        pos = before.rfind(word)
        if pos > best:
            best, label = pos, "out"
    for word in _IN_WORDS:
        pos = before.rfind(word)
        if pos > best:
            best, label = pos, "in"
    return label


def _dates_in(text: str, today: date) -> list[tuple[date, str | None]]:
    """Every explicit date in one message, in order, with its role if stated."""
    found: list[tuple[int, date, str | None]] = []
    taken: list[tuple[int, int]] = []

    def free(m: re.Match) -> bool:
        return all(m.end() <= a or m.start() >= b for a, b in taken)

    for m in _RANGE_DAY_MONTH.finditer(text):
        month = _month(m.group(3))
        first = _resolve(int(m.group(1)), month, m.group(4), today)
        second = _resolve(int(m.group(2)), month, m.group(4), today)
        if first and second:
            found += [(m.start(), first, "in"), (m.start() + 1, second, "out")]
            taken.append((m.start(), m.end()))
    for m in _RANGE_MONTH_DAY.finditer(text):
        if not free(m):
            continue
        month = _month(m.group(1))
        first = _resolve(int(m.group(2)), month, m.group(4), today)
        second = _resolve(int(m.group(3)), month, m.group(4), today)
        if first and second:
            found += [(m.start(), first, "in"), (m.start() + 1, second, "out")]
            taken.append((m.start(), m.end()))
    for pattern, day_group, month_group, year_group in (
        (_DAY_MONTH, 1, 2, 3),
        (_MONTH_DAY, 2, 1, 3),
    ):
        for m in pattern.finditer(text):
            if not free(m):
                continue
            value = _resolve(
                int(m.group(day_group)), _month(m.group(month_group)),
                m.group(year_group), today,
            )
            if value:
                label = _label(text, m.start()) or _label_after(text, m.end())
                found.append((m.start(), value, label))
                taken.append((m.start(), m.end()))
    for m in _ISO.finditer(text):
        if not free(m):
            continue
        try:
            value = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        found.append((m.start(), value, _label(text, m.start())))
        taken.append((m.start(), m.end()))

    found.sort(key=lambda item: item[0])
    return [(value, label) for _, value, label in found]


def _guests_in(text: str) -> int | None:
    adults = [_number(m.group(1)) for m in _ADULTS.finditer(text)]
    party = [_number(m.group(1)) for m in _PARTY.finditer(text)]
    children = [_number(m.group(1)) for m in _CHILDREN.finditer(text)]
    base = (adults or party or [None])[-1]
    if base is None and not children:
        return None
    return (base or 0) + (children[-1] if children else 0)


#: Words in a room type's name that say nothing about which room it is.
_GENERIC_ROOM_WORDS = {"room", "rooms", "the", "and", "with", "a", "of"}


def _room_in(text: str, room_names: list[str] | tuple[str, ...]) -> str | None:
    """The hotel's room type this message names, or None.

    Only the hotel's own room types, by name, so the value staff see is one
    they recognise. Two ways to name one:

      - the whole name: "the Lake View Deluxe", "Family Room"
      - one distinctive word of it followed by "room" or "suite": "a double
        room" for Garden Double, "the family room". Bare words do not count:
        "we are a family of 4" is a party, not a Family Room.

    A word shared by two room types ("garden" in Garden Double and Garden
    Twin) names neither, so it is left empty rather than guessed.
    """
    lowered = (text or "").lower()
    for name in sorted(room_names, key=len, reverse=True):
        if re.search(rf"(?<![\w]){re.escape(name.lower())}(?![\w])", lowered):
            return name
    hits: set[str] = set()
    for name in room_names:
        for word in re.findall(r"\w+", name.lower()):
            if len(word) < 4 or word in _GENERIC_ROOM_WORDS:
                continue
            if re.search(rf"(?<![\w]){re.escape(word)}\s+(?:rooms?|suite)(?![\w])", lowered):
                hits.add(name)
    return hits.pop() if len(hits) == 1 else None


def room_from_messages(
    guest_messages: list[str], room_names: list[str] | tuple[str, ...]
) -> str | None:
    """The latest room type the guest named, so a change of mind wins."""
    room = None
    for text in guest_messages:
        room = _room_in(text, room_names) or room
    return room


_YEAR_GIVEN = re.compile(r"(?<!\d)20\d\d(?!\d)")


def _next_occurrence(value: date | None, *, today: date, year_given: bool) -> date | None:
    """A past date the guest gave without a year, moved to next year.

    Measured 9 Dec 2026 with Groq: "14-16 January" came back as 2026-01-14,
    which validation then rejected as past - every January and February
    enquiry made in December was lost. The rule is the one extract_rules
    already applies: no year means the next time that date comes round.
    Only when the guest wrote no year; a past date they spelled out is
    still rejected, and they are asked again.
    """
    if value is None or value >= today or year_given:
        return value
    try:
        rolled = value.replace(year=value.year + 1)
    except ValueError:  # 29 February
        return value
    return rolled if rolled >= today else value


def mentions_booking_details(text: str, *, today: date) -> bool:
    """Does this message carry a date, a guest count or a number of nights?"""
    text = _for_rules(text)
    return bool(
        _dates_in(text, today) or _guests_in(text) is not None
        or _NIGHTS.search(text)
    )


def extract_rules(guest_messages: list[str], *, today: date) -> BookingSlots:
    """Slots from what the guest wrote, oldest message first, latest wins.

    Reading every message in order is what makes corrections work: "2
    guests" then "actually we are 3" leaves 3, as the model path would.
    """
    slots = BookingSlots()
    for text in guest_messages:
        text = _for_rules(text)
        dates = _dates_in(text, today)
        got_in = got_out = False
        for value, label in dates:
            if label == "out" or (label is None and got_in):
                slots.check_out_date, got_out = value, True
            else:
                slots.check_in_date, got_in = value, True
        nights = _NIGHTS.search(text)
        if nights and slots.check_in_date and not got_out:
            slots.check_out_date = slots.check_in_date + timedelta(
                days=_number(nights.group(1))
            )
        guests = _guests_in(text)
        if guests is not None:
            slots.guest_count = guests
    return slots


def _rules_extraction(
    guest_messages: list[str], transcript: str, *, today: date,
    degraded_from: str | None = None, room_names: tuple[str, ...] = (),
) -> Extraction:
    slots = extract_rules(guest_messages, today=today)
    slots.room_type_preference = room_from_messages(guest_messages, room_names)
    slots, problems = validate(slots, today=today)
    slots, weekday_problems = weekday_check("\n".join(guest_messages), slots)
    problems.extend(weekday_problems)
    if problems:
        detail = "; ".join(problems)
        follow_up = (
            f"Sorry, {detail}. " + _fallback_follow_up(slots.missing)
            if slots.missing else f"Sorry, {detail}. Could you confirm the dates?"
        )
    else:
        follow_up = _fallback_follow_up(slots.missing) if slots.missing else None
    return Extraction(
        slots=slots, problems=problems, follow_up=follow_up,
        degraded_from=degraded_from,
    )


def _guest_lines(transcript: str) -> list[str]:
    return [
        line[len("Guest: "):] for line in (transcript or "").splitlines()
        if line.startswith("Guest: ")
    ]


#: Phrases that start a booking on their own. Specific on purpose: a bare
#: "book" would send "can you book me a taxi?" down the booking path, and a
#: bare "available" would do the same to "is breakfast available?".
_BOOKING_PHRASES = (
    "book a room", "book room", "book rooms", "booking", "reservation",
    "reserve a room", "reserve room", "availability", "room available",
    "rooms available", "a room for", "rooms for", "room from", "stay from",
    "staying from", "want to stay", "like to stay", "book garna",
    "kotha chahiyo", "room chahiyo", "room book", "kotha book",
    # devanagari, always with the room in it: "कोठा बुक" (book a room),
    # "कोठा चाहियो" (I need a room). A bare "बुक गरिदिनु" (book it for me)
    # sent "हेलिकप्टर टुर बुक गरिदिनुहुन्छ?" - a helicopter tour the hotel
    # does not offer - into the booking flow. Not a bare "बुकिङ" either:
    # "बुकिङ रद्द गर्ने नियम" asks about the cancellation policy. A message
    # with dates AND a party size routes below without any phrase.
    "कोठा बुक", "रुम बुक", "कोठा चाहियो", "कोठा आरक्षण",
)

#: A guest saying they are coming, for the dates-without-a-party rule below.
_STAY_WORDS = (
    "coming", "arriv", "stay", "visit", "room", "kotha", "aaune", "aaudai",
    "कोठा", "आउने", "आउँदै", "बस्ने",
)

#: Words that make a message about booking POLICY rather than a booking.
_POLICY_WORDS = (
    "cancel", "radda", "rad garne", "रद्द", "क्यान्सिल", "policy", "niyam",
    "नियम", "refund", "firta", "फिर्ता",
)

#: The fixed openings of this module's own replies, so a guest answering
#: one ("14 December, 2 people") stays in the booking flow without a model.
_BOOKING_REPLY_MARKERS = (
    "could you tell me the check-in date", "could you tell me the check-out date",
    "could you tell me the number of guests", "could you confirm the dates",
    "i have noted your request", "tapai ko request note garey",
    "तपाईंको अनुरोध नोट गरेँ",
)


def is_booking_prompt(previous_reply: str) -> bool:
    """Was our last message one of this module's own booking questions?"""
    previous = (previous_reply or "").lower()
    return any(marker in previous for marker in _BOOKING_REPLY_MARKERS)


def looks_like_booking(text: str, *, previous_reply: str, today: date) -> bool:
    """Keyless routing: should this message go to the booking flow?

    The rules classifier only knows greetings and requests for a human, so
    without this a hotel running without a model never took a booking.
    """
    text = _for_rules(text)
    lowered = text.lower()
    # A question ABOUT bookings ("booking cancel garne niyam ke ho?" - what
    # is the cancellation policy?) mentions "booking" and is not one. With
    # no date or party size in it, it is a policy question for retrieval.
    asks_about_policy = any(w in lowered for w in _POLICY_WORDS)
    if asks_about_policy and not (
        _dates_in(text, today) or _guests_in(text) is not None
    ):
        return False
    if any(phrase in lowered for phrase in _BOOKING_PHRASES):
        return True
    details = mentions_booking_details(text, today=today)
    if not details:
        return False
    # A date AND a party size, unprompted, is a booking request.
    if _dates_in(text, today) and _guests_in(text) is not None:
        return True
    # So is a stay: two dates, or a date and a number of nights, from a
    # guest saying they are coming. "We're coming to Pokhara 15-18 Jan"
    # carries no party size and was answered from the knowledge base
    # instead (measured keyless, 9 Dec). The arrival words keep "is the
    # restaurant open 24-26 Dec?" out.
    stay = len(_dates_in(text, today)) >= 2 or bool(
        _dates_in(text, today) and _NIGHTS.search(text)
    )
    if stay and any(word in lowered for word in _STAY_WORDS):
        return True
    # Otherwise only when answering or correcting our own booking prompt.
    return is_booking_prompt(previous_reply)


def _fallback_follow_up(missing: list[str]) -> str:
    labels = [_SLOT_LABELS[m] for m in missing]
    if len(labels) == 1:
        joined = labels[0]
    elif len(labels) == 2:
        joined = f"{labels[0]} and {labels[1]}"
    else:
        joined = ", ".join(labels[:-1]) + f", and {labels[-1]}"
    return f"Happy to help with that. Could you tell me the {joined}?"


def extract(
    transcript: str,
    *,
    today: date,
    timezone: str,
    language: Language,
    room_names: list[str] | tuple[str, ...] = (),
) -> Extraction:
    """Pull booking slots out of the conversation, then validate them.

    `room_names` are the hotel's room types. Without a model they are the
    only way a room preference is read at all; with one, they replace the
    model's wording when it named one of them, and fill in a room the
    model missed.
    """
    guests_said = _guest_lines(transcript)
    room_names = tuple(room_names)
    if not model_router.fast_available():
        # No model: read only what is explicit, ask for the rest.
        return _rules_extraction(
            guests_said, transcript, today=today, room_names=room_names
        )

    system = SYSTEM.format(
        today=today.isoformat(),
        weekday=today.strftime("%A"),
        timezone=timezone or "Asia/Kathmandu",
        reply_language=_LANGUAGE_HINT.get(language, _LANGUAGE_HINT[Language.en]),
    )

    try:
        result = model_router._fast_call(system, transcript, max_tokens=900)
        match = _JSON_BLOCK.search(result.text or "")
        if not match:
            raise ValueError("no JSON in extraction response")
        data = json.loads(match.group(0))
    except (model_router.ChatError, ValueError, json.JSONDecodeError):
        # Available but failed: fall back to the explicit-only reading, and
        # record the degradation.
        return _rules_extraction(
            guests_said, transcript, today=today,
            degraded_from=model_router.FAST_PROVIDER, room_names=room_names,
        )

    guest_count = data.get("guest_count")
    try:
        guest_count = int(guest_count) if guest_count is not None else None
    except (TypeError, ValueError):
        guest_count = None

    room = str(data["room_type_preference"]) if data.get("room_type_preference") else None
    # The hotel's own name for it when the model's wording contains one;
    # the guest's own words for the room when the model missed it.
    room = (
        (_room_in(room, room_names) if room else None)
        or room
        or room_from_messages(guests_said, room_names)
    )
    year_given = bool(_YEAR_GIVEN.search(" ".join(guests_said)))
    slots = BookingSlots(
        check_in_date=_next_occurrence(
            _parse_date(data.get("check_in_date")), today=today, year_given=year_given
        ),
        check_out_date=_next_occurrence(
            _parse_date(data.get("check_out_date")), today=today, year_given=year_given
        ),
        guest_count=guest_count,
        room_type_preference=room,
    )
    slots, problems = validate(slots, today=today)
    # Guest lines only: our own confirmation ("Mon 21 Dec ...") names
    # weekdays too, and a guest correcting their dates afterwards would
    # otherwise have the new, right dates rejected against the old ones.
    slots, weekday_problems = weekday_check("\n".join(guests_said), slots)
    problems.extend(weekday_problems)

    follow_up = data.get("follow_up")
    follow_up = str(follow_up).strip() if follow_up else None
    if slots.missing and not follow_up:
        follow_up = _fallback_follow_up(slots.missing)
    if problems:
        # The model's own follow-up will not mention a value we just
        # rejected, so replace it with one that does.
        detail = "; ".join(problems)
        follow_up = (
            f"Sorry, {detail}. " + _fallback_follow_up(slots.missing)
            if slots.missing
            else f"Sorry, {detail}. Could you confirm the dates?"
        )

    return Extraction(
        slots=slots, problems=problems, follow_up=follow_up, telemetry=result
    )


def confirmation_text(slots: BookingSlots, *, language: Language) -> str:
    """Read the saved values back. Templated on purpose.

    A confirmation restates facts that are about to be acted on by staff, so
    it must match the stored row exactly. Letting a model paraphrase it
    invites a number to drift between what the guest saw and what was saved.
    """
    nights = (slots.check_out_date - slots.check_in_date).days
    check_in = f"{slots.check_in_date:%a %d %b %Y}"
    check_out = f"{slots.check_out_date:%a %d %b %Y}"
    guests = slots.guest_count
    room = slots.room_type_preference

    if language is Language.ne_devanagari:
        base = (
            f"तपाईंको अनुरोध नोट गरेँ: {check_in} देखि {check_out} सम्म "
            f"({nights} रात), {guests} जना।"
        )
        if room:
            base += f" कोठाको रुचि: {room}।"
        return base + " हाम्रो स्टाफले चाँडै सम्पर्क गर्नुहुनेछ।"

    if language is Language.ne_romanized:
        base = (
            f"Tapai ko request note garey: {check_in} dekhi {check_out} samma "
            f"({nights} raat), {guests} jana."
        )
        if room:
            base += f" Room preference: {room}."
        return base + " Hamro staff le chandai sampark garnu hunecha."

    base = (
        f"I have noted your request: {check_in} to {check_out} "
        f"({nights} night{'s' if nights != 1 else ''}) for {guests} "
        f"guest{'s' if guests != 1 else ''}."
    )
    if room:
        base += f" Room preference: {room}."
    return base + " Our staff will contact you shortly to confirm."
