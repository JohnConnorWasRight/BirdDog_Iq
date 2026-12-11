from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from bench.app import create_app
from bench.config import Config, load_config, save_config

HEADERS = {"sec-fetch-site": "none"}
ROOT = Path(__file__).resolve().parents[1]


class _OllamaHandler(BaseHTTPRequestHandler):
    seen: list[dict] = []

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path.startswith("/api/tags"):
            self._send({"models": [{"name": "qwen2.5-coder:7b"}, {"name": "qwen2.5-coder:14b"}]})
            return
        self.send_error(404)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode())
        _OllamaHandler.seen.append(payload)
        names = [tool["function"]["name"] for tool in payload.get("tools") or []]
        assert "search_plc_code" in names
        assert "read_live_tags" in names
        assert "query_tag_history" in names
        assert "write_tag" not in names
        done = [item for item in payload.get("messages") or [] if item.get("role") == "tool"]
        sequence = [
            ("list_programs_and_routines", {}),
            ("search_plc_code", {"query": "Gen_Run_Latch"}),
            ("read_routine", {"routine": "Main"}),
            ("find_tag_references", {"tag": "Gen_Reset_PB"}),
            ("list_live_tags", {}),
            ("read_live_tags", {"tags": ["Gen_Run_Latch", "Chiller_Run_Cmd"]}),
            ("query_tag_history", {"tag": "Gen_Run_Latch", "minutes": 60}),
        ]
        if len(done) < len(sequence):
            name, args = sequence[len(done)]
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": name, "arguments": args}}],
            }
        else:
            message = {
                "role": "assistant",
                "content": (
                    "Chiller_Run_Cmd is off because Gen_Run_Latch is sealed. "
                    "The unlatch in Main needs Gen_Reset_PB."
                ),
            }
        self._send({"model": payload.get("model"), "message": message, "done": True})

    def _send(self, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _serve() -> tuple[ThreadingHTTPServer, int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OllamaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def test_ollama_tool_loop_uses_real_program_evidence(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    _OllamaHandler.seen = []
    server, port = _serve()
    try:
        app = create_app(
            Config(ollama_url=f"http://127.0.0.1:{port}"),
            db_path=tmp_path / "sessions",
            poll=False,
        )
        with TestClient(app) as client:
            assert client.get("/").status_code == 200
            loaded = client.post("/api/sample", json={"id": "rockwell"}, headers=HEADERS)
            assert loaded.status_code == 200
            answer = client.post(
                "/api/chat",
                json={"question": "Why is the chiller run command off?", "model": "qwen2.5-coder:7b"},
                headers=HEADERS,
            )
            assert answer.status_code == 200, answer.text
            body = answer.json()
            assert body["ok"] is True
            assert body["offline"] is False
            assert body["model"] == "qwen2.5-coder:7b"
            assert "Gen_Reset_PB" in body["answer"]
            names = [event["name"] for event in body["events"] if event["type"] == "tool_call"]
            assert names == [
                "list_programs_and_routines",
                "search_plc_code",
                "read_routine",
                "find_tag_references",
                "list_live_tags",
                "read_live_tags",
                "query_tag_history",
            ]
            results = [event for event in body["events"] if event["type"] == "tool_result"]
            assert all(event["ok"] for event in results)
            assert any("Gen_Run_Latch" in json.dumps(event["result"]) for event in results)
            history = next(event for event in results if event["name"] == "query_tag_history")
            assert history["result"]["sql"].startswith("SELECT ts, tag, value FROM samples")
            assert history["result"]["rows"]
            live = next(event for event in results if event["name"] == "read_live_tags")
            assert live["result"]["live"] is False
            assert live["result"]["values"]["Gen_Run_Latch"] == 1
            assert _OllamaHandler.seen
            streamed = client.post(
                "/api/chat",
                json={"question": "Show the generator latch evidence.", "model": "qwen2.5-coder:7b"},
                headers={**HEADERS, "accept": "text/event-stream"},
            )
            assert streamed.status_code == 200
            text = streamed.text
            assert "event: tool_call" in text
            assert "event: tool_result" in text
            assert "event: answer" in text
            assert "Gen_Reset_PB" in text
    finally:
        server.shutdown()
        server.server_close()


def test_chat_does_not_invent_an_answer_when_ollama_is_down(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    app = create_app(
        Config(ollama_url="http://127.0.0.1:9"),
        db_path=tmp_path / "sessions",
        poll=False,
    )
    with TestClient(app) as client:
        client.get("/")
        missing = client.post("/api/chat", json={"question": "Status of the UPS?"}, headers=HEADERS)
        assert missing.status_code == 200
        body = missing.json()
        assert body["offline"] is True
        assert body["answer"] is None
        assert "Ollama" in body["message"]
        assert any("ollama pull" in step for step in body["steps"])


def test_connection_form_saves_and_probes_without_writing(tmp_path: Path):
    config_path = tmp_path / "bench.toml"
    app = create_app(Config(), db_path=tmp_path / "sessions", poll=False, config_path=config_path)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        with TestClient(app) as client:
            client.get("/")
            rejected = client.post(
                "/api/connection",
                json={"protocol": "logix", "host": "bad host"},
                headers=HEADERS,
            )
            assert rejected.status_code == 400
            refused = client.post(
                "/api/connection",
                json={"protocol": "write", "host": "127.0.0.1"},
                headers=HEADERS,
            )
            assert refused.status_code == 400
            saved = client.post(
                "/api/connection",
                json={
                    "protocol": "modbus",
                    "host": "127.0.0.1",
                    "port": port,
                    "unit": 1,
                    "tag_map": "Chiller_Run_Cmd = coil:0",
                },
                headers=HEADERS,
            )
            assert saved.status_code == 200, saved.text
            plc = saved.json()["plc"]
            assert plc["protocol"] == "modbus"
            assert plc["configured"] is True
            assert plc["name"] == "Modbus TCP"
            text = config_path.read_text(encoding="utf-8")
            assert 'driver = "modbus"' in text
            assert "Chiller_Run_Cmd" in text
            closed = client.post("/api/connection/test", headers=HEADERS)
            assert closed.status_code == 200
            assert closed.json()["test"]["ok"] is True
            assert "Nothing was written" in closed.json()["test"]["detail"]
            status = client.get("/api/status")
            assert status.json()["plc"]["host"] == "127.0.0.1"
            assert status.json()["program"] is None
            assert status.json()["historian"]["samples"] == 0
    finally:
        listener.close()


def test_config_file_round_trip_keeps_ollama_and_tags(tmp_path: Path):
    path = tmp_path / "bench.toml"
    save_config(
        path,
        Config(
            driver="s7",
            ollama_model="qwen2.5-coder:7b",
            s7_host="192.168.1.21",
            s7_tags={"Gen_Run_Latch": "DB10.DBX0.0"},
        ),
    )
    loaded = load_config(path)
    assert loaded.driver == "s7"
    assert loaded.ollama_model == "qwen2.5-coder:7b"
    assert loaded.s7_tags["Gen_Run_Latch"] == "DB10.DBX0.0"


def test_install_scripts_offer_ollama_and_keep_offline_wheels():
    for name in ("install_linux.sh", "install_mac.sh", "install_win.ps1"):
        text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        assert "ollama" in text.lower()
        assert "qwen2.5-coder:7b" in text
        assert "qwen2.5-coder:14b" in text
        assert "wheels" in text
        assert "plc-bench" in text
        assert "Bird Dog is installed" in text
    bundle = (ROOT / "scripts" / "build_offline_bundle.sh").read_text(encoding="utf-8")
    assert "plc-bench-offline" in bundle
    assert "--no-index" not in bundle or "wheels" in bundle
    windows = (ROOT / "scripts" / "build_offline_bundle.ps1").read_text(encoding="utf-8")
    assert "plc-bench-offline.zip" in windows
    page = (ROOT / "bench" / "web" / "index.html").read_text(encoding="utf-8")
    assert "carbon-fiber" in page
    assert "Bird Dog" in page
    assert "BIRD DOG" in page
