from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

_MODEL_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")

_PREFERRED = ("qwen2.5-coder:14b", "qwen2.5-coder:7b", "qwen2.5-coder:latest")
_cache: dict[str, tuple[float, list[str] | None]] = {}


class OllamaOffline(Exception):
    """The local Ollama server is not accepting connections."""


class OllamaError(Exception):
    """Ollama answered, but the reply could not be used."""


def normalize_endpoint(url: str) -> str:
    raw = (url or "").strip() or "http://127.0.0.1:11434"
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or host not in {"127.0.0.1", "localhost", "::1"}:
        return "http://127.0.0.1:11434"
    return raw.rstrip("/")


def endpoint_from(config) -> str:
    env = os.environ.get("OLLAMA_HOST") or os.environ.get("OLLAMA_URL") or ""
    return normalize_endpoint(env or getattr(config, "ollama_url", "") or "")


def list_models(endpoint: str, timeout: float = 0.6) -> list[str] | None:
    """Return installed model names, or None when Ollama is not reachable."""
    endpoint = normalize_endpoint(endpoint)
    cached = _cache.get(endpoint)
    now = time.time()
    if cached is not None:
        age = now - cached[0]
        limit = 3.0 if cached[1] is not None else 1.0
        if age < limit:
            return cached[1]
    try:
        with urllib.request.urlopen(endpoint + "/api/tags", timeout=timeout) as response:
            body = json.loads(response.read().decode())
        names = [str(item.get("name")) for item in body.get("models") or [] if item.get("name")]
    except Exception:
        names = None
    _cache[endpoint] = (now, names)
    return names


def clear_model_cache() -> None:
    _cache.clear()


def valid_model_name(name: str) -> bool:
    return bool(_MODEL_NAME.fullmatch(name))


def pick_model(models: list[str], preferred: str = "") -> str | None:
    if not models:
        return None
    ordered: list[str] = []
    for name in (preferred, os.environ.get("OLLAMA_MODEL", "")):
        if name and name not in ordered:
            ordered.append(name)
    ordered.extend(name for name in _PREFERRED if name not in ordered)
    for name in ordered:
        if name in models:
            return name
    for name in models:
        if name.split(":", 1)[0] == "qwen2.5-coder":
            return name
    return models[0]


def chat(endpoint: str, model: str, messages: list[dict], tools: list[dict], timeout: float = 120) -> dict:
    payload = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "stream": False,
        "options": {"temperature": 0.1},
    }
    request = urllib.request.Request(
        normalize_endpoint(endpoint) + "/api/chat",
        data=json.dumps(payload).encode(),
        headers={"content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise OllamaError(f"Ollama returned HTTP {exc.code}. {detail}".strip()) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise OllamaOffline("Ollama is not reachable on this computer.") from exc
    message = body.get("message")
    if not isinstance(message, dict):
        raise OllamaError("Ollama returned no message.")
    return message
