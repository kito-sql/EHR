"""
SMS wording. Rendered at send time in the patient's language.

Privacy rules (see the project brief):
* never the service, a diagnosis or a specialty;
* the doctor's name only if BOTH ClinicSettings.sms_include_doctor_name and
  Provider.show_name_in_sms are on (a doctor's name can reveal a specialty);
* the link opens a page where the patient can confirm, move or cancel.

Length matters: a French SMS fits in 160 GSM-7 characters; Arabic uses UCS-2 (70 per segment).
The French wording deliberately avoids characters outside GSM-7 (like "ê" or "ç") so it is not
switched to the more expensive UCS-2 encoding.
"""

from __future__ import annotations

from datetime import datetime

from django.conf import settings
from django.utils import timezone, translation
from django.utils.translation import gettext as _

# GSM 03.38 basic character set + the extension table characters (which count as 2).
GSM7_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿"
    "abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM7_EXTENDED = set("^{}\\[~]|€\f")


def sms_segments(text: str) -> int:
    """Number of SMS segments the text will be billed as."""
    if all(c in GSM7_BASIC or c in GSM7_EXTENDED for c in text):
        length = sum(2 if c in GSM7_EXTENDED else 1 for c in text)
        return 1 if length <= 160 else -(-length // 153)
    length = len(text.encode("utf-16-le")) // 2
    return 1 if length <= 70 else -(-length // 67)


def is_gsm7(text: str) -> bool:
    return all(c in GSM7_BASIC or c in GSM7_EXTENDED for c in text)


def _when(start: datetime, now: datetime) -> str:
    day = timezone.localtime(start).date()
    today = timezone.localtime(now).date()
    if day == today:
        return _("today")
    if (day - today).days == 1:
        return _("tomorrow")
    return _("on %(date)s") % {"date": timezone.localtime(start).strftime("%d/%m")}


def render(message, *, link: str, now: datetime | None = None) -> str:
    """The SMS text for an OutboundMessage. `link` is the patient's short link."""
    from core.models import ClinicSettings

    appointment = message.appointment
    clinic = ClinicSettings.get_solo()
    now = now or timezone.now()
    with translation.override(message.language or settings.LANGUAGE_CODE):
        values = {
            "when": _when(appointment.start_at, now),
            "time": timezone.localtime(appointment.start_at).strftime("%H:%M"),
            "clinic": clinic.clinic_name,
            "doctor": "",
            "link": link,
        }
        if clinic.sms_include_doctor_name and appointment.provider.show_name_in_sms:
            values["doctor"] = _(" with %(name)s") % {"name": appointment.provider.display_name}
        if message.kind == "reminder":
            text = _("Reminder: appointment %(when)s at %(time)s at %(clinic)s%(doctor)s. Confirm or cancel: %(link)s")
        elif message.kind == "confirmation":
            text = _("Appointment %(when)s at %(time)s at %(clinic)s%(doctor)s. Confirm, move or cancel: %(link)s")
        else:  # cancellation
            text = _("Your appointment %(when)s at %(time)s at %(clinic)s is cancelled by the clinic. Book again: %(link)s")
        return text % values
