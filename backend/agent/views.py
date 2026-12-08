"""Agent API: status, messages, chat (blocking + streaming), undo, reset,
model list/switch, and memory clearing."""
from __future__ import annotations

import json

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from django.http import StreamingHttpResponse

from . import oc, service
from .store import data_dir


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def status(request):
    probe = oc.ping()
    mode = service.mode_for(request.user) if probe.get("ok") else "unknown"
    return Response({"model": oc.active_model(),
                     "env_default": oc.default_model(),
                     "mode": mode, "ollama": probe,
                     "memory_entries": len(service.memory_entries(request.user)),
                     "messages": len(service.load_conversation().get("messages", []))})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def messages(request):
    conv = service.load_conversation()
    undoable = [m["id"] for m in conv.get("messages", [])
                if m["role"] == "assistant" and m.get("backup")]
    return Response({"mode": conv.get("mode"), "messages": conv.get("messages", []),
                     "undoable_ids": undoable})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def chat(request):
    text = (request.data.get("message") or "").strip()
    if not text:
        return Response({"error": "empty message"}, status=400)
    if len(text) > 4000:
        return Response({"error": "message too long (max 4000 chars)"}, status=400)
    try:
        result = service.run_turn(request.user, text)
    except oc.OllamaError as exc:
        # Ollama down / model missing / GPU OOM — surface as clean JSON, never
        # a Django traceback page (the streaming endpoint does the same).
        return Response({"error": exc.kind, "detail": str(exc)}, status=502)
    return Response(result)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def chat_stream(request):
    """NDJSON stream: meta/delta/round_reset/thinking/tool/done/error events.
    Deltas arrive as the model generates so the UI can render live."""
    text = (request.data.get("message") or "").strip()
    if not text:
        return Response({"error": "empty message"}, status=400)
    if len(text) > 4000:
        return Response({"error": "message too long (max 4000 chars)"}, status=400)

    def gen():
        yield json.dumps({"type": "meta", "model": oc.active_model(),
                          "mode": service.mode_for(request.user)}) + "\n"
        try:
            for event in service.turn_rounds(request.user, text, stream=True):
                if event["type"] == service.TurnEvent.FINAL:
                    payload = dict(event)
                    payload["type"] = "done"
                    yield json.dumps(payload, default=str) + "\n"
                else:
                    yield json.dumps(event, default=str) + "\n"
        except oc.OllamaError as exc:
            yield json.dumps({"type": "error", "code": exc.kind,
                              "detail": str(exc)}) + "\n"
        except Exception as exc:  # pragma: no cover — turn errors must stream, not 500
            yield json.dumps({"type": "error", "code": "turn",
                              "detail": f"{type(exc).__name__}: {exc}"}) + "\n"

    response = StreamingHttpResponse(gen(), content_type="application/x-ndjson")
    response["X-Accel-Buffering"] = "no"
    response["Cache-Control"] = "no-cache"
    return response


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def undo(request):
    try:
        message_id = int(request.data.get("message_id"))
    except (TypeError, ValueError):
        return Response({"ok": False, "error": "message_id must be an integer"}, status=400)
    return Response(service.undo(request.user, message_id))


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def reset(request):
    service.reset_conversation()
    return Response({"ok": True, "messages": []})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def clear_memory(request):
    removed = service.clear_memory(request.user)
    return Response({"ok": True, "removed": removed})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def models(request):
    """Mirror of `ollama list` for the model-switcher dropdown."""
    try:
        listing = oc.list_models()
    except oc.OllamaError as exc:
        return Response({"error": exc.kind, "detail": str(exc),
                         "models": [], "active": oc.active_model()},
                        status=502)
    return Response({"models": listing, "active": oc.active_model(),
                     "env_default": oc.default_model()})


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def set_model(request):
    name = (request.data.get("model") or "").strip()
    if not name:
        return Response({"error": "model required"}, status=400)
    try:
        listing = oc.list_models()
    except oc.OllamaError as exc:
        return Response({"error": exc.kind, "detail": str(exc)}, status=502)
    if name not in {m["name"] for m in listing}:
        return Response({"error": "unknown model — pick one from the list"},
                        status=400)
    oc.set_model(name)
    # the capability probe is per-model — reset so the new model is probed
    probe = data_dir() / "native_tools.json"
    if probe.exists():
        probe.unlink()
    return Response({"ok": True, "active": name,
                     "mode": service.mode_for(request.user)})
