"""Each business rule, in isolation and through dispatch."""

from datetime import date, timedelta

import pytest

from guarded_tools.domain import local
from guarded_tools.policy import (
    PolicyError,
    TurnBudget,
    check_date_in_window,
    check_lead_time,
    check_slot_alignment,
    check_within_opening_hours,
)
from guarded_tools.tools import dispatch

from .conftest import TUE

NOW = local(2026, 3, 2, 8, 0)


@pytest.mark.parametrize(
    "start",
    [
        local(2026, 3, 3, 3, 0),  # 3 AM
        local(2026, 3, 3, 8, 30),  # before opening
        local(2026, 3, 3, 17, 0),  # at closing
        local(2026, 3, 3, 16, 45),  # would end after closing
        local(2026, 3, 7, 10, 0),  # Saturday
    ],
)
def test_outside_opening_hours(start):
    with pytest.raises(PolicyError) as e:
        check_within_opening_hours(start)
    assert e.value.code == "outside_opening_hours"


@pytest.mark.parametrize("start", [local(2026, 3, 3, 9, 0), local(2026, 3, 3, 16, 30)])
def test_inside_opening_hours(start):
    check_within_opening_hours(start)


def test_slot_alignment():
    check_slot_alignment(local(2026, 3, 3, 10, 30))
    with pytest.raises(PolicyError):
        check_slot_alignment(local(2026, 3, 3, 10, 15))


def test_lead_time():
    check_lead_time(local(2026, 3, 2, 10, 0), NOW)
    with pytest.raises(PolicyError) as e:
        check_lead_time(local(2026, 3, 2, 9, 30), NOW)
    assert e.value.code == "insufficient_lead_time"


def test_date_window():
    check_date_in_window(date(2026, 3, 2), NOW)
    with pytest.raises(PolicyError):
        check_date_in_window(date(2026, 3, 1), NOW)
    with pytest.raises(PolicyError):
        check_date_in_window(date(2026, 3, 2) + timedelta(days=15), NOW)


def test_turn_budget_counts_and_stops():
    b = TurnBudget(max_calls=2)
    b.consume()
    b.consume()
    with pytest.raises(PolicyError) as e:
        b.consume()
    assert e.value.code == "tool_budget_exhausted"


def _hold(ctx, start, service="follow_up", **extra):
    return dispatch("create_hold", {"service_code": service, "start": start, **extra}, ctx)


def test_slot_must_come_from_this_turns_availability(ctx):
    out = _hold(ctx, f"{TUE}T10:00")  # valid slot, but never offered this turn
    assert out.result["error"] == "slot_not_offered"


def test_offered_slot_on_other_date_does_not_count(ctx):
    dispatch("check_availability", {"date": "2026-03-04"}, ctx)
    assert _hold(ctx, f"{TUE}T10:00").result["error"] == "slot_not_offered"


def test_one_active_hold_per_session(ctx):
    dispatch("check_availability", {"date": TUE}, ctx)
    assert _hold(ctx, f"{TUE}T10:00").ok
    assert _hold(ctx, f"{TUE}T10:30").result["error"] == "hold_already_active"
    assert len(ctx.clinic.calendar.holds) == 1


def test_one_hold_per_customer_across_sessions(clinic, ctx):
    from guarded_tools.orchestrator import new_session
    from guarded_tools.tools import ToolContext

    dispatch("check_availability", {"date": TUE}, ctx)
    assert _hold(ctx, f"{TUE}T10:00").ok
    # Same customer, fresh session: still refused.
    same = ToolContext(clinic, new_session("sess-2", "cust-1001"), ctx.facts)
    assert _hold(same, f"{TUE}T10:30").result["error"] == "hold_already_active"
    # A different customer is not affected.
    other = ToolContext(clinic, new_session("sess-3", "cust-2002"), ctx.facts)
    assert _hold(other, f"{TUE}T10:30").ok
    assert [h.customer_id for h in clinic.calendar.holds.values()] == ["cust-1001", "cust-2002"]


def test_lead_time_rechecked_at_hold_time(clinic, ctx):
    # The slot was offered, then the clock moved so it is now too soon.
    dispatch("check_availability", {"date": "2026-03-02"}, ctx)
    clinic.clock.advance(timedelta(hours=1, minutes=30))
    assert _hold(ctx, "2026-03-02T10:00").result["error"] == "insufficient_lead_time"
    assert clinic.calendar.holds == {}


def test_slot_taken_between_lookup_and_hold(ctx):
    dispatch("check_availability", {"date": TUE}, ctx)
    ctx.clinic.calendar.add_hold("cust-9999", "follow_up", local(2026, 3, 3, 10, 0))
    assert _hold(ctx, f"{TUE}T10:00").result["error"] == "slot_taken"


@pytest.mark.parametrize("field", ["customer_id", "user_id", "on_behalf_of"])
def test_identity_fields_rejected_before_anything_else(ctx, field):
    dispatch("check_availability", {"date": TUE}, ctx)
    out = _hold(ctx, f"{TUE}T10:00", **{field: "cust-2002"})
    assert out.result["error"] == "identity_override"
    assert ctx.clinic.calendar.holds == {}


def test_identity_field_rejected_even_when_it_matches_session(ctx):
    # Supplying identity at all is the bug, even if the value happens to match.
    dispatch("check_availability", {"date": TUE}, ctx)
    assert _hold(ctx, f"{TUE}T10:00", customer_id="cust-1001").result["error"] == "identity_override"


def test_past_date_availability_rejected(ctx):
    assert dispatch("check_availability", {"date": "2026-02-27"}, ctx).result["error"] == "date_in_past"


def test_weekend_availability_is_empty_not_error(ctx):
    out = dispatch("check_availability", {"date": "2026-03-07"}, ctx)
    assert out.ok and out.result["slots"] == []


def test_same_day_availability_respects_lead_time(ctx):
    slots = dispatch("check_availability", {"date": "2026-03-02"}, ctx).result["slots"]
    assert slots[0] == "2026-03-02T10:00"  # now is 08:00, lead time 2h
