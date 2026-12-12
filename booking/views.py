"""
Public, mobile-first booking pages. Server-rendered, work without JavaScript.

Flow: service -> doctor -> day & time -> name & phone -> confirmation (patient link page).
Steps with a single choice are skipped automatically.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from audit.models import AuditEvent
from audit.services import log_event
from core.models import ClinicSettings
from core.net import client_ip
from core.ratelimit import allow
from booking.forms import PatientDetailsForm
from scheduling.models import Appointment, Provider, Service
from scheduling.services import SlotTaken, TooManyBookings, book_appointment, cancel_appointment, reschedule_appointment
from scheduling.slots import Slot, available_slots, group_by_local_date, merge_any_provider
from scheduling.tokens import resolve_token

WHEN_FORMAT = "%Y%m%d%H%M"


# --- helpers ---------------------------------------------------------------------------------


def _bookable_services():
    return (
        Service.objects.filter(is_active=True, is_bookable_online=True, providers__is_active=True)
        .distinct()
        .order_by("display_order", "name_fr")
    )


def _service_or_404(service_id: int) -> Service:
    return get_object_or_404(_bookable_services(), pk=service_id)


def _providers_for(service: Service, provider_key: str) -> list[Provider]:
    qs = service.providers.filter(is_active=True).order_by("display_order", "display_name")
    if provider_key == "any":
        providers = list(qs)
    elif provider_key.isdigit():
        providers = list(qs.filter(pk=int(provider_key)))
    else:
        providers = []
    if not providers:
        raise Http404
    return providers


def _parse_when(value: str) -> datetime:
    try:
        naive = datetime.strptime(value, WHEN_FORMAT)
    except ValueError as exc:
        raise Http404 from exc
    return timezone.make_aware(naive, timezone.get_current_timezone())


def _slots(service: Service, providers: list[Provider], provider_key: str, *, exclude_appointment_id=None) -> list[Slot]:
    clinic = ClinicSettings.get_solo()
    today = timezone.localdate()
    slots = available_slots(
        service, providers, today, today + timedelta(days=clinic.booking_horizon_days),
        clinic=clinic, exclude_appointment_id=exclude_appointment_id,
    )
    if provider_key == "any":
        slots = merge_any_provider(slots, [p.pk for p in providers])
    return slots


def _day_view(slots: list[Slot], selected: str | None) -> dict:
    """Context for the day chips + time buttons."""
    by_day = group_by_local_date(slots)
    days = sorted(by_day)
    chosen: date | None = None
    if selected:
        try:
            chosen = date.fromisoformat(selected)
        except ValueError:
            chosen = None
    if chosen not in by_day:
        chosen = days[0] if days else None
    periods: list[tuple[str, list[Slot]]] = []
    if chosen:
        buckets = {"morning": [], "afternoon": [], "evening": []}
        for slot in by_day[chosen]:
            hour = slot.local_start.hour
            buckets["morning" if hour < 12 else "afternoon" if hour < 17 else "evening"].append(slot)
        labels = {"morning": _("Morning"), "afternoon": _("Afternoon"), "evening": _("Evening")}
        periods = [(labels[k], v) for k, v in buckets.items() if v]
    return {"days": days, "chosen_day": chosen, "periods": periods}


def _rate_limited(request, scope: str, limit: int, window: int) -> bool:
    return not allow(scope, client_ip(request), limit=limit, window_seconds=window)


# --- booking flow ------------------------------------------------------------------------------


def choose_service(request):
    services = list(_bookable_services())
    if len(services) == 1:
        return redirect("booking:provider", service_id=services[0].pk)
    return render(request, "booking/choose_service.html", {"services": services, "step": 1})


def choose_provider(request, service_id: int):
    service = _service_or_404(service_id)
    providers = list(service.providers.filter(is_active=True).order_by("display_order", "display_name"))
    if len(providers) == 1:
        return redirect("booking:slots", service_id=service.pk, provider_key=str(providers[0].pk))
    return render(request, "booking/choose_provider.html", {"service": service, "providers": providers, "step": 2})


def choose_slot(request, service_id: int, provider_key: str):
    service = _service_or_404(service_id)
    providers = _providers_for(service, provider_key)
    slots = _slots(service, providers, provider_key)
    context = {
        "service": service,
        "provider": providers[0] if provider_key != "any" else None,
        "provider_key": provider_key,
        "step": 3,
        **_day_view(slots, request.GET.get("date")),
    }
    return render(request, "booking/choose_slot.html", context)


@never_cache
@require_http_methods(["GET", "POST"])
def enter_details(request, service_id: int, provider_key: str, when: str):
    service = _service_or_404(service_id)
    providers = _providers_for(service, provider_key)
    start = _parse_when(when)
    slots_url = reverse("booking:slots", args=[service.pk, provider_key]) + f"?date={start.date().isoformat()}"

    free_providers = {s.provider_id for s in _slots(service, providers, "all") if s.start == start}
    candidates = [p for p in providers if p.pk in free_providers]
    if not candidates:
        messages.warning(request, _("Sorry, this time is no longer available. Please choose another one."))
        return HttpResponseRedirect(slots_url)

    clinic = ClinicSettings.get_solo()
    form = PatientDetailsForm(request.POST or None, require_consent=clinic.require_sms_consent_checkbox)
    if request.method == "POST":
        if _rate_limited(request, "book-ip", settings.RATELIMIT_BOOKING_PER_IP_PER_HOUR, 3600):
            messages.error(request, _("Too many attempts. Please try again later or call the clinic."))
        elif form.looks_like_bot():
            messages.error(request, _("Something went wrong. Please try again."))
            form = PatientDetailsForm(require_consent=clinic.require_sms_consent_checkbox)
        elif form.is_valid():
            try:
                result = book_appointment(
                    full_name=form.cleaned_data["full_name"],
                    phone=form.cleaned_data["phone"],
                    language=translation.get_language() or clinic.default_language,
                    service=service,
                    providers=candidates,
                    start=start,
                    source=Appointment.Source.ONLINE,
                    request=request,
                )
            except SlotTaken:
                messages.warning(request, _("Sorry, someone just booked this time. Please choose another one."))
                return HttpResponseRedirect(slots_url)
            except TooManyBookings:
                messages.error(request, _("This phone number already has several upcoming appointments. "
                                          "Please call the clinic."))
            except ValidationError as exc:
                form.add_error("phone", exc)
            else:
                return redirect(reverse("booking:manage", args=[result.token]) + "?new=1")

    return render(request, "booking/enter_details.html", {
        "service": service,
        "provider": candidates[0] if provider_key != "any" else None,
        "start": start,
        "form": form,
        "step": 4,
        "slots_url": slots_url,
    })


# --- patient link: view / cancel / reschedule ---------------------------------------------------


def short_link(request, token: str):
    """Short URL used in SMS (/m/<token>): redirect to the page in the patient's language."""
    appointment = resolve_token(token)
    lang = appointment.patient.preferred_language if appointment else translation.get_language()
    with translation.override(lang):
        return redirect("booking:manage", token=token)


def _appointment_from_link(request, token: str) -> Appointment | None:
    if _rate_limited(request, "link-ip", settings.RATELIMIT_LINK_PER_IP_PER_10MIN, 600):
        return None
    return resolve_token(token)


def _invalid_link(request):
    return render(request, "booking/link_invalid.html", status=404)


@never_cache
def manage(request, token: str):
    appointment = _appointment_from_link(request, token)
    if appointment is None:
        return _invalid_link(request)
    log_event(AuditEvent.Action.VIEW, appointment, request=request, actor_kind=AuditEvent.ActorKind.PATIENT)
    can_change = appointment.status in (Appointment.Status.BOOKED, Appointment.Status.CONFIRMED)
    return render(request, "booking/manage.html", {
        "appointment": appointment,
        "token": token,
        "can_change": can_change,
        "is_new": request.GET.get("new") == "1",
        "moved": request.GET.get("moved") == "1",
        "clinic": ClinicSettings.get_solo(),
    })


@never_cache
@require_http_methods(["GET", "POST"])
def cancel(request, token: str):
    appointment = _appointment_from_link(request, token)
    if appointment is None:
        return _invalid_link(request)
    if request.method == "POST" and appointment.can_transition_to(Appointment.Status.CANCELLED):
        cancel_appointment(appointment, reason=Appointment.CancellationReason.PATIENT_ONLINE, request=request)
        messages.success(request, _("Your appointment has been cancelled."))
        return redirect("booking:manage", token=token)
    return render(request, "booking/cancel_confirm.html", {"appointment": appointment, "token": token})


@never_cache
@require_http_methods(["GET", "POST"])
def reschedule(request, token: str):
    appointment = _appointment_from_link(request, token)
    if appointment is None:
        return _invalid_link(request)
    if appointment.status not in (Appointment.Status.BOOKED, Appointment.Status.CONFIRMED):
        return redirect("booking:manage", token=token)

    if request.method == "POST":
        new_start = _parse_when(request.POST.get("when", ""))
        try:
            reschedule_appointment(appointment, new_start, request=request)
        except SlotTaken:
            messages.warning(request, _("Sorry, this time is no longer available. Please choose another one."))
            return redirect(reverse("booking:reschedule", args=[token]) + f"?date={new_start.date().isoformat()}")
        return redirect(reverse("booking:manage", args=[token]) + "?moved=1")

    slots = _slots(appointment.service, [appointment.provider], str(appointment.provider_id),
                   exclude_appointment_id=appointment.pk)
    slots = [s for s in slots if s.start != appointment.start_at]
    pending = None
    if request.GET.get("when"):
        candidate = _parse_when(request.GET["when"])
        if any(s.start == candidate for s in slots):
            pending = candidate
    return render(request, "booking/reschedule.html", {
        "appointment": appointment,
        "token": token,
        "pending": pending,
        **_day_view(slots, request.GET.get("date")),
    })
