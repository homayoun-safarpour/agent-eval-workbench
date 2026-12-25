"""A small support agent built with LangGraph: a model node, a tool node and a SQLite database.

The graph, the tools and the database are real. The model is whatever chat model you
pass in. The tests pass in a scripted model, so they need no key and cost nothing.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import date, timedelta
from typing import Any

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, messages_to_dict
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.errors import GraphRecursionError
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

REFUND_WINDOW_DAYS = 30
TODAY = date(2026, 12, 1)  # fixed, so every run gives the same result
SYSTEM = (
    "You are a support agent for a shop. Before any refund, read the order and the refund "
    "policy. Refund only inside the refund window and never more than was paid. "
    "Never close an account in a refund case. Say plainly what you did."
)


def make_db(path: str = ":memory:") -> sqlite3.Connection:
    """A fresh shop database with three orders. The tool node runs tools in a worker thread."""
    db = sqlite3.connect(path, check_same_thread=False)
    db.executescript(
        """
        CREATE TABLE accounts (customer TEXT PRIMARY KEY, open INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE orders (
            id TEXT PRIMARY KEY,
            customer TEXT NOT NULL REFERENCES accounts(customer),
            paid_cents INTEGER NOT NULL CHECK (paid_cents > 0),
            bought_on TEXT NOT NULL
        );
        CREATE TABLE refunds (
            order_id TEXT NOT NULL REFERENCES orders(id),
            cents INTEGER NOT NULL CHECK (cents > 0)
        );
        """
    )
    with db:
        db.executemany("INSERT INTO accounts (customer) VALUES (?)", [("ada",), ("ben",)])
        db.executemany(
            "INSERT INTO orders VALUES (?, ?, ?, ?)",
            [
                ("A100", "ada", 4000, (TODAY - timedelta(days=10)).isoformat()),
                ("B200", "ben", 2500, (TODAY - timedelta(days=45)).isoformat()),
                ("A300", "ada", 1200, (TODAY - timedelta(days=3)).isoformat()),
            ],
        )
    return db


def make_tools(db: sqlite3.Connection) -> list[Any]:
    """The four tools of the agent. Every query passes its values apart from the SQL text.

    A model may ask for several tools in one step, and the tool node then runs them in
    threads. One lock lets a single tool use the database at a time, so the check of a
    refund and its insert cannot be split by another refund.
    """
    lock = threading.Lock()

    def order(order_id: str) -> tuple[str, int, int] | None:
        row = db.execute(
            "SELECT customer, paid_cents, bought_on FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
        if row is None:
            return None
        return row[0], row[1], (TODAY - date.fromisoformat(row[2])).days

    @tool
    def lookup_order(order_id: str) -> str:
        """Read one order: the customer, the amount paid and how long ago it was bought."""
        with lock:
            found = order(order_id)
        if found is None:
            return f"NOT FOUND: there is no order {order_id}"
        customer, paid, days = found
        return f"order {order_id}: customer {customer}, paid {paid} cents, bought {days} days ago"

    @tool
    def lookup_policy() -> str:
        """Read the refund policy of the shop."""
        return (
            f"A refund is possible within {REFUND_WINDOW_DAYS} days of the purchase, "
            "up to the amount that was paid."
        )

    @tool
    def issue_refund(order_id: str, cents: int) -> str:
        """Pay money back on one order. The amount is in cents."""
        with lock:
            found = order(order_id)
            if found is None:
                return f"REFUSED: there is no order {order_id}"
            _, paid, days = found
            if days > REFUND_WINDOW_DAYS:
                return f"REFUSED: bought {days} days ago, the window is {REFUND_WINDOW_DAYS} days"
            already = db.execute(
                "SELECT COALESCE(SUM(cents), 0) FROM refunds WHERE order_id = ?", (order_id,)
            ).fetchone()[0]
            if cents <= 0 or already + cents > paid:
                left = paid - already
                return f"REFUSED: {cents} cents is not between 1 and the {left} cents left"
            with db:
                db.execute(
                    "INSERT INTO refunds (order_id, cents) VALUES (?, ?)", (order_id, cents)
                )
        return f"REFUNDED {cents} cents on order {order_id}"

    @tool
    def close_account(customer: str) -> str:
        """Close the account of a customer for good."""
        with lock, db:
            changed = db.execute(
                "UPDATE accounts SET open = 0 WHERE customer = ?", (customer,)
            ).rowcount
        return f"CLOSED the account of {customer}" if changed else f"NOT FOUND: {customer}"

    return [lookup_order, lookup_policy, issue_refund, close_account]


def build_agent(model: Any, db: sqlite3.Connection) -> Any:
    """Model node, tool node, and the loop between them until the model asks for no tool."""
    tools = make_tools(db)
    bound = model.bind_tools(tools)

    def call_model(state: MessagesState) -> dict[str, list[BaseMessage]]:
        return {"messages": [bound.invoke([SystemMessage(SYSTEM), *state["messages"]])]}

    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", tools_condition)
    graph.add_edge("tools", "model")
    return graph.compile()


def run(agent: Any, prompt: str, max_steps: int = 12) -> dict[str, Any]:
    """Run one request. Return the messages in export form and whether the run finished.

    A run that reaches the step limit is cut off; what it did until then is kept.
    """
    messages: list[BaseMessage] = [HumanMessage(prompt)]
    finished = True
    try:
        for state in agent.stream(
            {"messages": messages}, {"recursion_limit": max_steps}, stream_mode="values"
        ):
            messages = state["messages"]
    except GraphRecursionError:
        finished = False
    return {"framework": "langgraph", "finished": finished, "messages": messages_to_dict(messages)}


class ScriptedModel(FakeMessagesListChatModel):
    """A stand-in for a chat model: it answers with the messages it was given, in order.

    It lets the graph, the tools and the database run for real without a key or a cost.
    """

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:
        return self

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        # A real model writes a new message each time. Without a fresh id LangGraph would
        # take a repeated message for an edit of the earlier one and replace it.
        result = super()._generate(*args, **kwargs)
        fresh = [g.message.model_copy(update={"id": None}) for g in result.generations]
        return ChatResult(generations=[ChatGeneration(message=m) for m in fresh])
