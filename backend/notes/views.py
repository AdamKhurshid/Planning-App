"""Notes API: CRUD + image uploads (with mandatory alt text) + the AI
section (Memory / Chat notes synthesized from the agent's data)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.core.files.storage import default_storage
from django.utils import timezone
from rest_framework import parsers, status
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from agent import service as agent_service
from agent.store import data_dir, read_json
from .models import Note
from .serializers import NoteSerializer

ALLOWED_IMAGE_TYPES = {"image/png": ".png", "image/jpeg": ".jpg",
                       "image/gif": ".gif", "image/webp": ".webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024


MIGRATE_HINT = (
    "The notes tables are not in the database yet. "
    "Stop the server and run: python manage.py migrate")


def _guard_db(handler):
    """Notes needs its table; if migrations were never applied after an
    update, answer with the fix instead of a raw 500/traceback."""

    def wrapped(*args, **kwargs):
        from django.db.utils import OperationalError
        try:
            return handler(*args, **kwargs)
        except OperationalError as exc:
            if "no such table" in str(exc):
                return Response({"error": MIGRATE_HINT}, status=503)
            raise
    wrapped.__name__ = handler.__name__
    return wrapped


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
@_guard_db
def notes(request):
    if request.method == "GET":
        qs = Note.objects.filter(owner=request.user)
        category = (request.query_params.get("category") or "").strip()
        query = (request.query_params.get("q") or "").strip()
        if category:
            qs = qs.filter(category=category)
        if query:
            qs = qs.filter(title__icontains=query) | qs.filter(body__icontains=query)
        return Response({"notes": NoteSerializer(qs[:200], many=True).data})
    serializer = NoteSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    note = serializer.save(owner=request.user)
    return Response({"note": NoteSerializer(note).data}, status=status.HTTP_201_CREATED)


@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
@_guard_db
def note_detail(request, note_id: int):
    note = Note.objects.filter(owner=request.user, pk=note_id).first()
    if not note:
        return Response({"error": "no such note"}, status=404)
    if request.method == "GET":
        return Response({"note": NoteSerializer(note).data})
    if request.method == "DELETE":
        note.delete()  # soft delete — recoverable via admin
        return Response({"ok": True})
    serializer = NoteSerializer(note, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    note = serializer.save()
    return Response({"note": NoteSerializer(note).data})


@api_view(["POST"])
@parser_classes([parsers.MultiPartParser])
@permission_classes([IsAuthenticated])
def upload_image(request):
    """Upload one picture for a note; alt text is required so the Markdown
    stays accessible. Returns the URL to embed as ![alt](<url>)."""
    image = request.FILES.get("image")
    alt = (request.data.get("alt") or "").strip()
    if not image:
        return Response({"error": "image file required"}, status=400)
    if not alt:
        return Response({"error": "alt text required — describe the picture"},
                        status=400)
    content_type = getattr(image, "content_type", "") or ""
    ext = ALLOWED_IMAGE_TYPES.get(content_type)
    if not ext:
        return Response({"error": "png, jpg, gif or webp only"}, status=400)
    if image.size > MAX_IMAGE_BYTES:
        return Response({"error": "image larger than 5 MB"}, status=400)
    name = f"notes/{uuid.uuid4().hex[:12]}{ext}"
    saved = default_storage.save(name, image)
    url = f"{settings.MEDIA_URL}{saved}"
    return Response({"ok": True, "url": url, "alt": alt[:300]}, status=201)


def _memory_markdown(user) -> str:
    entries = agent_service.memory_entries(user)
    base = agent_service._base_memory(user)  # noqa: SLF001 — same codebase
    lines = [f"# AI · Memory", "",
             "> Auto-synced from the Tempo agent. Cleared via Agent ▸ Clear memory.",
             "", "## Base memory", "", base, ""]
    if entries:
        lines += ["## Remembered notes", ""]
        lines += [f"- **{e['ts'][:10]}** — {e['note']}" for e in reversed(entries[-100:])]
    else:
        lines += ["## Remembered notes", "", "_No remembered notes yet._"]
    return "\n".join(lines)


def _chat_markdown() -> str:
    conv = read_json(data_dir() / "conversations" / "active.json", {"messages": []})
    lines = ["# AI · Chat", "",
             "> Live transcript of the current agent conversation.",
             ""]
    for m in conv.get("messages", []):
        who = "🧑 You" if m["role"] == "user" else "🤖 Tempo"
        lines.append(f"### {who} · {m.get('ts', '')[:16].replace('T', ' ')}")
        lines.append("")
        if m.get("content"):
            lines.append(m["content"])
        for call in m.get("tool_calls") or []:
            mark = "✗" if call.get("ok") is False else "✓"
            dup = " *(duplicate — skipped)*" if call.get("duplicate") else ""
            lines.append(f"- {mark} `{call.get('tool')}` — {call.get('summary', '')}{dup}")
            if call.get("error"):
                lines.append(f"  - ⚠ {call['error']}")
        lines.append("")
    if len(lines) == 5:
        lines += ["_No conversation yet — say something to the agent._"]
    return "\n".join(lines)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def ai_notes(request):
    """The special AI section: auto-synced, read-only markdown notes."""
    memory_updated = ""
    mem_file = data_dir() / "memory.json"
    try:
        memory_updated = datetime.fromtimestamp(
            mem_file.stat().st_mtime, tz=dt_timezone.utc).isoformat(timespec="seconds")
    except OSError:
        pass
    chat_updated = ""
    chat_file = data_dir() / "conversations" / "active.json"
    try:
        chat_updated = datetime.fromtimestamp(
            chat_file.stat().st_mtime, tz=dt_timezone.utc).isoformat(timespec="seconds")
    except OSError:
        pass
    return Response({"notes": [
        {"id": "ai:memory", "title": "AI · Memory", "category": "ai",
         "body": _memory_markdown(request.user), "readonly": True,
         "updated_at": memory_updated},
        {"id": "ai:chat", "title": "AI · Chat", "category": "ai",
         "body": _chat_markdown(), "readonly": True,
         "updated_at": chat_updated},
    ]})
