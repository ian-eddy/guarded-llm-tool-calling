from datetime import date

from guarded_tools.domain import Hold, local
from guarded_tools.ledger import ToolEvent, TurnFacts


def _facts():
    return TurnFacts(now=local(2026, 3, 2, 8))


def test_empty_ledger_supports_nothing():
    f = _facts()
    assert f.mentionable_datetimes() == set()
    assert f.allowed_price_cents() == set()
    assert f.all_holds() == []


def test_availability_and_dates():
    f = _facts()
    f.record_availability(date(2026, 3, 3), [local(2026, 3, 3, 10)])
    f.record_availability(date(2026, 3, 7), [])  # closed day, still "checked"
    assert f.offered_slots() == {local(2026, 3, 3, 10)}
    assert f.mentionable_dates() == {date(2026, 3, 3), date(2026, 3, 7)}


def test_prices_from_quotes_and_holds():
    f = _facts()
    f.record_price("follow_up", 6500)
    f.existing_holds.append(Hold("H-0009", "c", "sports_massage", local(2026, 3, 4, 9), 8000))
    assert f.allowed_price_cents() == {6500, 8000}
    assert local(2026, 3, 4, 9) in f.mentionable_datetimes()


def test_holds_for_customer():
    from guarded_tools.domain import Calendar

    cal = Calendar()
    cal.add_hold("cust-1001", "follow_up", local(2026, 3, 3, 10))
    cal.add_hold("cust-2002", "follow_up", local(2026, 3, 3, 11))
    assert [h.customer_id for h in cal.holds_for("cust-1001")] == ["cust-1001"]


def test_rejections_exclude_successes():
    f = _facts()
    f.record_event(ToolEvent("quote_price", "ok"))
    f.record_event(ToolEvent("create_hold", "rejected", "slot_taken"))
    assert [e.code for e in f.rejections()] == ["slot_taken"]
