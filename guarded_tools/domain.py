"""The fictional business: Harbor Street Physio.

Everything here is synthetic. The domain is deliberately small so the
interesting part of the demo -- the guards around the model -- stays visible.

Why a fake clock: lead-time rules and "today/tomorrow" depend on the current
time. Injecting the clock makes every test and demo run deterministic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TIMEZONE = ZoneInfo("America/Chicago")
OPEN_TIME = time(9, 0)
CLOSE_TIME = time(17, 0)
OPEN_WEEKDAYS = frozenset(range(5))  # Monday=0 .. Friday=4
SLOT_MINUTES = 30
MIN_LEAD = timedelta(hours=2)
BOOKING_HORIZON_DAYS = 14


@dataclass(frozen=True)
class Service:
    code: str
    name: str
    price_cents: int


# The catalogue is the only source of prices. Neither the model nor the user
# can supply a price; tools read it from here.
CATALOGUE: dict[str, Service] = {
    s.code: s
    for s in (
        Service("initial_assessment", "Initial Assessment", 9500),
        Service("follow_up", "Follow-up Session", 6500),
        Service("sports_massage", "Sports Massage", 8000),
    )
}


class FakeClock:
    """A settable clock. Always returns timezone-aware clinic-local time."""

    def __init__(self, now: datetime):
        if now.tzinfo is None:
            now = now.replace(tzinfo=TIMEZONE)
        self._now = now.astimezone(TIMEZONE)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> None:
        self._now = self._now + delta


@dataclass(frozen=True)
class Hold:
    """A temporary reservation of one slot for one customer."""

    hold_id: str
    customer_id: str
    service_code: str
    start: datetime
    price_cents: int


@dataclass
class Calendar:
    """In-memory calendar: booked slots (seeded) plus holds created at runtime."""

    booked: set[datetime] = field(default_factory=set)
    holds: dict[str, Hold] = field(default_factory=dict)
    _next_hold: int = 1

    def is_free(self, start: datetime) -> bool:
        taken = self.booked | {h.start for h in self.holds.values()}
        return start not in taken

    def slots_on(self, day: date) -> list[datetime]:
        """All slots inside opening hours on ``day`` (free or not)."""
        if day.weekday() not in OPEN_WEEKDAYS:
            return []
        out = []
        cursor = datetime.combine(day, OPEN_TIME, tzinfo=TIMEZONE)
        close = datetime.combine(day, CLOSE_TIME, tzinfo=TIMEZONE)
        while cursor + timedelta(minutes=SLOT_MINUTES) <= close:
            out.append(cursor)
            cursor += timedelta(minutes=SLOT_MINUTES)
        return out

    def available_on(self, day: date, now: datetime) -> list[datetime]:
        """Free slots on ``day`` that also respect the minimum lead time."""
        earliest = now + MIN_LEAD
        return [s for s in self.slots_on(day) if s >= earliest and self.is_free(s)]

    def holds_for(self, customer_id: str) -> list[Hold]:
        return [h for h in self.holds.values() if h.customer_id == customer_id]

    def add_hold(self, customer_id: str, service_code: str, start: datetime) -> Hold:
        hold = Hold(
            hold_id=f"H-{self._next_hold:04d}",
            customer_id=customer_id,
            service_code=service_code,
            start=start,
            price_cents=CATALOGUE[service_code].price_cents,
        )
        self._next_hold += 1
        self.holds[hold.hold_id] = hold
        return hold


def local(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    """Convenience constructor for clinic-local aware datetimes."""
    return datetime(year, month, day, hour, minute, tzinfo=TIMEZONE)


# Monday 2 March 2026, 08:00 clinic time. Chosen before the US DST change
# (8 March 2026) only to keep the example output easy to read.
DEMO_NOW = local(2026, 3, 2, 8, 0)


@dataclass
class Clinic:
    """Bundle of server-side state the tools operate on."""

    clock: FakeClock
    calendar: Calendar


def seeded_clinic(now: datetime = DEMO_NOW) -> Clinic:
    """A clinic with a few synthetic existing bookings."""
    booked = {
        local(2026, 3, 3, 9, 0),
        local(2026, 3, 3, 9, 30),
        local(2026, 3, 3, 11, 0),
        local(2026, 3, 3, 14, 0),
        local(2026, 3, 4, 10, 0),
    }
    return Clinic(clock=FakeClock(now), calendar=Calendar(booked=booked))
