"""
Tunisian mobile phone numbers: validation, normalisation to E.164, masking.

A Tunisian number is +216 followed by 8 digits. Mobile numbers start with one of
settings.TN_MOBILE_PREFIXES (2, 4, 5, 9 by default). Written in-house rather than
pulling in the `phonenumbers` package: the rule is one line and changes rarely.
"""

from __future__ import annotations

import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

# Arabic-Indic and Extended Arabic-Indic digits -> ASCII (phones with Arabic keyboards).
_DIGIT_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_SEPARATORS = re.compile(r"[\s\-.()/ ]")


def normalize_tn_mobile(raw: str | None) -> str:
    """Return the number as +216XXXXXXXX, or raise ValidationError."""
    value = _SEPARATORS.sub("", (raw or "").translate(_DIGIT_MAP))
    if value.startswith("+216"):
        value = value[4:]
    elif value.startswith("00216"):
        value = value[5:]
    elif len(value) == 11 and value.startswith("216"):
        value = value[3:]

    if not re.fullmatch(r"\d{8}", value) or value[0] not in settings.TN_MOBILE_PREFIXES:
        raise ValidationError(
            _("Enter a valid Tunisian mobile number (8 digits, e.g. 22 123 456)."),
            code="invalid_phone",
        )
    return "+216" + value


def mask_phone(e164: str | None) -> str:
    """+21622123456 -> '+216 •••• 34 56'. Used in logs, audit trail and exports."""
    if not e164 or len(e164) < 6:
        return "•••"
    return f"{e164[:4]} •••• {e164[-4:-2]} {e164[-2:]}"


# Anything that looks like a Tunisian number in free text: optional +216/00216, then
# 8 digits either contiguous or grouped 2-3-3 ("22 123 456"). Dates (2026-12-11) don't match.
PHONE_LIKE = re.compile(r"(?<!\d)(?:(?:\+|00)\s?216[\s.\-]?)?\d{2}[\s.\-]?\d{3}[\s.\-]?\d{3}(?!\d)")


def mask_phones_in_text(text: str) -> str:
    return PHONE_LIKE.sub(lambda m: "•••" + re.sub(r"\D", "", m.group(0))[-2:], text)
