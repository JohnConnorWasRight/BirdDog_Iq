"""Deterministic PLC diagnostics. No model and no network."""

from __future__ import annotations

import re

from bench.logic import _evaluate, _is_on, _show, investigate
from bench.tools import ToolError, ToolGateway

_KINDS = frozenset({"trace", "alarms", "compare", "summary", "search"})
_HEALTHY_WHEN_ON = re.compile(
    r"(permissive|ready|airflow|flow_ok|utility|epo_ok|_ok$)",
    re.I,
)
_ALARM_WHEN_ON = re.compile(r"(alarm|fault|trip|estop|e_stop)", re.I)
_LATCH = re.compile(r"latch", re.I)
_NOTE = "Deterministic code on this computer. This is not a model answer."


class DiagnosticError(Exception):
    pass


def run_diagnostics(gateway: ToolGateway, kind: str, question: str = "", tag: str = "") -> dict:
    kind = (kind or "").strip().lower()
    if kind not in _KINDS:
        raise DiagnosticError("Unknown diagnostic. Use trace, alarms, compare, summary, or search.")
    question = (question or "").strip()
    tag = (tag or "").strip()
    if kind == "search":
        return _search(gateway, question or tag)
    if gateway.store.project() is None:
        raise DiagnosticError(
            "No PLC program is loaded. Import an export or choose the optional offline sample."
        )
    if kind == "trace":
        return _trace(gateway, question, tag)
    if kind == "alarms":
        return _alarms(gateway)
    if kind == "compare":
        return _compare(gateway)
    return _summary(gateway)


def _call(gateway: ToolGateway, evidence: list[dict], name: str, args: dict):
    try:
        result = gateway.call(name, args)
    except ToolError as exc:
        evidence.append({"tool": name, "args": args, "ok": False, "result": {"error": str(exc)}})
        return None
    evidence.append({"tool": name, "args": args, "ok": True, "result": result})
    return result


def _values(gateway: ToolGateway, evidence: list[dict]) -> dict:
    result = _call(gateway, evidence, "read_live_tags", {})
    if isinstance(result, dict) and isinstance(result.get("values"), dict):
        return result["values"]
    project = gateway.store.project()
    if project is None:
        return {}
    return gateway.store.latest_map(project)


def _getter(gateway: ToolGateway, values: dict):
    project = gateway.store.project()

    def get(name: str):
        if name in values:
            return values.get(name)
        if project is None:
            return None
        return gateway.store.latest_map(project).get(name)

    return get


def _trace(gateway: ToolGateway, question: str, tag: str) -> dict:
    if tag and tag not in question:
        question = (question + " " + tag).strip()
    if not question:
        raise DiagnosticError("Name the output or permissive you want traced.")
    if len(question) > 2000:
        raise DiagnosticError("Keep the question under 2000 characters.")
    evidence: list[dict] = []
    _call(gateway, evidence, "list_programs_and_routines", {})
    values = _values(gateway, evidence)
    project = gateway.store.project()
    assert project is not None
    finding = investigate(project, question, _getter(gateway, values))
    focus: list[str] = []
    for step in finding.steps:
        if step.tag not in focus:
            focus.append(step.tag)
        if "Gen_Run_Latch" in step.reason and "Gen_Run_Latch" not in focus:
            focus.append("Gen_Run_Latch")
    history_tag = ""
    if any(step.tag == "Gen_Run_Latch" or "Gen_Run_Latch" in step.reason for step in finding.steps):
        history_tag = "Gen_Run_Latch"
    elif focus:
        history_tag = focus[0]
    if history_tag:
        _call(gateway, evidence, "query_tag_history", {"tag": history_tag, "minutes": 60})
    for name in focus[:4]:
        _call(gateway, evidence, "find_tag_references", {"tag": name})
    note = "Deterministic rung trace from the loaded export. This is not a model answer."
    return _pack("trace", "Rung and interlock trace", finding.narrative, note, evidence, finding)


def _classify(name: str, value) -> dict | None:
    on = _is_on(value)
    shown = _show(value)
    if _LATCH.search(name) and on:
        return {
            "tag": name,
            "value": value,
            "role": "latched",
            "detail": f"{name} is latched on ({shown}).",
        }
    if _ALARM_WHEN_ON.search(name) and not name.lower().endswith("_ok") and on:
        return {
            "tag": name,
            "value": value,
            "role": "alarm",
            "detail": f"{name} is on ({shown}). Treat it as an active alarm or trip.",
        }
    if _HEALTHY_WHEN_ON.search(name) and not on:
        return {
            "tag": name,
            "value": value,
            "role": "interlock",
            "detail": f"{name} is off ({shown}). This permissive or healthy-when-on bit is holding equipment.",
        }
    return None


def _alarms(gateway: ToolGateway) -> dict:
    evidence: list[dict] = []
    values = _values(gateway, evidence)
    project = gateway.store.project()
    assert project is not None
    active = []
    for tag in project.tags:
        item = _classify(tag.name, values.get(tag.name))
        if item is not None:
            active.append(item)
    if not active:
        narrative = "No alarm, trip, latch, or failed permissive matched the tag names in this export."
    else:
        lines = "\n".join(f"- {item['detail']}" for item in active)
        narrative = "Active alarms and interlocks from tag names and the latest values.\n\n" + lines
    narrative += "\n\nNothing was written to a controller."
    report = _pack("alarms", "Active alarms and interlocks", narrative, _NOTE, evidence, None)
    report["highlights"] = active
    return report


def _compare(gateway: ToolGateway) -> dict:
    evidence: list[dict] = []
    values = _values(gateway, evidence)
    project = gateway.store.project()
    assert project is not None
    get = _getter(gateway, values)
    rows = []
    checked = 0
    for rung in project.rungs:
        for coil in rung.coils:
            if coil.kind != "ote":
                continue
            checked += 1
            logic_on, _failed = _evaluate(rung.logic, get)
            actual = get(coil.tag)
            actual_on = _is_on(actual)
            if logic_on == actual_on:
                continue
            rows.append(
                {
                    "tag": coil.tag,
                    "value": actual,
                    "role": "mismatch",
                    "detail": (
                        f"{coil.tag} is {_show(actual)} but {rung.program} / {rung.routine} "
                        f"rung {rung.number} evaluates {'true' if logic_on else 'false'}."
                    ),
                }
            )
    if not rows:
        narrative = (
            f"Output coils match the logic evaluated with the latest values. Checked {checked} coils.\n\n"
            "Nothing was written to a controller."
        )
    else:
        lines = "\n".join(f"- {row['detail']}" for row in rows)
        narrative = (
            f"Compared {checked} output coils with the latest values. "
            f"{len(rows)} do not match the rung logic.\n\n{lines}\n\n"
            "Nothing was written to a controller."
        )
    report = _pack("compare", "Live values against logic", narrative, _NOTE, evidence, None)
    report["highlights"] = rows
    return report


def _summary(gateway: ToolGateway) -> dict:
    evidence: list[dict] = []
    _call(gateway, evidence, "list_programs_and_routines", {})
    values = _values(gateway, evidence)
    project = gateway.store.project()
    assert project is not None
    configured = bool(getattr(gateway.driver, "configured", False))
    driver = getattr(gateway.driver, "name", "No PLC connected")
    holding = []
    latched = []
    for tag in project.tags:
        item = _classify(tag.name, values.get(tag.name))
        if item is None:
            continue
        if item["role"] == "latched":
            latched.append(item["detail"])
        elif item["role"] in {"interlock", "alarm"}:
            holding.append(item["detail"])
    plc = (
        f"A read-only {driver} driver is configured."
        if configured
        else "No controller is connected. Values are from the export or the local historian."
    )
    parts = [
        f"Field status for {project.name} ({project.vendor}).",
        f"Source: {project.source_label}.",
        (
            f"{len(project.rungs)} rungs, {len(project.tags)} tags, "
            f"{gateway.store.sample_count()} historian samples."
        ),
        plc,
    ]
    if holding:
        parts.append("Holding conditions: " + " ".join(holding))
    else:
        parts.append("No failed permissive or active alarm name matched.")
    if latched:
        parts.append("Latches still sealed: " + " ".join(latched))
    parts.append(
        "Hand this to the general contractor. It was produced by Bird Dog code on this computer. "
        "Nothing was written to a controller."
    )
    return _pack("summary", "GC / field status summary", "\n\n".join(parts), _NOTE, evidence, None)


def _search(gateway: ToolGateway, query: str) -> dict:
    if gateway.store.project() is None:
        raise DiagnosticError(
            "No PLC program is loaded. Import an export or choose the optional offline sample."
        )
    if not query:
        raise DiagnosticError("Give a word to search for.")
    if len(query) > 200:
        raise DiagnosticError("Keep the search under 200 characters.")
    evidence: list[dict] = []
    result = _call(gateway, evidence, "search_plc_code", {"query": query})
    rows = result if isinstance(result, list) else []
    if not rows:
        narrative = f"No rung in the loaded export contains {query}."
    else:
        lines = []
        for rung in rows[:8]:
            lines.append(
                f"{rung.get('program')} / {rung.get('routine')} rung {rung.get('number')}: {rung.get('text')}"
            )
        noun = "rung" if len(rows) == 1 else "rungs"
        narrative = f"Found {len(rows)} {noun} containing {query}.\n\n" + "\n".join(lines)
    narrative += "\n\nNothing was written to a controller."
    return _pack("search", "Code search", narrative, "Deterministic code search. This is not a model answer.", evidence, None)


def _pack(kind: str, title: str, narrative: str, note: str, evidence: list[dict], finding) -> dict:
    steps = []
    cited = []
    if finding is not None:
        steps = [
            {
                "tag": step.tag,
                "actual": step.actual,
                "need": step.need,
                "reason": step.reason,
                "failed": [
                    {
                        "tag": check.tag,
                        "instruction": check.instruction,
                        "actual": check.actual,
                        "need": check.need,
                    }
                    for check in step.failed
                ],
                "rungs": [rung.__dict__ for rung in step.rungs],
            }
            for step in finding.steps
        ]
        cited = [rung.__dict__ for rung in finding.cited]
    return {
        "ok": True,
        "engine": "deterministic",
        "model": None,
        "kind": kind,
        "title": title,
        "narrative": narrative,
        "note": note,
        "evidence": evidence,
        "steps": steps,
        "cited": cited,
        "highlights": [],
    }
