"""Root URL configuration: everything the app exposes lives under /api/."""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from accounts.urls import preferences_patterns
from config.health import health

urlpatterns = [
    path("admin/", admin.site.urls),
    path("health", health, name="health"),
    path("health/", health),
    path("api/auth/", include("accounts.urls")),
    path("api/", include(preferences_patterns)),
    path("api/", include("planner.urls")),
    path("api/", include("projects.urls")),
    path("api/", include("scheduling.urls")),
    path("api/", include("notes.urls")),
    path("api/", include("agent.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
