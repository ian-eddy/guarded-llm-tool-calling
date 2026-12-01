"""The facts ledger: what the server *actually* did during one turn.

Why it exists: a model's draft reply is just text. To decide whether that text
is truthful we need an independent record of what happened -- which slots were
offered, which prices were quoted, which holds were created. Only tool code
writes to the ledger; the model never can.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from .domain import Hold


@dataclass(frozen=True)
class ToolEvent:
    """One proposed tool call and its outcome.

    status is one of: "ok", "rejected" (policy), "invalid" (schema),
    "unknown_tool", "budget", "error".
    """

    tool: str
    status: str
    code: str = ""
    detail: str = ""


@dataclass
class TurnFacts:
    now: datetime
    offered: dict[date, tuple[datetime, ...]] = field(default_factory=dict)
    quoted_prices: dict[str, int] = field(default_factory=dict)
    holds_created: list[Hold] = field(default_factory=list)
    existing_holds: list[Hold] = field(default_factory=list)
    events: list[ToolEvent] = field(default_factory=list)

    # --- writers (called by tools / orchestrator only) -------------------
    def record_availability(self, day: date, slots: list[datetime]) -> None:
        self.offered[day] = tuple(slots)

    def record_price(self, service_code: str, cents: int) -> None:
        self.quoted_prices[service_code] = cents

    def record_hold(self, hold: Hold) -> None:
        self.holds_created.append(hold)

    def record_event(self, event: ToolEvent) -> None:
        self.events.append(event)

    # --- readers (used by policy and grounding) --------------------------
    def offered_slots(self) -> set[datetime]:
        return {s for slots in self.offered.values() for s in slots}

    def all_holds(self) -> list[Hold]:
        return [*self.existing_holds, *self.holds_created]

    def mentionable_datetimes(self) -> set[datetime]:
        """Datetimes a reply may mention: offered slots and hold starts."""
        return self.offered_slots() | {h.start for h in self.all_holds()}

    def mentionable_dates(self) -> set[date]:
        # A date with zero offered slots (e.g. fully booked) may still be named.
        return {d.date() for d in self.mentionable_datetimes()} | set(self.offered)

    def allowed_price_cents(self) -> set[int]:
        return set(self.quoted_prices.values()) | {h.price_cents for h in self.all_holds()}

    def rejections(self) -> list[ToolEvent]:
        return [e for e in self.events if e.status != "ok"]
