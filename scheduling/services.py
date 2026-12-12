"""
Booking operations used by the public pages and the staff dashboard.

Every function runs in a transaction. The PostgreSQL exclusion constraint is the final
judge of double-booking: if two requests race for one slot, one INSERT/UPDATE fails with
IntegrityError, which we turn into SlotTaken.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.utils import timezone

from audit.models import AuditEvent
from audit.services import log_event
from patients.models import Patient
from scheduling.db import lock_provider_calendar
from scheduling.models import Appointment, Provider, Service
from scheduling.slots import is_slot_free
from scheduling.tokens import issue_token, revoke_tokens


RETRYABLE_SQLSTATES = {"40P01", "40001"}  # deadlock_detected, serialization_failure
MAX_ATTEMPTS = 3


def _is_retryable(exc: OperationalError) -> bool:
    """Two inserts racing on the exclusion constraint can deadlock in PostgreSQL; PostgreSQL
    aborts one of them. Retrying is safe: the retry then sees the winner and gets an
    IntegrityError (slot taken), or succeeds if the winner rolled back."""
    return getattr(exc.__cause__, "sqlstate", None) in RETRYABLE_SQLSTATES


class BookingError(Exception):
    """Base class: the message is safe to show to the user."""


class SlotTaken(BookingError):
    pass


class TooManyBookings(BookingError):
    pass


@dataclass
class BookingResult:
    appointment: Appointment
    token: str  # raw patient-link token; only available right now


def book_appointment(
    *,
    full_name: str,
    phone: str,
    language: str,
    service: Service,
    providers: list[Provider],
    start: datetime,
    source: str,
    actor=None,
    request=None,
    enforce_booking_window: bool = True,
    require_free_slot: bool = True,
) -> BookingResult:
    """Book `start` with the first of `providers` that is free.

    Public booking: enforce_booking_window and require_free_slot (must match a generated slot).
    Staff booking: both False. Any time is accepted as long as it doesn't overlap.
    Raises SlotTaken, TooManyBookings, or ValidationError (bad phone).
    """
    patient = Patient.find_or_create(full_name, phone, language)

    if source == Appointment.Source.ONLINE:
        limit = settings.MAX_UPCOMING_ONLINE_BOOKINGS_PER_PHONE
        upcoming = Appointment.objects.filter(
            patient__phone_e164=patient.phone_e164,
            status__in=[Appointment.Status.BOOKED, Appointment.Status.CONFIRMED],
            start_at__gt=timezone.now(),
        ).count()
        if upcoming >= limit:
            raise TooManyBookings()

    for provider in providers:
        if not provider.services.filter(pk=service.pk).exists():
            continue
        if require_free_slot and not is_slot_free(
            service, provider, start, enforce_booking_window=enforce_booking_window
        ):
            continue
        for attempt in range(MAX_ATTEMPTS):
            try:
                with transaction.atomic():
                    lock_provider_calendar(provider.pk)
                    appointment = Appointment.objects.create(
                        patient=patient,
                        provider=provider,
                        service=service,
                        start_at=start,
                        end_at=start + service.duration,
                        source=source,
                        created_by=actor,
                    )
                    token = issue_token(appointment)
                    log_event(
                        AuditEvent.Action.CREATE,
                        appointment,
                        request=request,
                        actor=actor,
                        actor_kind=AuditEvent.ActorKind.STAFF if actor else AuditEvent.ActorKind.PATIENT,
                        changes={"source": source},
                    )
                return BookingResult(appointment=appointment, token=token)
            except IntegrityError:
                break  # someone else got this doctor at this time; try the next doctor
            except OperationalError as exc:
                if not _is_retryable(exc) or attempt == MAX_ATTEMPTS - 1:
                    raise
    raise SlotTaken()


def cancel_appointment(appointment: Appointment, *, reason: str, actor=None, request=None) -> bool:
    """Cancel with a reason from Appointment.CancellationReason. Returns False if not cancellable."""
    with transaction.atomic():
        appt = Appointment.objects.select_for_update().get(pk=appointment.pk)
        if not appt.can_transition_to(Appointment.Status.CANCELLED):
            return False
        old = appt.status
        appt.status = Appointment.Status.CANCELLED
        appt.cancellation_reason = reason
        appt.save(update_fields=["status", "cancellation_reason", "updated_at"])
        log_event(
            AuditEvent.Action.CANCEL,
            appt,
            request=request,
            actor=actor,
            actor_kind=AuditEvent.ActorKind.STAFF if actor else AuditEvent.ActorKind.PATIENT,
            changes={"status": {"from": old, "to": appt.status}, "reason": reason},
        )
    appointment.refresh_from_db()
    return True


def reschedule_appointment(
    appointment: Appointment,
    new_start: datetime,
    *,
    actor=None,
    request=None,
    enforce_booking_window: bool = True,
) -> Appointment:
    """Move an appointment (same doctor, same service). Raises SlotTaken."""
    if enforce_booking_window and not is_slot_free(
        appointment.service, appointment.provider, new_start,
        enforce_booking_window=True, exclude_appointment_id=appointment.pk,
    ):
        raise SlotTaken()
    try:
        with transaction.atomic():
            lock_provider_calendar(appointment.provider_id)
            appt = Appointment.objects.select_for_update().select_related("service").get(pk=appointment.pk)
            if not appt.is_active or appt.status not in (Appointment.Status.BOOKED, Appointment.Status.CONFIRMED):
                raise SlotTaken()
            old_start = appt.start_at
            appt.start_at = new_start
            appt.end_at = new_start + appt.service.duration
            appt.status = Appointment.Status.BOOKED  # needs re-confirmation
            appt.version += 1  # reminders for the old time become obsolete (milestone c)
            appt.save(update_fields=["start_at", "end_at", "status", "version", "updated_at"])
            log_event(
                AuditEvent.Action.RESCHEDULE,
                appt,
                request=request,
                actor=actor,
                actor_kind=AuditEvent.ActorKind.STAFF if actor else AuditEvent.ActorKind.PATIENT,
                changes={"start_at": {"from": old_start.isoformat(), "to": new_start.isoformat()}},
            )
    except IntegrityError as exc:
        raise SlotTaken() from exc
    except OperationalError as exc:
        if _is_retryable(exc):  # lost a race; let the patient pick again
            raise SlotTaken() from exc
        raise
    return appt


__all__ = [
    "BookingError", "SlotTaken", "TooManyBookings", "BookingResult",
    "book_appointment", "cancel_appointment", "reschedule_appointment", "revoke_tokens",
]
