from __future__ import annotations

import re
import socket

from bench.config import Config
from bench.drivers import build_driver, safe_host, safe_tag

_PROTOCOLS = frozenset({"none", "logix", "plctag", "s7", "opcua", "modbus"})
_ENDPOINT = re.compile(r"^opc\.tcp://[A-Za-z0-9.\-]{1,253}:\d{1,5}$")


def normalize_protocol(driver: str) -> str:
    if driver in {"", "mock", "none"}:
        return "none"
    return driver


def connection_view(config: Config) -> dict:
    protocol = normalize_protocol(config.driver)
    host = ""
    port: int | None = None
    tag_map: dict[str, str] = {}
    slot = config.logix_slot
    if protocol in {"logix", "plctag"}:
        host = config.logix_host
        port = 44818
        slot = config.logix_slot
    elif protocol == "s7":
        host = config.s7_host
        port = 102
        slot = config.s7_slot
        tag_map = dict(config.s7_tags)
    elif protocol == "modbus":
        host = config.modbus_host
        port = config.modbus_port
        tag_map = dict(config.modbus_tags)
    elif protocol == "opcua":
        host, port = _split_endpoint(config.opcua_endpoint)
        tag_map = dict(config.opcua_nodes)
    driver = build_driver(config if protocol != "none" else Config(driver="none"))
    if protocol == "none":
        driver_name = "No PLC connected"
        configured = False
    else:
        driver_name = driver.name
        configured = bool(getattr(driver, "configured", False))
    return {
        "protocol": protocol,
        "name": driver_name,
        "configured": configured,
        "host": host,
        "port": port,
        "slot": slot,
        "rack": config.s7_rack,
        "unit": config.modbus_unit,
        "endpoint": config.opcua_endpoint if protocol == "opcua" else "",
        "tagMap": "\n".join(f"{key} = {value}" for key, value in tag_map.items()),
    }


def apply_connection(config: Config, payload: dict) -> None:
    """Update config from the page. Raises ValueError. Never writes to a PLC."""
    if not isinstance(payload, dict):
        raise ValueError("Send the PLC connection as JSON.")
    protocol = str(payload.get("protocol") or "none").strip().lower()
    if protocol not in _PROTOCOLS:
        raise ValueError("Unknown protocol. Use none, logix, plctag, s7, opcua, or modbus.")
    if protocol == "none":
        config.driver = "none"
        return
    slot = _small_int(payload.get("slot"), default=0 if protocol != "s7" else config.s7_slot, low=0, high=32, label="slot")
    rack = _small_int(payload.get("rack"), default=config.s7_rack, low=0, high=7, label="rack")
    unit = _small_int(payload.get("unit"), default=config.modbus_unit, low=0, high=255, label="unit")
    port = _small_int(payload.get("port"), default=config.modbus_port, low=1, high=65535, label="port")
    tag_map = _parse_map(str(payload.get("tag_map") or payload.get("tagMap") or ""))
    if protocol == "opcua":
        endpoint = str(payload.get("endpoint") or "").strip()
        host = str(payload.get("host") or "").strip()
        if not endpoint and host:
            endpoint = f"opc.tcp://{host}:{port if payload.get('port') else 4840}"
        if not _ENDPOINT.fullmatch(endpoint):
            raise ValueError("OPC UA endpoint must look like opc.tcp://192.168.1.20:4840.")
        config.driver = "opcua"
        config.opcua_endpoint = endpoint
        config.opcua_nodes = tag_map
        return
    host = str(payload.get("host") or "").strip()
    if not safe_host(host):
        raise ValueError("Enter a PLC host name or IP address, with no spaces or credentials.")
    if protocol in {"logix", "plctag"}:
        config.driver = protocol
        config.logix_host = host
        config.logix_slot = slot
        return
    if protocol == "s7":
        config.driver = "s7"
        config.s7_host = host
        config.s7_rack = rack
        config.s7_slot = slot
        config.s7_tags = tag_map
        return
    config.driver = "modbus"
    config.modbus_host = host
    config.modbus_port = port
    config.modbus_unit = unit
    config.modbus_tags = tag_map


def test_connection(config: Config, timeout: float = 1.5) -> dict:
    """Open a TCP socket and close it. This does not write a single PLC byte."""
    info = connection_view(config)
    if info["protocol"] == "none" or not info["configured"]:
        return {"ok": False, "detail": "No PLC is configured. Choose a protocol and host, then test again."}
    host = info["host"]
    port = info["port"]
    if info["protocol"] == "opcua":
        host, port = _split_endpoint(config.opcua_endpoint)
    if not host or not port:
        return {"ok": False, "detail": "A host and port are required to test the connection."}
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, int(port)))
    except OSError as exc:
        return {
            "ok": False,
            "detail": (
                f"Could not open a socket to {host}:{port} ({exc.__class__.__name__}). "
                "Nothing was written to the controller."
            ),
        }
    finally:
        sock.close()
    return {
        "ok": True,
        "detail": f"TCP connect to {host}:{port} succeeded. This was a reachability check only. Nothing was written.",
    }


def _split_endpoint(endpoint: str) -> tuple[str, int | None]:
    match = _ENDPOINT.fullmatch(endpoint or "")
    if not match:
        return "", None
    host, raw_port = endpoint[len("opc.tcp://") :].rsplit(":", 1)
    return host, int(raw_port)


def _small_int(value, *, default: int, low: int, high: int, label: str) -> int:
    if value is None or value == "":
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be an integer.") from exc
    if number < low or number > high:
        raise ValueError(f"{label} must be between {low} and {high}.")
    return number


def _parse_map(text: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"Tag map line needs 'Name = address': {line[:80]}")
        name, address = line.split("=", 1)
        name = name.strip()
        address = address.strip()
        if not safe_tag(name):
            raise ValueError(f"Tag name is not valid: {name[:80]}")
        if not address or len(address) > 160 or any(ord(char) < 32 for char in address):
            raise ValueError(f"Address for {name} is empty or too long.")
        mapping[name] = address
        if len(mapping) > 200:
            raise ValueError("Map at most 200 tags.")
    return mapping
