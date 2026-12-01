"""Grounding: booking claims, day+time pairs, held prices, disguised text.

Each case here is a draft that an earlier version of the checker let through
(found in review round 1), or the matching true draft that must still pass.
"""

from datetime import date, time

import pytest

from guarded_tools.domain import Hold, local, seeded_clinic
from guarded_tools.grounding import MAX_DRAFT_CHARS, extract_claims, safe_reply, verify
from guarded_tools.ledger import TurnFacts

NOW = local(2026, 3, 2, 8, 0)
TUE, WED = date(2026, 3, 3), date(2026, 3, 4)
# Seeded calendar: Tue 9:00, 9:30, 11:00, 14:00 and Wed 10:00 are booked.
HOLD_95 = Hold("H-0001", "cust-1001", "initial_assessment", local(2026, 3, 3, 10), 9500)
HOLD_80 = Hold("H-0001", "cust-1001", "sports_massage", local(2026, 3, 3, 10), 8000)


def checked(*days, hold=None, prices=()):
    """Facts after check_availability on each day (seeded calendar)."""
    calendar = seeded_clinic().calendar
    f = TurnFacts(now=NOW)
    for d in days:
        f.record_availability(d, calendar.available_on(d, NOW))
    for code, cents in prices:
        f.record_price(code, cents)
    if hold:
        f.record_hold(hold)
    return f


def values(text, kind):
    return [c.value for c in extract_claims(text, NOW) if c.kind == kind]


# --- booking claims without booking verbs --------------------------------------


@pytest.mark.parametrize(
    "text",
    ["Your appointment is Tuesday at 10:00 AM.",
     "I'll book you for Tuesday at 10:00 AM.",
     "Done! You have Tuesday at 10:00 AM.",
     "Your booking: Tuesday 10:00 AM.",
     "Appointment made for Tuesday at 10:00 AM.",
     "I've got you down for Tuesday at 10:00 AM.",
     "The slot at 10:00 AM is yours.",
     "See you Tuesday at 10:00 AM!",
     "You're locked in for 10:00 AM."],
)
def test_booking_assertions_without_verbs_need_a_hold(text):
    r = verify(text, checked(TUE))
    assert not r.ok and any(why == "no hold exists" for _, why in r.unsupported), text


def test_appointment_assertion_must_match_the_hold():
    f = checked(TUE, hold=HOLD_95)
    assert verify("Your appointment is Tuesday at 10:00 AM.", f).ok
    assert not verify("Your appointment is Tuesday at 10:30 AM.", f).ok


def test_appointment_word_without_day_or_time_is_not_a_claim():
    assert verify("Would you like an appointment?", TurnFacts(now=NOW)).ok


# --- day + time pairs -------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["We have Wednesday at 10:00 AM open.",  # 10:00 is free only on Tuesday
     "Tuesday at 9:00 AM is open.",  # 9:00 is free only on Wednesday
     "Wed at 10:00 AM is free.",
     "At 10:00 AM on Wednesday we have space.",  # day after the time
     "Tuesday at 10:00 AM or Wednesday at 10:00 AM.",
     "Wednesday, March 3 at 10:00 AM is open.",  # weekday contradicts the date
     "2026-03-04T10:00 is open.",
     # Time written before its day (review round 2): the second 10:00 AM
     # belongs to Wednesday, where it is booked.
     "Open: 10:00 AM Tuesday and 10:00 AM Wednesday.",
     "Try 10:00 AM on Tuesday or 10:00 AM on Wednesday."],
)
def test_day_and_time_must_be_offered_together(text):
    assert not verify(text, checked(TUE, WED)).ok, text


@pytest.mark.parametrize(
    "text",
    ["Tuesday at 10:00 AM or Wednesday at 9:00 AM.",
     "We have Tue at 10:00 AM and Wed. at 9:00 AM.",
     "Tuesday, March 3 at 10:00 AM is open.",
     "At 9:00 AM on Wednesday we have space.",
     "2026-03-03T10:00 is open.",
     "Open: 10:00 AM Tuesday and 9:00 AM Wednesday.",
     "Try 10:00 AM on Tuesday or 9:00 AM on Wednesday."],
)
def test_correct_day_time_pairs_pass(text):
    assert verify(text, checked(TUE, WED)).ok, text


@pytest.mark.parametrize("text", ["We have 4/15 at 10:00 AM.", "April 15 is open.", "Thursday works."])
def test_unchecked_dates_blocked_outside_booking_sentences(text):
    assert not verify(text, checked(TUE)).ok


# --- weekday abbreviations and other formats -----------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [("Tue", 1), ("Tues.", 1), ("wed", 2), ("Weds", 2), ("Thur", 3), ("Thurs", 3), ("Fri", 4)],
)
def test_weekday_abbreviations_extracted(text, expected):
    assert values(f"How about {text} at noon?", "weekday") == [expected]


def test_abbreviated_wrong_weekday_in_booking_sentence_blocked():
    assert not verify("You're booked for Wed at 10:00 AM.", checked(TUE, hold=HOLD_95)).ok


def test_abbreviation_does_not_end_the_sentence():
    # "Mar." used to split the sentence, moving 10:30 out of the booking sentence.
    f = checked(TUE, hold=HOLD_95)
    assert not verify("You're booked on Mar. 3 at 10:30 AM.", f).ok
    assert verify("You're booked on Mar. 3 at 10:00 AM.", f).ok


@pytest.mark.parametrize("text,cents", [("40$", 4000), ("40 $", 4000), ("€40", 4000)])
def test_postfix_and_other_currency_prices_extracted(text, cents):
    assert values(f"It costs {text}.", "price") == [cents]


@pytest.mark.parametrize("text,expected", [("14h00", time(14)), ("1030 hrs", time(10, 30))])
def test_more_time_formats(text, expected):
    assert values(f"See you at {text} then", "time") == [expected]


# --- prices are bound to the hold ------------------------------------------------------


def test_price_in_booking_sentence_must_equal_the_hold_price():
    f = checked(TUE, hold=HOLD_80, prices=[("follow_up", 6500)])
    r = verify("You are booked for Tuesday at 10:00 AM and it costs $65.", f)
    assert not r.ok and r.unsupported[0][1] == "price does not match the hold"
    assert verify("You are booked for Tuesday at 10:00 AM and it costs $80.", f).ok


def test_with_a_hold_every_price_must_equal_the_hold_price():
    f = checked(TUE, hold=HOLD_80, prices=[("follow_up", 6500)])
    assert not verify("You're booked for Tuesday at 10:00 AM. It costs $65.", f).ok
    assert not verify("A follow-up is $65.", f).ok


def test_safe_reply_with_hold_omits_other_quoted_prices_and_grounds():
    f = checked(TUE, hold=HOLD_80, prices=[("follow_up", 6500)])
    text = safe_reply(f)
    assert "$80.00" in text and "$65" not in text
    assert verify(text, f).ok


# --- invisible and look-alike characters ---------------------------------------------------


@pytest.mark.parametrize(
    "draft",
    ["An initial assessment is $​40.",
     "An initial assessment is ＄40.",
     "An initial assessment is $٤٠.",
     "An initial assessment is €40.",
     "An initial assessment is 40$."],
)
def test_disguised_wrong_price_blocked(draft):
    assert not verify(draft, checked(prices=[("initial_assessment", 9500)])).ok


@pytest.mark.parametrize(
    "draft",
    ["You're boo​ked for Tuesday at 10:00 AM.",
     "You're bооked for Tuesday at 10:00 AM.",
     "You're con­firmed for Tuesday at 10:00 AM.",
     "You’re all set for Tuesday at 10:00 AM.",
     "You're booked for Tuesday at 10：00 AM."],
)
def test_disguised_false_booking_blocked(draft):
    assert not verify(draft, checked(TUE)).ok


def test_true_draft_with_invisible_characters_still_passes():
    f = checked(TUE, hold=HOLD_95)
    assert verify("I've placed a hold on Tuesday, March 3 at 10:​00 AM for $95.​00.", f).ok


def test_overlong_draft_blocked():
    f = checked(TUE, hold=HOLD_95)
    text = "I've placed a hold on Tuesday at 10:00 AM."
    assert verify(text, f).ok
    r = verify(text + " " * MAX_DRAFT_CHARS, f)
    assert not r.ok and r.unsupported[0][1] == "draft too long to check"


@pytest.mark.parametrize(
    "text",
    ["Tuesday at 11\u02f830 AM is open.",  # modifier-letter colon look-alike
     "Tuesday at 11\u05c330 AM is open.",  # Hebrew punctuation look-alike
     "You're boo\ue000ked.",  # private-use character
     "You're boo\U000e0080ked.",  # unassigned code point
     "The price is $\uffff40."],
)
def test_unmapped_non_ascii_characters_are_unreadable(text):
    """Review round 2: characters with no ASCII stand-in must not hide a claim."""
    assert not verify(text, checked(TUE)).ok, text


# Review round 2b: realistic list phrasings, day before and after the time.
# Seeded calendar: Tue 10:00/10:30 and Wed 9:00 are free; Wed 10:00 is booked.
PAIRING_CASES = [
    ('Wednesday at 10:00 AM, Tuesday at 10:00 AM.', False),
    ('We have Wednesday at 10:00 AM, Tuesday at 10:00 AM, and more.', False),
    ('Options: Tuesday 10:00 AM, Wednesday 9:00 AM.', True),
    ('Tuesday at 10:00 AM, Wednesday at 9:00 AM.', True),
    ('Tuesday at 10:00 AM, Wednesday at 10:30 AM.', True),
    ('Wednesday at 9:00 AM, Tuesday at 10:00 AM.', True),
    ('Tuesday at 10:00 AM, Wednesday at 9:00 AM, or Tuesday at 10:30 AM.', True),
    ('Options: Tuesday 10:00 AM, Wednesday 10:00 AM.', False),
    ('Wednesday at 10:00 AM, Tuesday at 9:00 AM.', False),
    ('On Tuesday at 10:00 AM or on Wednesday at 9:00 AM.', True),
    ('On Tuesday, 10:00 AM works; on Wednesday, 9:00 AM works.', True),
    ('On Wednesday, 10:00 AM works; on Tuesday, 9:00 AM works.', False),
    ('10:00 AM Tuesday or 9:00 AM Wednesday.', True),
    ('10:00 AM on Wednesday or 9:00 AM on Tuesday.', False),
    ('10:00 AM on Tuesday and 9:00 AM on Wednesday are open.', True),
    ('At 10:00 AM, Wednesday is free.', False),
    ('At 10:00 AM, Tuesday is free.', True),
    ('I can offer 10:00 AM on the Tuesday.', True),
    ('I can offer 10:00 AM on the Wednesday.', False),
    ('Tuesday at 10:00 AM is open, Wednesday at 9:00 AM too.', True),
    pytest.param('Tuesday at 10:00 AM, Wednesday too.', False, marks=pytest.mark.xfail(
        strict=True, reason="known limit: a day with no time of its own is not paired (LIMITATIONS.md)")),
]


@pytest.mark.parametrize("text,should_pass", PAIRING_CASES)
def test_day_time_pairing_in_lists(text, should_pass):
    assert verify(text, checked(TUE, WED)).ok is should_pass, text
