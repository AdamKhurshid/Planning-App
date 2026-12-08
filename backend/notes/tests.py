"""Notes API tests: CRUD, image uploads (alt text required), the AI section,
and the migration-guard 503."""
import os
import tempfile
from unittest import mock

from django.test import override_settings

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.db.utils import OperationalError
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient, APITestCase

from accounts.models import Profile
from agent import service as agent_service
from agent.store import data_dir, write_json
from .models import Note


class Base(APITestCase):
    def setUp(self):
        # Isolate the shared agent file store — a notes test run must never
        # touch the live backend/agent/data dir.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"TEMPO_AGENT_DATA_DIR": tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        # image uploads must not leak files into the real backend/media dir
        media_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(media_tmp.cleanup)
        media_override = override_settings(MEDIA_ROOT=media_tmp.name)
        media_override.enable()
        self.addCleanup(media_override.disable)
        from django.contrib.auth import get_user_model
        self.user = get_user_model().objects.create_user("owner")
        self.token = Token.objects.create(user=self.user)
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")
        Profile.objects.get_or_create(user=self.user)
        agent_service.reset_conversation()
        write_json(data_dir() / "memory.json", {"entries": []})

    def tearDown(self):
        agent_service.reset_conversation()


class CrudTests(Base):
    def test_create_list_update_delete(self):
        res = self.client.post("/api/notes/", {"title": "Shopping", "body": "- oats\n- tea"},
                               format="json")
        self.assertEqual(res.status_code, 201)
        note = res.json()["note"]
        self.assertEqual(note["category"], "general")
        res = self.client.get("/api/notes/", {"q": "shopping"})
        self.assertEqual(len(res.json()["notes"]), 1)
        res = self.client.patch(f"/api/notes/{note['id']}/", {"pinned": True}, format="json")
        self.assertTrue(res.json()["note"]["pinned"])
        res = self.client.delete(f"/api/notes/{note['id']}/")
        self.assertTrue(res.json()["ok"])
        self.assertTrue(Note.all_objects.filter(pk=note["id"], deleted_at__isnull=False).exists())

    def test_ai_category_reserved(self):
        res = self.client.post("/api/notes/", {"title": "Sneaky", "category": "ai"}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_title_falls_back_to_untitled(self):
        res = self.client.post("/api/notes/", {"title": "   ", "body": ""}, format="json")
        self.assertEqual(res.json()["note"]["title"], "Untitled note")


class ImageTests(Base):
    def _png(self):
        # a 1x1 PNG (real bytes so content-type sniffing holds)
        return SimpleUploadedFile("t.png",
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
            b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82",
            content_type="image/png")

    def test_upload_requires_alt_text(self):
        res = self.client.post("/api/notes/images/", {"image": self._png()}, format="multipart")
        self.assertEqual(res.status_code, 400)
        self.assertIn("alt", res.json()["error"])

    def test_upload_returns_embeddable_url(self):
        res = self.client.post("/api/notes/images/",
                               {"image": self._png(), "alt": "whiteboard sketch"}, format="multipart")
        self.assertEqual(res.status_code, 201)
        self.assertTrue(res.json()["url"].startswith("/media/notes/"))
        self.assertEqual(res.json()["alt"], "whiteboard sketch")

    def test_rejects_non_image(self):
        fake = SimpleUploadedFile("t.txt", b"hello", content_type="text/plain")
        res = self.client.post("/api/notes/images/", {"image": fake, "alt": "x"}, format="multipart")
        self.assertEqual(res.status_code, 400)


class AiNotesTests(Base):
    def test_ai_section_lists_memory_and_chat(self):
        agent_service.add_memory_entry(self.user, "likes tea")
        with mock.patch.object(agent_service.oc, "chat",
                               return_value=iter([{"content": '{"reply": "Hi!"}',
                                                   "tool_calls": [], "done": True}])):
            agent_service.run_turn(self.user, "hello")
        res = self.client.get("/api/notes/ai/")
        notes = res.json()["notes"]
        self.assertEqual([n["id"] for n in notes], ["ai:memory", "ai:chat"])
        memory = notes[0]["body"]
        self.assertIn("likes tea", memory)
        chat = notes[1]["body"]
        self.assertIn("hello", chat)


class MigrationGuardTests(Base):
    def test_unmigrated_notes_returns_503_with_guidance(self):
        with mock.patch.object(Note.objects, "filter",
                               side_effect=OperationalError("no such table: notes_note")):
            res = self.client.get("/api/notes/")
            self.assertEqual(res.status_code, 503)
            self.assertIn("python manage.py migrate", res.json()["error"])

    def test_unmigrated_create_returns_503_with_guidance(self):
        with mock.patch.object(Note.objects, "create",
                               side_effect=OperationalError("no such table: notes_note")):
            res = self.client.post("/api/notes/", {"title": "X"}, format="json")
            self.assertEqual(res.status_code, 503)
            self.assertIn("python manage.py migrate", res.json()["error"])
