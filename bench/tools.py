from __future__ import annotations

import time
from collections import deque

from bench.drivers import Driver, safe_tag
from bench.models import Project
from bench.store import Store

ALLOW = frozenset(
    {
        "list_programs_and_routines",
        "search_plc_code",
        "read_routine",
        "find_tag_references",
        "list_live_tags",
        "read_live_tags",
        "query_tag_history",
    }
)

TOOL_SPECS: list[dict] = [
    {
        "name": "list_programs_and_routines",
        "description": (
            "List programs and routines in the loaded PLC export, with rung counts. "
            "Read only. Use this first to see what was uploaded."
        ),
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "search_plc_code",
        "description": (
            "Search routine text and comments in the loaded export for a word or tag. "
            "Read only. Returns at most 20 matching rungs."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Word, tag, or instruction to find."}
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_routine",
        "description": "Read the rungs in one program routine from the loaded export. Read only.",
        "parameters": {
            "type": "object",
            "properties": {
                "program": {"type": "string", "description": "Program name. Empty reads every program."},
                "routine": {"type": "string", "description": "Routine name. Empty reads every routine."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "find_tag_references",
        "description": "Find rungs that read or write a tag in the loaded export. Read only.",
        "parameters": {
            "type": "object",
            "properties": {"tag": {"type": "string", "description": "Exact tag name."}},
            "required": ["tag"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_live_tags",
        "description": (
            "List tags known from the loaded export, with the last recorded value. "
            "Does not open a new PLC read. Read only."
        ),
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "read_live_tags",
        "description": (
            "Read current values through the configured read-only PLC driver "
            "(EtherNet/IP, S7, OPC UA, or Modbus). Never writes. If no PLC is connected, "
            "returns the last exported or historian values and says they are not live."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tag names. Omit to read up to 200 known tags.",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "query_tag_history",
        "description": (
            "Run a parameterized SQL time-window query against the local historian "
            "(SELECT ts, tag, value FROM samples). Read only. Pass a tag and minutes, "
            "or since_ms and until_ms."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tag": {"type": "string", "description": "Tag name. Empty returns every tag in the window."},
                "minutes": {"type": "integer", "description": "Look back this many minutes from now. Default 30."},
                "since_ms": {"type": "integer", "description": "Window start, unix milliseconds."},
                "until_ms": {"type": "integer", "description": "Window end, unix milliseconds."},
                "limit": {"type": "integer", "description": "Maximum rows. Default 200, maximum 500."},
            },
            "additionalProperties": False,
        },
    },
]


class ToolError(Exception):
    pass


class ToolGateway:
    def __init__(self, store: Store, driver: Driver, limit: int = 60, window: float = 60) -> None:
        self.store = store
        self.driver = driver
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = {name: deque() for name in ALLOW}

    def call(self, name: str, args: dict | None = None) -> object:
        payload = args or {}
        if name not in ALLOW:
            self.store.audit(name, payload, False, "refused")
            raise ToolError("That tool is not available. This agent only reads.")
        now = time.monotonic()
        hits = self._hits[name]
        while hits and now - hits[0] > self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            self.store.audit(name, payload, False, "rate limit")
            raise ToolError("Rate limit. Wait a moment and try again.")
        hits.append(now)
        try:
            result = self._run(name, payload)
        except ToolError:
            raise
        except Exception as exc:
            self.store.audit(name, payload, False, str(exc))
            raise ToolError(str(exc)) from exc
        self.store.audit(name, payload, True, "ok")
        return result

    def _run(self, name: str, args: dict) -> object:
        project = self.store.project()
        if project is None and name != "query_tag_history":
            raise ToolError("No PLC program is loaded. Import an export or load the optional offline sample.")
        if name == "list_programs_and_routines":
            assert project is not None
            return _programs(project)
        if name == "search_plc_code":
            assert project is not None
            return _search(project, str(args.get("query") or ""))
        if name == "read_routine":
            assert project is not None
            return _routine(project, str(args.get("program") or ""), str(args.get("routine") or ""))
        if name == "find_tag_references":
            assert project is not None
            return _xrefs(project, str(args.get("tag") or ""))
        if name == "list_live_tags":
            assert project is not None
            return self._list_tags(project)
        if name == "read_live_tags":
            assert project is not None
            return self._read_tags(project, args.get("tags"))
        if name == "query_tag_history":
            return self._history(args)
        raise ToolError("That tool is not available. This agent only reads.")

    def _list_tags(self, project: Project) -> dict:
        latest = self.store.latest_map(project)
        configured = bool(getattr(self.driver, "configured", False))
        return {
            "driver": self.driver.name,
            "live": configured,
            "note": (
                "A read-only PLC driver is configured. Values shown here are the last recording until read_live_tags runs."
                if configured
                else "No PLC is connected. Values are from the export or the local historian."
            ),
            "tags": [
                {
                    "name": tag.name,
                    "description": tag.description,
                    "dataType": tag.data_type,
                    "last": latest.get(tag.name),
                }
                for tag in project.tags
            ],
        }

    def _read_tags(self, project: Project, requested) -> dict:
        if requested is None:
            names = [tag.name for tag in project.tags][:200]
        elif isinstance(requested, list) and all(isinstance(item, str) for item in requested):
            names = requested
        else:
            raise ToolError("tags must be a list of tag names.")
        if len(names) > 200:
            raise ToolError("Ask for at most 200 tags at a time.")
        known = {tag.name for tag in project.tags}
        names = [name for name in names if name in known and safe_tag(name)]
        if not names:
            raise ToolError("None of those tags are in the loaded program.")
        configured = bool(getattr(self.driver, "configured", False))
        if not configured:
            latest = self.store.latest_map(project)
            return {
                "live": False,
                "driver": self.driver.name,
                "note": (
                    "No PLC is connected. These are the last exported or historian values, not a live controller read."
                ),
                "values": {name: latest.get(name) for name in names},
            }
        values = self.driver.read(names)
        for name, value in values.items():
            if value is not None:
                self.store.record(name, value)
        return {
            "live": True,
            "driver": self.driver.name,
            "note": "Read-only driver read. Nothing was written to the controller.",
            "values": values,
        }

    def _history(self, args: dict) -> dict:
        tag = str(args.get("tag") or "").strip()
        if tag and not safe_tag(tag):
            raise ToolError("That tag name is not valid.")
        limit = _bounded_int(args.get("limit"), default=200, low=1, high=500, label="limit")
        now_ms = int(time.time() * 1000)
        since = args.get("since_ms")
        until = args.get("until_ms")
        if since is None and until is None:
            minutes = _bounded_int(
                args.get("minutes"),
                default=30,
                low=1,
                high=max(1, self.store.retention_days * 24 * 60),
                label="minutes",
            )
            since_ms = now_ms - minutes * 60_000
            until_ms = now_ms
        else:
            since_ms = _bounded_int(since, default=now_ms - 30 * 60_000, low=0, high=now_ms + 60_000, label="since_ms")
            until_ms = _bounded_int(until, default=now_ms, low=0, high=now_ms + 86_400_000, label="until_ms")
            minutes = max(1, int((until_ms - since_ms) / 60_000))
        if until_ms < since_ms:
            raise ToolError("The history window ends before it starts.")
        statement = "SELECT ts, tag, value FROM samples WHERE ts >= ? AND ts <= ?"
        if tag:
            statement += " AND tag = ?"
        statement += " ORDER BY ts ASC LIMIT ?"
        rows = self.store.query_window(tag, since_ms, until_ms, limit)
        return {
            "sql": statement,
            "tag": tag,
            "window": {"since_ms": since_ms, "until_ms": until_ms, "minutes": minutes},
            "rows": rows,
        }


def _bounded_int(value, *, default: int, low: int, high: int, label: str) -> int:
    if value is None or value == "":
        number = default
    else:
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise ToolError(f"{label} must be an integer.") from exc
    if number < low or number > high:
        raise ToolError(f"{label} must be between {low} and {high}.")
    return number


def _public(rung) -> dict:
    return {
        "program": rung.program,
        "routine": rung.routine,
        "number": rung.number,
        "text": rung.text,
        "comment": rung.comment,
        "language": rung.language,
        "writes": [{"tag": coil.tag, "kind": coil.kind} for coil in rung.coils],
    }


def _programs(project: Project) -> dict:
    groups: dict[tuple[str, str], dict] = {}
    for rung in project.rungs:
        key = (rung.program, rung.routine)
        row = groups.get(key)
        if row is None:
            row = {
                "program": rung.program,
                "routine": rung.routine,
                "language": rung.language,
                "rungs": 0,
            }
            groups[key] = row
        row["rungs"] += 1
    return {
        "name": project.name,
        "vendor": project.vendor,
        "source": project.source_label,
        "programs": list(groups.values()),
        "tag_count": len(project.tags),
        "rung_count": len(project.rungs),
    }


def _search(project: Project, query: str) -> list[dict]:
    needle = query.strip().lower()
    if not needle:
        raise ToolError("Give a word to search for.")
    if len(needle) > 200:
        raise ToolError("Keep the search under 200 characters.")
    found = []
    for rung in project.rungs:
        hay = f"{rung.text} {rung.comment} {rung.routine} {rung.program}".lower()
        if needle in hay:
            found.append(_public(rung))
        if len(found) >= 20:
            break
    return found


def _routine(project: Project, program: str, routine: str) -> list[dict]:
    rows = [
        _public(rung)
        for rung in project.rungs
        if (not program or rung.program == program) and (not routine or rung.routine == routine)
    ]
    if not rows:
        raise ToolError("No routine matched that name.")
    return rows[:200]


def _xrefs(project: Project, tag: str) -> list[dict]:
    if not tag:
        raise ToolError("Name a tag.")
    if len(tag) > 80:
        raise ToolError("That tag name is too long.")
    return [
        _public(rung)
        for rung in project.rungs
        if tag in rung.text or any(coil.tag == tag for coil in rung.coils)
    ][:50]
