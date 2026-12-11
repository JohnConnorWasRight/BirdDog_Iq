from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Config:
    driver: str = "none"
    retention_days: int = 90
    deadband: float = 0.0
    rate_limit: int = 60
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = ""
    logix_host: str = ""
    logix_slot: int = 0
    opcua_endpoint: str = ""
    opcua_nodes: dict[str, str] = field(default_factory=dict)
    s7_host: str = ""
    s7_rack: int = 0
    s7_slot: int = 1
    s7_tags: dict[str, str] = field(default_factory=dict)
    modbus_host: str = ""
    modbus_port: int = 502
    modbus_unit: int = 1
    modbus_tags: dict[str, str] = field(default_factory=dict)


def load_config(path: Path | None = None) -> Config:
    candidate = path or Path("bench.toml")
    if not candidate.exists():
        return Config()
    with candidate.open("rb") as handle:
        raw = tomllib.load(handle)
    config = Config(
        driver=str(raw.get("driver", "none")),
        retention_days=int(raw.get("retention_days", 90)),
        deadband=float(raw.get("deadband", 0)),
        rate_limit=int(raw.get("rate_limit", 60)),
    )
    ollama = raw.get("ollama") or {}
    config.ollama_url = str(ollama.get("url", "http://127.0.0.1:11434"))
    config.ollama_model = str(ollama.get("model", ""))
    logix = raw.get("logix") or {}
    config.logix_host = str(logix.get("host", ""))
    config.logix_slot = int(logix.get("slot", 0))
    opcua = raw.get("opcua") or {}
    config.opcua_endpoint = str(opcua.get("endpoint", ""))
    config.opcua_nodes = {str(key): str(value) for key, value in (opcua.get("nodes") or {}).items()}
    s7 = raw.get("s7") or {}
    config.s7_host = str(s7.get("host", ""))
    config.s7_rack = int(s7.get("rack", 0))
    config.s7_slot = int(s7.get("slot", 1))
    config.s7_tags = {str(key): str(value) for key, value in (s7.get("tags") or {}).items()}
    modbus = raw.get("modbus") or {}
    config.modbus_host = str(modbus.get("host", ""))
    config.modbus_port = int(modbus.get("port", 502))
    config.modbus_unit = int(modbus.get("unit", 1))
    config.modbus_tags = {str(key): str(value) for key, value in (modbus.get("tags") or {}).items()}
    return config


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _toml_key(value: str) -> str:
    return _toml_string(value)


def save_config(path: Path, config: Config) -> None:
    """Write the connection the operator saved from the page."""
    lines = [
        f"driver = {_toml_string(config.driver)}",
        f"retention_days = {int(config.retention_days)}",
        f"deadband = {float(config.deadband)}",
        f"rate_limit = {int(config.rate_limit)}",
        "",
        "[ollama]",
        f"url = {_toml_string(config.ollama_url)}",
        f"model = {_toml_string(config.ollama_model)}",
        "",
        "[logix]",
        f"host = {_toml_string(config.logix_host)}",
        f"slot = {int(config.logix_slot)}",
        "",
        "[opcua]",
        f"endpoint = {_toml_string(config.opcua_endpoint)}",
        "",
        "[opcua.nodes]",
    ]
    for key, value in config.opcua_nodes.items():
        lines.append(f"{_toml_key(key)} = {_toml_string(value)}")
    lines.extend(
        [
            "",
            "[s7]",
            f"host = {_toml_string(config.s7_host)}",
            f"rack = {int(config.s7_rack)}",
            f"slot = {int(config.s7_slot)}",
            "",
            "[s7.tags]",
        ]
    )
    for key, value in config.s7_tags.items():
        lines.append(f"{_toml_key(key)} = {_toml_string(value)}")
    lines.extend(
        [
            "",
            "[modbus]",
            f"host = {_toml_string(config.modbus_host)}",
            f"port = {int(config.modbus_port)}",
            f"unit = {int(config.modbus_unit)}",
            "",
            "[modbus.tags]",
        ]
    )
    for key, value in config.modbus_tags.items():
        lines.append(f"{_toml_key(key)} = {_toml_string(value)}")
    lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
