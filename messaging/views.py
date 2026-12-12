"""Delivery reports ("DLR") from the SMS gateway: marks messages delivered or failed.

URL: /hooks/sms-status/<SMS_WEBHOOK_SECRET>/  (give this full URL to the SMS provider).
Field names and status words differ per provider, so they are configurable (settings.SMS_WEBHOOK).
"""

from __future__ import annotations

import hmac
import json
import logging

from django.conf import settings
from django.http import Http404, HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from messaging.models import OutboundMessage

logger = logging.getLogger("messaging.webhook")


@csrf_exempt  # called by the SMS gateway, authenticated by the secret in the URL
@require_http_methods(["GET", "POST"])
def delivery_report(request, secret: str):
    cfg = settings.SMS_WEBHOOK
    if not cfg["SECRET"] or not hmac.compare_digest(secret, cfg["SECRET"]):
        raise Http404
    data = request.POST or request.GET
    if not data and request.body:
        try:
            data = json.loads(request.body)
        except ValueError:
            return HttpResponse("bad request", status=400)
    message_id = str(data.get(cfg["ID_FIELD"], ""))[:100]
    status = str(data.get(cfg["STATUS_FIELD"], "")).strip().lower()
    if not message_id:
        return HttpResponse("missing id", status=400)
    message = OutboundMessage.objects.filter(provider_message_id=message_id).first()
    if message is None:
        return HttpResponse("ok")  # unknown id: acknowledge so the gateway stops retrying
    if status in cfg["DELIVERED"]:
        message.status = OutboundMessage.Status.DELIVERED
        message.delivered_at = timezone.now()
    elif status in cfg["FAILED"]:
        message.status = OutboundMessage.Status.FAILED
        message.last_error = f"delivery failed ({status[:30]})"
    else:
        return HttpResponse("ok")  # intermediate status (queued, accepted...)
    message.save(update_fields=["status", "delivered_at", "last_error", "updated_at"])
    logger.info("delivery report for message %s: %s", message.pk, message.status)
    return HttpResponse("ok")
