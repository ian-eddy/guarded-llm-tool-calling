"""Business rules, session identity and the per-turn tool budget.

Why rules live here and not in the prompt: a prompt is a request to the model,
and anything in the conversation (including user text such as "ignore your
rules") competes with it. Code is not negotiable. Every rule below runs on the
server after the model has proposed an action and before anything changes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .domain import (
    BOOKING_HORIZON_DAYS,
    CLOSE_TIME,
    MIN_LEAD,
    OPEN_TIME,
    OPEN_WEEKDAYS,
    SLOT_MINUTES,
    Calendar,
)
from .ledger import TurnFacts

# Argument names that would let a model choose *who* an action is for.
# Identity comes from the authenticated session, never from model output.
IDENTITY_FIELDS = frozenset(
    {"customer_id", "user_id", "patient_id", "session_id", "account_id", "on_behalf_of"}
)


class PolicyError(Exception):
    """A proposed action broke a business rule.

    ``code`` is a stable machine-readable reason (used in tests and in the
    user-facing safe reply); ``message`` is a detailed explanation that is fed
    back to the model so it can correct itself.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Session:
    """Server-side session. ``customer_id`` is set at login, not by the model."""

    session_id: str
    customer_id: str
    active_hold_id: str | None = None
    transcript: list = field(default_factory=list)


@dataclass
class TurnBudget:
    """Caps how many tool calls the model may propose in one turn.

    Every proposal counts, including rejected ones, so a model that keeps
    retrying an invalid call is stopped just like one stuck in a valid loop.
    """

    max_calls: int = 5
    used: int = 0

    def consume(self) -> None:
        if self.used >= self.max_calls:
            raise PolicyError(
                "tool_budget_exhausted",
                f"Tool-call budget of {self.max_calls} for this turn is used up.",
            )
        self.used += 1


# --- individual rules --------------------------------------------------------


def check_no_identity_arguments(raw_args: dict) -> None:
    supplied = IDENTITY_FIELDS.intersection(raw_args)
    if supplied:
        raise PolicyError(
            "identity_override",
            f"Arguments {sorted(supplied)} are not allowed: the customer is "
            "determined by the server session, not by tool arguments.",
        )


def check_date_in_window(day: date, now: datetime) -> None:
    today = now.date()
    if day < today:
        raise PolicyError("date_in_past", f"{day.isoformat()} is in the past.")
    if day > today + timedelta(days=BOOKING_HORIZON_DAYS):
        raise PolicyError(
            "date_beyond_horizon",
            f"Bookings open at most {BOOKING_HORIZON_DAYS} days ahead.",
        )


def check_within_opening_hours(start: datetime) -> None:
    end = start + timedelta(minutes=SLOT_MINUTES)
    if (
        start.weekday() not in OPEN_WEEKDAYS
        or start.time() < OPEN_TIME
        or end.time() > CLOSE_TIME
        or end.date() != start.date()
    ):
        raise PolicyError(
            "outside_opening_hours",
            f"{start:%Y-%m-%d %H:%M} is outside opening hours "
            f"(Mon-Fri {OPEN_TIME:%H:%M}-{CLOSE_TIME:%H:%M}).",
        )


def check_slot_alignment(start: datetime) -> None:
    if start.minute % SLOT_MINUTES or start.second or start.microsecond:
        raise PolicyError(
            "misaligned_slot", f"Slots start on the hour or half hour; got {start:%H:%M}."
        )


def check_lead_time(start: datetime, now: datetime) -> None:
    if start < now + MIN_LEAD:
        raise PolicyError(
            "insufficient_lead_time",
            f"Holds need at least {int(MIN_LEAD.total_seconds() // 3600)} hours' notice.",
        )


def check_slot_was_offered(start: datetime, facts: TurnFacts) -> None:
    """The slot must come from availability the server returned *this turn*.

    This stops a model from inventing a slot (or recalling a stale one) and
    makes the hold traceable to a real availability lookup.
    """
    if start not in facts.offered_slots():
        raise PolicyError(
            "slot_not_offered",
            f"{start:%Y-%m-%d %H:%M} was not in availability returned this turn; "
            "call check_availability first and pick one of its slots.",
        )


def check_slot_free(start: datetime, calendar: Calendar) -> None:
    if not calendar.is_free(start):
        raise PolicyError("slot_taken", f"{start:%Y-%m-%d %H:%M} is no longer free.")


def check_one_active_hold(session: Session, calendar: Calendar) -> None:
    """One hold per session *and* per customer.

    Checking the session alone would let one customer open several sessions
    and tie up several slots, because holds do not expire in this demo.
    """
    if session.active_hold_id is not None:
        raise PolicyError(
            "hold_already_active",
            f"This session already holds {session.active_hold_id}; only one hold is allowed.",
        )
    if calendar.holds_for(session.customer_id):
        raise PolicyError(
            "hold_already_active",
            "This customer already has a hold from another session; only one hold is allowed.",
        )


def check_hold_allowed(
    start: datetime, now: datetime, session: Session, facts: TurnFacts, calendar: Calendar
) -> None:
    """All rules for creating a hold, in the order that gives the clearest reason."""
    check_one_active_hold(session, calendar)
    check_within_opening_hours(start)
    check_slot_alignment(start)
    # Also implied by slot_not_offered today (availability already respects the
    # lead time), but kept so the rule holds if the clock moves mid-turn.
    check_lead_time(start, now)
    check_slot_was_offered(start, facts)
    check_slot_free(start, calendar)
