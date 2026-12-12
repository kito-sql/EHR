from datetime import timedelta

from django.conf import settings
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.utils import timezone
from django.views.decorators.http import require_GET


def _dispatcher_state() -> str:
    from messaging.models import DispatcherHeartbeat

    beat = DispatcherHeartbeat.objects.filter(pk=1).first()
    if beat is None or beat.last_ok_at is None:
        return "never_run"
    if timezone.now() - beat.last_ok_at > timedelta(minutes=settings.DISPATCHER_STALE_MINUTES):
        return "stale"
    return "ok"


@never_cache
@require_GET
def healthz(request):
    """Liveness/readiness probe. Contains no patient data.

    200 = app and database OK. 503 = database unreachable.
    "dispatcher" is "stale" when the SMS dispatcher has not completed a run recently (timer stopped);
    that does not change the HTTP status, so the web page keeps working, but monitoring should alert.
    """
    checks: dict[str, object] = {}
    status = 200
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        checks["database"] = "ok"
        checks["dispatcher"] = _dispatcher_state()
    except Exception:
        checks["database"] = "error"
        status = 503
    return JsonResponse({"status": "ok" if status == 200 else "error", "checks": checks}, status=status)
