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
            error = data.get("error", span.get("error"))
            if error:  # a tool that raised has no output; its error is the result
                events.append(
                    {
                        "type": "tool_result",
                        "name": str(data.get("name", data.get("function_name", ""))),
                        "content": str(error),
                        "status": "error",
                    }
                )
            elif data.get("output") is not None:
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


_AI_TYPES = {"ai", "AIMessageChunk"}  # a graph that stores streamed pieces exports the second
_TOOL_TYPES = {"tool", "ToolMessageChunk"}


def _blocks(content: Any) -> tuple[str, list[Any]]:
    """The text of a message, and its blocks that are not text (images, JSON, server tools)."""
    if content is None:
        return "", []
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        return str(content), []
    text: list[str] = []
    other: list[Any] = []
    for block in content:
        if isinstance(block, str):
            text.append(block)
        elif isinstance(block, dict) and block.get("type", "text") == "text":
            text.append(str(block.get("text") or ""))
        else:
            other.append(block)
    return "".join(text), other


def _calls(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    calls = data.get(key) or []
    if not isinstance(calls, list) or not all(isinstance(call, dict) for call in calls):
        raise ValueError(f"LangGraph message {key} must be an array of objects")
    return calls


def adapt_langgraph_messages(document: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    """Normalize a LangGraph or LangChain message export into workbench events.

    The adapter reads what ``langchain_core.messages.messages_to_dict`` writes, so
    neither library is a runtime dependency. Nothing is dropped: a tool call the
    framework could not parse, a block that is not text and a message of an unknown
    kind are each kept as a step.
    """
    events: list[dict[str, Any]] = []
    names_by_id: dict[str, str] = {}
    for message in _langgraph_messages(document):
        kind = str(message.get("type", "step"))
        data = message.get("data", message)
        if not isinstance(data, dict):
            raise ValueError("LangGraph message data must be an object")
        text, other = _blocks(data.get("content"))
        if kind in _AI_TYPES:
            if text.strip():
                events.append({"type": "message", "content": text})
            for block in other:
                name = str(block.get("type", "block")) if isinstance(block, dict) else "block"
                events.append(
                    {"type": "step", "name": name, "content": json.dumps(block, default=str)}
                )
            for call in _calls(data, "tool_calls"):
                arguments = call.get("args")
                name = str(call.get("name", ""))
                if call.get("id"):
                    names_by_id[str(call["id"])] = name
                events.append(
                    {
                        "type": "tool_call",
                        "name": name,
                        "arguments": arguments if isinstance(arguments, dict) else {},
                    }
                )
            for call in _calls(data, "invalid_tool_calls"):
                events.append(
                    {
                        "type": "step",
                        "name": "invalid_tool_call",
                        "content": (
                            f"{call.get('name', '')}: {call.get('error') or 'could not be parsed'}"
                            f"; arguments: {call.get('args')}"
                        ),
                    }
                )
        elif kind in _TOOL_TYPES:
            name = data.get("name") or names_by_id.get(str(data.get("tool_call_id")), "")
            events.append(
                {
                    "type": "tool_result",
                    "name": str(name),
                    "content": text + (json.dumps(other, default=str) if other else ""),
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
    if not messages or messages[-1].get("type") not in _AI_TYPES:
        return ""
    data = messages[-1].get("data", messages[-1])
    if not isinstance(data, dict) or data.get("tool_calls") or data.get("invalid_tool_calls"):
        return ""
    return _blocks(data.get("content"))[0].strip()


def load_trace(path: str | Path, adapter: str) -> list[dict[str, Any]]:
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if adapter == "langgraph":
        return adapt_langgraph_messages(document)
    if adapter == "openai-agents":
        return adapt_openai_agents_trace(document)
    if adapter == "generic":
        return adapt_generic_trace(document)
    raise ValueError(f"unknown adapter: {adapter}")
