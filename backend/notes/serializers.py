from rest_framework import serializers

from .models import Note


class NoteSerializer(serializers.ModelSerializer):
    preview = serializers.CharField(read_only=True)
    # allow_blank so a whitespace title reaches validate_title and becomes
    # "Untitled note" instead of a 400
    title = serializers.CharField(max_length=200, allow_blank=True, required=False)

    class Meta:
        model = Note
        fields = ["id", "title", "body", "category", "pinned", "preview",
                  "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at", "preview"]

    def validate_category(self, value):
        if value.strip().lower() == "ai":
            raise serializers.ValidationError(
                "'ai' is reserved for the auto-synced agent notes.")
        return value.strip()[:40] or "general"

    def validate_title(self, value):
        return value.strip()[:200] or "Untitled note"
