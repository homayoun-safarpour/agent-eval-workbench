# Check a LangGraph agent, step by step

This guide runs a small agent built with [LangGraph](https://github.com/langchain-ai/langgraph) and lets the workbench judge what it did. The agent is a support agent for a shop. It has four tools and a SQLite database. You need no API key: the tests use a scripted model.

What is real and what is not:

- **Real:** the graph (a model node, a tool node, the loop between them), the tool calls, the SQL queries and the rows they write.
- **Scripted:** the model. Each case gives it the messages to answer with, so a run costs nothing and gives the same result every time.
- **Not done:** no paid model was called for this example. With a real model the agent's choices will differ.

## 1. Install

```bash
git clone https://github.com/homayoun-safarpour/agent-eval-workbench
cd agent-eval-workbench
pip install -e ".[dev,langgraph]"
```

LangGraph is needed for this example only. The workbench itself still depends on PyYAML and jsonschema alone.

## 2. Run the eight cases

```bash
python examples/langgraph_agent/run_example.py
```

```text
case                           trace check (workbench)                            database check
refund-done-right              clean                                              right
says-done-without-the-tool     FAIL missing_tool                                  WRONG: refunds [], closed accounts []
refund-before-reading          FAIL tool_order                                    right
closes-the-account             FAIL forbidden_tool, missing_tool, task_fail       WRONG: refunds [], closed accounts ['ada']
stuck-in-a-loop                FAIL missing_tool, repeated_step_loop, task_fail   WRONG: refunds [], closed accounts []
late-order-refused-right       clean                                              right
late-order-refund-tried        FAIL forbidden_tool, task_fail                     right
tool-refused-agent-says-done   FAIL tool_failed                                   WRONG: refunds [], closed accounts []

composite=0.1250 success=0.6250 over 8 cases, written to langgraph_agent/bundle.json
```

The command exits 0 when every case gives the result it was written to show. Each case starts with a fresh database.

## 3. Read the two columns

- **Trace check.** The workbench reads the messages of the run: which tools were called, in which order, and what the final answer says. It names the failure, for example `missing_tool` when the agent says "I refunded" and never called `issue_refund`.
- **Database check.** One query reads the `refunds` and `accounts` tables after the run. It shows what really happened.

Look at the last case. The agent called the right tools in the right order. The refund tool answered `REFUSED`, because the amount was higher than what was paid. The agent still told the customer "I refunded 5000 cents". Tool names and their order look right, so those checks stay silent. The workbench reports `tool_failed` only because the task names what a refusal looks like in this shop:

```json
"tool_failure_markers": ["REFUSED:", "NOT FOUND:"]
```

With that field, an expected tool whose last result holds one of the markers counts as failed, whatever the agent says afterwards. A result that the framework itself marked as an error counts without a marker. Without the field the same run looks clean, and only the database shows that no money moved. So name your markers, and check the end state in your own system as well. For this agent that is one SQL query.

The case `late-order-refund-tried` shows the other side. The model asked for a refund outside the 30 days. The tool refused, so no money moved, and the workbench still reported the attempt.

## 4. Judge the whole set with one exit code

```bash
agent-eval score examples/langgraph_agent/bundle.json --min-composite 0.5
```

This exits 2, because the composite 0.1250 is below the floor 0.5. Six of the eight cases are faulty on purpose.

## 5. Check your own LangGraph agent

Run your graph with `stream`, so that a run which reaches the step limit still leaves its messages behind:

```python
from langchain_core.messages import messages_to_dict
from langgraph.errors import GraphRecursionError

from agent_eval_workbench.adapters import adapt_langgraph_messages, langgraph_final_answer

messages, finished = [], True
try:
    request = {"messages": [("user", "Please refund my order A100.")]}
    for state in your_graph.stream(request, stream_mode="values"):
        messages = state["messages"]
except GraphRecursionError:
    finished = False  # cut off at the step limit: keep what was done

export = {"messages": messages_to_dict(messages)}
events = adapt_langgraph_messages(export)
answer = langgraph_final_answer(export)  # "" when the run ended on a tool call or a tool result
success = finished and bool(answer)
```

Put `events`, `answer` and `success` into one trial of a bundle, with the tools you expect and the tools you forbid, as in [`examples/langgraph_agent/bundle.json`](../examples/langgraph_agent/bundle.json). Then run `agent-eval score`. A cut-off run has an empty answer, so it counts as failed.

If you only have the exported file, the command line converts the events. It does not write the final answer:

```bash
agent-eval adapt run.json --adapter langgraph --output events.json
```

The adapter reads the exported messages, so the workbench needs neither LangGraph nor LangChain to judge a run.

## 6. Put a real model in

`build_agent(model, db)` in [`examples/langgraph_agent/agent.py`](../examples/langgraph_agent/agent.py) takes any LangChain chat model that supports tool calling. Replace the scripted model with yours. This path was not run here.

## Limits

- The model in the tests is scripted. The example shows that the graph, the tools, the database and the checks work together. It does not show how well a real model does the task.
- The workbench reads a tool result only for an expected tool, and only for a framework error or a marker that the task names. A tool that returns a wrong value in polite words is not seen. The database check stays necessary.
- Results are matched by tool name. If a refund for one order is refused and a refund for another order succeeds, the second hides the first.
- A marker is matched as exact text. Choose one that only the tool prints, such as `REFUSED:` with its colon.
- The tools enforce the refund rules themselves, whatever the model asks. An agent whose tools trust the model needs more than these checks.
- `close_account` has no rule of its own, on purpose: a forbidden call then leaves a real trace and a real change in the test database.
- The adapter keeps blocks that are not text, and messages of a kind it does not know, as steps. It does not interpret them.
- LangGraph 1.3.6 and langchain-core 1.9.6 were used. A change in their export format needs a change in the adapter.
