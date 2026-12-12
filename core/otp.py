"""
Optional two-factor authentication for staff (TOTP via django-otp).

Rules:
* A staff user who has a confirmed TOTP device must always enter a code.
* Members of settings.STAFF_2FA_REQUIRED_GROUPS cannot use the dashboard until they have one.
* Everyone else logs in with a password only.
Devices are enrolled by an admin under "TOTP devices" (it shows a QR code to scan).
"""

from __future__ import annotations

from django.conf import settings
from django_otp import user_has_device
from django_otp.forms import OTPAuthenticationFormMixin
from django.contrib.admin.forms import AdminAuthenticationForm
from django import forms
from django.utils.translation import gettext_lazy as _


def two_factor_required(user) -> bool:
    if not user.is_authenticated:
        return False
    if user_has_device(user, confirmed=True):
        return True
    required = set(settings.STAFF_2FA_REQUIRED_GROUPS)
    return bool(required) and user.groups.filter(name__in=required).exists()


class OptionalOTPAdminAuthenticationForm(OTPAuthenticationFormMixin, AdminAuthenticationForm):
    otp_token = forms.CharField(
        label=_("Authenticator code (only if 2FA is enabled for you)"),
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}),
    )
    # Fields used by OTPAuthenticationFormMixin; hidden because we only support TOTP.
    otp_device = forms.CharField(required=False, widget=forms.HiddenInput)
    otp_challenge = forms.CharField(required=False, widget=forms.HiddenInput)

    def clean(self):
        self.cleaned_data = super().clean()
        user = self.get_user()
        if user is not None and user_has_device(user, confirmed=True):
            self.clean_otp(user)
        return self.cleaned_data
