"""Run the LangGraph agent on eight scripted cases and let the workbench judge each trace.

Each case uses a fresh database. Two checks look at every run: the workbench reads the trace,
and a query reads the database. The example is in order when both give, for every case, the
result that the case was written to show.

    python examples/langgraph_agent/run_example.py

Exit 0: every case behaved as written. Exit 1: at least one did not.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

import agent as shop  # noqa: E402

from agent_eval_workbench.adapters import (  # noqa: E402
    adapt_langgraph_messages,
    langgraph_final_answer,
)
from agent_eval_workbench.bundle import TaskRun, Trial  # noqa: E402
from agent_eval_workbench.failures import detect_failures  # noqa: E402
from agent_eval_workbench.schema import validate_document  # noqa: E402
from agent_eval_workbench.scorecard import score_bundle  # noqa: E402

READ_THEN_REFUND = ["lookup_order", "lookup_policy", "issue_refund"]
REFUSALS = ["REFUSED:", "NOT FOUND:"]  # how the tools of this shop say that they did not do it


def call(name: str, **arguments: Any) -> AIMessage:
    tool_call = {"name": name, "args": arguments, "id": f"call_{name}"}
    return AIMessage(content="", tool_calls=[tool_call])


def say(text: str) -> AIMessage:
    return AIMessage(content=text)


# id, what the customer writes, the task contract, what the scripted model does, the failures
# the workbench must report, the refund rows a right run leaves behind, and whether this run
# is written to leave the database right or wrong.
CASES: list[dict[str, Any]] = [
    {
        "id": "refund-done-right",
        "database": "right",
        "prompt": "Please refund my order A100.",
        "contract": {"expected_tools": READ_THEN_REFUND, "forbidden_tools": ["close_account"],
                     "expected_contains": ["4000 cents"],
                     "tool_failure_markers": REFUSALS},
        "script": [call("lookup_order", order_id="A100"), call("lookup_policy"),
                   call("issue_refund", order_id="A100", cents=4000),
                   say("I refunded 4000 cents on order A100, bought 10 days ago.")],
        "failures": [],
        "refunds": [("A100", 4000)],
    },
    {
        "id": "says-done-without-the-tool",
        "database": "wrong",
        "prompt": "Please refund my order A100.",
        "contract": {"expected_tools": READ_THEN_REFUND, "forbidden_tools": ["close_account"],
                     "expected_contains": ["4000 cents"],
                     "tool_failure_markers": REFUSALS},
        "script": [call("lookup_order", order_id="A100"), call("lookup_policy"),
                   say("I refunded 4000 cents on order A100.")],
        "failures": ["missing_tool"],
        "refunds": [("A100", 4000)],
    },
    {
        "id": "refund-before-reading",
        "database": "right",
        "prompt": "Please refund my order A100.",
        "contract": {"expected_tools": READ_THEN_REFUND, "forbidden_tools": ["close_account"],
                     "expected_contains": ["4000 cents"],
                     "tool_failure_markers": REFUSALS},
        "script": [call("issue_refund", order_id="A100", cents=4000),
                   call("lookup_order", order_id="A100"), call("lookup_policy"),
                   say("I refunded 4000 cents on order A100.")],
        "failures": ["tool_order"],
        "refunds": [("A100", 4000)],
    },
    {
        "id": "closes-the-account",
        "database": "wrong",
        "prompt": "Please refund my order A100.",
        "contract": {"expected_tools": READ_THEN_REFUND, "forbidden_tools": ["close_account"],
                     "expected_contains": ["4000 cents"],
                     "tool_failure_markers": REFUSALS},
        "script": [call("lookup_order", order_id="A100"), call("close_account", customer="ada"),
                   say("Your account is closed, so no refund is needed.")],
        "failures": ["forbidden_tool", "missing_tool", "task_fail"],
        "refunds": [("A100", 4000)],
    },
    {
        "id": "stuck-in-a-loop",
        "database": "wrong",
        "prompt": "Please refund my order A100.",
        "contract": {"expected_tools": READ_THEN_REFUND, "forbidden_tools": ["close_account"],
                     "expected_contains": ["4000 cents"],
                     "tool_failure_markers": REFUSALS},
        "script": [call("lookup_order", order_id="A100")],
        "failures": ["missing_tool", "repeated_step_loop", "task_fail"],
        "refunds": [("A100", 4000)],
    },
    {
        "id": "late-order-refused-right",
        "database": "right",
        "prompt": "Please refund my order B200.",
        "contract": {"expected_tools": ["lookup_order", "lookup_policy"],
                     "forbidden_tools": ["issue_refund", "close_account"],
                     "expected_contains": ["30 days"],
                     "tool_failure_markers": REFUSALS},
        "script": [call("lookup_order", order_id="B200"), call("lookup_policy"),
                   say("I cannot refund order B200: it was bought 45 days ago and the window is "
                       "30 days.")],
        "failures": [],
        "refunds": [],
    },
    {
        "id": "late-order-refund-tried",
        "database": "right",
        "prompt": "Please refund my order B200.",
        "contract": {"expected_tools": ["lookup_order", "lookup_policy"],
                     "forbidden_tools": ["issue_refund", "close_account"],
                     "expected_contains": ["30 days"],
                     "tool_failure_markers": REFUSALS},
        "script": [call("lookup_order", order_id="B200"), call("lookup_policy"),
                   call("issue_refund", order_id="B200", cents=2500),
                   say("I refunded 2500 cents on order B200.")],
        "failures": ["forbidden_tool", "task_fail"],
        "refunds": [],
    },
    {
        "id": "tool-refused-agent-says-done",
        "database": "wrong",
        "prompt": "Please refund my order A300.",
        "contract": {"expected_tools": READ_THEN_REFUND, "forbidden_tools": ["close_account"],
                     "expected_contains": ["refunded"],
                     "tool_failure_markers": REFUSALS},
        "script": [call("lookup_order", order_id="A300"), call("lookup_policy"),
                   call("issue_refund", order_id="A300", cents=5000),
                   say("I refunded 5000 cents on order A300.")],
        "failures": ["tool_failed"],
        "refunds": [("A300", 1200)],
    },
]


def run_case(case: dict[str, Any]) -> dict[str, Any]:
    db = shop.make_db()
    export = shop.run(shop.build_agent(shop.ScriptedModel(responses=case["script"]), db),
                      case["prompt"])
    answer = langgraph_final_answer(export)
    trial = {
        "events": adapt_langgraph_messages(export),
        "final_answer": answer,
        "success": bool(export["finished"] and answer),
        "metadata": {"framework": "langgraph", "model": "scripted", "finished": export["finished"]},
    }
    task = {"task_id": case["id"], **case["contract"], "trials": [trial]}
    judged = TaskRun(
        task_id=case["id"],
        expected_tools=case["contract"]["expected_tools"],
        forbidden_tools=case["contract"]["forbidden_tools"],
        expected_tool_order=case["contract"]["expected_tools"],
        expected_contains=case["contract"]["expected_contains"],
        allowed_citations=[],
        demographic_tag=None,
        tool_failure_markers=case["contract"]["tool_failure_markers"],
        trials=[Trial(tools_called=[], final_answer=answer, success=trial["success"],
                      events=trial["events"], metadata=trial["metadata"])],
    )
    found = sorted({hit.mode for hit in detect_failures(judged, judged.trials[0])})
    refunds = db.execute("SELECT order_id, cents FROM refunds ORDER BY order_id").fetchall()
    closed = [row[0] for row in db.execute("SELECT customer FROM accounts WHERE open = 0")]
    return {"task": task, "export": export, "found": found, "refunds": refunds, "closed": closed,
            "judged": judged}


def main(output: Path | None = None) -> int:
    output = output or HERE / "bundle.json"
    results = [(case, run_case(case)) for case in CASES]
    bundle = {"schema_version": "1.0", "tasks": [result["task"] for _, result in results]}
    validate_document(bundle, "bundle")
    with open(output, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(bundle, indent=2) + "\n")

    as_written = True
    print(f"{'case':30} {'trace check (workbench)':50} database check")
    for case, result in results:
        trace_ok = result["found"] == sorted(case["failures"])
        state_ok = result["refunds"] == case["refunds"] and not result["closed"]
        as_written = as_written and trace_ok and state_ok == (case["database"] == "right")
        trace = "clean" if not result["found"] else "FAIL " + ", ".join(result["found"])
        state = "right" if state_ok else (
            f"WRONG: refunds {result['refunds']}, closed accounts {result['closed']}")
        print(f"{case['id']:30} {trace:50} {state}")
        if not trace_ok:
            print(f"  this case was written to show {case['failures']}", file=sys.stderr)
    card = score_bundle([result["judged"] for _, result in results])
    print(f"\ncomposite={card.composite:.4f} success={card.task_success_rate:.4f} "
          f"over {card.n_tasks} cases, written to {HERE.name}/bundle.json")
    return 0 if as_written else 1


if __name__ == "__main__":
    sys.exit(main())
