from __future__ import annotations

import time

from django import forms
from django.conf import settings
from django.core import signing
from django.utils.translation import gettext_lazy as _

from core.phone import normalize_tn_mobile
from patients.models import clean_name

_SALT = "booking.details-form"


class PatientDetailsForm(forms.Form):
    full_name = forms.CharField(
        label=_("Full name"),
        max_length=120,
        widget=forms.TextInput(attrs={"autocomplete": "name", "autocapitalize": "words"}),
    )
    phone = forms.CharField(
        label=_("Mobile number"),
        max_length=20,
        help_text=_("Tunisian mobile, 8 digits, e.g. 22 123 456"),
        widget=forms.TextInput(attrs={"inputmode": "tel", "autocomplete": "tel-national", "dir": "ltr"}),
    )
    consent = forms.BooleanField(
        label=_("I agree to receive SMS messages about this appointment (confirmation and reminders)."),
        required=True,
    )
    # Honeypot: hidden with CSS. People leave it empty; naive bots fill it in.
    website = forms.CharField(required=False, label=_("Leave this field empty"),
                              widget=forms.TextInput(attrs={"tabindex": "-1", "autocomplete": "off"}))
    # Signed time the form was shown: submissions that are too fast (or forged) are bots.
    rendered = forms.CharField(widget=forms.HiddenInput)

    def __init__(self, *args, require_consent: bool = True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["consent"].required = require_consent
        if not self.is_bound:
            self.initial["rendered"] = signing.dumps(int(time.time()), salt=_SALT)

    def clean_full_name(self) -> str:
        name = clean_name(self.cleaned_data["full_name"])
        if len(name) < 2:
            raise forms.ValidationError(_("Please enter your name."))
        return name

    def clean_phone(self) -> str:
        return normalize_tn_mobile(self.cleaned_data["phone"])

    def looks_like_bot(self) -> bool:
        if self.data.get("website"):
            return True
        try:
            shown_at = signing.loads(self.data.get("rendered", ""), salt=_SALT, max_age=2 * 60 * 60)
        except signing.BadSignature:
            return True
        return time.time() - shown_at < settings.BOOKING_FORM_MIN_SECONDS
