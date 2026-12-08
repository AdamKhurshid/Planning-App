"""The agent's planner tools: JSON schemas (both for Ollama native tool
calling and for the JSON-fallback protocol) plus direct-ORM executors.

Every write tool goes through the same validation the public API uses
(serializers / model.clean), so the agent can never write data the user
couldn't have written through the UI themselves.
"""
from __future__ import annotations

import re

from datetime import date, datetime, timedelta

from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.models import Profile
from common.models import Priority
from planner.models import Event, Holiday, Task, TimeBlock
from planner import prayer as prayer_mod
from planner import holidays as holidays_mod
from projects.models import Project, Section

RESULT_NOTE_CAP = 3000  # keep one result from blowing the context window


def _profile(user):
    profile, _ = Profile.objects.get_or_create(user=user)
    return profile


def _tz(profile):
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(profile.timezone or "UTC")
    except Exception:
        return ZoneInfo("UTC")


def _local_day(profile):
    return timezone.localtime().astimezone(_tz(profile)).date()


def _parse_day(value, fallback: date) -> date:
    if not value:
        return fallback
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return fallback


def _dt(day: date, hhmm: str | None, fallback_dt: datetime, tz) -> datetime:
    if not hhmm:
        return fallback_dt
    try:
        hour, minute = map(int, str(hhmm).split(":")[:2])
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
    except (ValueError, TypeError):
        return fallback_dt


def _clip(text, cap=RESULT_NOTE_CAP):
    text = str(text)
    return text if len(text) <= cap else text[:cap] + "…(truncated)"


# ---------------------------------------------------------------- summaries

def _task_row(t: Task) -> dict:
    return {"task_id": t.pk, "title": t.title, "priority": t.priority,
            "estimated_minutes": t.estimated_minutes, "deadline": t.deadline,
            "scheduled_date": t.scheduled_date, "done": t.is_completed,
            "project": t.project.title if t.project_id else ""}


# ---------------------------------------------------------------- executors

def create_task(user, args: dict) -> dict:
    title = (args.get("title") or "").strip()
    if not title:
        return {"ok": False, "error": "create_task needs a title."}
    task = Task(owner=user, title=title[:200])
    task.estimated_minutes = max(5, int(args.get("estimated_minutes") or 30))
    if args.get("priority") in Priority.values:
        task.priority = args["priority"]
    if args.get("description"):
        task.description = str(args["description"])[:2000]
    if args.get("deadline"):
        day = _parse_day(args["deadline"], None)
        if day:
            task.deadline = _dt(day, args.get("deadline_time"),
                                datetime(day.year, day.month, day.day, 23, 59,
                                         tzinfo=_tz(_profile(user))),
                                _tz(_profile(user)))
    if args.get("preferred_time"):
        task.preferred_time = str(args["preferred_time"])[:5]
    if args.get("recurrence_rule"):
        task.recurrence_rule = str(args["recurrence_rule"])[:200]
    proj_title = (args.get("project") or "").strip()
    if proj_title:
        project = Project.objects.filter(owner=user, title__iexact=proj_title).first()
        if not project:
            return {"ok": False, "error": f"no project named '{proj_title}'. Create it first."}
        task.project = project
    try:
        task.full_clean(exclude=["owner"])
        task.save()
    except ValidationError as exc:
        return {"ok": False, "error": "; ".join(exc.messages)}
    from planner.recurring_tasks import materialize_recurring_task
    if task.recurrence_rule:
        materialize_recurring_task(task, _profile(user).timezone or "UTC")
    return {"ok": True, "result": _task_row(task)}


def complete_task(user, args: dict) -> dict:
    task = Task.objects.filter(owner=user, pk=args.get("task_id")).first()
    if not task:
        return {"ok": False, "error": f"no task #{args.get('task_id')}."}
    task.completed_at = None if args.get("uncomplete") else timezone.now()
    task.save(update_fields=["completed_at"])
    return {"ok": True, "result": {"task_id": task.pk, "title": task.title,
                                   "done": task.is_completed}}


def create_event(user, args: dict) -> dict:
    title = (args.get("title") or "").strip()
    if not title:
        return {"ok": False, "error": "create_event needs a title."}
    profile = _profile(user)
    tz = _tz(profile)
    if not args.get("start_time"):
        return {"ok": False, "error": "create_event needs start_time as HH:MM."}
    day = _parse_day(args.get("date"), _local_day(profile))
    start = _dt(day, args["start_time"], None, tz)
    if start is None:
        return {"ok": False, "error": "create_event needs start_time as HH:MM."}
    minutes = max(5, int(args.get("minutes") or 60))
    event = Event(owner=user, title=title[:200], start=start,
                  end=start + timedelta(minutes=minutes),
                  all_day=bool(args.get("all_day")),
                  location=str(args.get("location") or "")[:200],
                  description=str(args.get("description") or "")[:2000],
                  category=str(args.get("category") or "")[:50])
    try:
        event.full_clean(exclude=["owner"])
        event.save()
    except ValidationError as exc:
        return {"ok": False, "error": "; ".join(exc.messages)}
    return {"ok": True, "result": {"event_id": event.pk, "title": event.title,
                                   "date": str(day),
                                   "start": event.start.isoformat(),
                                   "end": event.end.isoformat()}}


def create_project(user, args: dict) -> dict:
    title = (args.get("title") or "").strip()
    if not title:
        return {"ok": False, "error": "create_project needs a title."}
    if Project.objects.filter(owner=user, title__iexact=title).exists():
        return {"ok": False, "error": f"project '{title}' already exists."}
    project = Project(owner=user, title=title[:200],
                      description=str(args.get("description") or "")[:2000])
    if args.get("priority") in Priority.values:
        project.priority = args["priority"]
    try:
        project.full_clean(exclude=["owner"])
        project.save()
    except ValidationError as exc:
        return {"ok": False, "error": "; ".join(exc.messages)}
    return {"ok": True, "result": {"project_id": project.pk, "title": project.title}}


def schedule_task(user, args: dict) -> dict:
    """Put a task onto the calendar as a TimeBlock at a specific time."""
    task = Task.objects.filter(owner=user, pk=args.get("task_id")).first()
    if not task:
        return {"ok": False, "error": f"no task #{args.get('task_id')}."}
    profile = _profile(user)
    tz = _tz(profile)
    day = _parse_day(args.get("date"), _local_day(profile))
    start = _dt(day, args.get("start_time") or "09:00", None, tz)
    if start is None:
        return {"ok": False, "error": "schedule_task needs start_time as HH:MM."}
    minutes = max(5, int(args.get("minutes") or task.estimated_minutes or 60))
    block = TimeBlock(owner=user, task=task, start=start,
                      end=start + timedelta(minutes=minutes),
                      source=TimeBlock.Source.MANUAL)
    try:
        block.full_clean(exclude=["owner"])
        block.save()
    except ValidationError as exc:
        return {"ok": False, "error": "; ".join(exc.messages)}
    return {"ok": True, "result": {"block_id": block.pk, "task_id": task.pk,
                                   "title": task.title,
                                   "start": block.start.isoformat(),
                                   "end": block.end.isoformat()}}


def list_tasks(user, args: dict) -> dict:
    qs = Task.objects.filter(owner=user)
    if args.get("include_done") is not True:
        qs = qs.filter(completed_at__isnull=True)
    rows = []
    for t in qs.select_related("project")[: int(args.get("limit") or 40)]:
        row = _task_row(t)
        row["blocks"] = [b.start.isoformat() for b in t.blocks.all()[:5]]
        rows.append(row)
    return {"ok": True, "result": {"count": len(rows), "tasks": rows}}


def search_tasks(user, args: dict) -> dict:
    query = (args.get("query") or "").strip()
    qs = Task.objects.filter(owner=user, title__icontains=query)
    rows = [_task_row(t) for t in qs[: int(args.get("limit") or 20)]]
    return {"ok": True, "result": {"count": len(rows), "tasks": rows}}


def list_events(user, args: dict) -> dict:
    profile = _profile(user)
    day = _local_day(profile)
    start_day = _parse_day(args.get("start_date"), day)
    end_day = _parse_day(args.get("end_date"), start_day + timedelta(days=7))
    lo = datetime(start_day.year, start_day.month, start_day.day,
                  tzinfo=_tz(profile))
    hi = datetime(end_day.year, end_day.month, end_day.day,
                  23, 59, tzinfo=_tz(profile))
    events = Event.objects.filter(owner=user, start__gte=lo, start__lte=hi,
                                  deleted_at__isnull=True).order_by("start")
    rows = [{"event_id": e.pk, "title": e.title, "start": e.start.isoformat(),
             "end": e.end.isoformat(), "all_day": e.all_day,
             "location": e.location} for e in events[:40]]
    return {"ok": True, "result": {"start": str(start_day), "end": str(end_day),
                                   "count": len(rows), "events": rows}}


def list_projects(user, args: dict) -> dict:
    rows = [{"project_id": p.pk, "title": p.title, "status": p.status,
             "priority": p.priority,
             "open_tasks": p.tasks.filter(completed_at__isnull=True).count()}
            for p in Project.objects.filter(owner=user)[:30]]
    return {"ok": True, "result": {"count": len(rows), "projects": rows}}


def get_prayer_times(user, args: dict) -> dict:
    profile = _profile(user)
    if profile.latitude is None or profile.longitude is None:
        return {"ok": False, "error": "set your location in Settings first."}
    day = _parse_day(args.get("date"), _local_day(profile))
    try:
        times = prayer_mod.calculate_prayer_times(
            day, profile.latitude, profile.longitude, _tz(profile),
            profile.prayer_method or "MWL", profile.asr_madhab or "standard",
            profile.elevation or 0.0, profile.prayer_offsets or {})
    except (ValueError, TypeError) as exc:
        return {"ok": False, "error": str(exc)}
    times_map = {w["name"]: w["start"].strftime("%H:%M")
                 for w in times if hasattr(w.get("start"), "strftime")}
    return {"ok": True, "result": {"date": str(day), "times": times_map}}


def search_holidays(user, args: dict) -> dict:
    profile = _profile(user)
    day = _local_day(profile)
    start = _parse_day(args.get("start_date"), day)
    end = _parse_day(args.get("end_date"), start + timedelta(days=365))
    try:
        items = holidays_mod.holidays_in_range(user, profile, start, end)
    except holidays_mod.FeedUnavailable as exc:
        return {"ok": False, "error": f"holiday feed unavailable: {exc}"}
    rows = [{"date": str(h.date), "name": h.name} for h in items[:40]]
    return {"ok": True, "result": {"count": len(rows), "holidays": rows}}


def remember(user, args: dict) -> dict:
    from . import service
    note = (args.get("note") or "").strip()
    if not note:
        return {"ok": False, "error": "remember needs a note."}
    entry = service.add_memory_entry(user, note[:1000])
    return {"ok": True, "result": {"entry_id": entry["id"], "note": entry["note"]}}


def search_memory(user, args: dict) -> dict:
    from . import service
    query = (args.get("query") or "").strip().lower()
    entries = service.memory_entries(user)
    hits = [e for e in entries
            if not query or query in e["note"].lower()][: int(args.get("limit") or 10)]
    # the small model often reaches for this tool when it actually wants
    # tasks or events — the result text is where it can be corrected
    return {"ok": True,
            "result": {"count": len(hits), "entries": hits,
                       "note": "search_memory covers SAVED MEMORIES only. "
                               "For calendar tasks use search_tasks/list_tasks; "
                               "for events use list_events."}}


EXECUTORS = {
    "create_task": create_task, "complete_task": complete_task,
    "create_event": create_event, "create_project": create_project,
    "schedule_task": schedule_task, "list_tasks": list_tasks,
    "search_tasks": search_tasks, "list_events": list_events,
    "list_projects": list_projects, "get_prayer_times": get_prayer_times,
    "search_holidays": search_holidays, "remember": remember,
    "search_memory": search_memory,
}


def _schema(name: str, description: str, properties: dict, required: list) -> dict:
    return {"type": "function", "function": {"name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": required, "additionalProperties": False}}}


SPECS = [
    _schema("create_task", "Create a to-do (optionally with deadline, priority, "
            "project, preferred time, or RRULE recurrence).", {
                "title": {"type": "string"},
                "estimated_minutes": {"type": "integer"},
                "priority": {"type": "string", "enum": ["low", "medium", "high", "urgent"]},
                "deadline": {"type": "string", "description": "ISO date YYYY-MM-DD"},
                "deadline_time": {"type": "string", "description": "HH:MM"},
                "description": {"type": "string"},
                "project": {"type": "string", "description": "exact existing project title"},
                "preferred_time": {"type": "string", "description": "HH:MM, for recurring tasks"},
                "recurrence_rule": {"type": "string", "description": "RFC-5545 RRULE, e.g. FREQ=DAILY;COUNT=5"},
            }, ["title"]),
    _schema("complete_task", "Mark a task done (or uncomplete).",
            {"task_id": {"type": "integer"}, "uncomplete": {"type": "boolean"}},
            ["task_id"]),
    _schema("create_event", "Create a fixed calendar event.",
            {"title": {"type": "string"}, "date": {"type": "string"},
             "start_time": {"type": "string", "description": "HH:MM"},
             "minutes": {"type": "integer"}, "all_day": {"type": "boolean"},
             "location": {"type": "string"}, "description": {"type": "string"},
             "category": {"type": "string"}},
            ["title", "date", "start_time"]),
    _schema("create_project", "Create a project.",
            {"title": {"type": "string"}, "description": {"type": "string"},
             "priority": {"type": "string", "enum": ["low", "medium", "high", "urgent"]}},
            ["title"]),
    _schema("schedule_task", "Place an existing task on the calendar at a time.",
            {"task_id": {"type": "integer"}, "date": {"type": "string"},
             "start_time": {"type": "string", "description": "HH:MM"},
             "minutes": {"type": "integer"}},
            ["task_id", "date", "start_time"]),
    _schema("list_tasks", "List open (or all) tasks.",
            {"limit": {"type": "integer"}, "include_done": {"type": "boolean"}}, []),
    _schema("search_tasks", "Search tasks by title substring.",
            {"query": {"type": "string"}, "limit": {"type": "integer"}}, ["query"]),
    _schema("list_events", "List calendar events between two dates (inclusive).",
            {"start_date": {"type": "string", "description": "YYYY-MM-DD"},
             "end_date": {"type": "string", "description": "YYYY-MM-DD"}},
            ["start_date", "end_date"]),
    _schema("list_projects", "List projects with open-task counts.", {}, []),
    _schema("get_prayer_times", "Prayer times for a day at the profile location.",
            {"date": {"type": "string"}}, []),
    _schema("search_holidays", "Holidays between two dates for the profile country.",
            {"start_date": {"type": "string"}, "end_date": {"type": "string"}}, []),
    _schema("remember", "Save a lasting memory note about the user or how they work.",
            {"note": {"type": "string"}}, ["note"]),
    _schema("search_memory", "Search saved memory notes.",
            {"query": {"type": "string"}, "limit": {"type": "integer"}}, []),
]



# --- argument repair -------------------------------------------------------
# The small local model frequently hallucinates parameter names ("type",
# "start_date" on a tool that only takes query/limit). A hard "unknown
# argument" error makes it retry and often loop, so calls that CAN be
# interpreted get repaired here: obvious synonyms are renamed to the real
# parameter, camelCase is normalized, nulls are dropped, and anything
# unmappable is dropped with a note the model sees in its tool result.
_SYNONYMS = {
    "query":  ["q", "search", "search_term", "term", "keyword", "keywords",
               "text", "filter", "pattern", "substring", "name_filter",
               "search_query", "title_query"],
    "limit":  ["max_results", "count", "n", "top", "num", "num_results",
               "size", "per_page", "max", "results_limit", "max_items", "take"],
    "title":  ["name", "task", "task_name", "subject", "heading", "summary",
               "label"],
    "notes":  ["description", "details", "content", "text", "body", "comment",
               "info", "note_text"],
    "body":   ["description", "details", "content", "text", "comment", "info"],
    "note":   ["text", "content", "memory", "info", "description", "body"],
    "task_id": ["id", "task", "taskid", "task_pk", "taskid"],
    "note_id": ["id", "note", "noteid"],
    "event_id": ["id", "event", "eventid"],
    "project_id": ["id", "project", "projectid"],
    "date":   ["day", "on", "when", "for_date", "target_date", "due_date"],
    "start_date": ["from", "from_date", "begin", "begin_date", "start",
                   "beginning", "startday"],
    "end_date": ["to", "until", "until_date", "end", "through", "finish",
                 "endday"],
    "start_time": ["time", "at", "from_time", "begin_time", "start"],
    "minutes": ["duration", "duration_minutes", "length", "length_minutes",
                "blocks"],
    "estimated_minutes": ["minutes", "duration", "duration_minutes",
                          "estimate", "est_minutes", "time_estimate", "length"],
    "include_done": ["show_done", "with_done", "all", "done", "completed"],
    "priority": ["importance", "prio", "urgency", "level"],
    "category": ["type", "cat", "group", "kind", "tag"],
    "location": ["place", "where", "venue"],
}

_CAMEL = re.compile(r"[a-z0-9]([A-Z])")


def _snake_key(key: str) -> str:
    """maxResults -> max_results, taskID -> task_id, ' Title ' -> title."""
    key = key.strip().replace(" ", "_")
    key = _CAMEL.sub(lambda m: m.group(0)[:-1] + "_" + m.group(1), key)
    key = key.lower()
    return re.sub(r"_i_d$", "_id", key)


def _arg_types(name: str) -> dict:
    for spec in SPECS:
        if spec["function"]["name"] == name:
            props = spec["function"]["parameters"]["properties"]
            return {k: v.get("type") for k, v in props.items()}
    return {}


def _repair_arguments(name: str, arguments):
    """Return (clean arguments, list of human-readable fix notes)."""
    valid = _arg_names(name)
    args = dict(arguments or {})
    if not valid:
        return args, []
    notes = []

    # model sometimes re-wraps the call: {"tool": ..., "arguments": {...}}
    if set(args) == {"tool", "arguments"} and isinstance(args.get("arguments"), dict):
        args = dict(args["arguments"])
        notes.append("unwrapped nested tool-call JSON")

    cleaned = {}
    for raw_key, value in args.items():
        key = _snake_key(str(raw_key))
        if value is None or (isinstance(value, str) and not value.strip()):
            notes.append(f"dropped empty {key}")
            continue
        cleaned[key] = value

    repaired = {}
    for key, value in cleaned.items():
        if key in valid:
            if key in repaired:
                notes.append(f"dropped extra {key}")
            else:
                repaired[key] = value
            continue
        target = None
        for cand in valid:  # spec order decides when a synonym fits two params
            if cand not in repaired and key in _SYNONYMS.get(cand, []):
                target = cand
                break
        if target:
            repaired[target] = value
            notes.append(f"{key} → {target}")
        else:
            notes.append(f"dropped unsupported {key}")

    types = _arg_types(name)
    for key in list(repaired):
        kind = types.get(key)
        value = repaired[key]
        if kind == "integer" and isinstance(value, str):
            m = re.fullmatch(r"\s*(\d+)\s*", value)
            if m:
                repaired[key] = int(m.group(1))
            else:
                notes.append(f"dropped non-numeric {key}")
                repaired.pop(key)
        elif kind == "boolean" and isinstance(value, str):
            low = value.strip().lower()
            if low in ("true", "yes", "y", "1"):
                repaired[key] = True
            elif low in ("false", "no", "n", "0"):
                repaired[key] = False
            else:
                notes.append(f"dropped non-boolean {key}")
                repaired.pop(key)
    return repaired, notes


def run_tool(user, name: str, arguments: dict) -> dict:
    executor = EXECUTORS.get(name)
    if not executor:
        return {"ok": False,
                "error": f"Unknown tool '{name}'. Available: {', '.join(sorted(EXECUTORS))}."}
    arguments, fixes = _repair_arguments(name, arguments)
    bad = set(arguments) - set(_arg_names(name))
    if bad:
        return {"ok": False, "error": f"Unknown argument(s): {', '.join(sorted(bad))}. "
                f"Valid: {', '.join(_arg_names(name))}."}
    # repair drops junk, which can leave required parameters missing —
    # give the model a precise retry signal instead of a degraded result
    missing = [req for req in _required_names(name) if req not in arguments]
    if missing:
        return {"ok": False, "error": f"Missing required argument(s): {', '.join(missing)}. "
                f"Valid: {', '.join(_arg_names(name))}."}
    try:
        outcome = executor(user, arguments)
    except Exception as exc:  # never let one tool crash the turn
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if fixes and outcome.get("ok"):
        outcome["auto_fixed"] = fixes
    return outcome


def owner_user():
    """The app's single owner user (created at first login), or None if
    nobody has logged in yet. The MCP server scopes every tool call to
    this user — there is exactly one owner in this app."""
    from django.conf import settings
    from django.contrib.auth import get_user_model
    return get_user_model().objects.filter(
        username=settings.TEMPO_USERNAME).first()


def tool_specs() -> list:
    """The SPECS schemas re-shaped for MCP tools/list responses:
    name/description/inputSchema instead of the OpenAI wrapper."""
    return [{"name": s["function"]["name"],
             "description": s["function"]["description"],
             "inputSchema": s["function"]["parameters"]}
            for s in SPECS]


def _arg_names(name: str) -> list:
    for spec in SPECS:
        if spec["function"]["name"] == name:
            return list(spec["function"]["parameters"]["properties"])
    return []


def _required_names(name: str) -> list:
    for spec in SPECS:
        if spec["function"]["name"] == name:
            return list(spec["function"]["parameters"].get("required") or [])
    return []
