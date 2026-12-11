from __future__ import annotations

import re
import struct
from typing import Protocol

# Tag names are copied into a libplctag path. Keep them free of "&" and "=".
_TAG = re.compile(r"^[A-Za-z_][A-Za-z0-9_.:\[\]]{0,79}$")
_HOST = re.compile(r"^[A-Za-z0-9.\-]{1,253}$")


def safe_tag(name: str) -> bool:
    return bool(_TAG.fullmatch(name))


def safe_host(name: str) -> bool:
    return bool(_HOST.fullmatch(name))


def as_float(value: object) -> float | None:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return None


class Driver(Protocol):
    name: str

    def read(self, tags: list[str]) -> dict[str, float | None]:
        """Return the current value of each tag. Never changes the controller."""


class UnconfiguredDriver:
    """No controller is configured. Reads return nothing and never open a socket."""

    name = "No PLC connected"
    configured = False

    def read(self, tags: list[str]) -> dict[str, float | None]:
        return {tag: None for tag in tags}


class LogixDriver:
    """Rockwell EtherNet/IP reads through pylogix (Apache-2.0)."""

    name = "Rockwell EtherNet/IP"

    def __init__(self, host: str, slot: int = 0, factory=None) -> None:
        self.host = host
        self.slot = slot
        self.factory = factory

    @property
    def configured(self) -> bool:
        return bool(self.host)

    def read(self, tags: list[str]) -> dict[str, float | None]:
        plc = self._open()
        try:
            values: dict[str, float | None] = {}
            for tag in tags:
                result = plc.Read(tag)
                status = getattr(result, "Status", "")
                values[tag] = as_float(result.Value) if status == "Success" else None
            return values
        finally:
            close = getattr(plc, "Close", None)
            if close:
                close()

    def _open(self):
        if self.factory:
            return self.factory()
        from pylogix import PLC

        plc = PLC()
        plc.IPAddress = self.host
        plc.ProcessorSlot = self.slot
        return plc


class PlcTagDriver:
    """Rockwell reads through the libplctag Python wrapper (MPL-2.0)."""

    name = "Rockwell libplctag"

    def __init__(self, host: str, slot: int = 0, opener=None) -> None:
        self.host = host
        self.slot = slot
        self.opener = opener

    @property
    def configured(self) -> bool:
        return bool(self.host)

    def read(self, tags: list[str]) -> dict[str, float | None]:
        values: dict[str, float | None] = {}
        if not _HOST.fullmatch(self.host) or not isinstance(self.slot, int):
            return {tag: None for tag in tags}
        for tag in tags:
            if not safe_tag(tag):
                values[tag] = None
                continue
            path = (
                f"protocol=ab_eip&gateway={self.host}&path=1,{self.slot}"
                f"&cpu=lgx&elem_count=1&name={tag}"
            )
            handle = self._open(path)
            if hasattr(handle, "read"):
                handle.read()
            if hasattr(handle, "get_bit"):
                values[tag] = float(handle.get_bit(0))
            else:
                values[tag] = as_float(getattr(handle, "value", None))
        return values

    def _open(self, path: str):
        if self.opener:
            return self.opener(path)
        import plctag

        return plctag.Tag(path)


class OpcuaDriver:
    """OPC UA reads through asyncua. asyncua is LGPL-3.0 and stays optional."""

    name = "OPC UA"

    def __init__(self, endpoint: str, nodes: dict[str, str] | None = None, reader=None) -> None:
        self.endpoint = endpoint
        self.nodes = nodes or {}
        self.reader = reader

    @property
    def configured(self) -> bool:
        return bool(self.endpoint)

    def read(self, tags: list[str]) -> dict[str, float | None]:
        node_ids = {tag: self.nodes[tag] for tag in tags if tag in self.nodes and safe_tag(tag)}
        if self.reader:
            raw = self.reader(self.endpoint, node_ids)
        else:
            raw = _opcua_read(self.endpoint, node_ids)
        return {tag: as_float(raw.get(tag)) for tag in tags}


def _opcua_read(endpoint: str, node_ids: dict[str, str]) -> dict[str, object]:
    import asyncio

    async def pull() -> dict[str, object]:
        from asyncua import Client

        out: dict[str, object] = {}
        async with Client(url=endpoint) as client:
            for tag, node_id in node_ids.items():
                out[tag] = await client.get_node(node_id).read_value()
        return out

    return asyncio.run(pull())


class S7Driver:
    """Siemens S7 reads through python-snap7 (MIT, pure Python)."""

    name = "Siemens S7"

    def __init__(self, host: str, rack: int = 0, slot: int = 1, addresses: dict[str, str] | None = None, factory=None) -> None:
        self.host = host
        self.rack = rack
        self.slot = slot
        self.addresses = addresses or {}
        self.factory = factory

    @property
    def configured(self) -> bool:
        return bool(self.host)

    def read(self, tags: list[str]) -> dict[str, float | None]:
        client = self._open()
        try:
            if hasattr(client, "connect"):
                client.connect(self.host, self.rack, self.slot)
            values: dict[str, float | None] = {}
            for tag in tags:
                spec = self.addresses.get(tag)
                values[tag] = _decode_s7(client, spec) if spec else None
            return values
        finally:
            disconnect = getattr(client, "disconnect", None)
            if disconnect:
                disconnect()

    def _open(self):
        if self.factory:
            return self.factory()
        from s7 import Client

        return Client()


def _decode_s7(client, spec: str) -> float | None:
    import re

    bit = re.fullmatch(r"DB(\d+)\.DBX(\d+)\.(\d+)", spec, re.I)
    if bit:
        db, byte, offset = (int(part) for part in bit.groups())
        data = client.db_read(db, byte, 1)
        return float((data[0] >> offset) & 1)
    word = re.fullmatch(r"DB(\d+)\.DBW(\d+)", spec, re.I)
    if word:
        db, start = (int(part) for part in word.groups())
        data = client.db_read(db, start, 2)
        return float(struct.unpack(">h", bytes(data))[0])
    real = re.fullmatch(r"DB(\d+)\.DBD(\d+)", spec, re.I)
    if real:
        db, start = (int(part) for part in real.groups())
        data = client.db_read(db, start, 4)
        return float(struct.unpack(">f", bytes(data))[0])
    return None


class ModbusDriver:
    """Modbus TCP reads through pymodbus (BSD-3-Clause)."""

    name = "Modbus TCP"

    def __init__(self, host: str, port: int = 502, unit: int = 1, addresses: dict[str, str] | None = None, factory=None) -> None:
        self.host = host
        self.port = port
        self.unit = unit
        self.addresses = addresses or {}
        self.factory = factory

    @property
    def configured(self) -> bool:
        return bool(self.host)

    def read(self, tags: list[str]) -> dict[str, float | None]:
        client = self._open()
        try:
            if hasattr(client, "connect"):
                client.connect()
            values: dict[str, float | None] = {}
            for tag in tags:
                spec = self.addresses.get(tag, "")
                values[tag] = _decode_modbus(client, spec, self.unit)
            return values
        finally:
            close = getattr(client, "close", None)
            if close:
                close()

    def _open(self):
        if self.factory:
            return self.factory()
        from pymodbus.client import ModbusTcpClient

        return ModbusTcpClient(self.host, port=self.port)


def _decode_modbus(client, spec: str, unit: int) -> float | None:
    if ":" not in spec:
        return None
    kind, raw = spec.split(":", 1)
    address = int(raw)
    kind = kind.lower()
    if kind in {"coil", "discrete"}:
        method = client.read_coils if kind == "coil" else client.read_discrete_inputs
        result = method(address, count=1, device_id=unit)
        if getattr(result, "isError", lambda: False)():
            return None
        bits = getattr(result, "bits", None) or []
        return 1.0 if bits and bits[0] else 0.0
    if kind in {"holding", "input"}:
        method = client.read_holding_registers if kind == "holding" else client.read_input_registers
        result = method(address, count=1, device_id=unit)
        if getattr(result, "isError", lambda: False)():
            return None
        registers = getattr(result, "registers", None) or []
        return float(registers[0]) if registers else None
    return None


def build_driver(config) -> Driver:
    kind = config.driver
    if kind in {"", "none", "mock"}:
        return UnconfiguredDriver()
    if kind == "logix":
        return LogixDriver(config.logix_host, config.logix_slot)
    if kind == "plctag":
        return PlcTagDriver(config.logix_host, config.logix_slot)
    if kind == "opcua":
        return OpcuaDriver(config.opcua_endpoint, config.opcua_nodes)
    if kind == "s7":
        return S7Driver(config.s7_host, config.s7_rack, config.s7_slot, config.s7_tags)
    if kind == "modbus":
        return ModbusDriver(
            config.modbus_host,
            config.modbus_port,
            config.modbus_unit,
            config.modbus_tags,
        )
    raise ValueError(f"Unknown driver {kind}. Use none, logix, plctag, opcua, s7, or modbus.")
