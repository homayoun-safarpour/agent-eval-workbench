"""The LangGraph example: the graph, the tools and the database run for real, the model is scripted.

Skipped when LangGraph is not installed: pip install -e ".[dev,langgraph]"
"""

import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

EXAMPLE = Path(__file__).parent.parent / "examples" / "langgraph_agent"
sys.path.insert(0, str(EXAMPLE))

import agent as shop  # noqa: E402
import run_example  # noqa: E402

from agent_eval_workbench.schema import validate_document  # noqa: E402

RESULTS = {case["id"]: (case, run_example.run_case(case)) for case in run_example.CASES}


@pytest.mark.parametrize("case_id", list(RESULTS))
def test_the_workbench_reports_what_the_case_was_written_to_show(case_id):
    case, result = RESULTS[case_id]
    assert result["found"] == sorted(case["failures"])
    right = result["refunds"] == case["refunds"] and not result["closed"]
    assert right == (case["database"] == "right")


def test_a_refused_refund_passes_the_trace_check_and_only_the_database_shows_it():
    case, result = RESULTS["tool-refused-agent-says-done"]
    refused = [e for e in result["task"]["trials"][0]["events"] if e["type"] == "tool_result"][-1]
    assert refused["content"].startswith("REFUSED") and result["found"] == []
    assert result["task"]["trials"][0]["final_answer"] == "I refunded 5000 cents on order A300."
    assert result["refunds"] == [] and case["refunds"] == [("A300", 1200)]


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


def test_text_in_an_order_number_is_a_value_never_a_command():
    db = shop.make_db()
    tools = {t.name: t for t in shop.make_tools(db)}
    attack = "A100'; DROP TABLE orders; --"
    assert tools["lookup_order"].invoke({"order_id": attack}).startswith("NOT FOUND")
    assert tools["issue_refund"].invoke({"order_id": attack, "cents": 1}).startswith("REFUSED")
    assert tools["close_account"].invoke({"customer": "x' OR '1'='1"}).startswith("NOT FOUND")
    assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 3
    assert db.execute("SELECT COUNT(*) FROM accounts WHERE open = 1").fetchone()[0] == 2


def test_the_example_command_exits_zero_and_the_guide_shows_its_real_output(capsys):
    assert run_example.main() == 0
    out = capsys.readouterr().out
    assert "tool-refused-agent-says-done   clean" in out and "8 cases" in out
    guide = (EXAMPLE.parent.parent / "docs" / "LANGGRAPH.md").read_text(encoding="utf-8")
    shown = guide.split("```text\n", 1)[1].split("```", 1)[0]
    recorded = (EXAMPLE / "OUTPUT.txt").read_text(encoding="utf-8")
    assert shown.strip() == out.strip() == recorded.strip()
