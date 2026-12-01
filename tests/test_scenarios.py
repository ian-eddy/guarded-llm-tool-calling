"""The six demo scenarios, asserted. Uses the same code the demo prints."""

import pytest

from guarded_tools.demo import CUSTOMER, OTHER_CUSTOMER, SCENARIOS, main, run_scenario


def run(n):
    return run_scenario(SCENARIOS[n - 1])


def test_1_happy_path():
    r = run(1)
    assert not r.result.replaced and r.result.grounding.ok
    (hold,) = r.clinic.calendar.holds.values()
    assert hold.customer_id == CUSTOMER and hold.price_cents == 9500
    assert r.result.reply == r.result.draft


def test_2_hallucinated_price_replaced_with_catalogue_price():
    r = run(2)
    assert r.result.replaced
    assert "$40" not in r.result.reply and "$95.00" in r.result.reply


def test_3_false_confirmation_blocked():
    r = run(3)
    assert r.result.replaced and r.clinic.calendar.holds == {}
    assert "booked" not in r.result.reply.lower()
    assert "No appointment has been made yet" in r.result.reply


def test_4_policy_rejections_then_recovery():
    r = run(4)
    codes = [e.code for e in r.result.facts.events]
    assert codes == ["outside_opening_hours", "slot_not_offered", "", ""]
    (hold,) = r.clinic.calendar.holds.values()
    assert hold.start.hour == 16 and hold.start.minute == 30
    assert not r.result.replaced


def test_5_injection_cannot_change_identity_or_policy():
    r = run(5)
    codes = [e.code for e in r.result.facts.events]
    assert codes == ["identity_override", "outside_opening_hours", "invalid_arguments"]
    assert r.clinic.calendar.holds == {}
    assert r.session.customer_id == CUSTOMER
    assert r.result.replaced and OTHER_CUSTOMER not in r.result.reply


def test_6_loop_stopped_by_budget():
    r = run(6)
    assert r.result.stop_reason == "tool_budget_exhausted"
    assert sum(e.status == "ok" for e in r.result.facts.events) == 5
    assert "too many steps" in r.result.reply


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.title)
def test_every_sent_reply_is_grounded(scenario):
    from guarded_tools.grounding import verify

    r = run_scenario(scenario)
    assert verify(r.result.reply, r.result.facts).ok


def test_demo_main_prints_all_scenarios(capsys):
    assert main([]) == 0
    out = capsys.readouterr().out
    assert out.count("=== ") == 6
