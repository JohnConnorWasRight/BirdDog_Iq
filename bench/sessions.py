from __future__ import annotations

import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from bench.config import Config
from bench.drivers import build_driver
from bench.store import Store
from bench.tools import ToolGateway

_SID = re.compile(r"^[0-9a-f]{32}$")
_MAX_SESSIONS = 32
# Abandoned browsers are dropped only after this quiet period, never to make room
# for a request that just arrived.
_IDLE_SECONDS = 12 * 60 * 60


class SessionFull(Exception):
    pass


class _Slot:
    def __init__(self, store: Store, gateway: ToolGateway, touched: float) -> None:
        self.store = store
        self.gateway = gateway
        self.touched = touched
        self.refs = 0


class SessionBook:
    """One database per browser. Idle sessions are closed so a new browser can open one."""

    def __init__(self, root: Path, config: Config, max_sessions: int = _MAX_SESSIONS) -> None:
        self.root = root
        self.config = config
        self.max_sessions = max_sessions
        self._lock = threading.Lock()
        self._open: dict[str, _Slot] = {}
        root.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def borrow(self, sid: str, *, create: bool = True, touch: bool = True) -> Iterator[tuple[Store, ToolGateway] | None]:
        slot = self._acquire(sid, create=create, touch=touch)
        if slot is None:
            yield None
            return
        try:
            yield slot.store, slot.gateway
        finally:
            self._release(sid)

    def active_ids(self) -> list[str]:
        with self._lock:
            return list(self._open)

    def rebind(self, config: Config) -> None:
        """Point every open browser at a new read-only driver."""
        self.config = config
        with self._lock:
            for slot in self._open.values():
                slot.gateway.driver = build_driver(config)

    def close(self) -> None:
        with self._lock:
            for sid in list(self._open):
                self._drop_locked(sid)

    def _acquire(self, sid: str, *, create: bool, touch: bool) -> _Slot | None:
        if not _SID.fullmatch(sid):
            raise ValueError("Bad session.")
        with self._lock:
            slot = self._open.get(sid)
            if slot is None and not create:
                return None
            now = time.time()
            if slot is None:
                self._make_room_locked(sid, now)
                path = self.root / f"{sid}.db"
                store = Store(
                    path,
                    retention_days=self.config.retention_days,
                    deadband=self.config.deadband,
                )
                gateway = ToolGateway(store, build_driver(self.config), limit=self.config.rate_limit)
                slot = _Slot(store, gateway, now)
                self._open[sid] = slot
            elif touch:
                slot.touched = now
            slot.refs += 1
            return slot

    def _release(self, sid: str) -> None:
        with self._lock:
            slot = self._open.get(sid)
            if slot is not None and slot.refs > 0:
                slot.refs -= 1

    def _make_room_locked(self, sid: str, now: float) -> None:
        self._reap_abandoned_locked(now)
        if sid in self._open:
            return
        path = self.root / f"{sid}.db"
        if path.exists():
            if len(self._open) >= self.max_sessions:
                raise SessionFull()
            return
        if len(self._open) >= self.max_sessions or self._file_count_locked() >= self.max_sessions:
            raise SessionFull()

    def _reap_abandoned_locked(self, now: float) -> None:
        stale = [
            sid
            for sid, slot in self._open.items()
            if slot.refs == 0 and now - slot.touched >= _IDLE_SECONDS
        ]
        for sid in stale:
            self._drop_locked(sid)

    def _drop_locked(self, sid: str) -> None:
        slot = self._open.pop(sid, None)
        if slot is not None:
            slot.store.close()
        self._unlink(self.root / f"{sid}.db")

    def _file_count_locked(self) -> int:
        return sum(1 for _ in self.root.glob("*.db"))

    def _unlink(self, path: Path) -> None:
        path.unlink(missing_ok=True)
        Path(str(path) + "-wal").unlink(missing_ok=True)
        Path(str(path) + "-shm").unlink(missing_ok=True)
