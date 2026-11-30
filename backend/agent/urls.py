from django.urls import path

from . import views

urlpatterns = [
    path("agent/status/", views.status, name="agent-status"),
    path("agent/messages/", views.messages, name="agent-messages"),
    path("agent/chat/", views.chat, name="agent-chat"),
    path("agent/chat/stream/", views.chat_stream, name="agent-chat-stream"),
    path("agent/undo/", views.undo, name="agent-undo"),
    path("agent/reset/", views.reset, name="agent-reset"),
    path("agent/clear-memory/", views.clear_memory, name="agent-clear-memory"),
    path("agent/models/", views.models, name="agent-models"),
    path("agent/model/", views.set_model, name="agent-set-model"),
]
