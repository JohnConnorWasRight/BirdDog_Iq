from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import threading
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from bench.config import Config, save_config
from bench.connect import apply_connection, connection_view, test_connection
from bench.diagnostics import DiagnosticError, run_diagnostics
from bench.firmware import FirmwareError, FirmwareLedger, offline_command, runtime_info
from bench.logic import investigate
from bench.parsers import parse_program
from bench.scenario import SAMPLES, samples_dir
from bench.sessions import SessionBook, SessionFull
from bench.store import Store
from bench.tools import ToolError, ToolGateway

_MAX_BODY = 1_600_000
_MAX_UPLOAD = 32_000_000
_COOKIE_ERROR = "Reload the page so this browser keeps its own program."
_BUSY = "Bird Dog is busy. Try again in a minute."
_PAGE = Path(__file__).resolve().parent / "web" / "index.html"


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


def create_app(
    config: Config | None = None,
    db_path: Path | None = None,
    poll: bool = False,
    config_path: Path | None = None,
    narrate_findings: bool = True,
    upgrades_dir: Path | None = None,
) -> FastAPI:
    del narrate_findings
    config = config or Config()
    session_root = db_path or Path("data/sessions")
    sessions = SessionBook(session_root, config)
    ledger = FirmwareLedger(upgrades_dir or (Path(session_root).parent / "upgrades"))
    visitors = _VisitorLimit()
    stop = threading.Event()
    started = time.time()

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
            ledger.close()

    app = FastAPI(title="Bird Dog", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.sessions = sessions
    app.state.config = config
    app.state.config_path = config_path
    app.state.stop = stop
    app.state.firmware = ledger
    app.state.started = started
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
            return JSONResponse({"error": _BUSY}, status_code=503)

    @app.get("/api/status")
    def status(request: Request):
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                return _status(app, store, gateway)
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": _BUSY}, status_code=503)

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

    @app.get("/api/firmware")
    def firmware_state() -> dict:
        return {
            "runtime": runtime_info(app.state.started),
            "current": ledger.current(),
            "history": ledger.history(),
        }

    @app.get("/api/firmware/manifest")
    def firmware_manifest() -> Response:
        info = runtime_info(app.state.started)
        payload = {
            "product": "bird-dog",
            "kind": "update-manifest",
            "version": info["version"],
            "build": info["build"],
            "network": "none",
            "writes": "refused",
            "drivers": info["drivers"],
        }
        return Response(
            json.dumps(payload, indent=2),
            media_type="application/json",
            headers={"content-disposition": 'attachment; filename="birddog-manifest.json"'},
        )

    @app.get("/api/firmware/export")
    def firmware_export(request: Request):
        try:
            with _borrow(request) as opened:
                store, gateway = opened
                try:
                    report = run_diagnostics(gateway, "summary")
                    summary = report["narrative"]
                except DiagnosticError as exc:
                    summary = str(exc)
                blob = ledger.export_zip(runtime_info(app.state.started), _status(app, store, gateway), summary)
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": _BUSY}, status_code=503)
        return Response(
            blob,
            media_type="application/zip",
            headers={"content-disposition": 'attachment; filename="birddog-diagnostics.zip"'},
        )

    @app.post("/api/firmware/upload")
    async def firmware_upload(request: Request):
        if request.state.fresh:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        filename = request.headers.get("x-filename") or ""
        expected = (request.headers.get("x-checksum") or "").strip().lower()
        if expected and (len(expected) != 64 or any(char not in "0123456789abcdef" for char in expected)):
            return JSONResponse({"error": "Enter a SHA-256 checksum as 64 hex characters."}, status_code=400)
        blob, error = await _raw(request, _MAX_UPLOAD)
        if error is not None:
            return error
        try:
            package = ledger.stage(filename, blob, expected)
        except FirmwareError as exc:
            return JSONResponse(
                {"error": str(exc), "sha256": hashlib.sha256(blob).hexdigest() if blob else "", "history": ledger.history()},
                status_code=400,
            )
        return JSONResponse(
            {
                "ok": True,
                "effect": "ledger",
                "plcWrite": False,
                "network": False,
                "package": package,
                "sha256": package["sha256"],
                "steps": [
                    "SHA-256 " + package["sha256"],
                    package["detail"],
                    "Staged in the local upgrades directory.",
                    "Nothing was written to a controller and nothing was downloaded.",
                ],
                "history": ledger.history(),
            }
        )

    @app.post("/api/firmware/apply")
    async def firmware_apply(request: Request):
        body, error = await _body(request)
        if error is not None:
            return error
        package_id = str(body.get("id") or "").strip() if isinstance(body, dict) else ""
        if not package_id:
            return JSONResponse({"error": "Name the staged package to apply."}, status_code=400)
        if request.state.fresh:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        try:
            package = ledger.apply(package_id)
        except FirmwareError as exc:
            return JSONResponse({"error": str(exc), "history": ledger.history()}, status_code=400)
        command = offline_command(package)
        steps = [
            "Checksum of the staged file matches the ledger.",
            "The package is marked applied in the local upgrade ledger.",
            "No controller was written.",
            "No network was used.",
            "Rollback restores the previous ledger entry.",
        ]
        if command:
            steps.append(
                "To install this wheel on the box, run the offline command, then restart Bird Dog. "
                "Bird Dog does not run it for you."
            )
        else:
            steps.append("The archive stays staged on disk. Bird Dog does not execute it.")
        return JSONResponse(
            {
                "ok": True,
                "effect": "ledger",
                "plcWrite": False,
                "network": False,
                "package": package,
                "command": command,
                "steps": steps,
                "current": ledger.current(),
                "history": ledger.history(),
            }
        )

    @app.post("/api/firmware/rollback")
    async def firmware_rollback(request: Request):
        _body_unused, error = await _body(request)
        if error is not None:
            return error
        if request.state.fresh:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        try:
            package = ledger.rollback()
        except FirmwareError as exc:
            return JSONResponse({"error": str(exc), "history": ledger.history()}, status_code=400)
        return JSONResponse(
            {
                "ok": True,
                "effect": "ledger",
                "plcWrite": False,
                "network": False,
                "package": package,
                "steps": [
                    "The applied ledger entry was marked rolled back.",
                    "The previous package is current again when one was recorded.",
                    "No controller was written and no network was used.",
                ],
                "current": ledger.current(),
                "history": ledger.history(),
            }
        )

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
            return JSONResponse({"error": _BUSY}, status_code=503)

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
            return JSONResponse({"error": _BUSY}, status_code=503)
        payload["test"] = result
        return JSONResponse(payload)

    @app.post("/api/diagnose")
    async def diagnose(request: Request):
        body, error = await _body(request)
        if error is not None:
            return error
        if not isinstance(body, dict):
            return JSONResponse({"error": "Send the diagnostic as JSON."}, status_code=400)
        kind = str(body.get("kind") or "trace")
        question = body.get("question") if isinstance(body.get("question"), str) else ""
        tag = body.get("tag") if isinstance(body.get("tag"), str) else ""
        if len(question) > 2000:
            return JSONResponse({"error": "Keep the question under 2000 characters."}, status_code=400)
        try:
            with _borrow(request) as opened:
                _store, gateway = opened
                report = await asyncio.to_thread(run_diagnostics, gateway, kind, question, tag)
                return JSONResponse(report)
        except DiagnosticError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except NeedsCookie:
            return JSONResponse({"error": _COOKIE_ERROR}, status_code=409)
        except SessionFull:
            return JSONResponse({"error": _BUSY}, status_code=503)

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
            return JSONResponse({"error": _BUSY}, status_code=503)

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
            return JSONResponse({"error": _BUSY}, status_code=503)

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
            return JSONResponse({"error": _BUSY}, status_code=503)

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
            return JSONResponse({"error": _BUSY}, status_code=503)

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
    plc = connection_view(app.state.config)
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
    runtime = runtime_info(app.state.started)
    return {
        "runtime": runtime,
        "plc": plc,
        "program": program,
        "historian": {
            "samples": store.sample_count(),
            "retentionDays": store.retention_days,
        },
        "firmware": {
            "version": runtime["version"],
            "build": runtime["build"],
            "current": app.state.firmware.current(),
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


async def _raw(request: Request, limit: int) -> tuple[bytes, JSONResponse | None]:
    length = request.headers.get("content-length")
    if length is not None:
        try:
            declared = int(length)
        except ValueError:
            return b"", JSONResponse({"error": "Bad request."}, status_code=400)
        if declared > limit:
            return b"", JSONResponse({"error": "That upload is too large."}, status_code=413)
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return b"", JSONResponse({"error": "That upload is too large."}, status_code=413)
        chunks.append(chunk)
    return b"".join(chunks), None


async def _body(request: Request) -> tuple[object, JSONResponse | None]:
    raw, error = await _raw(request, _MAX_BODY)
    if error is not None:
        return {}, error
    if not raw:
        return {}, None
    try:
        return json.loads(raw), None
    except json.JSONDecodeError:
        return {}, None
