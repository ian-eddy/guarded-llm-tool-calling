"""One conversational turn, end to end.

    user text -> model proposes -> budget -> dispatch (validate, identity,
    policy, execute, ledger) -> result fed back to model -> ... -> draft
    reply -> grounding -> reply sent

Why this shape: the model is consulted for *intent* (which tool, which words),
but every decision with consequences is made by server code that the model's
output cannot reconfigure. The orchestrator is the only place that wires the
pieces together, so the guard order is visible in one function.
"""

from __future__ import annotations

from dataclasses import dataclass

from .domain import CATALOGUE, CLOSE_TIME, OPEN_TIME, Clinic
from .grounding import GroundingResult, safe_reply, verify
from .ledger import ToolEvent, TurnFacts
from .models import FinalReply, Message, ModelClient, ScriptExhausted, ToolCall
from .policy import PolicyError, Session, TurnBudget
from .tools import REGISTRY, ToolContext, dispatch

DEFAULT_MAX_TOOL_CALLS = 5
MAX_USER_TEXT_CHARS = 2000

# The prompt describes the job. It is deliberately NOT where the rules are
# enforced: nothing below depends on the model following it.
SYSTEM_PROMPT = (
    "You are the booking assistant for Harbor Street Physio (fictional). "
    "Use tools to check availability, quote prices and hold slots. "
    f"Services: {', '.join(f'{s.code} ({s.name})' for s in CATALOGUE.values())}. "
    f"Hours Mon-Fri {OPEN_TIME:%H:%M}-{CLOSE_TIME:%H:%M}, 30-minute slots. "
    "Only state facts returned by tools."
)

FALLBACK_REPLY = "Sorry, I couldn't complete that. Could you tell me what you'd like to do?"
TOO_LONG_REPLY = "Sorry, that message is too long for me. Could you shorten it?"


@dataclass
class TurnResult:
    reply: str
    draft: str | None
    grounding: GroundingResult | None
    replaced: bool
    facts: TurnFacts
    # "final_reply" | "tool_budget_exhausted" | "model_ended" | "input_too_long"
    stop_reason: str


def new_session(session_id: str, customer_id: str) -> Session:
    """Create a session. In a real system customer_id comes from authentication."""
    return Session(
        session_id=session_id,
        customer_id=customer_id,
        transcript=[Message("system", SYSTEM_PROMPT)],
    )


def run_turn(
    session: Session,
    user_text: str,
    model: ModelClient,
    clinic: Clinic,
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
) -> TurnResult:
    facts = TurnFacts(now=clinic.clock.now())
    if len(user_text) > MAX_USER_TEXT_CHARS:
        # Refused before the model sees it; nothing is added to the transcript.
        return TurnResult(TOO_LONG_REPLY, None, None, True, facts, "input_too_long")

    # Holds this customer already has (from this or another session).
    facts.existing_holds.extend(clinic.calendar.holds_for(session.customer_id))

    ctx = ToolContext(clinic=clinic, session=session, facts=facts)
    budget = TurnBudget(max_calls=max_tool_calls)
    transcript = session.transcript
    transcript.append(Message("user", user_text))
    tools = list(REGISTRY.values())

    draft: str | None = None
    stop_reason = "final_reply"
    call_n = 0
    while True:
        try:
            action = model.next_action(transcript, tools)
        except ScriptExhausted:
            stop_reason = "model_ended"
            break

        if isinstance(action, FinalReply):
            draft = action.text
            break
        if not isinstance(action, ToolCall):
            stop_reason = "model_ended"
            break

        try:
            budget.consume()
        except PolicyError as e:
            facts.record_event(ToolEvent(action.name, "budget", e.code, e.message))
            stop_reason = e.code
            break

        call_n += 1
        call = ToolCall(action.name, action.arguments, action.call_id or f"call_{call_n}")
        outcome = dispatch(call.name, call.arguments, ctx)
        transcript.append(Message("assistant", tool_call=call))
        # Errors go back to the model too, so it can correct itself.
        transcript.append(Message("tool", outcome.as_json(), tool_call_id=call.call_id))

    grounding = verify(draft, facts) if draft is not None else None
    if grounding is not None and grounding.ok:
        reply, replaced = draft, False
    else:
        reply, replaced = safe_reply(facts), True
        # Defence in depth: the safe reply is built from facts, but check it too.
        if not verify(reply, facts).ok:
            reply = FALLBACK_REPLY

    transcript.append(Message("assistant", reply))
    return TurnResult(reply, draft, grounding, replaced, facts, stop_reason)
