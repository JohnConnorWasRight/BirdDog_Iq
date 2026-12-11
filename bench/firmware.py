"""Offline firmware ledger. Files stay on this computer. Nothing is fetched or executed."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import platform
import re
import sqlite3
import tarfile
import threading
import time
import zipfile
from pathlib import Path

from bench import __version__

_MAX_BYTES = 32_000_000
_MAX_MEMBERS = 2000
_MAX_UNPACKED = 64_000_000
_PRODUCTS = frozenset({"bird-dog", "plc-bench", "birddog"})
_VERSION = re.compile(r"^[A-Za-z0-9._+-]{1,40}$")
_MODULES = (
    ("pylogix", "Rockwell EtherNet/IP (pylogix)"),
    ("s7", "Siemens S7comm (python-snap7)"),
    ("pymodbus", "Modbus TCP (pymodbus)"),
    ("asyncua", "OPC UA (asyncua)"),
    ("plctag", "Rockwell EtherNet/IP (libplctag)"),
)


class FirmwareError(Exception):
    pass


def runtime_info(started: float) -> dict:
    drivers = []
    for module, label in _MODULES:
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        drivers.append({"module": module, "label": label, "installed": found})
    return {
        "product": "Bird Dog",
        "version": __version__,
        "build": f"{__version__}-standalone",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "mode": "standalone",
        "network": "none",
        "writes": "refused",
        "uptimeSeconds": max(0, int(time.time() - started)),
        "drivers": drivers,
    }


def _unsafe(name: str) -> bool:
    cleaned = name.replace("\\", "/")
    if cleaned.startswith("/") or cleaned.startswith("~"):
        return True
    parts = [part for part in cleaned.split("/") if part not in {"", "."}]
    return any(part == ".." for part in parts)


def _version(value: object) -> str:
    text = str(value or "").strip()
    return text if _VERSION.fullmatch(text) else ""


def _product(value: object) -> str:
    text = str(value or "").strip().lower()
    return text if text in _PRODUCTS else ""


class FirmwareLedger:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.staging = root / "staging"
        self.root.mkdir(parents=True, exist_ok=True)
        self.staging.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(root / "ledger.db", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS packages (
              id TEXT PRIMARY KEY,
              filename TEXT NOT NULL,
              sha256 TEXT NOT NULL,
              size INTEGER NOT NULL,
              integrity TEXT NOT NULL,
              status TEXT NOT NULL,
              version TEXT NOT NULL,
              product TEXT NOT NULL,
              detail TEXT NOT NULL,
              path TEXT NOT NULL,
              previous_id TEXT NOT NULL,
              created_ms INTEGER NOT NULL,
              updated_ms INTEGER NOT NULL
            )
            """
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def history(self) -> list[dict]:
        rows = self._db.execute("SELECT * FROM packages ORDER BY created_ms DESC LIMIT 50").fetchall()
        return [_public(row) for row in rows]

    def current(self) -> dict | None:
        row = self._db.execute(
            "SELECT * FROM packages WHERE status = 'applied' ORDER BY updated_ms DESC LIMIT 1"
        ).fetchone()
        return _public(row) if row is not None else None

    def get(self, package_id: str) -> dict | None:
        row = self._db.execute("SELECT * FROM packages WHERE id = ?", (package_id,)).fetchone()
        return _public(row) if row is not None else None

    def stage(self, filename: str, blob: bytes, expected: str = "") -> dict:
        if len(blob) > _MAX_BYTES:
            raise FirmwareError("That package is larger than 32 MB.")
        if not blob:
            raise FirmwareError("That package was empty.")
        safe_name = _filename(filename)
        digest = hashlib.sha256(blob).hexdigest()
        if expected and expected.lower() != digest:
            self._insert(
                package_id="rej-" + digest[:16],
                filename=safe_name,
                sha256=digest,
                size=len(blob),
                integrity="failed",
                status="rejected",
                version="",
                product="",
                detail="Checksum does not match the value you entered.",
                path="",
                previous_id="",
            )
            raise FirmwareError("Checksum does not match the value you entered. The package was not staged.")
        try:
            version, product, detail = _inspect(safe_name, blob)
        except FirmwareError as exc:
            self._insert(
                package_id="rej-" + digest[:16],
                filename=safe_name,
                sha256=digest,
                size=len(blob),
                integrity="failed",
                status="rejected",
                version="",
                product="",
                detail=str(exc),
                path="",
                previous_id="",
            )
            raise
        package_id = "pkg-" + digest[:16]
        existing = self.get(package_id)
        if existing and existing["status"] != "rejected":
            return existing
        folder = self.staging / package_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / safe_name
        path.write_bytes(blob)
        self._insert(
            package_id=package_id,
            filename=safe_name,
            sha256=digest,
            size=len(blob),
            integrity="verified",
            status="staged",
            version=version,
            product=product,
            detail=detail,
            path=str(path),
            previous_id="",
        )
        stored = self.get(package_id)
        assert stored is not None
        return stored

    def apply(self, package_id: str) -> dict:
        row = self._row(package_id)
        if row is None:
            raise FirmwareError("That upgrade is not in the local ledger.")
        if row["integrity"] != "verified" or row["status"] == "rejected":
            raise FirmwareError("Only a verified package can be applied.")
        if row["status"] == "applied":
            return _public(row)
        path = Path(row["path"])
        if not path.is_file():
            raise FirmwareError("The staged file is missing. Upload it again.")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != row["sha256"]:
            raise FirmwareError("The staged file no longer matches its checksum. Upload it again.")
        now = int(time.time() * 1000)
        previous = ""
        with self._lock:
            current = self._db.execute(
                "SELECT id FROM packages WHERE status = 'applied' ORDER BY updated_ms DESC LIMIT 1"
            ).fetchone()
            if current is not None and current["id"] != package_id:
                previous = str(current["id"])
                self._db.execute(
                    "UPDATE packages SET status = 'superseded', updated_ms = ? WHERE id = ?",
                    (now, previous),
                )
            self._db.execute(
                """
                UPDATE packages
                SET status = 'applied', previous_id = ?, updated_ms = ?
                WHERE id = ?
                """,
                (previous, now, package_id),
            )
            self._db.commit()
        stored = self.get(package_id)
        assert stored is not None
        return stored

    def rollback(self) -> dict:
        with self._lock:
            current = self._db.execute(
                "SELECT * FROM packages WHERE status = 'applied' ORDER BY updated_ms DESC LIMIT 1"
            ).fetchone()
            if current is None:
                raise FirmwareError("No applied upgrade to roll back.")
            now = int(time.time() * 1000)
            previous = str(current["previous_id"] or "")
            self._db.execute(
                "UPDATE packages SET status = 'rolled_back', updated_ms = ? WHERE id = ?",
                (now, current["id"]),
            )
            restored = None
            if previous:
                self._db.execute(
                    "UPDATE packages SET status = 'applied', updated_ms = ? WHERE id = ?",
                    (now, previous),
                )
                restored = previous
            self._db.commit()
        if restored:
            row = self.get(restored)
            assert row is not None
            return row
        return _public(current) | {"status": "rolled_back"}

    def export_zip(self, runtime: dict, status: dict, summary: str) -> bytes:
        manifest = {
            "product": "bird-dog",
            "kind": "diagnostics",
            "version": runtime.get("version"),
            "build": runtime.get("build"),
            "network": "none",
            "writes": "refused",
            "exportedMs": int(time.time() * 1000),
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
            archive.writestr("runtime.json", json.dumps(runtime, indent=2))
            archive.writestr("status.json", json.dumps(status, indent=2))
            archive.writestr("history.json", json.dumps(self.history(), indent=2))
            archive.writestr("diagnostics.txt", summary)
        return buffer.getvalue()

    def _row(self, package_id: str):
        return self._db.execute("SELECT * FROM packages WHERE id = ?", (package_id,)).fetchone()

    def _insert(self, **fields: object) -> None:
        now = int(time.time() * 1000)
        with self._lock:
            self._db.execute(
                """
                INSERT INTO packages (
                  id, filename, sha256, size, integrity, status, version, product,
                  detail, path, previous_id, created_ms, updated_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  filename = excluded.filename,
                  sha256 = excluded.sha256,
                  size = excluded.size,
                  integrity = excluded.integrity,
                  status = excluded.status,
                  version = excluded.version,
                  product = excluded.product,
                  detail = excluded.detail,
                  path = excluded.path,
                  updated_ms = excluded.updated_ms
                """,
                (
                    fields["package_id"],
                    fields["filename"],
                    fields["sha256"],
                    fields["size"],
                    fields["integrity"],
                    fields["status"],
                    fields["version"],
                    fields["product"],
                    fields["detail"],
                    fields["path"],
                    fields["previous_id"],
                    now,
                    now,
                ),
            )
            self._db.commit()


def offline_command(package: dict) -> str:
    name = str(package.get("filename") or "")
    path = str(package.get("path") or "")
    if name.lower().endswith(".whl") and path:
        return 'pip install --no-index --no-deps "' + path.replace('"', "") + '"'
    return ""


def _filename(name: str) -> str:
    base = Path(name.replace("\\", "/")).name.strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    if not cleaned or len(cleaned) > 120:
        raise FirmwareError("Use a short file name ending in .zip, .tar.gz, .tgz, or .whl.")
    lower = cleaned.lower()
    if not (lower.endswith(".zip") or lower.endswith(".whl") or lower.endswith(".tar.gz") or lower.endswith(".tgz")):
        raise FirmwareError("Upload a .zip, .tar.gz, .tgz, or .whl package.")
    return cleaned


def _inspect(filename: str, blob: bytes) -> tuple[str, str, str]:
    lower = filename.lower()
    if lower.endswith(".tar.gz") or lower.endswith(".tgz"):
        return _inspect_tar(blob)
    return _inspect_zip(blob, wheel=lower.endswith(".whl"))


def _inspect_zip(blob: bytes, wheel: bool) -> tuple[str, str, str]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile as exc:
        raise FirmwareError("That zip archive could not be opened.") from exc
    with archive:
        bad = archive.testzip()
        if bad:
            raise FirmwareError("That zip archive failed its integrity check.")
        infos = archive.infolist()
        _budget(len(infos), sum(info.file_size for info in infos))
        for info in infos:
            if _unsafe(info.filename):
                raise FirmwareError("The archive contains an unsafe path.")
        manifest = _zip_manifest(archive)
        if manifest is not None:
            return _from_manifest(manifest, "Zip manifest verified.")
        if wheel:
            meta = _wheel_meta(archive)
            if meta is not None:
                version, product = meta
                return version, product, "Wheel metadata names plc-bench."
        raise FirmwareError(
            "No Bird Dog manifest. Add manifest.json with product set to bird-dog, or upload a plc-bench wheel."
        )


def _inspect_tar(blob: bytes) -> tuple[str, str, str]:
    try:
        archive = tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz")
    except (tarfile.TarError, OSError) as exc:
        raise FirmwareError("That tar.gz archive could not be opened.") from exc
    with archive:
        members = archive.getmembers()
        _budget(len(members), sum(max(0, member.size) for member in members))
        manifest_bytes = None
        for member in members:
            if _unsafe(member.name) or member.issym() or member.islnk():
                raise FirmwareError("The archive contains an unsafe path.")
            if Path(member.name).name == "manifest.json" and member.isfile() and manifest_bytes is None:
                handle = archive.extractfile(member)
                if handle is not None:
                    manifest_bytes = handle.read(_MAX_UNPACKED + 1)
        if manifest_bytes is None:
            raise FirmwareError(
                "No Bird Dog manifest. Add manifest.json with product set to bird-dog."
            )
        return _from_manifest(_parse_manifest(manifest_bytes), "Tar manifest verified.")


def _budget(count: int, unpacked: int) -> None:
    if count > _MAX_MEMBERS or unpacked > _MAX_UNPACKED:
        raise FirmwareError("That archive is too large to stage.")


def _zip_manifest(archive: zipfile.ZipFile) -> dict | None:
    names = [info.filename for info in archive.infolist() if Path(info.filename).name == "manifest.json"]
    if not names:
        return None
    root = [name for name in names if name.replace("\\", "/").strip("/") == "manifest.json"]
    chosen = root[0] if root else names[0]
    return _parse_manifest(archive.read(chosen))


def _wheel_meta(archive: zipfile.ZipFile) -> tuple[str, str] | None:
    for info in archive.infolist():
        if Path(info.filename).name != "METADATA":
            continue
        if not info.filename.replace("\\", "/").endswith(".dist-info/METADATA"):
            continue
        text = archive.read(info).decode("utf-8", errors="replace")
        name = ""
        version = ""
        for line in text.splitlines():
            if line.lower().startswith("name:"):
                name = line.split(":", 1)[1].strip().lower()
            elif line.lower().startswith("version:"):
                version = _version(line.split(":", 1)[1])
        if name == "plc-bench":
            return version or "unversioned", "plc-bench"
    return None


def _parse_manifest(raw: bytes) -> dict:
    if len(raw) > 65_536:
        raise FirmwareError("The manifest is too large.")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FirmwareError("manifest.json is not valid JSON.") from exc
    if not isinstance(data, dict):
        raise FirmwareError("manifest.json must be an object.")
    return data


def _from_manifest(data: dict, detail: str) -> tuple[str, str, str]:
    product = _product(data.get("product"))
    if not product:
        raise FirmwareError("manifest.json product must be bird-dog or plc-bench.")
    version = _version(data.get("version"))
    return version, product, detail


def _public(row) -> dict:
    return {
        "id": row["id"],
        "filename": row["filename"],
        "sha256": row["sha256"],
        "size": row["size"],
        "integrity": row["integrity"],
        "status": row["status"],
        "version": row["version"],
        "product": row["product"],
        "detail": row["detail"],
        "path": row["path"],
        "previousId": row["previous_id"],
        "created": row["created_ms"],
        "updated": row["updated_ms"],
    }
