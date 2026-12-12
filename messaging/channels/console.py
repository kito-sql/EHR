"""Development channel: "sends" by writing a log line. Nothing leaves the machine.

Message text is NOT logged (privacy rule), except in development when both DEBUG and
SMS_CONSOLE_SHOW_BODY=1 are set, with fake data only.
"""

from __future__ import annotations

import logging
import uuid

from django.conf import settings

from core.phone import mask_phone
from messaging.channels.base import BaseChannel, Outcome, SendResult
from messaging.texts import sms_segments

logger = logging.getLogger("messaging.console")


class ConsoleChannel(BaseChannel):
    name = "console"
    # Tests inspect what was "sent". Cleared by tests; grows only in a running dev process.
    outbox: list[dict] = []

    def send(self, *, to_e164: str, text: str, idempotency_key: str) -> SendResult:
        ConsoleChannel.outbox.append({"to": to_e164, "text": text, "key": idempotency_key})
        logger.info("SMS (console) to %s, %d segment(s), key %s", mask_phone(to_e164), sms_segments(text), idempotency_key)
        if settings.DEBUG and getattr(settings, "SMS_CONSOLE_SHOW_BODY", False):
            print(f"----- SMS to {mask_phone(to_e164)} -----\n{text}\n-----", flush=True)  # dev only
        return SendResult(Outcome.SENT, provider_message_id=f"console-{uuid.uuid4().hex[:12]}")
