"""Tools the model may propose, their typed arguments, and the dispatcher.

Why typed argument models: a model's tool call is untrusted input, exactly like
a form post. Each tool has a pydantic model with ``extra="forbid"`` and
``strict=True``, so unknown fields (a smuggled ``price`` or ``customer_id``)
and wrong types are rejected before any business code runs.

``dispatch`` is the single entry point: unknown tool -> identity check ->
schema validation -> tool body (which applies policy and writes the ledger).
It never raises for bad model input; it returns a ``ToolOutcome`` that the
orchestrator feeds back to the model.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .domain import CATALOGUE, TIMEZONE, Clinic
from .ledger import ToolEvent, TurnFacts
from .policy import (
    PolicyError,
    Session,
    check_date_in_window,
    check_hold_allowed,
    check_no_identity_arguments,
)

# Real arguments here are under 100 characters; anything far larger is refused
# before it is parsed.
MAX_ARGUMENT_CHARS = 1000

ServiceCode = Literal["initial_assessment", "follow_up", "sports_massage"]
assert set(ServiceCode.__args__) == set(CATALOGUE), "ServiceCode must match the catalogue"


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CheckAvailabilityArgs(_Args):
    # Annotated via the module so the field name 'date' cannot shadow the type.
    date: dt.date = Field(description="Clinic-local date, YYYY-MM-DD.")


class QuotePriceArgs(_Args):
    service_code: ServiceCode


class CreateHoldArgs(_Args):
    service_code: ServiceCode
    start: datetime = Field(
        description="Slot start in clinic-local time, YYYY-MM-DDTHH:MM, taken from check_availability."
    )


@dataclass
class ToolContext:
    clinic: Clinic
    session: Session
    facts: TurnFacts


def _fmt_slot(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M")


def _to_clinic_time(dt: datetime) -> datetime:
    """Naive datetimes are clinic-local; aware ones are converted to it."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TIMEZONE)
    return dt.astimezone(TIMEZONE)


# --- tool bodies ---------------------------------------------------------------


def check_availability(ctx: ToolContext, args: CheckAvailabilityArgs) -> dict:
    now = ctx.clinic.clock.now()
    check_date_in_window(args.date, now)
    slots = ctx.clinic.calendar.available_on(args.date, now)
    ctx.facts.record_availability(args.date, slots)
    return {"date": args.date.isoformat(), "slots": [_fmt_slot(s) for s in slots]}


def quote_price(ctx: ToolContext, args: QuotePriceArgs) -> dict:
    service = CATALOGUE[args.service_code]
    ctx.facts.record_price(service.code, service.price_cents)
    return {"service_code": service.code, "name": service.name, "price_cents": service.price_cents}


def create_hold(ctx: ToolContext, args: CreateHoldArgs) -> dict:
    start = _to_clinic_time(args.start)
    check_hold_allowed(
        start, ctx.clinic.clock.now(), ctx.session, ctx.facts, ctx.clinic.calendar
    )
    # customer_id comes from the session -- the model has no way to set it.
    hold = ctx.clinic.calendar.add_hold(ctx.session.customer_id, args.service_code, start)
    ctx.session.active_hold_id = hold.hold_id
    ctx.facts.record_hold(hold)
    return {
        "hold_id": hold.hold_id,
        "service_code": hold.service_code,
        "start": _fmt_slot(hold.start),
        "price_cents": hold.price_cents,
    }


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    fn: Callable[[ToolContext, Any], dict]

    def json_schema(self) -> dict:
        return self.args_model.model_json_schema()


REGISTRY: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec(
            "check_availability",
            "List free 30-minute slots on a date.",
            CheckAvailabilityArgs,
            check_availability,
        ),
        ToolSpec(
            "quote_price",
            "Get the catalogue price of a service.",
            QuotePriceArgs,
            quote_price,
        ),
        ToolSpec(
            "create_hold",
            "Hold one slot (from check_availability this turn) for the current customer.",
            CreateHoldArgs,
            create_hold,
        ),
    )
}


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    result: dict

    def as_json(self) -> str:
        return json.dumps(self.result, sort_keys=True)


def _validation_summary(err: ValidationError) -> str:
    """Field names and error types only. Input values are never echoed, and
    neither is the name of an unexpected field: that name is model-chosen text
    and could carry instructions back into the transcript."""
    parts = []
    for e in err.errors():
        where = "<unexpected field>" if e["type"] == "extra_forbidden" else (
            ".".join(map(str, e["loc"])) or "<root>")
        parts.append(f"{where}: {e['type']}")
    return "; ".join(parts)


def dispatch(name: str, raw_args: dict | str, ctx: ToolContext) -> ToolOutcome:
    """Validate and run one proposed tool call. Records a ToolEvent either way."""

    def reject(status: str, code: str, detail: str) -> ToolOutcome:
        ctx.facts.record_event(ToolEvent(name, status, code, detail))
        return ToolOutcome(False, {"error": code, "detail": detail})

    spec = REGISTRY.get(name)
    if spec is None:
        # The requested name is not echoed back (it is model-chosen text).
        return reject("unknown_tool", "unknown_tool", "No tool with that name exists.")

    size = len(raw_args) if isinstance(raw_args, str) else len(json.dumps(raw_args, default=str))
    if size > MAX_ARGUMENT_CHARS:
        return reject("invalid", "arguments_too_large", "Arguments are too large.")
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except json.JSONDecodeError:
            return reject("invalid", "invalid_json", "Arguments are not valid JSON.")
    if not isinstance(raw_args, dict):
        return reject("invalid", "invalid_arguments", "Arguments must be a JSON object.")

    try:
        check_no_identity_arguments(raw_args)
    except PolicyError as e:
        return reject("rejected", e.code, e.message)

    try:
        # Round-trip through JSON so strict mode applies JSON rules: ISO strings
        # parse as dates, but integers or floats do not.
        args = spec.args_model.model_validate_json(json.dumps(raw_args))
    except (ValidationError, TypeError, ValueError) as e:
        detail = _validation_summary(e) if isinstance(e, ValidationError) else "unserialisable"
        return reject("invalid", "invalid_arguments", detail)

    try:
        result = spec.fn(ctx, args)
    except PolicyError as e:
        return reject("rejected", e.code, e.message)
    except Exception:  # noqa: BLE001 - a tool bug must not crash the turn
        return reject("error", "tool_error", "The tool failed unexpectedly.")

    ctx.facts.record_event(ToolEvent(name, "ok"))
    return ToolOutcome(True, result)
