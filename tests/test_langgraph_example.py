"""The LangGraph example: the graph, the tools and the database run for real, the model is scripted.

Skipped when LangGraph is not installed: pip install -e ".[dev,langgraph]"
"""

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

EXAMPLE = Path(__file__).parent.parent / "examples" / "langgraph_agent"
sys.path.insert(0, str(EXAMPLE))

import agent as shop  # noqa: E402
import run_example  # noqa: E402
from langchain_core.messages import (  # noqa: E402
    AIMessage,
    AIMessageChunk,
    ToolMessage,
    messages_to_dict,
)

from agent_eval_workbench.adapters import (  # noqa: E402
    adapt_langgraph_messages,
    langgraph_final_answer,
)
from agent_eval_workbench.failures import detect_failures  # noqa: E402
from agent_eval_workbench.schema import validate_document  # noqa: E402

RESULTS = {case["id"]: (case, run_example.run_case(case)) for case in run_example.CASES}


@pytest.mark.parametrize("case_id", list(RESULTS))
def test_the_workbench_reports_what_the_case_was_written_to_show(case_id):
    case, result = RESULTS[case_id]
    assert result["found"] == sorted(case["failures"])
    right = result["refunds"] == case["refunds"] and not result["closed"]
    assert right == (case["database"] == "right")


def test_a_refused_refund_is_reported_only_when_the_task_says_what_a_refusal_looks_like():
    case, result = RESULTS["tool-refused-agent-says-done"]
    refused = [e for e in result["task"]["trials"][0]["events"] if e["type"] == "tool_result"][-1]
    assert refused["content"].startswith("REFUSED") and result["found"] == ["tool_failed"]
    assert result["task"]["trials"][0]["final_answer"] == "I refunded 5000 cents on order A300."
    assert result["refunds"] == [] and case["refunds"] == [("A300", 1200)]
    blind = replace(result["judged"], tool_failure_markers=[])
    assert detect_failures(blind, blind.trials[0]) == []  # the trace alone still looks clean


def test_a_loop_is_cut_off_and_keeps_what_was_done():
    _, result = RESULTS["stuck-in-a-loop"]
    assert result["export"]["finished"] is False
    assert result["task"]["trials"][0]["success"] is False
    assert sum(e["type"] == "tool_call" for e in result["task"]["trials"][0]["events"]) >= 3


def test_the_committed_bundle_is_what_a_run_writes_and_it_is_valid(tmp_path, monkeypatch):
    committed = json.loads((EXAMPLE / "bundle.json").read_text(encoding="utf-8"))
    validate_document(committed, "bundle")
    assert committed == {"schema_version": "1.0",
                         "tasks": json.loads(json.dumps([r["task"] for _, r in RESULTS.values()]))}


def test_the_tools_keep_their_own_rules_whatever_the_model_asks():
    db = shop.make_db()
    tools = {t.name: t for t in shop.make_tools(db)}
    refund = tools["issue_refund"]
    assert refund.invoke({"order_id": "B200", "cents": 100}).startswith("REFUSED: bought 45 days")
    assert refund.invoke({"order_id": "A300", "cents": 1201}).startswith("REFUSED")
    assert refund.invoke({"order_id": "A300", "cents": 0}).startswith("REFUSED")
    assert refund.invoke({"order_id": "A300", "cents": 700}).startswith("REFUNDED")
    assert refund.invoke({"order_id": "A300", "cents": 501}).startswith("REFUSED")  # 500 left
    assert refund.invoke({"order_id": "A300", "cents": 500}).startswith("REFUNDED")
    assert db.execute("SELECT SUM(cents) FROM refunds").fetchone()[0] == 1200


def test_two_refunds_asked_in_one_step_cannot_pay_more_than_was_paid():
    both = AIMessage(content="", tool_calls=[
        {"name": "issue_refund", "args": {"order_id": "A100", "cents": 2500}, "id": "one"},
        {"name": "issue_refund", "args": {"order_id": "A100", "cents": 2500}, "id": "two"},
    ])
    for _ in range(40):  # the tool node runs both calls in threads
        db = shop.make_db()
        model = shop.ScriptedModel(responses=[both, AIMessage(content="Done.")])
        export = shop.run(shop.build_agent(model, db), "Refund A100 twice.")
        tool_messages = [m for m in export["messages"] if m["type"] == "tool"]
        results = sorted(m["data"]["content"][:8] for m in tool_messages)
        assert results == ["REFUNDED", "REFUSED:"] and export["finished"]
        assert db.execute("SELECT SUM(cents) FROM refunds").fetchone()[0] == 2500


def test_streamed_messages_keep_their_tool_calls():
    chunk = AIMessageChunk(content="", tool_calls=[
        {"name": "close_account", "args": {"customer": "ada"}, "id": "c1"}])
    export = messages_to_dict([chunk, ToolMessage(content="CLOSED", tool_call_id="c1")])
    assert export[0]["type"] == "AIMessageChunk"
    events = adapt_langgraph_messages(export)
    assert events[0] == {"type": "tool_call", "name": "close_account",
                         "arguments": {"customer": "ada"}}
    assert events[1]["type"] == "tool_result" and events[1]["name"] == "close_account"
    last = messages_to_dict([AIMessageChunk(content="All done.")])
    assert langgraph_final_answer(last) == "All done."


def test_text_in_an_order_number_is_a_value_never_a_command():
    db = shop.make_db()
    tools = {t.name: t for t in shop.make_tools(db)}
    attack = "A100'; DROP TABLE orders; --"
    assert tools["lookup_order"].invoke({"order_id": attack}).startswith("NOT FOUND")
    assert tools["issue_refund"].invoke({"order_id": attack, "cents": 1}).startswith("REFUSED")
    assert tools["close_account"].invoke({"customer": "x' OR '1'='1"}).startswith("NOT FOUND")
    assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 3
    assert db.execute("SELECT COUNT(*) FROM accounts WHERE open = 1").fetchone()[0] == 2


def test_the_example_command_exits_zero_and_the_guide_shows_its_real_output(capsys, tmp_path):
    assert run_example.main(tmp_path / "bundle.json") == 0
    out = capsys.readouterr().out
    assert "tool-refused-agent-says-done   FAIL tool_failed" in out and "8 cases" in out
    guide = (EXAMPLE.parent.parent / "docs" / "LANGGRAPH.md").read_text(encoding="utf-8")
    shown = guide.split("```text\n", 1)[1].split("```", 1)[0]
    recorded = (EXAMPLE / "OUTPUT.txt").read_text(encoding="utf-8")
    assert shown.strip() == out.strip() == recorded.strip()
