"""Ollama HTTP client: chat (non-streaming + streaming), model listing,
model switching, and the native-tool capability probe.

Everything environment-specific: TEMPO_OLLAMA_HOST (default 127.0.0.1:11434)
and TEMPO_OLLAMA_MODEL (the default when the user hasn't switched models in
the UI — the switch is persisted to the agent data dir, not the env).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .store import data_dir, read_json, write_json

DEFAULT_HOST = "http://127.0.0.1:11434"
DEFAULT_MODEL = "gemma3n:e4b"
CHAT_TIMEOUT = 180.0
LIST_TIMEOUT = 5.0
OPTIONS = {"temperature": 0.2, "num_predict": 400}


class OllamaError(Exception):
    """One of: connect (server down), model (missing model), http (other)."""

    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind = kind


def host() -> str:
    return os.environ.get("TEMPO_OLLAMA_HOST", DEFAULT_HOST).rstrip("/")


def default_model() -> str:
    return os.environ.get("TEMPO_OLLAMA_MODEL", DEFAULT_MODEL)


def active_model() -> str:
    """The model actually in use: UI switch wins over the env default."""
    stored = read_json(data_dir() / "settings.json", {})
    m = (stored.get("model") or "").strip()
    return m or default_model()


def set_model(name: str) -> None:
    write_json(data_dir() / "settings.json", {"model": name.strip()})


def _request(path: str, payload: dict | None, timeout: float):
    url = f"{host()}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode(errors="replace")[:300]
        except Exception:
            pass
        if "model" in body and ("not found" in body.lower() or "no such model" in body.lower()):
            raise OllamaError("model", f"model not found on the Ollama server: {body}") from exc
        raise OllamaError("http", f"Ollama HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise OllamaError("connect", f"cannot reach Ollama at {host()}: {exc.reason}") from exc


def list_models() -> list[dict]:
    """Everything `ollama list` would show: name + byte size per tag."""
    with _request("/api/tags", None, LIST_TIMEOUT) as resp:
        data = json.loads(resp.read().decode())
    return [
        {"name": m.get("name") or m.get("model", ""),
         "size": m.get("size") or 0,
         "family": (m.get("details") or {}).get("family", "")}
        for m in data.get("models", [])
    ]


def ping() -> dict:
    """Cheap server probe for /status: version + whether the model is pulled."""
    try:
        with _request("/api/version", None, LIST_TIMEOUT) as resp:
            version = json.loads(resp.read().decode()).get("version", "")
        names = {m["name"] for m in list_models()}
        model = active_model()
        return {"ok": True, "version": version, "model": model,
                "pulled": model in names, "models": len(names)}
    except OllamaError as exc:
        return {"ok": False, "error": exc.kind, "detail": str(exc)}


def _probe_file() -> bool:
    return data_dir() / "native_tools.json"


def native_tools_supported(model: str | None = None) -> bool:
    """Does this model's template carry the tools section? Cached per model —
    a probe failure sticks until the model is switched, so a server hiccup
    can't silently downgrade every turn to JSON mode (and vice versa)."""
    model = model or active_model()
    cache = read_json(_probe_file(), {})
    hit = cache.get(model)
    if isinstance(hit, bool):
        return hit
    supported = False
    try:
        with _request("/api/show", {"model": model}, LIST_TIMEOUT) as resp:
            info = json.loads(resp.read().decode())
        supported = "tools" in (info.get("template") or "")
    except (OllamaError, ValueError):
        supported = False
    cache[model] = supported
    write_json(_probe_file(), cache)
    return supported


def chat(messages: list[dict], tools: list[dict] | None = None,
         timeout: float = CHAT_TIMEOUT):
    """One /api/chat call.

    Returns a GENERATOR of chunk dicts ({"content", "tool_calls", "done"}).
    Callers that only want the final result should consume it with
    collect(). Streaming keeps the connection open so the view can push
    deltas out as they arrive; low temperature + a prediction cap keep
    small local models from rambling or echoing the system prompt."""
    payload: dict = {"model": active_model(), "messages": messages,
                     "stream": True, "options": OPTIONS}
    if tools:
        payload["tools"] = tools
    resp = _request("/api/chat", payload, timeout)
    try:
        for raw in resp:
            line = raw.decode(errors="replace").strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue  # partial line — skip; done chunk always arrives
            msg = data.get("message") or {}
            yield {"content": msg.get("content") or "",
                   "tool_calls": msg.get("tool_calls") or [],
                   "done": bool(data.get("done")),
                   "error": data.get("error")}
            if data.get("done"):
                break
    except urllib.error.URLError as exc:
        raise OllamaError("connect", f"stream interrupted: {exc.reason}") from exc
    finally:
        resp.close()


def collect(chunks) -> dict:
    """Consume a chat() generator into {"content", "tool_calls"}."""
    content_parts: list[str] = []
    tool_calls: list[dict] = []
    for chunk in chunks:
        if chunk.get("error"):
            raise OllamaError("http", str(chunk["error"]))
        if chunk.get("content"):
            content_parts.append(chunk["content"])
        for call in chunk.get("tool_calls") or []:
            tool_calls.append(call)
    return {"content": "".join(content_parts), "tool_calls": tool_calls}
