from django.urls import path

from . import views

urlpatterns = [
    path("notes/", views.notes),
    path("notes/images/", views.upload_image),
    path("notes/ai/", views.ai_notes),
    path("notes/<int:note_id>/", views.note_detail),
]
