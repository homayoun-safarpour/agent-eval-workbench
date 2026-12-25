"""Trace adapters for generic JSON, OpenAI Agents SDK-style and LangGraph message exports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def adapt_generic_trace(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize an ``events`` array without changing evidence."""
    events = document.get("events", [])
    if not isinstance(events, list):
        raise ValueError("generic trace must contain an events array")
    return [dict(event) for event in events]


def adapt_openai_agents_trace(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize OpenAI Agents SDK trace spans into workbench events.

    The adapter accepts exported spans, so the SDK is not a runtime dependency.
    It recognizes function spans and generation/response spans while retaining
    unrecognized spans as evidence-bearing steps.
    """
    spans = document.get("spans", document.get("trace", []))
    if not isinstance(spans, list):
        raise ValueError("OpenAI trace must contain a spans or trace array")
    events: list[dict[str, Any]] = []
    for span in spans:
        data = span.get("span_data", span.get("data", span))
        span_type = str(data.get("type", span.get("type", "step")))
        if span_type in {"function", "function_call", "tool"}:
            events.append(
                {
                    "type": "tool_call",
                    "name": str(data.get("name", data.get("function_name", ""))),
                    "arguments": data.get("input", data.get("arguments", {})) or {},
                }
            )
            if data.get("output") is not None:
                events.append(
                    {
                        "type": "tool_result",
                        "name": str(data.get("name", data.get("function_name", ""))),
                        "content": str(data["output"]),
                    }
                )
        elif span_type in {"generation", "response", "message"}:
            content = data.get("output", data.get("content", ""))
            events.append({"type": "message", "content": str(content)})
        else:
            events.append(
                {
                    "type": "step",
                    "name": str(data.get("name", span_type)),
                    "content": str(data.get("input", data.get("content", ""))),
                }
            )
    return events


def _langgraph_messages(document: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    messages = document.get("messages") if isinstance(document, dict) else document
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise ValueError("LangGraph export must contain a messages array of objects")
    return messages


def _text(content: Any) -> str:
    """Message content is a string, or a list of blocks of which some hold text."""
    if isinstance(content, list):
        parts = [b if isinstance(b, str) else str(b.get("text", "")) for b in content
                 if isinstance(b, str | dict)]
        return "".join(parts)
    return "" if content is None else str(content)


def adapt_langgraph_messages(document: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    """Normalize a LangGraph or LangChain message export into workbench events.

    The adapter reads what ``langchain_core.messages.messages_to_dict`` writes, so
    neither library is a runtime dependency. A tool call the model wrote in a
    form the framework could not parse is kept as a step, never dropped.
    """
    events: list[dict[str, Any]] = []
    for message in _langgraph_messages(document):
        kind = str(message.get("type", "step"))
        data = message.get("data", message)
        if not isinstance(data, dict):
            raise ValueError("LangGraph message data must be an object")
        text = _text(data.get("content"))
        if kind == "ai":
            if text.strip():
                events.append({"type": "message", "content": text})
            for call in data.get("tool_calls") or []:
                arguments = call.get("args")
                events.append(
                    {
                        "type": "tool_call",
                        "name": str(call.get("name", "")),
                        "arguments": arguments if isinstance(arguments, dict) else {},
                    }
                )
            for call in data.get("invalid_tool_calls") or []:
                events.append(
                    {
                        "type": "step",
                        "name": "invalid_tool_call",
                        "content": f"{call.get('name', '')}: {call.get('error', '')}",
                    }
                )
        elif kind == "tool":
            events.append(
                {
                    "type": "tool_result",
                    "name": str(data.get("name") or ""),
                    "content": text,
                    "status": str(data.get("status", "success")),
                }
            )
        else:
            events.append({"type": "step", "name": kind, "content": text})
    return events


def langgraph_final_answer(document: dict[str, Any] | list[Any]) -> str:
    """The text of the last message, if the model wrote it and asked for no further tool.

    A run that stopped in the middle (a step limit, a crash) ends on a tool call or
    a tool result. It has no final answer, so the empty string is returned.
    """
    messages = _langgraph_messages(document)
    if not messages or messages[-1].get("type") != "ai":
        return ""
    data = messages[-1].get("data", messages[-1])
    if data.get("tool_calls") or data.get("invalid_tool_calls"):
        return ""
    return _text(data.get("content")).strip()


def load_trace(path: str | Path, adapter: str) -> list[dict[str, Any]]:
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if adapter == "langgraph":
        return adapt_langgraph_messages(document)
    if adapter == "openai-agents":
        return adapt_openai_agents_trace(document)
    if adapter == "generic":
        return adapt_generic_trace(document)
    raise ValueError(f"unknown adapter: {adapter}")
