from __future__ import annotations

from datetime import time

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _


class User(AbstractUser):
    """Staff account. A custom user model from day one makes later changes painless."""

    class Meta:
        verbose_name = _("staff user")
        verbose_name_plural = _("staff users")


class ClinicSettings(models.Model):
    """Single-row table with the clinic's operational settings, editable in the admin."""

    clinic_name = models.CharField(_("clinic name"), max_length=80, default="[CLINIC NAME]")
    clinic_phone = models.CharField(
        _("clinic phone (shown to patients)"), max_length=30, blank=True,
        help_text=_("Shown on the booking page and in cancellation messages. Optional."),
    )
    default_language = models.CharField(
        _("default language"), max_length=5, choices=settings.LANGUAGES, default="fr"
    )

    # Booking rules
    slot_step_minutes = models.PositiveSmallIntegerField(
        _("slot step (minutes)"), default=15, validators=[MinValueValidator(5), MaxValueValidator(120)],
        help_text=_("Spacing between proposed start times."),
    )
    booking_horizon_days = models.PositiveSmallIntegerField(
        _("booking horizon (days)"), default=30, validators=[MinValueValidator(1), MaxValueValidator(180)],
        help_text=_("How far ahead patients may book online."),
    )
    minimum_notice_minutes = models.PositiveIntegerField(
        _("minimum notice (minutes)"), default=120,
        help_text=_("Patients cannot book online closer than this to the start time."),
    )

    require_sms_consent_checkbox = models.BooleanField(
        _("require SMS consent checkbox"), default=True,
        help_text=_("Patients must tick 'I agree to receive SMS about this appointment'. "
                    "Ask the clinic's lawyer whether a notice alone is enough."),
    )

    # Reminder rules (used from milestone c)
    send_window_start = models.TimeField(_("send SMS from"), default=time(8, 0))
    send_window_end = models.TimeField(_("send SMS until"), default=time(20, 0))
    sms_include_doctor_name = models.BooleanField(
        _("include doctor name in SMS"), default=False,
        help_text=_("Off by default for privacy. A doctor's name can reveal a specialty."),
    )

    # Data retention
    retention_months = models.PositiveSmallIntegerField(
        _("keep appointment data for (months)"), default=24, validators=[MinValueValidator(1)],
        help_text=_("Older appointments are deleted by the purge job. Confirm this period with the clinic's lawyer."),
    )

    class Meta:
        verbose_name = _("clinic settings")
        verbose_name_plural = _("clinic settings")
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="clinicsettings_singleton")]

    def __str__(self) -> str:
        return str(_("Clinic settings"))

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get_solo(cls) -> ClinicSettings:
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj
