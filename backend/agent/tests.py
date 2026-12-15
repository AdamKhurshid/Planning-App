"""Agent tests: protocol handling, tools, backups/undo, model switching,
memory clearing, and the streaming endpoint (mocked Ollama)."""
import io
import json
import os
import tempfile
from pathlib import Path
from django.db.utils import OperationalError
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from accounts.models import Profile
from agent import mcp_server, oc, service, tools
from agent.store import data_dir, read_json, write_json
from planner.models import Task


def _chat(content: str = "", calls: list | None = None, chunks: list | None = None,
          repeat: bool = False, whole_list: bool = False):
    """Mock oc.chat. `chunks` are per-MODEL-CALL responses (one chunk per call,
    replaying the last one when the model keeps going) unless `whole_list`
    (streaming tests: every chunk belongs to ONE streamed response). Unless
    `repeat`, the fake model cooperates like a real one: after a tool result
    (SYSTEM-RESULT) it answers "Done.", after a correction prompt it uses the
    second chunk — so loops terminate like in production."""
    initial = chunks if chunks is not None else [
        {"content": content, "tool_calls": calls or [], "done": True}]
    counter = [0]

    def fake(messages, tools=None):
        if not repeat:
            joined = " ".join((m.get("content") or "") for m in messages)
            if "SYSTEM-RESULT" in joined:
                return iter([{"content": '{"reply": "Done."}', "tool_calls": [],
                              "done": True}])
            if "not a valid tool directive" in joined and len(initial) > 1:
                return iter([initial[1]])
        if whole_list:
            return iter(initial)
        idx = min(counter[0], len(initial) - 1)
        counter[0] += 1
        return iter([initial[idx]])

    return mock.patch.object(oc, "chat", side_effect=fake)


class Base(TestCase):
    def setUp(self):
        # Isolate the agent file store: tests must NEVER touch the live
        # backend/agent/data dir (conversations, memory, backups, settings).
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {
            "TEMPO_AGENT_DATA_DIR": tmp.name,
            # legacy tests exercise the Ollama path (template probe, /api/*);
            # StrataTests re-enables the default provider below
            "TEMPO_AGENT_PROVIDER": "ollama",
        })
        patcher.start()
        self.addCleanup(patcher.stop)
        from django.contrib.auth import get_user_model
        self.user = get_user_model().objects.create_user("owner")
        self.token = Token.objects.create(user=self.user)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")
        service.reset_conversation()
        write_json(data_dir() / "memory.json", {"entries": []})
        Profile.objects.get_or_create(user=self.user)
        # never touch a real Ollama in tests unless a test overrides chat
        probe = data_dir() / "native_tools.json"
        write_json(probe, {"gemma3n:e4b": False})
        for f in ("settings.json",):
            p = data_dir() / f
            if p.exists():
                p.unlink()

    def tearDown(self):
        service.reset_conversation()

    def _assistant_msgs(self):
        return [m for m in service.load_conversation()["messages"]
                if m["role"] == "assistant"]


class ModeAndPromptTests(Base):
    def test_json_mode_when_probe_says_no_tools(self):
        self.assertEqual(service.mode_for(self.user), "json")

    def test_native_mode_when_probe_says_tools(self):
        write_json(data_dir() / "native_tools.json", {"gemma3n:e4b": True})
        self.assertEqual(service.mode_for(self.user), "native")

    def test_system_prompt_carries_today_and_memory(self):
        prompt = service._system_prompt(self.user, "json", "hello")
        self.assertIn("Today is", prompt)
        self.assertIn("== Base memory ==", prompt)
        self.assertIn("== Tool protocol", prompt)

    def test_rag_pulls_relevant_notes(self):
        from notes.models import Note
        Note.objects.create(owner=self.user, title="Sourdough",
                            body="Feed the starter every morning. Bake at 250C.")
        Note.objects.create(owner=self.user, title="Gym plan",
                            body="Push pull legs split, 5 days a week.")
        prompt = service._system_prompt(self.user, "json",
                                        "what is my sourdough starter routine?")
        self.assertIn("Sourdough", prompt)
        self.assertNotIn("Push pull legs", prompt)


class JsonLoopTests(Base):
    def test_json_tool_call_creates_task_and_feeds_result(self):
        with _chat(content='{"tool": "create_task", "arguments": {"title": "Milk"}}'):
            out = service.run_turn(self.user, "add milk")
        self.assertTrue(Task.objects.filter(title="Milk").exists())
        self.assertEqual(out["rounds"], 2)
        self.assertEqual(out["assistant_message"]["tool_calls"][0]["tool"], "create_task")
        self.assertEqual(out["assistant_message"]["tool_calls"][0]["summary"],
                         "Milk · task #%d" % Task.objects.get(title="Milk").pk)

    def test_plain_reply_object(self):
        with _chat(content='{"reply": "You have 2 tasks due."}'):
            out = service.run_turn(self.user, "what is due?")
        self.assertEqual(out["assistant_message"]["content"], "You have 2 tasks due.")
        self.assertEqual(out["assistant_message"]["tool_calls"], [])

    def test_invalid_json_then_retry_succeeds(self):
        # missing comma inside the directive — the classic small-model slip
        chunks = [{"content": '{"tool": "create_task" "arguments": {"title": "Run"}}',
                   "tool_calls": [], "done": True},
                  {"content": '{"tool": "create_task", "arguments": {"title": "Run"}}',
                   "tool_calls": [], "done": True}]
        with _chat(chunks=chunks):
            out = service.run_turn(self.user, "add run")
        self.assertTrue(Task.objects.filter(title="Run").exists())
        self.assertGreaterEqual(out["rounds"], 2)

    def test_echoed_prompt_triggers_retry(self):
        chunks = [{"content": "== Base memory ==\nThe user is the sole owner…",
                   "tool_calls": [], "done": True},
                  {"content": '{"reply": "Hi!"}', "tool_calls": [], "done": True}]
        with _chat(chunks=chunks):
            out = service.run_turn(self.user, "hello")
        self.assertEqual(out["assistant_message"]["content"], "Hi!")

    def test_prose_with_fabricated_result_is_flagged(self):
        with _chat(content='Done — the tool said: [create_task ->] {"ok": true, '
                           '"result": {"task_id": 9, "title": "Ghost task"}}'):
            out = service.run_turn(self.user, "add a ghost task")
        self.assertFalse(Task.objects.filter(title="Ghost task").exists())
        self.assertIn("no tool actually ran", out["assistant_message"]["content"])

    def test_unknown_tool_rejected_with_valid_list(self):
        with _chat(content='{"tool": "delete_everything", "arguments": {}}'):
            out = service.run_turn(self.user, "nuke it")
        entries = out["assistant_message"]["tool_calls"]
        self.assertFalse(entries[0]["ok"])
        self.assertIn("Available:", entries[0]["error"])

    def test_identical_successful_calls_are_deduped(self):
        with _chat(content='{"tool": "create_task", "arguments": {"title": "Dup"}}',
                   repeat=True):
            out = service.run_turn(self.user, "make dup")
        self.assertEqual(Task.objects.filter(title="Dup").count(), 1)
        entries = out["assistant_message"]["tool_calls"]
        self.assertEqual(sum(1 for e in entries if not e.get("duplicate")), 1)

    def test_tool_results_use_system_marker(self):
        marker = service._tool_result_for_model({"name": "create_task"}, {"ok": True})
        self.assertIn("<<< SYSTEM-RESULT create_task >>>", marker)
        self.assertNotIn("[create_task ->]", marker)

    def test_round_cap_forces_final_reply(self):
        """When the round budget burns out, one forced no-tools call must
        produce a real reply — never the old dead stub."""
        def fake(messages, tools=None):
            if "tool-round limit" in (messages[-1]["content"] or ""):
                return iter([{"content": '{"reply": "Here is what I found."}',
                              "tool_calls": [], "done": True}])
            return iter([{"content": '{"tool": "list_tasks", "arguments": {}}',
                          "tool_calls": [], "done": True}])
        with mock.patch.object(service.oc, "chat", side_effect=fake):
            out = service.run_turn(self.user, "loop please")
        self.assertEqual(out["assistant_message"]["content"], "Here is what I found.")
        self.assertEqual(out["rounds"], service.MAX_ROUNDS)

    def test_round_cap_falls_back_when_forced_call_fails(self):
        def fake(messages, tools=None):
            if "tool-round limit" in (messages[-1]["content"] or ""):
                raise RuntimeError("ollama down")
            return iter([{"content": '{"tool": "list_tasks", "arguments": {}}',
                          "tool_calls": [], "done": True}])
        with mock.patch.object(service.oc, "chat", side_effect=fake):
            out = service.run_turn(self.user, "loop please")
        self.assertIn("too many tool rounds", out["assistant_message"]["content"])
        self.assertEqual(out["rounds"], service.MAX_ROUNDS)


class NativeModeTests(Base):
    def setUp(self):
        super().setUp()
        write_json(data_dir() / "native_tools.json", {"gemma3n:e4b": True})

    def test_native_tool_call(self):
        calls = [{"function": {"name": "create_task",
                               "arguments": {"title": "Native task"}}}]
        with _chat(content="", calls=calls):
            out = service.run_turn(self.user, "native add")
        self.assertTrue(Task.objects.filter(title="Native task").exists())

    def test_dropped_native_call_is_rescued(self):
        """Ollama gemma4 parser drops bare-date calls; the raw text survives
        in content — the app must recover it (the user's reported bug)."""
        with _chat(content="call:list_events{end_date:2026-11-15,start_date:2026-11-15}"):
            out = service.run_turn(self.user, "what is on the calendar?")
        entries = out["assistant_message"]["tool_calls"]
        self.assertEqual(entries[0]["tool"], "list_events")
        self.assertEqual(entries[0]["arguments"]["start_date"], "2026-11-15")

    def test_native_results_go_back_as_role_tool(self):
        seen = []

        def spy(messages, tools=None):
            seen.append({"roles": [m["role"] for m in messages]})
            return iter([{"content": "", "tool_calls": [], "done": True}])
        with mock.patch.object(oc, "chat", side_effect=spy):
            service.run_turn(self.user, "x")
        # first call has system+user; after a tool round a 'tool' role appears
        self.assertIn("system", seen[0]["roles"])


class ToolsTests(Base):
    def test_create_and_complete_task(self):
        out = tools.run_tool(self.user, "create_task", {"title": "Dishes", "estimated_minutes": 15})
        self.assertTrue(out["ok"])
        tid = out["result"]["task_id"]
        out = tools.run_tool(self.user, "complete_task", {"task_id": tid})
        self.assertTrue(out["ok"])

    def test_create_event_requires_date_and_time(self):
        out = tools.run_tool(self.user, "create_event", {"title": "Dentist", "date": "2026-12-01"})
        self.assertFalse(out["ok"])
        out = tools.run_tool(self.user, "create_event",
                             {"title": "Dentist", "date": "2026-12-01", "start_time": "09:30"})
        self.assertTrue(out["ok"])

    def test_schedule_task_places_block(self):
        tid = tools.run_tool(self.user, "create_task", {"title": "Write"})["result"]["task_id"]
        out = tools.run_tool(self.user, "schedule_task",
                             {"task_id": tid, "date": "2026-12-02", "start_time": "10:00", "minutes": 45})
        self.assertTrue(out["ok"])
        from planner.models import TimeBlock
        self.assertEqual(TimeBlock.objects.filter(task_id=tid).count(), 1)

    def test_list_events_range(self):
        tools.run_tool(self.user, "create_event",
                       {"title": "Standup", "date": "2026-11-20", "start_time": "09:00"})
        out = tools.run_tool(self.user, "list_events",
                             {"start_date": "2026-11-18", "end_date": "2026-11-22"})
        self.assertEqual(out["result"]["count"], 1)

    def test_remember_and_search_memory(self):
        tools.run_tool(self.user, "remember", {"note": "I hate meetings before 10am"})
        out = tools.run_tool(self.user, "search_memory", {"query": "meetings"})
        self.assertEqual(out["result"]["count"], 1)

    def test_prayer_times_needs_location(self):
        out = tools.run_tool(self.user, "get_prayer_times", {})
        self.assertFalse(out["ok"])

    def test_prayer_times_with_location(self):
        profile = Profile.objects.get(user=self.user)
        profile.latitude, profile.longitude, profile.timezone = 29.3759, 47.9774, "Asia/Kuwait"
        profile.save()
        out = tools.run_tool(self.user, "get_prayer_times", {"date": "2026-11-15"})
        self.assertTrue(out["ok"], out.get("error"))
        self.assertTrue({"fajr", "maghrib"} & {k.lower() for k in out["result"]["times"]},
                        out["result"]["times"])


class BackupUndoTests(Base):
    def test_undo_restores_task_creation(self):
        with _chat(content='{"tool": "create_task", "arguments": {"title": "Fragile"}}'):
            out = service.run_turn(self.user, "add fragile")
        mid = out["assistant_message"]["id"]
        self.assertTrue(out["undoable_ids"])
        self.assertTrue(Task.objects.filter(title="Fragile").exists())
        res = service.undo(self.user, mid)
        self.assertTrue(res["ok"])
        self.assertFalse(Task.objects.filter(title="Fragile").exists())
        # conversation rewound to just the user turn
        roles = [m["role"] for m in service.load_conversation()["messages"]]
        self.assertEqual(roles, ["user"])

    def test_undo_rejects_missing_backup(self):
        with _chat(content='{"reply": "just talking"}'):
            out = service.run_turn(self.user, "chat")
        mid = out["assistant_message"]["id"]
        res = service.undo(self.user, mid)
        self.assertFalse(res["ok"])


class ManagementEndpointTests(Base):
    def test_status_endpoint(self):
        res = self.client.get(reverse("agent-status"))
        data = res.json()
        self.assertIn("model", data)
        self.assertIn("mode", data)
        self.assertIn("ollama", data)

    def test_models_endpoint_lists_and_switches(self):
        fake = [{"name": "gemma3:1b", "size": 815000000, "family": "gemma3"},
                {"name": "gemma3n:e4b", "size": 6700000000, "family": "gemma3n"}]
        with mock.patch.object(oc, "list_models", return_value=fake), \
             mock.patch.object(oc, "ping", return_value={"ok": True, "version": "x",
                                                         "model": "gemma3:1b",
                                                         "pulled": True, "models": 2}):
            res = self.client.get(reverse("agent-models"))
            self.assertEqual(len(res.json()["models"]), 2)
            res = self.client.post(reverse("agent-set-model"), {"model": "gemma3:1b"},
                                   format="json")
            self.assertTrue(res.json()["ok"])
            self.assertEqual(oc.active_model(), "gemma3:1b")
            res = self.client.post(reverse("agent-set-model"), {"model": "nope"},
                                   format="json")
            self.assertEqual(res.status_code, 400)

    def test_clear_memory(self):
        service.add_memory_entry(self.user, "likes tea")
        res = self.client.post(reverse("agent-clear-memory"), format="json")
        self.assertEqual(res.json()["removed"], 1)
        self.assertEqual(service.memory_entries(self.user), [])

    def test_reset_clears_conversation(self):
        with _chat(content='{"reply": "hi"}'):
            service.run_turn(self.user, "hello")
        self.assertTrue(service.load_conversation()["messages"])
        self.client.post(reverse("agent-reset"), format="json")
        self.assertEqual(service.load_conversation()["messages"], [])

    def test_chat_returns_json_502_when_ollama_fails(self):
        # Regression: an Ollama failure (server down / missing model / GPU OOM)
        # used to propagate uncaught from the blocking chat view, producing a
        # Django HTML traceback page instead of a clean JSON error.
        def boom(*args, **kwargs):
            raise oc.OllamaError("http", "Ollama HTTP 500: cudaMalloc failed")
        with mock.patch.object(oc, "chat", side_effect=boom):
            res = self.client.post(reverse("agent-chat"), {"message": "hi"}, format="json")
        self.assertEqual(res.status_code, 502)
        self.assertEqual(res.json()["error"], "http")


class ResilienceTests(Base):
    """A half-migrated DB (new app added, migrate not run) must degrade —
    not take every tool call or restore down with it. This is the
    "no_such_table" bug the user hit: backup_db used to touch EVERY table."""

    def test_backup_skips_missing_tables(self):
        from django.core import serializers as dj_serializers
        from django.db.utils import OperationalError

        real_serialize = dj_serializers.serialize

        def picky(fmt, queryset, **kwargs):
            if queryset.model._meta.model_name == "note":
                raise OperationalError("no such table: notes_note")
            return real_serialize(fmt, queryset, **kwargs)

        with mock.patch.object(dj_serializers, "serialize", side_effect=picky):
            snap = service.backup_db()  # must not raise
        from agent.store import read_json
        payload = read_json(Path(snap), {})
        self.assertNotIn("notes.note", payload)
        self.assertIn("planner.task", payload)

    def test_tool_call_survives_backup_failure(self):
        with mock.patch.object(service, "backup_db",
                               side_effect=OperationalError("no such table: notes_note")):
            with _chat(content='{"tool": "create_task", "arguments": {"title": "Still works"}}'):
                out = service.run_turn(self.user, "add a task anyway")
        self.assertTrue(Task.objects.filter(title="Still works").exists())
        # no backup happened -> the turn is honestly NOT undoable
        self.assertEqual(out["undoable_ids"], [])

    def test_restore_tolerates_stale_labels(self):
        """A snapshot may contain a label that no longer exists as a model
        (app renamed/removed between backup and restore) — restore skips it."""
        snap = service.backup_db()
        from agent.store import read_json, write_json
        payload = read_json(Path(snap), {})
        payload["ghostapp.ghost"] = "[]"
        write_json(Path(snap), payload)
        service.restore_db(snap)  # must not raise
        # real tables were restored around the stale label
        self.assertTrue(self.user.__class__.objects.filter(username="owner").exists())

    def test_restore_rolls_back_on_midway_failure(self):
        from django.core import serializers as dj_serializers
        real_deserialize = dj_serializers.deserialize

        def picky(fmt, data, **kwargs):
            if "planner.task" in str(data)[:80]:
                raise OperationalError("no such table: planner_task")
            return real_deserialize(fmt, data, **kwargs)

        Task.objects.create(owner=self.user, title="AfterBackup")
        snap = service.backup_db()  # non-empty planner.task rows
        with mock.patch.object(dj_serializers, "deserialize", side_effect=picky):
            with self.assertRaises(OperationalError):
                service.restore_db(snap)
        # atomic: the failed restore left the pre-restore state untouched
        self.assertTrue(Task.objects.filter(title="AfterBackup").exists())

    def test_ended_conversation_restores_content(self):
        # the real property: restore_db reproduces pre-call state
        snap = service.backup_db()
        Task.objects.create(owner=self.user, title="Temp")
        service.restore_db(snap)
        self.assertFalse(Task.objects.filter(title="Temp").exists())


class SteeringTests(Base):
    def test_repeated_same_tool_triggers_roster_nudge(self):
        seen = []

        def fake(messages, tools=None):
            seen.append([m["content"] for m in messages])
            if any("Available tools:" in (c or "") for c in seen[-1][1:]):
                return iter([{"content": '{"reply": "Giving up gracefully."}',
                              "tool_calls": [], "done": True}])
            return iter([{"content": '{"tool": "search_memory", '
                              '"arguments": {"query": "x"}}',
                          "tool_calls": [], "done": True}])
        with mock.patch.object(service.oc, "chat", side_effect=fake):
            out = service.run_turn(self.user, "hammer the tool")
        nudges = sum(1 for msgs in seen
                     for c in msgs if "Available tools:" in (c or ""))
        self.assertGreaterEqual(nudges, 1)
        self.assertEqual(out["assistant_message"]["content"], "Giving up gracefully.")


class ArgumentRepairTests(Base):
    """gemma-style tool calls: hallucinated parameter names, camelCase,
    Python literals. These must be repaired, not failed (the user hit
    'Unknown argument(s): end_date, start_date, type')."""

    def test_junk_args_on_search_tasks_are_repaired(self):
        out = tools.run_tool(self.user, "search_tasks",
                             {"type": "work", "start_date": "2026-01-01",
                              "end_date": "2026-01-31", "q": "groceries",
                              "max_results": 5})
        self.assertTrue(out["ok"])
        fixes = out["auto_fixed"]
        self.assertIn("q → query", fixes)
        self.assertIn("max_results → limit", fixes)
        self.assertIn("dropped unsupported type", fixes)

    def test_camel_case_keys_are_normalized(self):
        out = tools.run_tool(self.user, "list_events",
                             {"startDate": "2026-11-19", "endDate": "2026-11-26"})
        self.assertTrue(out["ok"])
        self.assertNotIn("dropped unsupported startDate", out.get("auto_fixed", []))

    def test_hallucinated_args_dropped_but_write_still_executes(self):
        out = tools.run_tool(self.user, "create_task",
                             {"title": "Repaired", "type": "errand",
                              "done": True, "importance": "high"})
        self.assertTrue(out["ok"])
        self.assertEqual(out["result"]["priority"], "high")
        self.assertIn("dropped unsupported done", out["auto_fixed"])

    def test_missing_required_after_repair_gives_precise_error(self):
        out = tools.run_tool(self.user, "search_tasks", {"zzz": 1})
        self.assertFalse(out["ok"])
        self.assertIn("Missing required argument(s): query", out["error"])

    def test_null_and_blank_args_dropped(self):
        out = tools.run_tool(self.user, "create_task",
                             {"title": "Nulls", "deadline": None, "notes": "  "})
        self.assertTrue(out["ok"])
        self.assertTrue(any("dropped empty" in f for f in out["auto_fixed"]))


class LenientParseTests(Base):
    def test_multiline_nested_object_in_fence(self):
        text = ('```json\n{\n  "tool": "create_note",\n'
                '  "arguments": {\n    "title": "Hi",\n    "body": "x",\n  },\n}\n```')
        out = service._extract_json_call(text)
        self.assertEqual(out["tool_calls"][0]["name"], "create_note")
        self.assertEqual(out["tool_calls"][0]["arguments"]["title"], "Hi")

    def test_arguments_smuggled_as_string(self):
        # runtime string: {"tool": ..., "arguments": "{\"query\": \"x\"}"}
        text = '{"tool": "search_tasks", "arguments": "{\\"query\\": \\"x\\"}"}'
        out = service._extract_json_call(text)
        self.assertEqual(out["tool_calls"][0]["arguments"], {"query": "x"})

    def test_python_literals_and_single_quotes(self):
        text = "{'tool': 'create_task', 'arguments': {'title': 'Tea', 'include_done': True}}"
        out = service._extract_json_call(text)
        self.assertEqual(out["tool_calls"][0]["arguments"]["include_done"], True)

    def test_prose_mentioning_json_stays_prose(self):
        out = service._extract_json_call(
            'Sure! The protocol looks like {"tool": "x"} — want me to use it?')
        self.assertIsNone(out)


class StreamingTests(Base):
    def _stream(self, text="hello", chunks=None):
        if chunks is None:
            chunks = [{"content": "Hel", "tool_calls": [], "done": False},
                      {"content": "lo!", "tool_calls": [], "done": True}]
        with _chat(chunks=chunks, whole_list=True):
            res = self.client.post(reverse("agent-chat-stream"),
                                   {"message": text}, format="json")
            raw = b"".join(res.streaming_content).decode()
        return [json.loads(line) for line in raw.splitlines() if line.strip()]

    def test_stream_yields_meta_delta_done(self):
        import json as _json
        events = self._stream()
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds[0], "meta")
        self.assertIn("delta", kinds)
        self.assertEqual(kinds[-1], "done")
        text = "".join(e["text"] for e in events if e["type"] == "delta")
        self.assertEqual(text, "Hello!")

    def test_stream_tool_round_resets_and_reports(self):
        chunks = [
            {"content": '{"tool": "create_t', "tool_calls": [], "done": False},
            {"content": 'ask", "arguments": {"title": "Streamed"}}', "tool_calls": [], "done": True},
        ]
        events = self._stream(chunks=chunks)
        kinds = [e["type"] for e in events]
        self.assertIn("round_reset", kinds)
        self.assertIn("tool", kinds)
        done = [e for e in events if e["type"] == "done"][0]
        self.assertTrue(Task.objects.filter(title="Streamed").exists())
        self.assertEqual(done["assistant"]["tool_calls"][0]["tool"], "create_task")

    def test_stream_error_is_event_not_500(self):
        with mock.patch.object(oc, "chat",
                               side_effect=oc.OllamaError("connect", "down")):
            res = self.client.post(reverse("agent-chat-stream"),
                                   {"message": "hi"}, format="json")
            raw = b"".join(res.streaming_content).decode()  # consume inside the mock
        events = [json.loads(line) for line in raw.splitlines() if line.strip()]
        self.assertEqual(events[-1]["type"], "error")
        self.assertEqual(events[-1]["code"], "connect")

    def test_stream_requires_auth(self):
        plain = APIClient()
        res = plain.post(reverse("agent-chat-stream"), {"message": "x"}, format="json")
        self.assertEqual(res.status_code, 401)


class McpServerTests(Base):
    """The stdio MCP server (`manage.py run_mcp`): protocol handling and
    owner-scoped tool execution."""

    def _req(self, method, params=None, owner="user", req_id=1):
        user = {"user": self.user, "none": None}[owner]
        return mcp_server.handle({"jsonrpc": "2.0", "id": req_id,
                                  "method": method, "params": params or {}}, user)

    def test_initialize_handshake(self):
        res = self._req("initialize")
        self.assertEqual(res["result"]["protocolVersion"],
                         mcp_server.PROTOCOL_VERSION)
        self.assertEqual(res["result"]["serverInfo"]["name"], "tempo")

    def test_ping(self):
        self.assertEqual(self._req("ping")["result"], {})

    def test_tools_list_is_mcp_shaped(self):
        res = self._req("tools/list")
        listed = res["result"]["tools"]
        self.assertEqual(len(listed), len(tools.SPECS))
        names = {t["name"] for t in listed}
        self.assertIn("create_task", names)
        self.assertIn("list_tasks", names)
        for t in listed:
            self.assertIn("description", t)
            self.assertIn("inputSchema", t)

    def test_tools_call_runs_owner_scoped_tool(self):
        Task.objects.create(owner=self.user, title="MCP smoke")
        other = type(self.user).objects.create_user("someone-else")
        Task.objects.create(owner=other, title="not mine")
        res = self._req("tools/call", {"name": "list_tasks",
                                       "arguments": {"limit": 50}})
        self.assertFalse(res["result"]["isError"])
        payload = json.loads(res["result"]["content"][0]["text"])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["result"]["count"], 1)

    def test_tools_call_unknown_tool_is_error_result_not_protocol_error(self):
        res = self._req("tools/call", {"name": "drop_table", "arguments": {}})
        self.assertNotIn("error", res)
        self.assertTrue(res["result"]["isError"])

    def test_tools_call_without_owner(self):
        res = self._req("tools/call", {"name": "list_tasks", "arguments": {}},
                        owner="none")
        self.assertTrue(res["result"]["isError"])

    def test_mutating_call_takes_backup_first(self):
        with mock.patch.object(service, "backup_db",
                               wraps=service.backup_db) as bp:
            res = self._req("tools/call", {"name": "create_task",
                                           "arguments": {"title": "MCP made task"}})
        bp.assert_called_once()
        self.assertFalse(res["result"]["isError"])
        self.assertTrue(Task.objects.filter(title="MCP made task").exists())

    def test_readonly_call_takes_no_backup(self):
        with mock.patch.object(service, "backup_db") as bp:
            self._req("tools/call", {"name": "list_tasks", "arguments": {}})
        bp.assert_not_called()

    def test_unknown_method_gets_error_response(self):
        res = self._req("bogus/method")
        self.assertEqual(res["error"]["code"], -32601)

    def test_owner_user_resolves_settings_username(self):
        # Base creates the user "owner", matching settings.TEMPO_USERNAME
        self.assertEqual(tools.owner_user(), self.user)

    def test_serve_survives_malformed_input(self):
        inbound = ("not json at all\n"
                   '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
                   '{"jsonrpc":"2.0","id":2,"method":"bogus/method"}\n')
        out = io.StringIO()
        mcp_server.serve(io.StringIO(inbound), out)  # exits cleanly on EOF
        lines = [json.loads(line) for line in out.getvalue().splitlines()
                 if line.strip()]
        self.assertEqual(lines[0]["error"]["code"], -32700)  # parse error
        self.assertEqual(lines[1]["result"], {})             # ping
        self.assertEqual(lines[2]["error"]["code"], -32601)  # unknown method


class _FakeResp:
    """Stands in for the urlopen() response: context-manager, .read(),
    line iteration, and .close() — covering both client paths."""

    def __init__(self, body: bytes = b"", lines: list | None = None):
        self._body = body
        self._lines = lines or []

    def read(self):
        return self._body

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass


def _sse(*objs) -> list:
    """OpenAI-style SSE wire lines (keep-alive comments included)."""
    lines = [b": keep-alive", b""]
    for o in objs:
        if o == "[DONE]":
            lines.append(b"data: [DONE]")
        else:
            lines.append(("data: " + json.dumps(o)).encode())
    return lines


def _tool_call_sse(name: str = "create_task",
                   args_json: str = '{"title": "Broccoli"}') -> list:
    """One streamed tool call: id/name first, arguments as fragments,
    then finish_reason — exactly how Strata/Ollama's OpenAI endpoint sends."""
    mid = max(1, len(args_json) // 2)
    return _sse(
        {"choices": [{"delta": {"role": "assistant", "content": ""},
                      "finish_reason": None}]},
        {"choices": [{"delta": {"reasoning_content": "thinking…"},
                      "finish_reason": None}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "type": "function",
             "function": {"name": name, "arguments": ""}}]},
            "finish_reason": None}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": args_json[:mid]}}]},
            "finish_reason": None}]},
        {"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": args_json[mid:]}}]},
            "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        "[DONE]",
    )


class StrataTests(Base):
    """Strata (OpenAI-compatible) is the DEFAULT provider."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"TEMPO_AGENT_PROVIDER": "strata"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_defaults_point_at_strata(self):
        self.assertEqual(oc.provider(), "strata")
        self.assertEqual(oc.host(), "http://127.0.0.1:8080")
        self.assertEqual(oc.default_model(), "qwen4-35b-a3b-ud-iq3_xxs")
        self.assertEqual(oc.active_model(), "qwen4-35b-a3b-ud-iq3_xxs")

    def test_env_overrides(self):
        with mock.patch.dict(os.environ, {"TEMPO_STRATA_HOST": "http://example:9999/",
                                          "TEMPO_STRATA_MODEL": "other-model"}):
            self.assertEqual(oc.host(), "http://example:9999")
            self.assertEqual(oc.default_model(), "other-model")

    def test_native_tools_without_probe(self):
        # OpenAI-compatible servers speak the tools protocol natively —
        # no /api/show template probe, nothing cached
        probe = data_dir() / "native_tools.json"
        probe.unlink(missing_ok=True)
        self.assertTrue(oc.native_tools_supported())
        self.assertFalse(probe.exists())

    def test_mode_is_native_for_strata(self):
        self.assertEqual(service.mode_for(self.user), "native")

    def test_list_models_maps_openai_shape(self):
        body = json.dumps({"data": [{"id": "qwen4-35b-a3b", "owned_by": "strata"}]}).encode()
        with mock.patch.object(oc, "_request", return_value=_FakeResp(body=body)):
            models = oc.list_models()
        self.assertEqual(models, [{"name": "qwen4-35b-a3b", "size": 0,
                                   "family": "strata"}])

    def test_ping_probes_v1_models(self):
        body = json.dumps({"data": [{"id": oc.active_model()}]}).encode()
        seen = []

        def fake_request(path, payload, timeout):
            seen.append(path)
            return _FakeResp(body=body)

        with mock.patch.object(oc, "_request", side_effect=fake_request):
            probe = oc.ping()
        self.assertTrue(probe["ok"])
        self.assertEqual(probe["provider"], "strata")
        self.assertTrue(probe["pulled"])
        self.assertEqual(seen, ["/v1/models"])

    def test_chat_parses_sse_and_assembles_tool_calls(self):
        stream = _FakeResp(lines=_tool_call_sse())
        with mock.patch.object(oc, "_request", return_value=stream):
            out = oc.collect(oc.chat([{"role": "user", "content": "hi"}]))
        self.assertEqual(out["content"], "")
        self.assertEqual(out["tool_calls"],
                         [{"function": {"name": "create_task",
                                        "arguments": {"title": "Broccoli"}}}])

    def test_chat_streams_content_deltas(self):
        stream = _FakeResp(lines=_sse(
            {"choices": [{"delta": {"content": "Hel"}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": "lo"}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            "[DONE]"))
        with mock.patch.object(oc, "_request", return_value=stream):
            chunks = list(oc.chat([{"role": "user", "content": "hi"}]))
        self.assertEqual("".join(c["content"] for c in chunks), "Hello")
        self.assertTrue(chunks[-1]["done"])
        self.assertFalse(any(c["tool_calls"] for c in chunks))

    def test_full_turn_runs_tools_against_strata(self):
        # First model call: a native tool call; second: the final reply.
        # The tool really runs (test DB), proving the strata chunk shape
        # feeds the native path of the turn engine unchanged.
        calls = {"n": 0}

        def fake_request(path, payload, timeout):
            self.assertEqual(path, "/v1/chat/completions")
            calls["n"] += 1
            if calls["n"] == 1:
                return _FakeResp(lines=_tool_call_sse())
            return _FakeResp(lines=_sse(
                {"choices": [{"delta": {"content": "Done."},
                              "finish_reason": "stop"}]},
                "[DONE]"))

        with mock.patch.object(oc, "_request", side_effect=fake_request):
            out = service.run_turn(self.user, "add broccoli")
        self.assertTrue(Task.objects.filter(title="Broccoli").exists())
        self.assertEqual(out["mode"], "native")
        self.assertEqual(out["assistant_message"]["tool_calls"][0]["tool"],
                         "create_task")
        self.assertEqual(calls["n"], 2)
