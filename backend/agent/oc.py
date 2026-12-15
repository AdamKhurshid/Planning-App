"""Model-server HTTP client: chat (non-streaming + streaming), model
listing, model switching, and the native-tool capability probe.

Two providers, selected with TEMPO_AGENT_PROVIDER (default "strata"):

* strata — a local OpenAI-compatible server (Strata). TEMPO_STRATA_HOST
  (default http://127.0.0.1:8080) and TEMPO_STRATA_MODEL (default
  qwen4-35b-a3b-ud-iq3_xxs); speaks /v1/chat/completions with SSE
  streaming and native tool calls.
* ollama — TEMPO_OLLAMA_HOST (default 127.0.0.1:11434),
  TEMPO_OLLAMA_MODEL (default gemma3n:e4b); speaks /api/chat.

The model actually in use: the UI switch wins over the env default (the
switch is persisted to the agent data dir, not the env). Both providers
yield chunks in the SAME shape ({"content", "tool_calls", "done",
"error"}), so the turn engine never knows which one is live."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .store import data_dir, read_json, write_json

DEFAULT_PROVIDER = "strata"
STRATA_HOST = "http://127.0.0.1:8080"
STRATA_MODEL = "qwen4-35b-a3b-ud-iq3_xxs"
OLLAMA_HOST = "http://127.0.0.1:11434"
OLLAMA_MODEL = "gemma3n:e4b"
CHAT_TIMEOUT = 180.0
LIST_TIMEOUT = 5.0
OPTIONS = {"temperature": 0.2, "num_predict": 400}


class OllamaError(Exception):
    """Provider error. One of: connect (server down), model (missing
    model), http (other). Name kept for backwards compatibility across
    the agent package."""

    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind = kind


def provider() -> str:
    """'strata' (OpenAI-compatible, the default) or 'ollama'."""
    p = os.environ.get("TEMPO_AGENT_PROVIDER", DEFAULT_PROVIDER).strip().lower()
    return "ollama" if p == "ollama" else "strata"


def host() -> str:
    if provider() == "ollama":
        return os.environ.get("TEMPO_OLLAMA_HOST", OLLAMA_HOST).rstrip("/")
    return os.environ.get("TEMPO_STRATA_HOST", STRATA_HOST).rstrip("/")


def default_model() -> str:
    if provider() == "ollama":
        return os.environ.get("TEMPO_OLLAMA_MODEL", OLLAMA_MODEL)
    return os.environ.get("TEMPO_STRATA_MODEL", STRATA_MODEL)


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
        lowered = body.lower()
        if "model" in lowered and ("not found" in lowered or "no such model" in lowered
                                   or "does not exist" in lowered):
            raise OllamaError("model",
                              f"model not found on the server at {host()}: {body}") from exc
        raise OllamaError("http",
                          f"the server at {host()} returned HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise OllamaError("connect",
                          f"cannot reach the model server at {host()}: {exc.reason}") from exc


def list_models() -> list[dict]:
    """Everything the server offers: name (+ byte size where reported) per
    model. OpenAI-compatible servers don't report sizes — they come back 0."""
    if provider() == "ollama":
        with _request("/api/tags", None, LIST_TIMEOUT) as resp:
            data = json.loads(resp.read().decode())
        return [
            {"name": m.get("name") or m.get("model", ""),
             "size": m.get("size") or 0,
             "family": (m.get("details") or {}).get("family", "")}
            for m in data.get("models", [])
        ]
    with _request("/v1/models", None, LIST_TIMEOUT) as resp:
        data = json.loads(resp.read().decode())
    return [
        {"name": m.get("id", ""), "size": 0,
         "family": m.get("owned_by") or provider()}
        for m in data.get("data", [])
    ]


def ping() -> dict:
    """Cheap server probe for /status: is the server up, is the active
    model available. `version` is Ollama-only (OpenAI-compatible servers
    don't expose one)."""
    model = active_model()
    try:
        if provider() == "ollama":
            with _request("/api/version", None, LIST_TIMEOUT) as resp:
                version = json.loads(resp.read().decode()).get("version", "")
        else:
            version = ""
        names = {m["name"] for m in list_models()}
        return {"ok": True, "provider": provider(), "version": version,
                "model": model, "pulled": model in names, "models": len(names)}
    except OllamaError as exc:
        return {"ok": False, "provider": provider(), "error": exc.kind,
                "detail": str(exc)}


def _probe_file():
    return data_dir() / "native_tools.json"


def native_tools_supported(model: str | None = None) -> bool:
    """Does the active provider/model speak the native tool protocol?

    OpenAI-compatible servers (Strata) do — /v1/chat/completions carries
    tool specs natively — so no probe is needed. For Ollama the model's
    template must contain a tools section; that is probed via /api/show
    and cached per model — a probe failure sticks until the model is
    switched, so a server hiccup can't silently downgrade every turn to
    JSON mode (and vice versa)."""
    if provider() != "ollama":
        return True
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
    """One model call against the active provider.

    Returns a GENERATOR of chunk dicts ({"content", "tool_calls", "done"}).
    Callers that only want the final result should consume it with
    collect(). Streaming keeps the connection open so the view can push
    deltas out as they arrive; low temperature + a prediction cap keep
    small local models from rambling or echoing the system prompt."""
    if provider() == "ollama":
        yield from _chat_ollama(messages, tools, timeout)
    else:
        yield from _chat_openai(messages, tools, timeout)


def _chat_ollama(messages: list[dict], tools: list[dict] | None,
                 timeout: float):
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


def _chat_openai(messages: list[dict], tools: list[dict] | None,
                 timeout: float):
    """/v1/chat/completions with SSE streaming. Tool calls arrive as
    incremental deltas (id/name once, arguments as JSON-string fragments);
    they are accumulated per index and emitted as one assembled call — in
    the same shape Ollama uses — on the chunk that ends the stream."""
    payload: dict = {"model": active_model(), "messages": messages,
                     "stream": True,
                     "temperature": OPTIONS["temperature"],
                     "max_tokens": OPTIONS["num_predict"]}
    if tools:
        payload["tools"] = tools
    resp = _request("/v1/chat/completions", payload, timeout)
    pending: dict = {}  # index -> {"name": str, "arguments": str}
    try:
        for raw in resp:
            line = raw.decode(errors="replace").strip()
            if not line.startswith("data:"):
                continue  # keep-alive comments and blank lines
            body = line[len("data:"):].strip()
            if body == "[DONE]":
                break
            try:
                data = json.loads(body)
            except ValueError:
                continue  # partial line — skip
            choices = data.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            delta = choice.get("delta") or {}
            for tc in delta.get("tool_calls") or []:
                slot = pending.setdefault(tc.get("index", 0),
                                          {"name": "", "arguments": ""})
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["arguments"] += fn["arguments"]
            finish = choice.get("finish_reason")
            content = delta.get("content") or ""
            # reasoning_content deltas (thinking models) are deliberately
            # dropped — the wire protocol has no channel for them.
            calls = []
            if finish:
                for slot in pending.values():
                    try:
                        args = json.loads(slot["arguments"]) if slot["arguments"] else {}
                    except ValueError:
                        args = {}
                    if not isinstance(args, dict):
                        args = {}
                    calls.append({"function": {"name": slot["name"],
                                               "arguments": args}})
                pending = {}
            yield {"content": content, "tool_calls": calls,
                   "done": bool(finish), "error": data.get("error")}
            if finish:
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