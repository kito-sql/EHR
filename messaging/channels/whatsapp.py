"""Placeholder for a future WhatsApp Business "utility template" channel.

When implemented: map OutboundMessage.kind to an approved template id and pass the values
(date, time, clinic, link) as template parameters instead of free text. No schema change needed:
set ReminderRule.channel = "whatsapp" and register the class in settings.MESSAGE_CHANNELS.
"""

from messaging.channels.base import BaseChannel, Outcome, SendResult


class WhatsAppChannel(BaseChannel):
    name = "whatsapp"

    def send(self, *, to_e164: str, text: str, idempotency_key: str) -> SendResult:
        return SendResult(Outcome.FAILED, error="WhatsApp channel not implemented")
