"""Model clients: scripted behaviour and the optional live adapter's guards."""

import sys
import types

import pytest

from guarded_tools.models import (
    FinalReply,
    Message,
    OpenAIModel,
    ScriptedModel,
    ScriptExhausted,
    ToolCall,
    last_tool_result,
)


def test_scripted_model_replays_and_reacts():
    model = ScriptedModel([ToolCall("quote_price", {}), lambda m: FinalReply(str(len(m)))])
    assert model.next_action([], []).name == "quote_price"
    assert model.next_action([Message("user", "x")], []).text == "1"
    with pytest.raises(ScriptExhausted):
        model.next_action([], [])


def test_last_tool_result():
    msgs = [Message("tool", '{"a": 1}'), Message("assistant", "x"), Message("tool", '{"b": 2}')]
    assert last_tool_result(msgs) == {"b": 2}
    assert last_tool_result([]) == {}


def test_openai_model_requires_key_and_makes_no_call(monkeypatch):
    # A stub package, so the missing-key branch is what is tested (not the
    # "package not installed" branch), and no client is ever constructed.
    created = []
    stub = types.SimpleNamespace(OpenAI=lambda: created.append(1))
    monkeypatch.setitem(sys.modules, "openai", stub)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        OpenAIModel()
    assert created == []


def test_openai_wire_format_pairs_tool_calls():
    call = ToolCall("quote_price", {"service_code": "follow_up"}, "call_1")
    wire = OpenAIModel._to_wire([
        Message("user", "hi"),
        Message("assistant", tool_call=call),
        Message("tool", "{}", tool_call_id="call_1"),
    ])
    assert wire[1]["tool_calls"][0]["id"] == "call_1"
    assert wire[1]["tool_calls"][0]["function"]["arguments"] == '{"service_code": "follow_up"}'
    assert wire[2] == {"role": "tool", "tool_call_id": "call_1", "content": "{}"}
