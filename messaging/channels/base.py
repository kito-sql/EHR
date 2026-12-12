"""Channel interface. A channel turns (phone, text) into a message on a patient's phone.

To add a channel (e.g. WhatsApp): subclass BaseChannel, implement send(), and register it in
settings.MESSAGE_CHANNELS. No database change is needed: OutboundMessage.channel is a string.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Outcome(str, Enum):
    SENT = "sent"          # accepted by the gateway
    RETRY = "retry"        # definitely NOT sent (e.g. connection refused, HTTP 5xx/429): safe to retry
    FAILED = "failed"      # rejected for good (e.g. invalid number, bad credentials)
    UNKNOWN = "unknown"    # may or may not have been sent (timeout after sending): never auto-retried


@dataclass
class SendResult:
    outcome: Outcome
    provider_message_id: str = ""
    error: str = ""  # short, must never contain the phone number or the text


class BaseChannel:
    name = "base"

    def send(self, *, to_e164: str, text: str, idempotency_key: str) -> SendResult:
        raise NotImplementedError
