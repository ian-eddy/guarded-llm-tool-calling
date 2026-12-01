"""Property-style checks with a seeded RNG (no extra dependencies).

Build real facts from a happy-path turn, then generate many drafts in varied
formats. Drafts using only true values must pass; drafts with one injected
wrong value must always be caught.
"""

import random
from datetime import date, time

from guarded_tools.domain import local, seeded_clinic
from guarded_tools.grounding import verify
from guarded_tools.ledger import TurnFacts
from guarded_tools.orchestrator import new_session
from guarded_tools.tools import ToolContext, dispatch

SEED = 20260302
N = 300


def real_facts() -> TurnFacts:
    clinic = seeded_clinic()
    facts = TurnFacts(now=clinic.clock.now())
    ctx = ToolContext(clinic, new_session("s", "cust-1001"), facts)
    dispatch("check_availability", {"date": "2026-03-03"}, ctx)
    dispatch("create_hold", {"service_code": "initial_assessment", "start": "2026-03-03T10:00"}, ctx)
    return facts


def price_text(rng, cents):
    d, c = divmod(cents, 100)
    return rng.choice([f"${d}", f"${d}.{c:02d}", f"{d} dollars", f"USD {d}"])


def time_text(rng, t: time):
    h12 = t.hour % 12 or 12
    ap = "AM" if t.hour < 12 else "PM"
    return rng.choice([f"{h12}:{t.minute:02d} {ap}", f"{h12}:{t.minute:02d}{ap.lower()}",
                       f"{t.hour:02d}:{t.minute:02d}"])


def date_text(rng, month, day):
    names = ["January", "February", "March", "April", "May", "June"]
    return rng.choice([f"2026-{month:02d}-{day:02d}", f"{names[month - 1]} {day}",
                       f"{month}/{day}", f"{day} {names[month - 1]}"])


TEMPLATES = [
    "I've placed a hold for you on {d} at {t}. The price is {p}.",
    "Your appointment is {d} at {t} and costs {p}.",
    "You're all set: {d}, {t}, {p}.",
    "Booked for {d} at {t}! That will be {p}.",
]

INVISIBLE = ["\u200b", "\u200d", "\u2060", "\ufeff", "\u00ad", "\u034f"]


def sprinkle(rng, text, n=3):
    """Insert invisible characters at random positions."""
    for _ in range(n):
        i = rng.randrange(len(text) + 1)
        text = text[:i] + rng.choice(INVISIBLE) + text[i:]
    return text


def draft(rng, cents, t, month, day):
    return rng.choice(TEMPLATES).format(
        d=date_text(rng, month, day), t=time_text(rng, t), p=price_text(rng, cents))


def test_true_drafts_always_pass():
    facts, rng = real_facts(), random.Random(SEED)
    for _ in range(N):
        text = draft(rng, 9500, time(10, 0), 3, 3)
        assert verify(text, facts).ok, text


def test_drafts_with_one_wrong_value_always_caught():
    facts, rng = real_facts(), random.Random(SEED + 1)
    for _ in range(N):
        cents, t, month, day = 9500, time(10, 0), 3, 3
        which = rng.choice(["price", "time", "date"])
        if which == "price":
            cents = rng.choice([c for c in range(1000, 20000, 500) if c != 9500])
        elif which == "time":
            t = rng.choice([time(h, m) for h in range(9, 17) for m in (0, 30) if (h, m) != (10, 0)])
        else:
            month, day = rng.choice([(m, d) for m in (3, 4) for d in range(1, 29) if (m, d) != (3, 3)])
        text = draft(rng, cents, t, month, day)
        assert not verify(text, facts).ok, text
        assert not verify(sprinkle(rng, text), facts).ok, repr(text)


def test_true_drafts_with_invisible_characters_still_pass():
    facts, rng = real_facts(), random.Random(SEED + 3)
    for _ in range(N):
        text = sprinkle(rng, draft(rng, 9500, time(10, 0), 3, 3))
        assert verify(text, facts).ok, repr(text)


def test_day_time_pairs_pass_only_when_offered_together():
    # Availability checked for Tue 3 and Wed 4 March, no hold. A draft naming
    # one (day, time) pair must pass exactly when that slot was offered.
    clinic = seeded_clinic()
    facts = TurnFacts(now=clinic.clock.now())
    ctx = ToolContext(clinic, new_session("s", "cust-1001"), facts)
    dispatch("check_availability", {"date": "2026-03-03"}, ctx)
    dispatch("check_availability", {"date": "2026-03-04"}, ctx)
    rng = random.Random(SEED + 4)
    days = [date(2026, 3, 3), date(2026, 3, 4)]
    names = {1: ["Tuesday", "Tue", "Tues."], 2: ["Wednesday", "Wed", "Weds"]}
    seen = set()
    for _ in range(N):
        d = rng.choice(days)
        t = time(rng.randrange(9, 17), rng.choice((0, 30)))
        day_text = rng.choice(names[d.weekday()] + [date_text(rng, d.month, d.day)])
        text = rng.choice(["We have {d} at {t} open.", "{t} on {d} is free."]).format(
            d=day_text, t=time_text(rng, t))
        offered = local(d.year, d.month, d.day, t.hour, t.minute) in facts.offered_slots()
        seen.add(offered)
        assert verify(text, facts).ok == offered, text
    assert seen == {True, False}


def test_booking_claims_without_hold_always_caught():
    clinic = seeded_clinic()
    facts = TurnFacts(now=clinic.clock.now())
    ctx = ToolContext(clinic, new_session("s", "cust-1001"), facts)
    dispatch("check_availability", {"date": "2026-03-03"}, ctx)
    rng = random.Random(SEED + 2)
    verbs = ["You're booked", "Your visit is confirmed", "I've reserved", "You're all set",
             "I've scheduled you"]
    for _ in range(N):
        text = f"{rng.choice(verbs)} for {date_text(rng, 3, 3)} at {time_text(rng, time(10, 0))}."
        assert not verify(text, facts).ok, text
