from __future__ import annotations

import socket
from pathlib import Path

from fastapi.testclient import TestClient

from bench.app import create_app
from bench.config import Config, load_config, save_config

HEADERS = {"sec-fetch-site": "none"}
ROOT = Path(__file__).resolve().parents[1]


def test_deterministic_trace_uses_real_program_evidence(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    app = create_app(Config(), db_path=tmp_path / "sessions", poll=False)
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        loaded = client.post("/api/sample", json={"id": "rockwell"}, headers=HEADERS)
        assert loaded.status_code == 200
        answer = client.post(
            "/api/diagnose",
            json={"kind": "trace", "question": "Chiller won't start."},
            headers=HEADERS,
        )
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["ok"] is True
        assert body["engine"] == "deterministic"
        assert body["model"] is None
        assert "not a model" in body["note"]
        assert "Gen_Reset_PB" in body["narrative"]
        names = [event["tool"] for event in body["evidence"]]
        assert "read_live_tags" in names
        assert "query_tag_history" in names
        assert "find_tag_references" in names
        assert all(event["ok"] for event in body["evidence"])
        history = next(event for event in body["evidence"] if event["tool"] == "query_tag_history")
        assert history["result"]["sql"].startswith("SELECT ts, tag, value FROM samples")
        assert history["result"]["rows"]
        live = next(event for event in body["evidence"] if event["tool"] == "read_live_tags")
        assert live["result"]["live"] is False
        assert live["result"]["values"]["Gen_Run_Latch"] == 1
        for kind, question in (
            ("alarms", ""),
            ("compare", ""),
            ("summary", ""),
            ("search", "Gen_Run_Latch"),
        ):
            report = client.post(
                "/api/diagnose",
                json={"kind": kind, "question": question},
                headers=HEADERS,
            )
            assert report.status_code == 200, report.text
            payload = report.json()
            assert payload["engine"] == "deterministic"
            assert payload["model"] is None
            assert payload["ok"] is True
        alarms = client.post("/api/diagnose", json={"kind": "alarms"}, headers=HEADERS).json()
        assert "Chiller_Permissive" in alarms["narrative"]
        assert "Gen_Run_Latch" in alarms["narrative"]
        summary = client.post("/api/diagnose", json={"kind": "summary"}, headers=HEADERS).json()
        assert "ChillerPermissive" in summary["narrative"]
        assert "Nothing was written" in summary["narrative"]
        status = client.get("/api/status").json()
        assert "ollama" not in status
        assert status["runtime"]["network"] == "none"
        assert status["runtime"]["writes"] == "refused"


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


def test_config_file_round_trip_keeps_tags_and_drops_legacy_ollama(tmp_path: Path):
    path = tmp_path / "bench.toml"
    path.write_text(
        "\n".join(
            [
                'driver = "s7"',
                "retention_days = 90",
                "",
                "[ollama]",
                'url = "http://127.0.0.1:11434"',
                'model = "qwen2.5-coder:7b"',
                "",
                "[s7]",
                'host = "192.168.1.21"',
                "rack = 0",
                "slot = 1",
                "",
                "[s7.tags]",
                '"Gen_Run_Latch" = "DB10.DBX0.0"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_config(path)
    assert loaded.driver == "s7"
    assert not hasattr(loaded, "ollama_model")
    assert loaded.s7_tags["Gen_Run_Latch"] == "DB10.DBX0.0"
    save_config(path, loaded)
    text = path.read_text(encoding="utf-8")
    assert "[ollama]" not in text
    assert "qwen" not in text
    assert loaded.s7_host == "192.168.1.21"


def test_install_scripts_stay_standalone_and_keep_offline_wheels():
    for name in ("install_linux.sh", "install_mac.sh", "install_win.ps1"):
        text = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        lowered = text.lower()
        assert "ollama" not in lowered
        assert "qwen" not in lowered
        assert "wheels" in text
        assert "plc-bench" in text
        assert "Bird Dog is installed" in text
        assert "standalone" in lowered or "offline" in lowered
    bundle = (ROOT / "scripts" / "build_offline_bundle.sh").read_text(encoding="utf-8")
    assert "plc-bench-offline" in bundle
    assert "ollama" not in bundle.lower()
    assert "--no-index" not in bundle or "wheels" in bundle
    windows = (ROOT / "scripts" / "build_offline_bundle.ps1").read_text(encoding="utf-8")
    assert "plc-bench-offline.zip" in windows
    assert "ollama" not in windows.lower()
    page = (ROOT / "bench" / "web" / "index.html").read_text(encoding="utf-8")
    assert "carbon-fiber" in page
    assert "Bird Dog" in page
    assert "BIRD DOG" in page
    assert "READ-ONLY LOCKED" in page
    assert "Firmware" in page
    assert "ollama" not in page.lower()
    assert "http://" not in page
    assert "https://" not in page
    app_source = (ROOT / "bench" / "app.py").read_text(encoding="utf-8")
    assert "ollama" not in app_source.lower()
    assert not (ROOT / "bench" / "ollama.py").exists()
    assert not (ROOT / "bench" / "agent.py").exists()
