from __future__ import annotations

import asyncio
import json
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from bench.agent import run_agent
from bench.config import Config, save_config
from bench.connect import apply_connection, connection_view, test_connection
from bench.logic import investigate
from bench.ollama import OllamaOffline, clear_model_cache, endpoint_from, list_models, pick_model, valid_model_name
from bench.parsers import parse_program
from bench.scenario import SAMPLES, samples_dir
from bench.sessions import SessionBook, SessionFull
from bench.store import Store
from bench.tools import ToolError, ToolGateway

_MAX_BODY = 1_600_000
_COOKIE_ERROR = "Reload the page so this browser keeps its own program."
_OFFLINE_MESSAGE = "Ollama is not running on this computer, so no model answered."
_OFFLINE_STEPS = [
    "Install Ollama from https://ollama.com if it is not already on this computer.",
    "Start it in a terminal: ollama serve",
    "Pull a local coding model while online: ollama pull qwen2.5-coder:7b",
    "On a machine with the memory, ollama pull qwen2.5-coder:14b is the larger option.",
    "Leave this page open. Parsed logic and tags stay available without a model.",
]
_MODEL_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


class NeedsCookie(Exception):
    pass


class _VisitorLimit:
    """Shared budget for one computer, so a new browser does not reset it."""

    def __init__(self, limit: int = 90, window: float = 60) -> None:
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] > self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True


_PAGE = Path(__file__).resolve().parent / "web" / "index.html"


def create_app(
    config: Config | None = None,
    db_path: Path | None = None,
    poll: bool = False,
    config_path: Path | None = None,
    narrate_findings: bool = True,
) -> FastAPI:
    del narrate_findings
    config = config or Config()
    sessions = SessionBook(db_path or Path("data/sessions"), config)
    visitors = _VisitorLimit()
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        thread = None
        if poll:
            thread = threading.Thread(target=_poll, args=(sessions, stop), daemon=True)
            thread.start()
        try:
            yield
        finally:
            stop.set()
            if thread is not None:
                thread.join(timeout=3)
            sessions.close()

    app = FastAPI(title="Bird Dog", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.sessions = sessions
    app.state.config = config
    app.state.config_path = config_path
    app.state.stop = stop
    app.state.model_choice = config.ollama_model
    app.state.plc_test = {"ok": None, "detail": "Not tested yet."}

    @app.middleware("http")
    async def same_origin(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            site = request.headers.get("sec-fetch-site")
            if site and site not in {"same-origin", "none"}:
                return JSONResponse({"error": "Cross-site request refused."}, status_code=403)
            if not site:
                origin = request.headers.get("origin")
                if not origin or origin == "null":
                    return JSONResponse({"error": "Origin required."}, status_code=403)
            host = request.client.host if request.client else "local"
            if not visitors.allow(host):
                return JSONResponse({"error": "Too many requests. Wait a moment and try again."}, status_code=429)
        presented = request.cookies.get("bench_session", "")
        fresh = len(presented) != 32 or any(char not in "0123456789abcdef" for char in presented)
        request.state.fresh = fresh
        sid = secrets.token_hex(16) if fresh else presented
        request.state.sid = sid
        response = await call_next(request)
        if fresh:
            response.set_cookie(
                "bench_session",
                sid,
                max_age=60 * 60 * 24 * 30,
                httponly=True,
                samesite="lax",
                path="/",
            )
        return response

    @app.get("/", response_class=HTMLResponse)
    def home() -> str:
        return _PAGE.read_text(encoding="utf-8")

    @app.get("/api/state")
    def state(request: Request):
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                return _state(store, gateway.driver)
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)

    @app.get("/api/status")
    def status(request: Request):
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                return _status(app, store, gateway)
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)

    @app.get("/api/samples")
    def samples() -> dict:
        return {
            "optional": True,
            "title": "Optional offline sample",
            "detail": (
                "Chiller, ATS, and generator permissive interlock for parser checks with no PLC. "
                "This is not a live plant and it is not loaded until you choose it."
            ),
            "samples": [
                {"id": key, "label": item["label"], "vendor": item["vendor"], "optional": True}
                for key, item in SAMPLES.items()
            ],
        }

    @app.post("/api/model")
    async def choose_model(request: Request) -> JSONResponse:
        body, error = await _body(request)
        if error is not None:
            return error
        name = str(body.get("model") or "").strip() if isinstance(body, dict) else ""
        if name and not valid_model_name(name):
            return JSONResponse({"error": "That model name is not valid."}, status_code=400)
        app.state.model_choice = name
        app.state.config.ollama_model = name
        _persist(app)
        clear_model_cache()
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                return JSONResponse(_status(app, store, gateway))
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)

    @app.post("/api/connection")
    async def save_connection(request: Request) -> JSONResponse:
        body, error = await _body(request)
        if error is not None:
            return error
        if not isinstance(body, dict):
            return JSONResponse({"error": "Send the PLC connection as JSON."}, status_code=400)
        try:
            apply_connection(app.state.config, body)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        app.state.sessions.rebind(app.state.config)
        app.state.plc_test = {"ok": None, "detail": "Saved. Not tested yet."}
        _persist(app)
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                return JSONResponse(_status(app, store, gateway))
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)

    @app.post("/api/connection/test")
    async def probe(request: Request) -> JSONResponse:
        result = await asyncio.to_thread(test_connection, app.state.config)
        app.state.plc_test = {"ok": bool(result.get("ok")), "detail": result.get("detail") or ""}
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                payload = _status(app, store, gateway)
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)
        payload["test"] = result
        return JSONResponse(payload)

    @app.post("/api/chat")
    async def chat(request: Request):
        body, error = await _body(request)
        if error is not None:
            return error
        question = body.get("question") if isinstance(body, dict) else None
        if not isinstance(question, str) or not question.strip():
            return JSONResponse({"error": "Ask what you want inspected."}, status_code=400)
        question = question.strip()
        if len(question) > 2000:
            return JSONResponse({"error": "Keep the question under 2000 characters."}, status_code=400)
        history = _history(body.get("history") if isinstance(body, dict) else None)
        requested = str(body.get("model") or "").strip() if isinstance(body, dict) else ""
        if requested and not _MODEL_RE.fullmatch(requested):
            return JSONResponse({"error": "That model name is not valid."}, status_code=400)
        try:
            with _borrow(request) as opened:
                _store, gateway = opened
                endpoint = endpoint_from(app.state.config)
                models = await asyncio.to_thread(list_models, endpoint)
                if models is None:
                    payload = _offline(endpoint)
                    if _wants_stream(request):
                        return _stream([payload, {"type": "done"}])
                    return JSONResponse(payload)
                choice = requested or app.state.model_choice
                if choice and choice not in models:
                    missing = {
                        "type": "error",
                        "ok": False,
                        "offline": False,
                        "answer": None,
                        "model": None,
                        "message": f"{choice} is not installed in local Ollama. Pull it, or pick a model from the list. No answer was invented.",
                        "events": [],
                    }
                    if _wants_stream(request):
                        return _stream([missing, {"type": "done"}])
                    return JSONResponse(missing, status_code=400)
                model = choice or pick_model(models, "")
                if not model:
                    payload = _offline(endpoint, message="Ollama is running, but no model is installed, so nothing answered.")
                    payload["steps"] = [
                        "Pull a model: ollama pull qwen2.5-coder:7b",
                        "Or, with more memory: ollama pull qwen2.5-coder:14b",
                    ]
                    if _wants_stream(request):
                        return _stream([payload, {"type": "done"}])
                    return JSONResponse(payload)

                def work(on_event=None):
                    return run_agent(
                        gateway,
                        question,
                        endpoint=endpoint,
                        model=model,
                        history=history,
                        on_event=on_event,
                    )

                if _wants_stream(request):
                    return _stream_agent(work)
                try:
                    events = await asyncio.to_thread(work)
                except OllamaOffline:
                    return JSONResponse(_offline(endpoint))
                return JSONResponse(_chat_payload(events, model))
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)

    @app.post("/api/inspect")
    async def inspect(request: Request) -> JSONResponse:
        body, error = await _body(request)
        if error is not None:
            return error
        question = body.get("question") if isinstance(body, dict) else None
        if not isinstance(question, str) or not question.strip():
            return JSONResponse({"error": "Name the output you want traced."}, status_code=400)
        if len(question) > 2000:
            return JSONResponse({"error": "Keep the question under 2000 characters."}, status_code=400)
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                project = store.project()
                if project is None:
                    return JSONResponse(
                        {"error": "No PLC program is loaded. Import an export or choose the optional offline sample."},
                        status_code=400,
                    )
                try:
                    await asyncio.to_thread(gateway.call, "read_live_tags", {})
                except ToolError:
                    pass
                project = store.project()
                values = store.latest_map(project)
                finding = investigate(project, question.strip(), lambda name: values.get(name))
                return JSONResponse(
                    {
                        "from": "trace",
                        "model": None,
                        "note": "Rung trace from the loaded export. This is not a model answer.",
                        "narrative": finding.narrative,
                        "steps": [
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
                        ],
                        "cited": [rung.__dict__ for rung in finding.cited],
                    }
                )
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)

    @app.post("/api/import")
    async def import_program(request: Request) -> JSONResponse:
        body, error = await _body(request)
        if error is not None:
            return error
        if not isinstance(body, dict):
            return JSONResponse({"error": "Send the export as JSON."}, status_code=400)
        filename = str(body.get("filename") or "upload")[:180]
        if filename.lower().endswith(".acd"):
            return JSONResponse(
                {"error": "ACD is binary. Export L5X from Studio 5000, or run bench load file.ACD on this computer."},
                status_code=400,
            )
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            return JSONResponse({"error": "That file was empty."}, status_code=400)
        if request.state.fresh:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        try:
            project = await asyncio.to_thread(parse_program, filename, text)
        except (ValueError, ImportError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                store.replace(project, seed_fault=False)
                return JSONResponse(_state(store, gateway.driver))
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)

    @app.post("/api/sample")
    async def load_sample(request: Request) -> JSONResponse:
        body, error = await _body(request)
        if error is not None:
            return error
        sample_id = body.get("id") if isinstance(body, dict) else None
        meta = SAMPLES.get(str(sample_id))
        if meta is None:
            return JSONResponse({"error": "Unknown sample."}, status_code=400)
        if request.state.fresh:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        text = (samples_dir() / meta["file"]).read_text(encoding="utf-8")
        try:
            project = await asyncio.to_thread(parse_program, meta["file"], text)
        except (ValueError, ImportError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        project.vendor = meta["vendor"]
        project.source_label = meta["label"]
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                store.replace(project, seed_fault=True)
                payload = _state(store, gateway.driver)
                payload["optionalSample"] = True
                return JSONResponse(payload)
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)

    @app.post("/api/tools")
    async def tools(request: Request) -> JSONResponse:
        body, error = await _body(request)
        if error is not None:
            return error
        if not isinstance(body, dict):
            return JSONResponse({"error": "Send a tool name."}, status_code=400)
        name = str(body.get("name") or "")
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        try:
            with _borrow(request) as opened:
                _store, gateway = opened
                try:
                    result = await asyncio.to_thread(gateway.call, name, args)
                except ToolError as exc:
                    return JSONResponse({"error": str(exc)}, status_code=400)
                return JSONResponse({"result": result})
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": "The agent is busy. Try again in a minute."}, status_code=503)

    return app


def _borrow(request: Request):
    if request.state.fresh:
        raise NeedsCookie()
    return request.app.state.sessions.borrow(request.state.sid)


def _persist(app: FastAPI) -> None:
    path = app.state.config_path
    if path is not None:
        save_config(Path(path), app.state.config)


def _poll(sessions: SessionBook, stop: threading.Event) -> None:
    while not stop.is_set():
        for sid in sessions.active_ids():
            try:
                with sessions.borrow(sid, create=False, touch=False) as opened:
                    if opened is None:
                        continue
                    _store, gateway = opened
                    if not getattr(gateway.driver, "configured", False):
                        continue
                    gateway.call("read_live_tags", {})
            except Exception:
                pass
        stop.wait(2)


def _status(app: FastAPI, store: Store, gateway: ToolGateway) -> dict:
    config = app.state.config
    endpoint = endpoint_from(config)
    models = list_models(endpoint)
    choice = app.state.model_choice or config.ollama_model
    selected = None
    if models:
        selected = choice if choice and choice in models else pick_model(models, choice)
    plc = connection_view(config)
    plc["driver"] = gateway.driver.name
    plc["lastTest"] = app.state.plc_test
    project = store.project()
    program = None
    if project is not None:
        routines = {(rung.program, rung.routine) for rung in project.rungs}
        program = {
            "loaded": True,
            "name": project.name,
            "controller": project.controller,
            "vendor": project.vendor,
            "sourceLabel": project.source_label,
            "optional": project.source_label.lower().startswith("optional sample"),
            "tagCount": len(project.tags),
            "rungCount": len(project.rungs),
            "routineCount": len(routines),
        }
    return {
        "ollama": {
            "ok": models is not None,
            "endpoint": endpoint,
            "models": models or [],
            "model": selected,
            "choice": choice,
            "message": None if models is not None else _OFFLINE_MESSAGE,
            "steps": [] if models is not None else list(_OFFLINE_STEPS),
        },
        "plc": plc,
        "program": program,
        "historian": {
            "samples": store.sample_count(),
            "retentionDays": store.retention_days,
        },
    }


def _state(store: Store, driver) -> dict:
    configured = bool(getattr(driver, "configured", False))
    project = store.project()
    base = {
        "driver": driver.name,
        "connected": configured,
        "historian": {"samples": store.sample_count(), "retentionDays": store.retention_days},
    }
    if project is None:
        return {**base, "project": None}
    values = store.latest_map(project)
    return {
        **base,
        "project": {
            "name": project.name,
            "controller": project.controller,
            "vendor": project.vendor,
            "sourceLabel": project.source_label,
            "optional": project.source_label.lower().startswith("optional sample"),
            "tags": [
                {
                    "name": tag.name,
                    "description": tag.description,
                    "dataType": tag.data_type,
                    "value": values.get(tag.name),
                }
                for tag in project.tags
            ],
            "rungs": [
                {
                    "program": rung.program,
                    "routine": rung.routine,
                    "number": rung.number,
                    "comment": rung.comment,
                    "text": rung.text,
                    "language": rung.language,
                }
                for rung in project.rungs
            ],
            "samples": store.series(),
        },
    }


def _offline(endpoint: str, message: str | None = None) -> dict:
    return {
        "type": "offline",
        "ok": False,
        "offline": True,
        "answer": None,
        "model": None,
        "endpoint": endpoint,
        "message": message or _OFFLINE_MESSAGE,
        "steps": list(_OFFLINE_STEPS),
        "events": [],
    }


def _chat_payload(events: list[dict], model: str) -> dict:
    answer = ""
    for event in events:
        if event.get("type") == "answer":
            answer = str(event.get("text") or "")
    error = next((event for event in events if event.get("type") == "error"), None)
    return {
        "ok": error is None,
        "offline": False,
        "model": model,
        "answer": answer or None,
        "message": None if error is None else error.get("message"),
        "events": events,
    }


def _history(raw: object) -> list[dict]:
    if not isinstance(raw, list):
        return []
    cleaned = []
    for item in raw[-8:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content.strip():
            cleaned.append({"role": role, "content": content.strip()[:2000]})
    return cleaned


def _wants_stream(request: Request) -> bool:
    return "text/event-stream" in request.headers.get("accept", "")


def _stream(events: list[dict]) -> StreamingResponse:
    async def chunks():
        for event in events:
            yield _sse(event)

    return StreamingResponse(chunks(), media_type="text/event-stream")


def _stream_agent(work) -> StreamingResponse:
    async def chunks():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()

        def on_event(event: dict) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, event)

        async def runner() -> None:
            try:
                await asyncio.to_thread(work, on_event)
            except OllamaOffline as exc:
                await queue.put({"type": "offline", "ok": False, "offline": True, "answer": None, "message": str(exc), "steps": list(_OFFLINE_STEPS)})
            except Exception as exc:
                await queue.put({"type": "error", "message": str(exc)})
            finally:
                await queue.put(None)

        task = asyncio.create_task(runner())
        while True:
            event = await queue.get()
            if event is None:
                yield _sse({"type": "done"})
                break
            yield _sse(event)
        await task

    return StreamingResponse(chunks(), media_type="text/event-stream")


def _sse(event: dict) -> str:
    kind = str(event.get("type") or "message")
    return f"event: {kind}\ndata: {json.dumps(event)}\n\n"


async def _body(request: Request) -> tuple[object, JSONResponse | None]:
    length = request.headers.get("content-length")
    if length is not None:
        try:
            declared = int(length)
        except ValueError:
            return {}, JSONResponse({"error": "Bad request."}, status_code=400)
        if declared > _MAX_BODY:
            return {}, JSONResponse({"error": "That upload is too large."}, status_code=413)
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > _MAX_BODY:
            return {}, JSONResponse({"error": "That upload is too large."}, status_code=413)
        chunks.append(chunk)
    if not chunks:
        return {}, None
    try:
        return json.loads(b"".join(chunks)), None
    except json.JSONDecodeError:
        return {}, None
