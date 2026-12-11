from __future__ import annotations

import struct
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bench.app import create_app
from bench.config import Config, load_config
from bench.drivers import LogixDriver, ModbusDriver, PlcTagDriver, S7Driver
from bench.logic import _unwrap, investigate, parse_neutral, parse_structured_text
from bench.models import Coil, Expr, Project, Rung, Tag
from bench.parsers import parse_acd, parse_program
from bench.scenario import SAMPLES, samples_dir
from bench.store import Store
from bench.tools import ToolError, ToolGateway

HEADERS = {"sec-fetch-site": "none"}
ROOT = Path(__file__).resolve().parents[1]


def _get(project: Project):
    values = {tag.name: tag.value for tag in project.tags}

    def get(name: str):
        return values.get(name)

    return get


def test_parallel_branch_names_the_open_contact():
    logic, coils = parse_neutral("XIC(Start)[XIC(Auto),XIC(Manual)]OTE(Run);")
    assert coils[0].tag == "Run"
    assert logic.op == "and"
    project = Project(
        "Line",
        "Line",
        "rockwell",
        "test",
        [
            Tag("Start", "", "BOOL", 1),
            Tag("Auto", "", "BOOL", 0),
            Tag("Manual", "", "BOOL", 0),
            Tag("Run", "Run command", "BOOL", 0),
        ],
        [Rung("Line", "Main", 0, "", "XIC(Start)[XIC(Auto),XIC(Manual)]OTE(Run);", "ladder", logic, coils)],
    )
    finding = investigate(project, "Why is Run off?", _get(project))
    assert "Auto" in finding.narrative
    assert finding.steps[0].failed[0].tag == "Auto"


def test_rejects_document_type():
    with pytest.raises(ValueError, match="document type"):
        parse_program("bad.L5X", "<!DOCTYPE foo [<!ENTITY xxe SYSTEM \"file:///etc/passwd\">]><RSLogix5000Content/>")


def test_each_vendor_sample_finds_the_charge_latch():
    for sample_id, meta in SAMPLES.items():
        text = (samples_dir() / meta["file"]).read_text(encoding="utf-8")
        project = parse_program(meta["file"], text)
        assert project.rungs, sample_id
        names = {tag.name for tag in project.tags}
        assert "Gen_Run_Latch" in names, sample_id
        assert "Chiller_Run_Cmd" in names, sample_id
        for tag in project.tags:
            if tag.name in {
                "EPO_OK",
                "CRAH_Airflow_OK",
                "ATS_On_Utility",
                "Gen_Run_Latch",
                "Chilled_Water_Flow_OK",
                "Chiller_Start_Cmd",
            }:
                tag.value = 1
        finding = investigate(project, "Chiller won't start.", _get(project))
        assert "Gen_Run_Latch" in finding.narrative, sample_id
        assert "Gen_Reset_PB" in finding.narrative, sample_id


def test_rockwell_l5x_keeps_rung_zero():
    text = (samples_dir() / "chiller_permissive.L5X").read_text(encoding="utf-8")
    project = parse_program("chiller_permissive.L5X", text)
    assert project.vendor == "rockwell"
    assert len(project.rungs) == 7
    assert project.rungs[0].number == 0
    assert project.rungs[0].coils[0].tag == "Chiller_Permissive"


def test_acd_without_package_explains_the_install():
    with pytest.raises(ImportError, match="acd-tools"):
        parse_acd(Path("missing.ACD"))


def test_historian_deadband_and_retention(tmp_path: Path):
    store = Store(tmp_path / "bench.db", retention_days=90, deadband=0.1)
    assert store.record("Gas_Pressure_OK", 1.0) is False or store.record("Gas_Pressure_OK", 1.05) is False
    assert store.record("Analog", 10) is True
    assert store.record("Analog", 10.05) is False
    assert store.record("Analog", 10.5) is True
    store._db.execute("INSERT INTO samples (ts, tag, value) VALUES (1, 'Ancient', 1)")
    store.record("Analog", 12)
    left = store._db.execute("SELECT COUNT(*) AS n FROM samples WHERE tag = 'Ancient'").fetchone()["n"]
    assert left == 0
    store.close()


def test_rate_limit_and_audit(tmp_path: Path):
    store = Store(tmp_path / "bench.db")
    text = (samples_dir() / "chiller_permissive.L5X").read_text(encoding="utf-8")
    store.replace(parse_program("chiller_permissive.L5X", text), seed_fault=False)
    gateway = ToolGateway(store, type("D", (), {"name": "No PLC connected", "read": lambda self, tags: {tag: 1 for tag in tags}})(), limit=2)
    assert gateway.call("find_tag_references", {"tag": "Gen_Run_Latch"})
    assert gateway.call("search_plc_code", {"query": "latch"})
    assert gateway.call("search_plc_code", {"query": "latch"})
    with pytest.raises(ToolError, match="Rate limit"):
        gateway.call("search_plc_code", {"query": "latch"})
    with pytest.raises(ToolError, match="not available"):
        gateway.call("write_tag", {"tag": "Gen_Run_Latch"})
    tools = [row["tool"] for row in store.recent_audit()]
    assert "write_tag" in tools
    assert "search_plc_code" in tools
    assert store.project() is not None
    fresh = Store(tmp_path / "empty.db")
    assert fresh.project() is None
    fresh.close()
    store.close()


def test_drivers_only_read():
    forbidden = ("db_write", ".Write(", "write_value", "write_register", "write_coil", "force(")
    source = (ROOT / "bench" / "drivers" / "__init__.py").read_text(encoding="utf-8")
    for word in forbidden:
        assert word not in source


def test_logix_s7_and_modbus_reads_use_injected_clients():
    class Logix:
        def Read(self, tag):
            return type("R", (), {"Tag": tag, "Value": 1, "Status": "Success"})()

        def Close(self):
            return None

    assert LogixDriver("10.0.0.1", factory=lambda: Logix()).read(["Start_PB"]) == {"Start_PB": 1.0}

    class S7:
        def connect(self, host, rack, slot):
            return None

        def db_read(self, db, start, size):
            if size == 1:
                return bytes([0b0000_0100])
            if size == 2:
                return struct.pack(">h", 7)
            return struct.pack(">f", 1.5)

        def disconnect(self):
            return None

    s7 = S7Driver("10.0.0.2", addresses={"Charge_Latch": "DB10.DBX0.2", "Count": "DB10.DBW4", "Temp": "DB10.DBD8"}, factory=lambda: S7())
    assert s7.read(["Charge_Latch", "Count", "Temp"]) == {"Charge_Latch": 1.0, "Count": 7.0, "Temp": pytest.approx(1.5)}

    class Modbus:
        def connect(self):
            return True

        def read_coils(self, address, count=1, device_id=1):
            return type("R", (), {"bits": [False], "isError": lambda self: False})()

        def read_holding_registers(self, address, count=1, device_id=1):
            return type("R", (), {"registers": [42], "isError": lambda self: False})()

        def close(self):
            return None

    modbus = ModbusDriver("10.0.0.3", addresses={"Run": "coil:0", "Speed": "holding:4"}, factory=lambda: Modbus())
    assert modbus.read(["Run", "Speed"]) == {"Run": 0.0, "Speed": 42.0}

    class TagHandle:
        def read(self):
            return 0

        def get_bit(self, offset):
            return 1

    opened = []
    plc = PlcTagDriver("10.0.0.4", opener=lambda path: opened.append(path) or TagHandle())
    assert plc.read(["Main_Gas_Valve"]) == {"Main_Gas_Valve": 1.0}
    assert plc.read(["x&gateway=attacker-host"]) == {"x&gateway=attacker-host": None}
    assert "10.0.0.4" in opened[0]
    assert "Main_Gas_Valve" in opened[0]
    assert all("attacker" not in path for path in opened)


def test_config_round_trip(tmp_path: Path):
    path = tmp_path / "bench.toml"
    path.write_text(
        """
driver = "s7"
retention_days = 14
[s7]
host = "192.168.0.10"
slot = 1
[s7.tags]
Charge_Latch = "DB10.DBX0.0"
[opcua]
endpoint = "opc.tcp://192.168.0.10:4840"
[opcua.nodes]
Main_Gas_Valve = "ns=3;s=Main_Gas_Valve"
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.driver == "s7"
    assert config.s7_tags["Charge_Latch"] == "DB10.DBX0.0"
    assert config.opcua_nodes["Main_Gas_Valve"].startswith("ns=3")
    assert isinstance(config, Config)


def test_full_book_keeps_other_browsers(tmp_path: Path):
    from bench.sessions import SessionBook, SessionFull

    book = SessionBook(tmp_path / "sessions", Config(), max_sessions=2)
    first, second, third = "11" * 16, "22" * 16, "33" * 16
    with book.borrow(first) as opened:
        assert opened is not None
        assert opened[0].project() is None
    with book.borrow(second):
        pass
    with pytest.raises(SessionFull):
        with book.borrow(third):
            pass
    assert first in book.active_ids()
    assert second in book.active_ids()
    with book.borrow(first) as opened:
        assert opened[0].project() is None
    book.close()


def test_comment_heavy_and_nested_text_stays_fast():
    import time

    commented = "// hold\n(* hold *)\n" * 20000 + "IF a THEN x := TRUE; ELSE x := FALSE; END_IF"
    nested = "IF a THEN " * 2000 + "x := TRUE; ELSE x := FALSE; " + "END_IF " * 2000
    started = time.perf_counter()
    commented_rungs = parse_structured_text(commented, "P", "R")
    nested_rungs = parse_structured_text(nested, "P", "R")
    assert time.perf_counter() - started < 1.5
    assert commented_rungs[0].coils[0].kind == "ote"
    assert nested_rungs[-1].coils[0].tag == "x"


def test_unclosed_structured_text_stays_fast():
    import time

    text = "IF a THEN x := TRUE; " * 8000
    started = time.perf_counter()
    assert parse_structured_text(text, "P", "R") == []
    assert time.perf_counter() - started < 1.5


def test_oversized_logic_is_refused_quickly():
    import time

    from bench.parsers import parse_program

    started = time.perf_counter()
    wrapped = "(" * 200_000 + "A" + ")" * 200_000
    assert _unwrap(wrapped) == "A"
    huge = "IF " + ("A AND " * 4000) + "A THEN x := TRUE; END_IF"
    with pytest.raises(ValueError, match="longer than Bench"):
        parse_structured_text(huge, "P", "R")
    coils = " ".join(f"T{i} := TRUE;" for i in range(80))
    with pytest.raises(ValueError, match="more coils"):
        parse_structured_text(f"IF A THEN {coils} END_IF", "P", "R")
    unclosed = "VAR " * 50_000 + "\nPROGRAM Furnace\nIF A THEN x := TRUE; END_IF\n"
    project = parse_program("furnace.exp", unclosed)
    assert time.perf_counter() - started < 1.5
    assert project.rungs[0].coils[0].tag == "x"


def test_neutral_junk_stays_fast():
    import time

    text = ")" * 150_000 + "XIC(Start)OTE(Run);"
    started = time.perf_counter()
    _logic, coils = parse_neutral(text)
    assert time.perf_counter() - started < 1.5
    assert coils[0].tag == "Run"


def test_api_loads_optional_sample_and_keeps_sessions(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_URL", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    app = create_app(
        Config(),
        db_path=tmp_path / "sessions",
        poll=False,
    )
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "Bird Dog" in page.text
        assert "BIRD DOG" in page.text
        assert "carbon-fiber" in page.text
        assert "Optional offline sample" in page.text
        assert "READ-ONLY LOCKED" in page.text
        assert "escapeHtml(rung.program)" in page.text
        assert "${rung.program}" not in page.text
        assert "Furnace" not in page.text
        assert "ollama" not in page.text.lower()
        assert client.get("/api/state").json()["project"] is None
        offline = client.post(
            "/api/diagnose",
            json={"kind": "trace", "question": "Why is the chiller off?"},
            headers=HEADERS,
        )
        assert offline.status_code == 400
        assert "No PLC program" in offline.json()["error"]
        too_big = client.post(
            "/api/diagnose",
            content=b'{"question":"' + (b"a" * 1_700_000) + b'"}',
            headers={**HEADERS, "content-type": "application/json"},
        )
        assert too_big.status_code == 413
        blocked = client.post("/api/diagnose", json={"kind": "summary"})
        assert blocked.status_code == 403
        cross = client.post(
            "/api/diagnose",
            json={"kind": "summary"},
            headers={"sec-fetch-site": "cross-site"},
        )
        assert cross.status_code == 403
        for sample_id in ("rockwell", "siemens-scl", "siemens-simatic", "schneider", "codesys-st", "codesys-plcopen", "codesys-exp"):
            loaded = client.post("/api/sample", json={"id": sample_id}, headers=HEADERS)
            assert loaded.status_code == 200, loaded.text
            assert loaded.json()["optionalSample"] is True
            assert loaded.json()["project"]["vendor"]
        traced = client.post(
            "/api/inspect",
            json={"question": "Chiller won't start."},
            headers=HEADERS,
        )
        assert traced.status_code == 200
        assert traced.json()["from"] == "trace"
        assert "Gen_Reset_PB" in traced.json()["narrative"]
        assert "not a model" in traced.json()["note"]
        xref = client.post(
            "/api/tools",
            json={"name": "find_tag_references", "args": {"tag": "Gen_Run_Latch"}},
            headers=HEADERS,
        )
        assert xref.status_code == 200
        assert xref.json()["result"]
        listed = client.post("/api/tools", json={"name": "list_programs_and_routines", "args": {}}, headers=HEADERS)
        assert listed.status_code == 200
        assert listed.json()["result"]["rung_count"] == 7
        bad = client.post("/api/import", json={"filename": "notes.txt", "text": "hello"}, headers=HEADERS)
        assert bad.status_code == 400
        client.post("/api/sample", json={"id": "rockwell"}, headers=HEADERS)
        first = dict(client.cookies)
        client.cookies.clear()
        refused = client.post("/api/sample", json={"id": "siemens-scl"}, headers=HEADERS)
        assert refused.status_code == 409
        client.cookies.update(first)
        assert client.get("/api/state").json()["project"]["vendor"] == "rockwell"
        client.cookies.clear()
        assert client.get("/").status_code == 200
        other = client.post("/api/sample", json={"id": "siemens-scl"}, headers=HEADERS)
        assert other.status_code == 200
        assert client.get("/api/state").json()["project"]["vendor"] == "siemens"
        client.cookies.clear()
        client.cookies.update(first)
        assert client.get("/api/state").json()["project"]["vendor"] == "rockwell"
