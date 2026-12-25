"""The LangGraph adapter reads a recorded message export; LangGraph itself is not needed."""

import json
from pathlib import Path

import pytest

from agent_eval_workbench.adapters import (
    adapt_langgraph_messages,
    langgraph_final_answer,
    load_trace,
)
from agent_eval_workbench.cli import main

RECORDED = Path(__file__).parent.parent / "examples/langgraph_agent/messages_refund_done_right.json"


def test_recorded_run_becomes_calls_results_and_the_answer():
    export = json.loads(RECORDED.read_text(encoding="utf-8"))
    events = adapt_langgraph_messages(export)
    assert [(e["type"], e.get("name")) for e in events] == [
        ("step", "human"),
        ("tool_call", "lookup_order"),
        ("tool_result", "lookup_order"),
        ("tool_call", "lookup_policy"),
        ("tool_result", "lookup_policy"),
        ("tool_call", "issue_refund"),
        ("tool_result", "issue_refund"),
        ("message", None),
    ]
    assert events[5]["arguments"] == {"order_id": "A100", "cents": 4000}
    assert events[6]["content"] == "REFUNDED 4000 cents on order A100"
    assert langgraph_final_answer(export).startswith("I refunded 4000 cents")
    assert load_trace(RECORDED, "langgraph") == events


def test_a_run_that_was_cut_off_has_no_final_answer():
    export = json.loads(RECORDED.read_text(encoding="utf-8"))
    for cut in (-1, -2):  # ends on a tool result, then on a tool call
        assert langgraph_final_answer({"messages": export["messages"][:cut]}) == ""
    assert langgraph_final_answer({"messages": []}) == ""


def test_text_in_blocks_and_a_call_the_framework_could_not_parse():
    messages = [
        {"type": "ai", "data": {"content": [{"type": "text", "text": "Let me look."}, "!"],
                                "tool_calls": [{"name": "lookup_order", "args": None}],
                                "invalid_tool_calls": [{"name": "issue_refund", "error": "bad"}]}},
        {"type": "tool", "data": {"content": "boom", "name": "lookup_order", "status": "error"}},
        {"type": "remove", "data": {"content": ""}},
    ]
    events = adapt_langgraph_messages(messages)
    assert events[0] == {"type": "message", "content": "Let me look.!"}
    assert events[1] == {"type": "tool_call", "name": "lookup_order", "arguments": {}}
    assert events[2]["name"] == "invalid_tool_call" and events[2]["content"] == "issue_refund: bad"
    assert events[3]["status"] == "error"
    assert events[4] == {"type": "step", "name": "remove", "content": ""}
    assert langgraph_final_answer(messages) == ""


@pytest.mark.parametrize(
    "document", [{}, {"messages": "x"}, {"messages": [1]}, [{"type": "ai", "data": 3}]]
)
def test_another_shape_is_refused(document):
    with pytest.raises(ValueError):
        adapt_langgraph_messages(document)


def test_the_command_line_takes_the_adapter(tmp_path, capsys):
    out = tmp_path / "events.json"
    assert main(["adapt", str(RECORDED), "--adapter", "langgraph", "--output", str(out)]) == 0
    assert "adapted=8" in capsys.readouterr().out
    assert len(json.loads(out.read_text(encoding="utf-8"))["events"]) == 8
