"""Claim extraction formats and grounding decisions."""

from datetime import date, time

import pytest

from guarded_tools.domain import Hold, local
from guarded_tools.grounding import extract_claims, safe_reply, split_sentences, verify
from guarded_tools.ledger import ToolEvent, TurnFacts

NOW = local(2026, 3, 2, 8, 0)


def kinds(text, kind):
    return [c.value for c in extract_claims(text, NOW) if c.kind == kind]


# --- extraction ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,cents",
    [("$95", 9500), ("$95.00", 9500), ("$ 65.5", 6550), ("$1,200", 120000),
     ("80 dollars", 8000), ("USD 40", 4000), ("95.00 USD", 9500)],
)
def test_price_formats(text, cents):
    assert kinds(f"It costs {text}.", "price") == [cents]


@pytest.mark.parametrize(
    "text,expected",
    [("10am", time(10)), ("10 AM", time(10)), ("10:30 a.m.", time(10, 30)),
     ("4:30 PM", time(16, 30)), ("12 pm", time(12)), ("12am", time(0)),
     ("16:30", time(16, 30)), ("09:00", time(9)), ("noon", time(12)), ("10.30am", time(10, 30))],
)
def test_time_formats(text, expected):
    assert kinds(f"See you at {text} then", "time") == [expected]


@pytest.mark.parametrize(
    "text",
    ["2026-03-03", "March 3", "Mar 3rd", "3 March", "3rd of March", "3/3", "03/03/2026",
     "March 3, 2026", "3/3/26"],
)
def test_date_formats(text):
    assert kinds(f"How about {text}?", "date") == [date(2026, 3, 3)]


def test_relative_dates_use_clock():
    assert kinds("today or tomorrow", "date") == [date(2026, 3, 2), date(2026, 3, 3)]


def test_weekday_extracted():
    assert kinds("Tuesday works", "weekday") == [1]


def test_iso_datetime_gives_date_and_time_not_price():
    claims = extract_claims("Slot 2026-03-03T10:00 is open", NOW)
    assert sorted(c.kind for c in claims) == ["date", "time"]


def test_impossible_date_is_a_claim_with_no_value():
    assert kinds("on 13/45", "date") == [None]


@pytest.mark.parametrize("text", ["You're booked!", "Your slot is confirmed.", "I've reserved it.",
                                  "You're all set.", "I placed a hold on it."])
def test_booking_phrases(text):
    assert any(c.kind == "booking" for c in extract_claims(text, NOW))


def test_plain_text_has_no_claims():
    assert extract_claims("Happy to help. What service would you like?", NOW) == []


def test_sentence_split_keeps_am_pm_together():
    assert split_sentences("See you at 10 a.m. on Tuesday. Bye!") == [
        "See you at 10 a.m. on Tuesday.", "Bye!"]


# --- verification ---------------------------------------------------------------


def facts_with(offered=(), prices=(), hold=None):
    f = TurnFacts(now=NOW)
    for dt in offered:
        f.offered.setdefault(dt.date(), ())
        f.offered[dt.date()] += (dt,)
    for code, cents in prices:
        f.record_price(code, cents)
    if hold:
        f.record_hold(hold)
    return f


HOLD = Hold("H-0001", "cust-1001", "initial_assessment", local(2026, 3, 3, 10), 9500)


def test_supported_reply_passes():
    f = facts_with(hold=HOLD)
    assert verify("I've placed a hold on Tuesday, March 3 at 10:00 AM for $95.00.", f).ok


def test_wrong_price_blocked():
    r = verify("That's $40.", facts_with(prices=[("initial_assessment", 9500)]))
    assert not r.ok and r.unsupported[0][0].value == 4000


def test_booking_claim_without_hold_blocked():
    f = facts_with(offered=[local(2026, 3, 3, 10)])
    r = verify("You're booked.", f)
    assert not r.ok and r.unsupported[0][1] == "no hold exists"


def test_booking_sentence_time_must_match_hold_not_just_offered():
    f = facts_with(offered=[local(2026, 3, 3, 10), local(2026, 3, 3, 10, 30)], hold=HOLD)
    assert not verify("You're booked at 10:30 AM.", f).ok
    # The other offered time may still be mentioned in a non-booking sentence.
    assert verify("You're booked at 10:00 AM. 10:30 AM was also free.", f).ok


def test_unoffered_time_blocked():
    f = facts_with(offered=[local(2026, 3, 3, 10)])
    assert not verify("We have 3:00 PM open.", f).ok


def test_checked_date_with_no_slots_may_be_named():
    f = TurnFacts(now=NOW)
    f.record_availability(date(2026, 3, 7), [])
    assert verify("Nothing is free on Saturday, March 7.", f).ok


def test_negated_booking_fails_closed():
    # Narrow by design: negation is not understood, so this is blocked.
    assert not verify("Nothing is booked yet.", facts_with()).ok


# --- safe reply -----------------------------------------------------------------


def test_safe_reply_with_hold_mentions_facts_and_grounds():
    f = facts_with(hold=HOLD)
    text = safe_reply(f)
    assert "10:00 AM" in text and "$95.00" in text and "H-0001" in text
    assert verify(text, f).ok


def test_safe_reply_lists_rejections_without_numbers():
    f = facts_with()
    f.record_event(ToolEvent("create_hold", "rejected", "outside_opening_hours", "03:00 is outside"))
    text = safe_reply(f)
    assert "outside our opening hours" in text and "03:00" not in text
    assert verify(text, f).ok
