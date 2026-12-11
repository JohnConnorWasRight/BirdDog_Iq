from __future__ import annotations

import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from bench.app import create_app
from bench.config import Config

HEADERS = {"sec-fetch-site": "none"}


def _zip(entries: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in entries.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def _upload(client: TestClient, blob: bytes, filename: str, checksum: str = ""):
    headers = {**HEADERS, "content-type": "application/octet-stream", "x-filename": filename}
    if checksum:
        headers["x-checksum"] = checksum
    return client.post("/api/firmware/upload", content=blob, headers=headers)


def test_firmware_stages_verifies_applies_and_rolls_back(tmp_path: Path):
    app = create_app(Config(), db_path=tmp_path / "sessions", poll=False)
    blob = _zip({"manifest.json": json.dumps({"product": "bird-dog", "version": "1.4.0", "kind": "upgrade"})})
    digest = hashlib.sha256(blob).hexdigest()
    with TestClient(app) as client:
        client.get("/")
        listed = client.get("/api/firmware")
        assert listed.status_code == 200
        assert listed.json()["runtime"]["network"] == "none"
        assert listed.json()["runtime"]["writes"] == "refused"
        assert listed.json()["current"] is None
        mismatch = _upload(client, blob, "bird-dog-1.4.0.zip", "0" * 64)
        assert mismatch.status_code == 400
        assert mismatch.json()["sha256"] == digest
        assert any(item["status"] == "rejected" for item in mismatch.json()["history"])
        staged = _upload(client, blob, "bird-dog-1.4.0.zip", digest)
        assert staged.status_code == 200, staged.text
        package = staged.json()["package"]
        assert package["sha256"] == digest
        assert package["integrity"] == "verified"
        assert package["status"] == "staged"
        assert package["version"] == "1.4.0"
        assert staged.json()["plcWrite"] is False
        assert staged.json()["network"] is False
        bad = _upload(client, _zip({"manifest.json": json.dumps({"product": "other", "version": "1"})}), "nope.zip")
        assert bad.status_code == 400
        unsafe = _upload(client, _zip({"../evil.txt": "nope", "manifest.json": "{}"}), "evil.zip")
        assert unsafe.status_code == 400
        applied = client.post("/api/firmware/apply", json={"id": package["id"]}, headers=HEADERS)
        assert applied.status_code == 200, applied.text
        assert applied.json()["effect"] == "ledger"
        assert applied.json()["plcWrite"] is False
        assert applied.json()["current"]["id"] == package["id"]
        assert applied.json()["command"] == ""
        assert any("No controller was written" in step for step in applied.json()["steps"])
        rolled = client.post("/api/firmware/rollback", json={}, headers=HEADERS)
        assert rolled.status_code == 200, rolled.text
        assert rolled.json()["current"] is None
        assert rolled.json()["plcWrite"] is False
        empty = client.post("/api/firmware/rollback", json={}, headers=HEADERS)
        assert empty.status_code == 400
        exported = client.get("/api/firmware/export")
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("application/zip")
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["product"] == "bird-dog"
            assert manifest["network"] == "none"
            assert manifest["writes"] == "refused"
        manifest_file = client.get("/api/firmware/manifest")
        assert manifest_file.status_code == 200
        body = json.loads(manifest_file.content)
        assert body["kind"] == "update-manifest"
        assert body["network"] == "none"


def test_firmware_accepts_a_plc_bench_wheel_without_running_it(tmp_path: Path):
    app = create_app(Config(), db_path=tmp_path / "sessions", poll=False)
    blob = _zip(
        {
            "plc_bench-0.3.0.dist-info/METADATA": "Name: plc-bench\nVersion: 9.9.9\n",
            "plc_bench-0.3.0.dist-info/WHEEL": "Wheel-Version: 1.0\n",
        }
    )
    with TestClient(app) as client:
        client.get("/")
        staged = _upload(client, blob, "plc_bench-9.9.9-py3-none-any.whl")
        assert staged.status_code == 200, staged.text
        assert staged.json()["package"]["product"] == "plc-bench"
        assert staged.json()["package"]["version"] == "9.9.9"
        applied = client.post(
            "/api/firmware/apply",
            json={"id": staged.json()["package"]["id"]},
            headers=HEADERS,
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["command"].startswith("pip install --no-index --no-deps ")
        assert "does not run it" in " ".join(applied.json()["steps"])


def test_firmware_rejects_a_tar_with_an_unsafe_path(tmp_path: Path):
    app = create_app(Config(), db_path=tmp_path / "sessions", poll=False)
    payload = b'{"product":"bird-dog","version":"1.0.0"}'
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo(name="../escape.json")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    with TestClient(app) as client:
        client.get("/")
        refused = _upload(client, buffer.getvalue(), "escape.tar.gz")
        assert refused.status_code == 400
        assert "unsafe" in refused.json()["error"].lower()
