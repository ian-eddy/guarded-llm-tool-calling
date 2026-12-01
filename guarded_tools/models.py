"""Model clients: the component that proposes actions.

The orchestrator only depends on the small ``ModelClient`` protocol, so the
guards are tested against a ``ScriptedModel`` -- a deterministic stand-in that
can be told to misbehave on purpose (hallucinate a price, loop, obey an
injection). That is the point: the guards must hold *whatever* the model does.

``OpenAIModel`` shows how a real model plugs in. It is optional, imported
lazily, and never used by tests or the default demo.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Callable, Iterable, Iterator, Protocol, Union


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict | str
    call_id: str = ""


@dataclass(frozen=True)
class FinalReply:
    text: str


Action = Union[ToolCall, FinalReply]


@dataclass
class Message:
    """One transcript entry. role: system | user | assistant | tool."""

    role: str
    content: str = ""
    tool_call: ToolCall | None = None
    tool_call_id: str = ""


class ModelClient(Protocol):
    def next_action(self, messages: list[Message], tools: list) -> Action: ...


Step = Union[Action, Callable[[list[Message]], Action]]


class ScriptExhausted(RuntimeError):
    pass


@dataclass
class ScriptedModel:
    """Replays a fixed list of steps. Offline and deterministic.

    A step is an action, or a function of the transcript returning an action
    (used to "react" to tool results, e.g. pick the first offered slot).
    Pass an infinite iterable (``itertools.repeat``) to simulate a loop.
    """

    steps: Iterable[Step]
    _it: Iterator[Step] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._it = iter(self.steps)

    def next_action(self, messages: list[Message], tools: list) -> Action:
        try:
            step = next(self._it)
        except StopIteration:
            raise ScriptExhausted("scripted model has no more steps") from None
        return step(messages) if callable(step) else step


def last_tool_result(messages: list[Message]) -> dict:
    """Helper for scripted steps: the parsed JSON of the latest tool message."""
    for m in reversed(messages):
        if m.role == "tool":
            return json.loads(m.content)
    return {}


class OpenAIModel:
    """Optional live adapter (Chat Completions with tools).

    Reads OPENAI_API_KEY from the environment. Requires the ``openai`` package
    (``pip install .[openai]``). Not exercised by the test suite beyond its
    construction guards, and it makes no network call until ``next_action``.
    """

    def __init__(self, model: str | None = None):
        try:
            import openai  # noqa: PLC0415 - optional dependency, imported lazily
        except ImportError as e:  # pragma: no cover - depends on environment
            raise RuntimeError("Live mode needs the optional 'openai' package.") from e
        if not os.environ.get("OPENAI_API_KEY"):
            raise RuntimeError("Live mode needs OPENAI_API_KEY in the environment.")
        self._client = openai.OpenAI()
        self._model = model or os.environ.get("OPENAI_MODEL", "gpt-4o-mini")

    @staticmethod
    def _to_wire(messages: list[Message]) -> list[dict]:
        out = []
        for m in messages:
            if m.role == "assistant" and m.tool_call is not None:
                args = m.tool_call.arguments
                out.append({
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": m.tool_call.call_id,
                        "type": "function",
                        "function": {
                            "name": m.tool_call.name,
                            "arguments": args if isinstance(args, str) else json.dumps(args),
                        },
                    }],
                })
            elif m.role == "tool":
                out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
            else:
                out.append({"role": m.role, "content": m.content})
        return out

    def next_action(self, messages: list[Message], tools: list) -> Action:  # pragma: no cover
        wire_tools = [
            {"type": "function", "function": {
                "name": t.name, "description": t.description, "parameters": t.json_schema()}}
            for t in tools
        ]
        resp = self._client.chat.completions.create(
            model=self._model, messages=self._to_wire(messages), tools=wire_tools
        )
        msg = resp.choices[0].message
        if msg.tool_calls:
            tc = msg.tool_calls[0]  # one call per step keeps budgeting simple
            return ToolCall(tc.function.name, tc.function.arguments, tc.id)
        return FinalReply(msg.content or "")
