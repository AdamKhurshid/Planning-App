"""Liveness/readiness probe for external monitors: GET /health."""
from django.db import connection
from django.http import JsonResponse


def health(request):
    """200 while the app serves requests and the database answers; 503 otherwise."""
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception:
        return JsonResponse({"status": "degraded", "db": "error"}, status=503)
    return JsonResponse({"status": "ok", "db": "ok"})
