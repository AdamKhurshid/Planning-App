"""Rescue Gemma-4 native tool calls that Ollama's gemma4.go parser drops.

Why this exists
---------------
Gemma 4 emits native tool calls in its own syntax, e.g.:

    call:list_events{end_date:2026-11-15,start_date:2026-11-15}

Ollama's server-side parser (model/parsers/gemma4.go) quotes bare KEYS but
treats digits and '-' as JSON-literal starts, so a BARE date value is never
wrapped as a string. JSON decoding then reads `2026` and chokes on the
hyphen:

    level=WARN source=gemma4.go msg="gemma4 tool call parsing failed"
      error="invalid character '-' after object key:value pair\n
             repair failed to produce valid JSON arguments"

and the whole tool call is DROPPED before it ever reaches your app
(ollama/ollama issues #15445, #15241 — still reported on recent versions).

This module parses the `call:NAME{args}` syntax the way the MODEL writes it —
delimited strings (<|"|>...<|"|>), single- or double-quoted strings, and bare
values including dates — so your app can recover the dropped call itself.

Usage (inside backend/agent/service.py, native-mode branch of run_turn):

    from . import native_rescue
    ...
    calls = [...]  # existing extraction from result["tool_calls"]
    if not calls:
        calls = native_rescue.rescue_native_calls(result.get("content") or "")

Pure stdlib, no imports outside the standard library.
"""
from __future__ import annotations

import re

# "call:" prefix + tool name, then the argument block starts.
_CALL_RE = re.compile(r"call\s*:\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\{")
# Ollama's Gemma-4 string delimiter: <|"|>value<|"|>
_DELIM = '<|"|>'
_NUM_RE = re.compile(r"^-?\d+$")
_FLOAT_RE = re.compile(r"^-?\d+\.\d+$")


def _split_top_level(body: str) -> list[str]:
    """Split `k:v,k:v` on commas that are not inside quotes or nesting."""
    parts: list[str] = []
    depth = 0
    quote: str | None = None
    i = 0
    start = 0
    while i < len(body):
        ch = body[i]
        if quote == _DELIM:
            # Closing delimiter must be consumed atomically, else its inner
            # `"` would be mistaken for a plain quote start.
            if body.startswith(_DELIM, i):
                quote = None
                i += len(_DELIM) - 1
        elif ch in ("'", '"'):
            quote = ch
        elif body.startswith(_DELIM, i):
            quote = _DELIM
            i += len(_DELIM) - 1
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(body[start:i])
            start = i + 1
        i += 1
    parts.append(body[start:])
    return [p for p in (s.strip() for s in parts) if p]


def _coerce(value: str):
    """Bare values: numbers and literals typed, everything else — including
    dates like 2026-11-15 — kept as strings (tool schemas want strings)."""
    v = value.strip()
    if _NUM_RE.match(v):
        return int(v)
    if _FLOAT_RE.match(v):
        return float(v)
    low = v.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none"):
        return None
    return v


def _parse_pair(pair: str) -> tuple[str, object] | None:
    """Parse one `key:value` fragment; values may be delimited/quoted/bare."""
    quote: str | None = None
    depth = 0
    i = 0
    while i < len(pair):
        ch = pair[i]
        if quote == _DELIM:
            if pair.startswith(_DELIM, i):
                quote = None
                i += len(_DELIM) - 1
        elif ch in ("'", '"'):
            quote = ch
        elif pair.startswith(_DELIM, i):
            quote = _DELIM
            i += len(_DELIM) - 1
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        elif ch == ":" and depth == 0:
            key = pair[:i].strip().strip("'\"")
            raw = pair[i + 1:].strip()
            if not key:
                return None
            if raw.startswith(_DELIM) and raw.endswith(_DELIM) and len(raw) >= 2 * len(_DELIM):
                return key, raw[len(_DELIM):-len(_DELIM)]
            if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
                return key, raw[1:-1]
            if raw.startswith("{") or raw.startswith("["):
                try:
                    import json
                    return key, json.loads(raw)
                except ValueError:
                    return key, raw
            return key, _coerce(raw)
        i += 1
    return None


def _parse_args(body: str) -> dict:
    args: dict = {}
    for part in _split_top_level(body):
        kv = _parse_pair(part)
        if kv:
            args[kv[0]] = kv[1]
    return args


def _balanced_body(text: str, open_idx: int) -> str | None:
    """Return the {...} body starting at open_idx (which points at '{'),
    respecting quotes so braces inside strings don't end the scan."""
    depth = 0
    quote: str | None = None
    i = open_idx
    while i < len(text):
        ch = text[i]
        if quote == _DELIM:
            if text.startswith(_DELIM, i):
                quote = None
                i += len(_DELIM) - 1
        elif ch in ("'", '"'):
            quote = ch
        elif text.startswith(_DELIM, i):
            quote = _DELIM
            i += len(_DELIM) - 1
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1:i]
        i += 1
    return None


def rescue_native_calls(content: str) -> list[dict]:
    """Extract every `call:NAME{...}` directive from model content.

    Returns [{"name": str, "arguments": dict}, ...] in order of appearance;
    empty list when nothing (or nothing parseable) is present.
    """
    calls: list[dict] = []
    if not content or _CALL_RE.search(content) is None:
        return calls
    for m in _CALL_RE.finditer(content):
        body = _balanced_body(content, m.end() - 1)
        if body is None:
            continue
        calls.append({"name": m.group(1), "arguments": _parse_args(body)})
    return calls
