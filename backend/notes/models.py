"""Notes: plain Markdown files the user edits in the app (Google-Docs-style
editor with toolbar + live preview + image uploads). The agent reads them via
RAG, and the AI section shows auto-synced Memory / Chat notes."""
from django.db import models

from common.models import OwnedSoftDeleteModel


class Note(OwnedSoftDeleteModel):
    """A Markdown note. `category` separates user folders; "ai" is reserved
    for the auto-synced agent notes (Memory / Chat) which are NOT stored here —
    they are computed from the agent's data dir on read."""

    title = models.CharField(max_length=200)
    body = models.TextField(blank=True, default="")
    category = models.CharField(max_length=40, blank=True, default="general")
    pinned = models.BooleanField(default=False)

    class Meta:
        ordering = ["-pinned", "-updated_at"]

    def __str__(self):
        return self.title

    @property
    def preview(self):
        text = self.body.strip()
        return (text[:120] + "…") if len(text) > 120 else text
