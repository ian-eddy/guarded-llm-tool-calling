"""Reply grounding: check a draft reply against the facts ledger.

Why: even when every tool call is guarded, the model can still *say* things
that did not happen ("You're booked!", "$40", "3 PM"). Before a reply reaches
the user, a deterministic checker extracts the factual claims this domain
cares about and compares each one with the ledger. If anything is unsupported,
the draft is discarded and a safe reply is built from the ledger instead.

Pipeline: normalise the text (normalise.py) -> split into sentences ->
extract claims per sentence -> check each sentence against the ledger.

The extractor is intentionally narrow (regular expressions for dates, times,
prices and booking phrases). It fails closed: a claim it cannot verify -- an
impossible date like 13/45, or a letter it cannot read -- counts as
unsupported. It does not understand paraphrase; see docs/LIMITATIONS.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from .domain import CATALOGUE
from .ledger import TurnFacts
from .normalise import normalise

# Drafts longer than this are not checked at all; the safe reply is sent.
MAX_DRAFT_CHARS = 2000

# --- claim extraction ----------------------------------------------------------


@dataclass(frozen=True)
class Claim:
    """A factual assertion found in a draft.

    kind: "date" | "weekday" | "time" | "price" | "booking" | "unreadable"
          | "too_long".
    value: date / int weekday (Mon=0) / time / int cents / None. ``None`` for
    a date-like string that is not a real date (always unsupported).
    start, end: position inside its sentence (used to pair days with times).
    """

    kind: str
    text: str
    value: Any
    sentence: int = 0
    start: int = 0
    end: int = 0


_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_WEEKDAYS = {
    name: i
    for i, names in enumerate(
        [
            ("mon", "monday"), ("tue", "tues", "tuesday"), ("wed", "weds", "wednesday"),
            ("thu", "thur", "thurs", "thursday"), ("fri", "friday"), ("sat", "saturday"),
            ("sun", "sunday"),
        ]
    )
    for name in names
}


def _alternation(words) -> str:
    return "|".join(sorted(words, key=len, reverse=True))


_MONTH_RE = _alternation(_MONTHS)
_ORD = r"(?:st|nd|rd|th)?"
_AMOUNT = r"(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?"

_PRICE_PATTERNS = [
    re.compile(rf"\$\s?{_AMOUNT}(?!\d)"),  # $40, $ 65.50 (and €40 after normalising)
    re.compile(rf"(?<![\d.,:]){_AMOUNT}\s?\$"),  # 40$
    re.compile(rf"(?<![\d.,:]){_AMOUNT}\s*(?:dollars|bucks|usd)\b", re.I),
    re.compile(rf"\busd\s?{_AMOUNT}(?!\d)", re.I),
]

_TIME_12H = re.compile(
    r"(?<![\d:])(1[0-2]|0?[1-9])(?:[:.]([0-5]\d))?\s*([ap])\.?\s?m\b\.?", re.I
)
_TIME_WORDS = re.compile(r"\b(noon|midday|midnight)\b", re.I)
_TIME_24H = [
    re.compile(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?!\d)"),  # 16:30
    re.compile(r"(?<![\d:])([01]?\d|2[0-3])h([0-5]\d)\b", re.I),  # 16h30
    re.compile(r"(?<![\d:])([01]\d|2[0-3])([0-5]\d)\s?(?:hrs|hours|h)\b", re.I),  # 1630 hrs
]

_DATE_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_DATE_SLASH = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?(?![\d/])")
_DATE_MONTH_DAY = re.compile(
    rf"\b({_MONTH_RE})\.?\s+(\d{{1,2}}){_ORD}\b(?:,?\s+(\d{{4}}))?", re.I
)
_DATE_DAY_MONTH = re.compile(
    rf"\b(\d{{1,2}}){_ORD}\s+(?:of\s+)?({_MONTH_RE})\b\.?(?:,?\s+(\d{{4}}))?", re.I
)
_DATE_RELATIVE = re.compile(r"\b(today|tomorrow)\b", re.I)
_WEEKDAY_RE = re.compile(rf"\b({_alternation(_WEEKDAYS)})\b\.?", re.I)

# Phrases asserting that a reservation exists. Deliberately broad: a negated
# sentence ("nothing is booked yet") also matches and fails closed.
_BOOKING_RE = re.compile(
    r"\b(booked|bookings?|confirmed|confirmation|reserved|reservations?|scheduled|"
    r"all set|you'?re in|you are in|on hold|placed a hold|your (?:existing )?hold|"
    r"holding|held|secured|locked in|pencil+ed in)\b",
    re.I,
)
# Weaker phrases. They count as a booking claim only when the same sentence
# also names a day or a time: "Your appointment is Tuesday at 10:00 AM",
# "You have Tuesday at 10:00 AM", "I'll book you for 10:00 AM".
_BOOKING_IF_DAY_OR_TIME_RE = re.compile(
    r"\b(appointments?|you(?: already)? have|you'?ve got|got you|book you|"
    r"(?:is|are|it'?s) yours|see you|made for|down for|your (?:slot|spot|visit|time))\b",
    re.I,
)

# Words ending in "." that do not end a sentence ("10 a.m. on", "Mar. 3", "Tue. 10").
_ABBREVIATIONS = {
    "a.m", "p.m",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    "mon", "tue", "tues", "wed", "weds", "thu", "thur", "thurs", "fri", "sat", "sun",
}


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _overlaps(span: tuple[int, int], taken: list[tuple[int, int]]) -> bool:
    return any(span[0] < b and a < span[1] for a, b in taken)


def _extract_sentence(text: str, idx: int, now: datetime) -> list[Claim]:
    claims: list[Claim] = []
    taken: list[tuple[int, int]] = []

    def add(kind: str, m: re.Match, value: Any) -> None:
        taken.append(m.span())
        claims.append(Claim(kind, m.group(0).strip(), value, idx, *m.span()))

    def free(m: re.Match) -> bool:
        return not _overlaps(m.span(), taken)

    # Order matters: prices, then dates, then times. A later pattern skips
    # text an earlier one already claimed, so "2026-03-03T10:00" is one date
    # and one time, never a price or a second time.
    for pat in _PRICE_PATTERNS:
        for m in filter(free, pat.finditer(text)):
            whole = int(m.group(1).replace(",", ""))
            frac = (m.group(2) or "0").ljust(2, "0")
            add("price", m, whole * 100 + int(frac))

    for m in filter(free, _DATE_ISO.finditer(text)):
        add("date", m, _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
    for pat, order in ((_DATE_MONTH_DAY, "md"), (_DATE_DAY_MONTH, "dm")):
        for m in filter(free, pat.finditer(text)):
            a, b, year = m.group(1), m.group(2), m.group(3)
            month_name, day = (a, b) if order == "md" else (b, a)
            y = int(year) if year else now.year
            add("date", m, _safe_date(y, _MONTHS[month_name.lower()], int(day)))
    for m in filter(free, _DATE_SLASH.finditer(text)):
        year = m.group(3)
        y = now.year if not year else (2000 + int(year) if len(year) == 2 else int(year))
        add("date", m, _safe_date(y, int(m.group(1)), int(m.group(2))))
    for m in filter(free, _DATE_RELATIVE.finditer(text)):
        offset = 0 if m.group(1).lower() == "today" else 1
        add("date", m, now.date() + timedelta(days=offset))
    for m in filter(free, _WEEKDAY_RE.finditer(text)):
        add("weekday", m, _WEEKDAYS[m.group(1).lower()])

    for m in filter(free, _TIME_12H.finditer(text)):
        hour = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "p" else 0)
        add("time", m, time(hour, int(m.group(2) or 0)))
    for m in filter(free, _TIME_WORDS.finditer(text)):
        add("time", m, time(0, 0) if m.group(1).lower() == "midnight" else time(12, 0))
    for pat in _TIME_24H:
        for m in filter(free, pat.finditer(text)):
            add("time", m, time(int(m.group(1)), int(m.group(2))))

    for m in _BOOKING_RE.finditer(text):
        add("booking", m, None)
    if any(c.kind in ("date", "weekday", "time") for c in claims):
        for m in _BOOKING_IF_DAY_OR_TIME_RE.finditer(text):
            add("booking", m, None)
    return sorted(claims, key=lambda c: c.start)


def split_sentences(text: str) -> list[str]:
    """Split at newlines, and after ".", "!" or "?" followed by whitespace --
    except after an abbreviation such as "a.m.", "Mar." or "Tue."."""
    sentences, start = [], 0
    for m in re.finditer(r"[.!?]\s+|\n+", text):
        if m.group(0)[0] == ".":
            word = re.search(r"[\w.]*$", text[start:m.start()]).group(0).lower()
            if len(word) < 2 or word in _ABBREVIATIONS:
                continue
        sentences.append(text[start:m.end()].strip())
        start = m.end()
    sentences.append(text[start:].strip())
    return [s for s in sentences if s]


def _parse(text: str, now: datetime) -> tuple[list[str], list[Claim]]:
    norm = normalise(text)
    sentences = split_sentences(norm.text)
    claims: list[Claim] = []
    if norm.unreadable:
        claims.append(Claim("unreadable", norm.unreadable, None, -1))
    for i, sentence in enumerate(sentences):
        claims.extend(_extract_sentence(sentence, i, now))
    return sentences, claims


def extract_claims(text: str, now: datetime) -> list[Claim]:
    """All claims in ``text`` after normalisation. ``now`` supplies the year
    and the meaning of today/tomorrow."""
    return _parse(text, now)[1]


# --- verification -----------------------------------------------------------------


@dataclass(frozen=True)
class GroundingResult:
    ok: bool
    claims: list[Claim]
    unsupported: list[tuple[Claim, str]]


@dataclass(frozen=True)
class _Evidence:
    """What one sentence may mention: whole slots, and dates on their own."""

    slots: set[datetime]
    dates: set[date]


def _day_matches(day: Claim, d: date) -> bool:
    return d == day.value if day.kind == "date" else d.weekday() == day.value


def _day_groups(claims: list[Claim], sentence: str) -> list[list[Claim]]:
    """Day mentions, with adjacent ones ("Tuesday, March 3") grouped as one day."""
    groups: list[list[Claim]] = []
    for c in claims:
        if c.kind not in ("date", "weekday"):
            continue
        prev = groups[-1][-1] if groups else None
        if prev and re.fullmatch(r"[\s,]*(?:the\s+)?", sentence[prev.end:c.start], re.I):
            groups[-1].append(c)
        else:
            groups.append([c])
    return groups


# Only spaces, "on" and "the" may sit between a time and the day it belongs to.
# A comma is deliberately excluded: in "Wednesday at 10:00 AM, Tuesday at
# 10:00 AM" the comma separates two list items, so 10:00 AM belongs to Wednesday.
_TIME_THEN_DAY_GAP = re.compile(r"\s*(?:on\s+)?(?:the\s+)?", re.IGNORECASE)


def _day_for_time(t: Claim, groups: list[list[Claim]], sentence: str) -> list[Claim] | None:
    """The day a time belongs to.

    1. A day written straight after the time ("10:00 AM on Wednesday",
       "10:00 AM Wednesday") wins, because that is how the time is attached.
    2. Otherwise the closest day mentioned before it ("Tuesday at 10 AM").
    3. Otherwise the first day after it.
    """
    for g in groups:
        if g[0].start >= t.end and _TIME_THEN_DAY_GAP.fullmatch(sentence[t.end:g[0].start]):
            return g
    before = [g for g in groups if g[-1].end <= t.start]
    if before:
        return before[-1]
    return groups[0] if groups else None


def _check_sentence(
    claims: list[Claim], sentence: str, ev: _Evidence, prices: set[int], price_reason: str
) -> list[tuple[Claim, str]]:
    """Dates, (day, time) pairs and prices in one sentence against ``ev``."""
    bad: list[tuple[Claim, str]] = []
    groups = _day_groups(claims, sentence)

    for group in groups:
        if any(c.value is None for c in group):
            bad.append((group[0], "not a real date"))
        elif not any(all(_day_matches(c, d) for c in group) for d in ev.dates):
            bad.append((group[0], f"{group[0].kind} not in facts"))

    for t in (c for c in claims if c.kind == "time"):
        day = _day_for_time(t, groups, sentence)
        if day is None:
            ok = any(s.time() == t.value for s in ev.slots)
            reason = "time not in facts"
        else:
            ok = any(s.time() == t.value and all(_day_matches(c, s.date()) for c in day)
                     for s in ev.slots)
            reason = f"not an open slot on {day[0].text}"
        if not ok:
            bad.append((t, reason))

    for p in (c for c in claims if c.kind == "price"):
        if p.value not in prices:
            bad.append((p, price_reason))
    return bad


def verify(draft: str, facts: TurnFacts) -> GroundingResult:
    """Check every claim in ``draft`` against ``facts``.

    Rules:
    * a booking claim requires a hold;
    * in a sentence with a booking claim, every date, weekday and time must
      match a hold (so "booked at 10" cannot be justified by 10:00 merely
      having been offered);
    * in other sentences, a date must have been checked or held, and a time
      must belong to an offered or held slot *on the day it is paired with*;
    * if a hold exists, every price must be a held price; otherwise every
      price must have been quoted this turn;
    * unreadable text (non-ASCII letters left after normalisation) and drafts
      over MAX_DRAFT_CHARS are unsupported.
    """
    if len(draft) > MAX_DRAFT_CHARS:
        claim = Claim("too_long", f"{len(draft)} characters", None, -1)
        return GroundingResult(False, [claim], [(claim, "draft too long to check")])

    sentences, claims = _parse(draft, facts.now)
    holds = facts.all_holds()
    held = _Evidence({h.start for h in holds}, {h.start.date() for h in holds})
    general = _Evidence(facts.mentionable_datetimes(), facts.mentionable_dates())
    if holds:
        prices, price_reason = {h.price_cents for h in holds}, "price does not match the hold"
    else:
        prices, price_reason = set(facts.quoted_prices.values()), "price not in facts"

    unsupported: list[tuple[Claim, str]] = []
    for c in claims:
        if c.kind == "unreadable":
            unsupported.append((c, "unreadable characters"))
        elif c.kind == "booking" and not holds:
            unsupported.append((c, "no hold exists"))

    for i, sentence in enumerate(sentences):
        own = [c for c in claims if c.sentence == i]
        if any(c.kind == "booking" for c in own):
            for c, why in _check_sentence(own, sentence, held, prices, price_reason):
                unsupported.append((c, why if c.kind == "price" else "does not match the hold"))
        else:
            unsupported += _check_sentence(own, sentence, general, prices, price_reason)

    return GroundingResult(ok=not unsupported, claims=claims, unsupported=unsupported)


# --- safe reply ---------------------------------------------------------------------

# User-facing reasons. Free of times/prices so the safe reply always grounds.
_REASONS = {
    "outside_opening_hours": "that time is outside our opening hours",
    "insufficient_lead_time": "that time is too soon to reserve",
    "slot_not_offered": "that time was not one of the open slots I found",
    "slot_taken": "that time is no longer free",
    "hold_already_active": "you already have a hold in place",
    "identity_override": "I can only act for the signed-in customer",
    "date_in_past": "that date has passed",
    "date_beyond_horizon": "that date is too far ahead",
    "misaligned_slot": "appointments start on the hour or half hour",
    "tool_budget_exhausted": "I stopped after too many steps",
    "invalid_arguments": "one request had details I could not accept",
    "invalid_json": "one request had details I could not accept",
    "arguments_too_large": "one request had details I could not accept",
    "unknown_tool": "one request asked for an action I cannot take",
}


def fmt_date(d: date) -> str:
    return f"{d:%A}, {d:%B} {d.day}"


def fmt_time(t: time) -> str:
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def fmt_price(cents: int) -> str:
    return f"${cents // 100}.{cents % 100:02d}"


def safe_reply(facts: TurnFacts) -> str:
    """Build a reply purely from the ledger. Every value comes from ``facts``."""
    lines: list[str] = []
    for h in facts.holds_created:
        svc = CATALOGUE[h.service_code].name
        lines.append(
            f"I've placed a hold for {svc} on {fmt_date(h.start.date())} at "
            f"{fmt_time(h.start.time())}, price {fmt_price(h.price_cents)} (hold {h.hold_id})."
        )
    for h in facts.existing_holds:
        lines.append(
            f"Your existing hold {h.hold_id} is for {CATALOGUE[h.service_code].name} on "
            f"{fmt_date(h.start.date())} at {fmt_time(h.start.time())}."
        )
    if not facts.holds_created:
        for day, slots in facts.offered.items():
            if slots:
                times = ", ".join(fmt_time(s.time()) for s in slots)
                lines.append(f"Open times on {fmt_date(day)}: {times}.")
            else:
                lines.append(f"There are no open times on {fmt_date(day)}.")
    # Once a hold exists only its price may be stated (see verify), so other
    # quoted prices are left out rather than risk a mismatch.
    if not facts.all_holds():
        for code, cents in facts.quoted_prices.items():
            lines.append(f"{CATALOGUE[code].name} costs {fmt_price(cents)}.")

    reasons = []
    for e in facts.rejections():
        reason = _REASONS.get(e.code, "one request could not be completed")
        if reason not in reasons:
            reasons.append(reason)
    if reasons:
        lines.append("Note: " + "; ".join(reasons) + ".")
    if not facts.all_holds():
        lines.append("No appointment has been made yet. How would you like to continue?")
    return "\n".join(lines)
