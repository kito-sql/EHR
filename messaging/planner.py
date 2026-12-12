"""
Plans outbox rows for an appointment. Called after every appointment save (messaging.signals),
inside the same transaction, so the outbox can never disagree with the calendar.

Rules:
* Reminders are only planned for booked/confirmed appointments in the future.
* A reminder due outside the allowed sending window (default 08:00-20:00, Africa/Tunis) is moved
  EARLIER to the end of the previous window ("07:00" -> 20:00 the evening before), so it still
  arrives before the appointment. If that moment is already past, it goes at the next allowed
  moment from now. It is skipped if that would be less than 30 minutes before the appointment.
* Two reminders less than 3 hours apart are pointless: the later one is skipped.
  (Booked this afternoon for tomorrow morning: one reminder, not two in a row.)
* Rescheduling bumps Appointment.version: pending messages of the old version are cancelled and
  new ones planned. Keys contain the version, so nothing is planned twice.
* When the clinic cancels (clinic decision, doctor absent), the patient gets a cancellation notice.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.utils import timezone

from core.models import ClinicSettings
from messaging.models import OutboundMessage, ReminderRule

MIN_LEAD = timedelta(minutes=30)
MIN_GAP_BETWEEN_REMINDERS = timedelta(hours=3)
CLINIC_CANCELLATION_REASONS = {"clinic", "doctor_absent"}


# --- send window -------------------------------------------------------------------------------


def _at(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=timezone.get_current_timezone())


def in_window(moment: datetime, start: time, end: time) -> bool:
    local = timezone.localtime(moment)
    return start <= local.time() <= end


def latest_allowed_at_or_before(moment: datetime, start: time, end: time) -> datetime:
    local = timezone.localtime(moment)
    if start <= local.time() <= end:
        return moment
    if local.time() > end:
        return _at(local.date(), end)
    return _at(local.date() - timedelta(days=1), end)


def earliest_allowed_at_or_after(moment: datetime, start: time, end: time) -> datetime:
    local = timezone.localtime(moment)
    if start <= local.time() <= end:
        return moment
    if local.time() < start:
        return _at(local.date(), start)
    return _at(local.date() + timedelta(days=1), start)


def plan_send_time(due: datetime, appointment_start: datetime, now: datetime, window: tuple[time, time]) -> datetime | None:
    start, end = window
    send = latest_allowed_at_or_before(due, start, end)
    if send < now:
        send = earliest_allowed_at_or_after(now, start, end)
    if send > appointment_start - MIN_LEAD:
        return None
    return send


# --- planning ------------------------------------------------------------------------------------


def _key(appointment, suffix: str) -> str:
    return f"appt:{appointment.pk}:v{appointment.version}:{suffix}"


def sync_messages(appointment, *, now: datetime | None = None) -> None:
    """Bring the appointment's outbox rows in line with its current state. Idempotent."""
    from scheduling.models import Appointment  # avoid an import cycle at app loading

    now = now or timezone.now()
    clinic = ClinicSettings.get_solo()
    window = (clinic.send_window_start, clinic.send_window_end)
    plannable = (
        appointment.status in (Appointment.Status.BOOKED, Appointment.Status.CONFIRMED)
        and appointment.start_at > now
    )

    # 1. Pending reminders/confirmations that no longer apply are cancelled.
    stale = OutboundMessage.objects.filter(
        appointment=appointment,
        status=OutboundMessage.Status.PENDING,
        kind__in=[OutboundMessage.Kind.REMINDER, OutboundMessage.Kind.CONFIRMATION],
    )
    if plannable:
        stale = stale.exclude(appointment_version=appointment.version)
    stale.update(status=OutboundMessage.Status.CANCELLED, last_error="appointment changed", updated_at=now)

    # 2. Plan what is missing for the current version.
    if plannable:
        existing = OutboundMessage.objects.filter(
            appointment=appointment, appointment_version=appointment.version
        ).exclude(status=OutboundMessage.Status.CANCELLED)
        existing_keys = set(existing.values_list("idempotency_key", flat=True))
        planned = list(existing.filter(kind=OutboundMessage.Kind.REMINDER).values_list("scheduled_for", flat=True))
        rules = list(ReminderRule.objects.filter(is_active=True))
        # Confirmations first, then reminders from the earliest (24 h) to the latest (2 h).
        rules.sort(key=lambda r: (r.kind != ReminderRule.Kind.CONFIRMATION, -r.offset_minutes))
        for rule in rules:
            key = _key(appointment, f"rule:{rule.pk}")
            if key in existing_keys:
                continue
            if rule.kind == ReminderRule.Kind.CONFIRMATION:
                due, kind = now, OutboundMessage.Kind.CONFIRMATION
            else:
                due, kind = appointment.start_at - timedelta(minutes=rule.offset_minutes), OutboundMessage.Kind.REMINDER
            send_at = plan_send_time(due, appointment.start_at, now, window)
            if send_at is None:
                continue
            if kind == OutboundMessage.Kind.REMINDER and any(abs(send_at - p) < MIN_GAP_BETWEEN_REMINDERS for p in planned):
                continue
            _create(appointment, key, kind, rule, rule.channel, send_at)
            if kind == OutboundMessage.Kind.REMINDER:
                planned.append(send_at)

    # 3. Clinic-side cancellation of a future appointment: tell the patient.
    if (
        appointment.status == Appointment.Status.CANCELLED
        and appointment.cancellation_reason in CLINIC_CANCELLATION_REASONS
        and appointment.start_at > now
    ):
        send_at = earliest_allowed_at_or_after(now, *window)
        if send_at < appointment.start_at:
            _create(appointment, _key(appointment, "cancelled"), OutboundMessage.Kind.CANCELLATION, None, "sms", send_at)


def _create(appointment, key: str, kind: str, rule: ReminderRule | None, channel: str, send_at: datetime) -> None:
    OutboundMessage.objects.get_or_create(
        idempotency_key=key,
        defaults={
            "appointment": appointment,
            "appointment_version": appointment.version,
            "rule": rule,
            "kind": kind,
            "channel": channel,
            "language": appointment.patient.preferred_language,
            "scheduled_for": send_at,
        },
    )
