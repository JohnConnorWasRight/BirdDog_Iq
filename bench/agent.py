from __future__ import annotations

import json
from collections.abc import Callable

from bench.ollama import OllamaError, chat
from bench.tools import TOOL_SPECS, ToolError, ToolGateway

MAX_ROUNDS = 8

SYSTEM = (
    "You are a read-only data center PLC agent for commissioning and operations. "
    "You investigate chillers, CRAH and CRAC units, generators, ATS and switchgear, UPS, and EPMS/BMS logic. "
    "Use only the provided tools. They cannot write, force, download, or change a controller. "
    "Before you conclude, call the tools and base every tag value and rung on what they return. "
    "If no program is loaded or a tool reports that no PLC is connected, say that. Do not invent tags, rungs, or values. "
    "Do not tell the technician to force or write a tag. Edits belong in the vendor programming software. "
    "Keep the final answer under 220 words and name the tool evidence you used."
)


def ollama_tools() -> list[dict]:
    return [{"type": "function", "function": spec} for spec in TOOL_SPECS]


def run_agent(
    gateway: ToolGateway,
    question: str,
    *,
    endpoint: str,
    model: str,
    history: list[dict] | None = None,
    timeout: float = 120,
    on_event: Callable[[dict], None] | None = None,
) -> list[dict]:
    """Multi-step Ollama tool loop. Events are tool_call, tool_result, answer, or error."""
    events: list[dict] = []

    def emit(event: dict) -> None:
        events.append(event)
        if on_event is not None:
            on_event(event)

    messages: list[dict] = [{"role": "system", "content": SYSTEM}]
    for item in history or []:
        messages.append(item)
    messages.append({"role": "user", "content": question})
    tools = ollama_tools()
    for _round in range(MAX_ROUNDS):
        try:
            message = chat(endpoint, model, messages, tools, timeout=timeout)
        except OllamaError as exc:
            emit({"type": "error", "message": str(exc)})
            return events
        calls = _tool_calls(message)
        if not calls:
            text = str(message.get("content") or "").strip()
            if not text:
                text = "The model returned an empty reply. The tool evidence above is what was read."
            emit({"type": "answer", "text": text, "model": model})
            return events
        messages.append(message)
        for call in calls:
            name = call["name"]
            args = call["args"]
            emit({"type": "tool_call", "name": name, "args": args})
            try:
                result = gateway.call(name, args)
                ok = True
            except ToolError as exc:
                result = {"error": str(exc)}
                ok = False
            emit({"type": "tool_result", "name": name, "ok": ok, "result": result})
            messages.append(
                {
                    "role": "tool",
                    "tool_name": name,
                    "content": json.dumps(result)[:12000],
                }
            )
    emit(
        {
            "type": "answer",
            "text": (
                "Stopped after 8 tool rounds. The evidence above is what was read. "
                "No further conclusion was made."
            ),
            "model": model,
        }
    )
    return events


def _tool_calls(message: dict) -> list[dict]:
    raw = message.get("tool_calls") or []
    if not isinstance(raw, list):
        return []
    calls = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        function = item.get("function") if isinstance(item.get("function"), dict) else item
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        calls.append({"name": name, "args": _arguments(function.get("arguments"))})
    return calls


def _arguments(raw: object) -> dict:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {"_unparsed": raw[:500]}
        if isinstance(parsed, dict):
            return parsed
    return {}
