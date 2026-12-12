"""
Outbox for patient messages (SMS today, WhatsApp later).

Messages are planned when an appointment is saved (messaging.planner) and sent by the
dispatcher (messaging.dispatcher), run every few minutes by a timer. Each row has a UNIQUE
idempotency key and moves pending -> sending -> sent under a row lock, so running the
dispatcher twice, or two dispatchers at once, never sends a message twice.

No message text is stored: it is rendered at send time (messaging.texts). That keeps
personal data out of this table and makes later wording changes apply to queued messages.
"""

from __future__ import annotations

from datetime import time

from django.db import models
from django.utils.translation import gettext_lazy as _

from core.phone import mask_phone


class ReminderRule(models.Model):
    class Kind(models.TextChoices):
        REMINDER = "reminder", _("reminder before the appointment")
        CONFIRMATION = "confirmation", _("confirmation right after booking or moving")

    name = models.CharField(_("name"), max_length=60)
    kind = models.CharField(_("kind"), max_length=20, choices=Kind.choices, default=Kind.REMINDER)
    offset_minutes = models.PositiveIntegerField(
        _("minutes before the appointment"), default=0,
        help_text=_("1440 = 24 hours, 120 = 2 hours. Ignored for confirmations."),
    )
    channel = models.CharField(_("channel"), max_length=20, default="sms")
    is_active = models.BooleanField(_("active"), default=True)

    class Meta:
        ordering = ["kind", "-offset_minutes"]
        verbose_name = _("reminder rule")
        verbose_name_plural = _("reminder rules")

    def __str__(self) -> str:
        return self.name


class OutboundMessage(models.Model):
    class Kind(models.TextChoices):
        REMINDER = "reminder", _("reminder")
        CONFIRMATION = "confirmation", _("confirmation")
        CANCELLATION = "cancellation", _("cancellation notice")

    class Status(models.TextChoices):
        PENDING = "pending", _("waiting to be sent")
        SENDING = "sending", _("sending")
        SENT = "sent", _("sent (accepted by the SMS gateway)")
        DELIVERED = "delivered", _("delivered to the phone")
        FAILED = "failed", _("failed")
        CANCELLED = "cancelled", _("not needed any more")
        UNKNOWN = "unknown", _("unknown: check before resending")

    idempotency_key = models.CharField(max_length=100, unique=True)
    appointment = models.ForeignKey(
        "scheduling.Appointment", verbose_name=_("appointment"), on_delete=models.CASCADE, related_name="messages"
    )
    appointment_version = models.PositiveIntegerField()
    rule = models.ForeignKey(ReminderRule, null=True, blank=True, on_delete=models.SET_NULL)
    kind = models.CharField(_("kind"), max_length=20, choices=Kind.choices)
    channel = models.CharField(_("channel"), max_length=20, default="sms")
    language = models.CharField(_("language"), max_length=5)
    scheduled_for = models.DateTimeField(_("send at"), db_index=True)
    status = models.CharField(_("status"), max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    attempts = models.PositiveSmallIntegerField(_("attempts"), default=0)
    next_attempt_at = models.DateTimeField(_("next attempt"), null=True, blank=True)
    to_e164 = models.CharField(_("sent to"), max_length=16, blank=True)  # filled when sent
    segments = models.PositiveSmallIntegerField(_("SMS segments"), null=True, blank=True)
    provider_message_id = models.CharField(_("gateway message id"), max_length=100, blank=True, db_index=True)
    last_error = models.CharField(_("last error"), max_length=200, blank=True)  # never contains phone or text
    sent_at = models.DateTimeField(_("sent at"), null=True, blank=True)
    delivered_at = models.DateTimeField(_("delivered at"), null=True, blank=True)
    created_at = models.DateTimeField(_("created"), auto_now_add=True)
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["-scheduled_for"]
        verbose_name = _("outgoing message")
        verbose_name_plural = _("outgoing messages")
        indexes = [models.Index(fields=["status", "scheduled_for"])]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} #{self.pk} ({self.status})"

    def audit_repr(self) -> str:
        return f"message #{self.pk} for appointment #{self.appointment_id}"

    @property
    def masked_to(self) -> str:
        return mask_phone(self.to_e164) if self.to_e164 else ""


class DispatcherHeartbeat(models.Model):
    """Single row updated by every dispatcher run; read by /healthz and the runbook checks."""

    last_run_at = models.DateTimeField(null=True, blank=True)
    last_ok_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=200, blank=True)
    last_sent = models.PositiveIntegerField(default=0)
    last_failed = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = _("dispatcher status")
        verbose_name_plural = _("dispatcher status")

    @classmethod
    def get_solo(cls) -> DispatcherHeartbeat:
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj


DEFAULT_SEND_WINDOW = (time(8, 0), time(20, 0))
