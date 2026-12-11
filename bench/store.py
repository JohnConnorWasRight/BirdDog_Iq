from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import asdict
from pathlib import Path

from bench.models import Coil, Expr, Project, Rung, Tag
from bench.scenario import fault_history


def _expr(node: dict) -> Expr:
    return Expr(node["op"], [_expr(item) for item in node.get("items") or []], node.get("tag") or "")


def dump_project(project: Project) -> str:
    return json.dumps(asdict(project))


def load_project(raw: str) -> Project:
    data = json.loads(raw)
    rungs = [
        Rung(
            rung["program"],
            rung["routine"],
            int(rung["number"]),
            rung.get("comment") or "",
            rung["text"],
            rung["language"],
            _expr(rung["logic"]),
            [Coil(coil["kind"], coil["tag"]) for coil in rung["coils"]],
        )
        for rung in data["rungs"]
    ]
    tags = [
        Tag(tag["name"], tag.get("description") or "", tag.get("data_type") or "BOOL", float(tag.get("value") or 0))
        for tag in data["tags"]
    ]
    return Project(
        data["name"],
        data["controller"],
        data["vendor"],
        data["source_label"],
        tags,
        rungs,
    )


class Store:
    def __init__(self, path: Path, retention_days: int = 90, deadband: float = 0.0) -> None:
        self.path = path
        self.retention_days = retention_days
        self.deadband = deadband
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=3000")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS project (
              id INTEGER PRIMARY KEY CHECK (id = 1),
              payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS samples (
              id INTEGER PRIMARY KEY,
              ts INTEGER NOT NULL,
              tag TEXT NOT NULL,
              value REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS samples_tag_ts ON samples(tag, ts);
            CREATE TABLE IF NOT EXISTS audit (
              id INTEGER PRIMARY KEY,
              ts INTEGER NOT NULL,
              tool TEXT NOT NULL,
              args TEXT NOT NULL,
              ok INTEGER NOT NULL,
              detail TEXT NOT NULL
            );
            """
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def project(self) -> Project | None:
        row = self._db.execute("SELECT payload FROM project WHERE id = 1").fetchone()
        if row is None:
            return None
        return load_project(row["payload"])

    def replace(self, project: Project, seed_fault: bool) -> None:
        payload = dump_project(project)
        if len(payload) > 4_000_000:
            raise ValueError("That program is larger than Bench will keep (4 MB of traced logic).")
        with self._lock:
            self._db.execute(
                "INSERT INTO project (id, payload) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload",
                (payload,),
            )
            self._db.execute("DELETE FROM samples")
            if seed_fault:
                names = {tag.name for tag in project.tags}
                rows = [
                    (stamp, tag, value)
                    for stamp, tag, value in fault_history(int(time.time() * 1000))
                    if tag in names
                ]
                self._db.executemany(
                    "INSERT INTO samples (ts, tag, value) VALUES (?, ?, ?)",
                    rows,
                )
            self._prune_locked()
            self._db.commit()

    def record(self, tag: str, value: float) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM samples WHERE tag = ? ORDER BY ts DESC, id DESC LIMIT 1",
                (tag,),
            ).fetchone()
            if row is not None and abs(float(row["value"]) - value) <= self.deadband:
                return False
            self._db.execute(
                "INSERT INTO samples (ts, tag, value) VALUES (?, ?, ?)",
                (int(time.time() * 1000), tag, value),
            )
            self._prune_locked()
            self._db.commit()
            return True

    def _prune_locked(self) -> None:
        cutoff = int(time.time() * 1000) - self.retention_days * 86_400_000
        self._db.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))

    def latest_map(self, project: Project) -> dict[str, float | None]:
        values: dict[str, float | None] = {tag.name: tag.value for tag in project.tags}
        rows = self._db.execute(
            "SELECT tag, value FROM samples ORDER BY ts ASC, id ASC"
        ).fetchall()
        for row in rows:
            if row["tag"] in values:
                values[row["tag"]] = float(row["value"])
        return values

    def history(self, tag: str, minutes: int = 30, limit: int = 200) -> list[dict[str, float]]:
        cutoff = int(time.time() * 1000) - minutes * 60_000
        rows = self.query_window(tag, cutoff, int(time.time() * 1000), limit)
        return [{"t": row["t"], "value": row["value"]} for row in rows]

    def query_window(self, tag: str, since_ms: int, until_ms: int, limit: int) -> list[dict]:
        sql = "SELECT ts, tag, value FROM samples WHERE ts >= ? AND ts <= ?"
        params: list[object] = [since_ms, until_ms]
        if tag:
            sql += " AND tag = ?"
            params.append(tag)
        sql += " ORDER BY ts ASC LIMIT ?"
        params.append(limit)
        rows = self._db.execute(sql, params).fetchall()
        return [{"t": row["ts"], "tag": row["tag"], "value": row["value"]} for row in rows]

    def sample_count(self) -> int:
        row = self._db.execute("SELECT COUNT(*) AS n FROM samples").fetchone()
        return int(row["n"]) if row is not None else 0

    def series(self) -> list[dict[str, float | str]]:
        rows = self._db.execute(
            "SELECT ts, tag, value FROM samples ORDER BY ts ASC LIMIT 4000"
        ).fetchall()
        return [{"t": row["ts"], "tag": row["tag"], "value": row["value"]} for row in rows]

    def audit(self, tool: str, args: dict, ok: bool, detail: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO audit (ts, tool, args, ok, detail) VALUES (?, ?, ?, ?, ?)",
                (int(time.time() * 1000), tool, json.dumps(args)[:2000], 1 if ok else 0, detail[:500]),
            )
            self._db.execute(
                "DELETE FROM audit WHERE id NOT IN (SELECT id FROM audit ORDER BY id DESC LIMIT 500)"
            )
            self._db.commit()

    def recent_audit(self, limit: int = 20) -> list[dict]:
        rows = self._db.execute(
            "SELECT ts, tool, ok, detail FROM audit ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            {"t": row["ts"], "tool": row["tool"], "ok": bool(row["ok"]), "detail": row["detail"]}
            for row in rows
        ]
