from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _

from core.phone import mask_phone, normalize_tn_mobile


def clean_name(value: str) -> str:
    return " ".join((value or "").split())


class Patient(models.Model):
    """Minimal patient record: name, phone, SMS language. Nothing medical.

    The phone is NOT unique: family members often share one number. A booking reuses a
    patient only when both the name (case-insensitive) and the phone match.
    """

    full_name = models.CharField(_("full name"), max_length=120)
    # Normalised to E.164 in clean(); the DB check below rejects anything else.
    phone_e164 = models.CharField(_("mobile phone"), max_length=16, db_index=True)
    preferred_language = models.CharField(
        _("SMS language"), max_length=5, choices=settings.LANGUAGES, default="fr"
    )
    created_at = models.DateTimeField(_("created"), auto_now_add=True)

    class Meta:
        ordering = ["full_name"]
        verbose_name = _("patient")
        verbose_name_plural = _("patients")
        constraints = [
            models.CheckConstraint(
                condition=models.Q(phone_e164__regex=r"^\+216[0-9]{8}$"), name="patient_phone_e164"
            )
        ]

    def __str__(self) -> str:
        return f"{self.full_name} ({self.phone_e164})"

    def audit_repr(self) -> str:
        return f"{self.full_name} ({mask_phone(self.phone_e164)})"

    def clean(self) -> None:
        self.full_name = clean_name(self.full_name)
        # Accept "22 123 456" etc. in forms; always store E.164.
        try:
            self.phone_e164 = normalize_tn_mobile(self.phone_e164)
        except ValidationError as exc:
            raise ValidationError({"phone_e164": exc.messages}) from exc

    @classmethod
    def find_or_create(cls, full_name: str, phone: str, language: str = "fr") -> Patient:
        """Used by the booking page and walk-in form. Raises ValidationError on a bad phone."""
        name = clean_name(full_name)
        e164 = normalize_tn_mobile(phone)
        patient = cls.objects.filter(phone_e164=e164, full_name__iexact=name).order_by("pk").first()
        if patient is None:
            patient = cls.objects.create(full_name=name, phone_e164=e164, preferred_language=language)
        elif patient.preferred_language != language:
            patient.preferred_language = language
            patient.save(update_fields=["preferred_language"])
        return patient
