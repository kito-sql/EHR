from __future__ import annotations

import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import RangeBoundary, RangeOperators
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils import timezone
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _

from scheduling.db import TsTzRange


class Service(models.Model):
    """A bookable service, e.g. "Consultation" (30 min). Never shown in SMS."""

    name_fr = models.CharField(_("name (French)"), max_length=80)
    name_ar = models.CharField(_("name (Arabic)"), max_length=80, blank=True)
    name_en = models.CharField(_("name (English)"), max_length=80, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(
        _("duration (minutes)"), validators=[MinValueValidator(5), MaxValueValidator(480)]
    )
    is_bookable_online = models.BooleanField(_("bookable online"), default=True)
    is_active = models.BooleanField(_("active"), default=True)
    display_order = models.PositiveSmallIntegerField(_("display order"), default=0)

    class Meta:
        ordering = ["display_order", "name_fr"]
        verbose_name = _("service")
        verbose_name_plural = _("services")
        constraints = [models.CheckConstraint(condition=models.Q(duration_minutes__gte=5), name="service_min_duration")]

    def __str__(self) -> str:
        return self.name

    @property
    def name(self) -> str:
        lang = (get_language() or "fr")[:2]
        return getattr(self, f"name_{lang}", "") or self.name_fr

    @property
    def duration(self) -> timedelta:
        return timedelta(minutes=self.duration_minutes)


class Provider(models.Model):
    """A doctor (or other practitioner) whose calendar can be booked."""

    display_name = models.CharField(_("display name"), max_length=80, help_text=_('e.g. "Dr. Ben Ali"'))
    services = models.ManyToManyField(Service, verbose_name=_("services offered"), related_name="providers")
    is_active = models.BooleanField(_("active"), default=True)
    show_name_in_sms = models.BooleanField(
        _("may appear in SMS"), default=False,
        help_text=_("Only used if 'include doctor name in SMS' is also on in clinic settings."),
    )
    display_order = models.PositiveSmallIntegerField(_("display order"), default=0)

    class Meta:
        ordering = ["display_order", "display_name"]
        verbose_name = _("doctor")
        verbose_name_plural = _("doctors")

    def __str__(self) -> str:
        return self.display_name


class AvailabilityRule(models.Model):
    """A recurring weekly working window, e.g. Monday 08:30–12:30."""

    class Weekday(models.IntegerChoices):  # Python's convention: Monday = 0
        MONDAY = 0, _("Monday")
        TUESDAY = 1, _("Tuesday")
        WEDNESDAY = 2, _("Wednesday")
        THURSDAY = 3, _("Thursday")
        FRIDAY = 4, _("Friday")
        SATURDAY = 5, _("Saturday")
        SUNDAY = 6, _("Sunday")

    provider = models.ForeignKey(
        Provider, verbose_name=_("doctor"), on_delete=models.CASCADE, related_name="availability_rules"
    )
    weekday = models.PositiveSmallIntegerField(_("day"), choices=Weekday.choices)
    start_time = models.TimeField(_("from"))
    end_time = models.TimeField(_("until"))
    valid_from = models.DateField(_("valid from"), null=True, blank=True)
    valid_until = models.DateField(_("valid until"), null=True, blank=True, help_text=_("Empty = no end date."))

    class Meta:
        ordering = ["provider", "weekday", "start_time"]
        verbose_name = _("weekly availability")
        verbose_name_plural = _("weekly availability")
        constraints = [
            models.CheckConstraint(condition=models.Q(end_time__gt=models.F("start_time")), name="avail_end_after_start"),
            models.CheckConstraint(
                condition=models.Q(valid_until__isnull=True)
                | models.Q(valid_from__isnull=True)
                | models.Q(valid_until__gte=models.F("valid_from")),
                name="avail_valid_range",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.provider} {self.get_weekday_display()} {self.start_time:%H:%M}-{self.end_time:%H:%M}"


class TimeOff(models.Model):
    """Absence of one doctor, or a clinic-wide closure when no doctor is selected."""

    provider = models.ForeignKey(
        Provider, verbose_name=_("doctor"), null=True, blank=True, on_delete=models.CASCADE,
        related_name="time_off", help_text=_("Leave empty to close the whole clinic (e.g. public holiday)."),
    )
    start_at = models.DateTimeField(_("from"))
    end_at = models.DateTimeField(_("until"))
    reason_internal = models.CharField(_("internal note"), max_length=120, blank=True)

    class Meta:
        ordering = ["-start_at"]
        verbose_name = _("time off / closure")
        verbose_name_plural = _("time off / closures")
        constraints = [models.CheckConstraint(condition=models.Q(end_at__gt=models.F("start_at")), name="timeoff_end_after_start")]

    def __str__(self) -> str:
        who = self.provider or _("Whole clinic")
        return f"{who}: {timezone.localtime(self.start_at):%Y-%m-%d %H:%M} → {timezone.localtime(self.end_at):%Y-%m-%d %H:%M}"


class ExtraHours(models.Model):
    """One-off extra working hours on a specific date, e.g. "Dr X works Saturday the 20th, 9–12".

    Adds bookable time on top of the weekly availability (time off still wins).
    """

    provider = models.ForeignKey(
        Provider, verbose_name=_("doctor"), on_delete=models.CASCADE, related_name="extra_hours"
    )
    date = models.DateField(_("date"))
    start_time = models.TimeField(_("from"))
    end_time = models.TimeField(_("until"))
    note = models.CharField(_("internal note"), max_length=120, blank=True)

    class Meta:
        ordering = ["-date", "start_time"]
        verbose_name = _("extra hours")
        verbose_name_plural = _("extra hours")
        constraints = [
            models.CheckConstraint(condition=models.Q(end_time__gt=models.F("start_time")), name="extra_end_after_start"),
        ]

    def __str__(self) -> str:
        return f"{self.provider} {self.date:%Y-%m-%d} {self.start_time:%H:%M}-{self.end_time:%H:%M}"


class Appointment(models.Model):
    class Status(models.TextChoices):
        BOOKED = "booked", _("booked")
        CONFIRMED = "confirmed", _("confirmed")
        ARRIVED = "arrived", _("arrived (waiting)")
        CANCELLED = "cancelled", _("cancelled")
        NO_SHOW = "no_show", _("no-show")
        COMPLETED = "completed", _("completed")

    class Source(models.TextChoices):
        ONLINE = "online", _("online booking")
        RECEPTION = "reception", _("reception (phone)")
        WALK_IN = "walk_in", _("walk-in")

    class CancellationReason(models.TextChoices):
        # A short fixed list on purpose: never free text, so no medical detail can end up here.
        PATIENT = "patient", _("patient request")
        PATIENT_ONLINE = "patient_online", _("patient (via link)")
        CLINIC = "clinic", _("clinic decision")
        DOCTOR_ABSENT = "doctor_absent", _("doctor absent")
        DUPLICATE = "duplicate", _("duplicate booking")
        OTHER = "other", _("other")

    # Statuses that occupy the doctor's time. Only these take part in the overlap constraint.
    ACTIVE_STATUSES = ["booked", "confirmed", "arrived", "completed", "no_show"]

    # Allowed status changes. Cancelled is final: re-book instead, so reminders stay correct.
    TRANSITIONS: dict[str, set[str]] = {
        "booked": {"confirmed", "arrived", "cancelled", "no_show", "completed"},
        "confirmed": {"booked", "arrived", "cancelled", "no_show", "completed"},
        "arrived": {"completed", "confirmed"},  # confirmed = undo a wrong "arrived"
        "no_show": {"arrived", "completed"},  # late patient, or correction of a mistake
        "completed": {"no_show"},  # correction of a mistake
        "cancelled": set(),
    }

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    patient = models.ForeignKey(
        "patients.Patient", verbose_name=_("patient"), on_delete=models.PROTECT, related_name="appointments"
    )
    provider = models.ForeignKey(Provider, verbose_name=_("doctor"), on_delete=models.PROTECT, related_name="appointments")
    service = models.ForeignKey(Service, verbose_name=_("service"), on_delete=models.PROTECT, related_name="appointments")
    start_at = models.DateTimeField(_("start"))
    end_at = models.DateTimeField(_("end"), help_text=_("Computed from the service duration."))
    status = models.CharField(_("status"), max_length=12, choices=Status.choices, default=Status.BOOKED, db_index=True)
    source = models.CharField(_("source"), max_length=12, choices=Source.choices, default=Source.RECEPTION)
    # Incremented on every reschedule; part of reminder idempotency keys (milestone c).
    version = models.PositiveIntegerField(default=1, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name=_("created by"), null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )
    cancelled_at = models.DateTimeField(_("cancelled at"), null=True, blank=True, editable=False)
    cancellation_reason = models.CharField(
        _("cancellation reason"), max_length=20, choices=CancellationReason.choices, blank=True
    )
    arrived_at = models.DateTimeField(_("arrived at"), null=True, blank=True, editable=False)
    # Waiting-room number, per doctor and per day, given when the patient is marked as arrived.
    queue_number = models.PositiveSmallIntegerField(_("queue number"), null=True, blank=True, editable=False)
    created_at = models.DateTimeField(_("created"), auto_now_add=True)
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["start_at"]
        verbose_name = _("appointment")
        verbose_name_plural = _("appointments")
        indexes = [models.Index(fields=["provider", "start_at"])]
        constraints = [
            models.CheckConstraint(condition=models.Q(end_at__gt=models.F("start_at")), name="appt_end_after_start"),
            # THE double-booking guard. PostgreSQL itself refuses two active appointments of
            # the same doctor whose [start, end) ranges overlap, however many requests race.
            # Requires the btree_gist extension (migration 0001).
            ExclusionConstraint(
                name="appt_no_overlap_per_provider",
                expressions=[
                    (TsTzRange("start_at", "end_at", RangeBoundary()), RangeOperators.OVERLAPS),
                    ("provider", RangeOperators.EQUAL),
                ],
                condition=models.Q(status__in=["booked", "confirmed", "arrived", "completed", "no_show"]),
                violation_error_message=_("This doctor already has an appointment at that time."),
            ),
        ]

    def __str__(self) -> str:
        return f"{timezone.localtime(self.start_at):%Y-%m-%d %H:%M} · {self.provider} · {self.patient.full_name}"

    def audit_repr(self) -> str:
        # No patient name/phone in the audit trail's summary column; the id is enough.
        return f"#{self.pk} {timezone.localtime(self.start_at):%Y-%m-%d %H:%M} {self.provider}"

    @property
    def is_active(self) -> bool:
        return self.status in self.ACTIVE_STATUSES

    def compute_end(self) -> None:
        if self.start_at and self.service_id:
            self.end_at = self.start_at + self.service.duration

    def clean_fields(self, exclude=None) -> None:
        # end_at is derived from the service, never typed in: compute it before field checks.
        self.compute_end()
        super().clean_fields(exclude=exclude)

    def validate_constraints(self, exclude=None) -> None:
        # Overlaps are checked in clean() with a readable message, and enforced by PostgreSQL.
        # Django's Python-side check of the conditional exclusion constraint is skipped:
        # it is redundant, and in Django 5.2 it fails to resolve the `status` condition.
        super().validate_constraints(exclude={*(exclude or ()), "end_at"})

    def clean(self) -> None:
        errors: dict[str, str] = {}
        if self.service_id and self.provider_id and not self.provider.services.filter(pk=self.service_id).exists():
            errors["service"] = _("This doctor does not offer this service.")
        self.compute_end()

        if self.pk:
            previous = Appointment.objects.filter(pk=self.pk).values_list("status", flat=True).first()
            if previous and previous != self.status and self.status not in self.TRANSITIONS.get(previous, set()):
                errors["status"] = _("Cannot change status from %(old)s to %(new)s.") % {
                    "old": self.Status(previous).label,
                    "new": self.Status(self.status).label,
                }

        # Friendly early check. The exclusion constraint remains the real guarantee.
        if self.is_active and self.provider_id and self.start_at and self.end_at:
            clash = (
                Appointment.objects.filter(
                    provider_id=self.provider_id,
                    status__in=self.ACTIVE_STATUSES,
                    start_at__lt=self.end_at,
                    end_at__gt=self.start_at,
                )
                .exclude(pk=self.pk)
                .exists()
            )
            if clash:
                errors["start_at"] = _("This doctor already has an appointment at that time.")
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.end_at is None:
            self.compute_end()
        if self.status == self.Status.CANCELLED and self.cancelled_at is None:
            self.cancelled_at = timezone.now()
        if self.status == self.Status.ARRIVED:
            if self.arrived_at is None:
                self.arrived_at = timezone.now()
            if self.queue_number is None:
                self.queue_number = self._next_queue_number()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:  # status helpers set these fields as a side effect
            kwargs["update_fields"] = {*update_fields, "cancelled_at", "arrived_at", "queue_number"}
        super().save(*args, **kwargs)

    def _next_queue_number(self) -> int:
        from scheduling.db import lock_provider_calendar

        with transaction.atomic():
            lock_provider_calendar(self.provider_id)  # two receptionists can't hand out the same number
            day = timezone.localtime(self.start_at).date()
            current = (
                Appointment.objects.filter(provider_id=self.provider_id, start_at__date=day)
                .exclude(pk=self.pk)
                .aggregate(m=models.Max("queue_number"))["m"]
            )
        return (current or 0) + 1

    def can_transition_to(self, new_status: str) -> bool:
        return new_status in self.TRANSITIONS.get(self.status, set())


class AccessToken(models.Model):
    """Lets a patient open, cancel or reschedule ONE appointment without an account.

    The link carries a short random token (64 bits, ~11 characters: SMS length costs money).
    Only its SHA-256 hash is stored, so a database leak does not leak working links.
    A token works until the appointment starts (validity follows reschedules) unless revoked.
    """

    appointment = models.ForeignKey(Appointment, on_delete=models.CASCADE, related_name="access_tokens")
    token_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = _("patient link")
        verbose_name_plural = _("patient links")

    def __str__(self) -> str:
        return f"link for appointment #{self.appointment_id}"
