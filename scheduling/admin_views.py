"""Reception calendar (day / week) and quick booking form, served inside the admin."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django import forms
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from audit.models import AuditEvent
from audit.services import log_event
from core.models import ClinicSettings
from core.phone import normalize_tn_mobile
from patients.models import Patient, clean_name
from scheduling.models import Appointment, AvailabilityRule, ExtraHours, Provider, Service, TimeOff
from scheduling.services import SlotTaken, book_appointment
from scheduling.slots import working_windows


# --- calendar grid -------------------------------------------------------------------------------


@dataclass
class Block:
    appointments: list[Appointment] = field(default_factory=list)
    rowspan: int = 1


@dataclass
class Cell:
    kind: str  # "block", "covered", "open", "closed"
    block: Block | None = None
    start: datetime | None = None
    provider_id: int | None = None


@dataclass
class Column:
    label: str
    provider: Provider
    day: date
    cells: list[Cell] = field(default_factory=list)


def _local(day: date, t: time) -> datetime:
    return datetime.combine(day, t, tzinfo=timezone.get_current_timezone())


def build_calendar(columns: list[Column], step_minutes: int) -> list[datetime]:
    """Fill each column's cells; return the row start times (of the first column's day)."""
    step = timedelta(minutes=step_minutes)
    provider_ids = {c.provider.pk for c in columns}
    days = {c.day for c in columns}
    first_day, last_day = min(days), max(days)
    range_start, range_end = _local(first_day, time.min), _local(last_day + timedelta(days=1), time.min)

    rules = list(AvailabilityRule.objects.filter(provider_id__in=provider_ids))
    appts = list(
        Appointment.objects.filter(provider_id__in=provider_ids, start_at__lt=range_end, end_at__gt=range_start)
        .exclude(status=Appointment.Status.CANCELLED)
        .select_related("patient", "service")
        .order_by("start_at")
    )
    time_off = list(
        TimeOff.objects.filter(Q(provider_id__in=provider_ids) | Q(provider__isnull=True),
                               start_at__lt=range_end, end_at__gt=range_start)
    )

    extras = list(ExtraHours.objects.filter(provider_id__in=provider_ids, date__gte=first_day, date__lte=last_day))

    def windows_for(col: Column) -> list[tuple[time, time]]:
        return working_windows(
            col.day,
            [r for r in rules if r.provider_id == col.provider.pk],
            [e for e in extras if e.provider_id == col.provider.pk],
        )

    # Visible hours: union of working windows and appointments, default 08:00-18:00.
    open_t, close_t = time(8, 0), time(18, 0)
    starts = [w[0] for c in columns for w in windows_for(c)] + [timezone.localtime(a.start_at).time() for a in appts]
    ends = [w[1] for c in columns for w in windows_for(c)] + [timezone.localtime(a.end_at).time() for a in appts]
    if starts:
        open_t = min(starts)
        close_t = max(ends)
    open_minutes = (open_t.hour * 60 + open_t.minute) // step_minutes * step_minutes
    row_count = max(1, -(-((close_t.hour * 60 + close_t.minute) - open_minutes) // step_minutes))
    row_offsets = [timedelta(minutes=open_minutes) + i * step for i in range(row_count)]

    for col in columns:
        col_windows = windows_for(col)
        col_off = [t for t in time_off if t.provider_id in (None, col.provider.pk)]
        col_appts = [a for a in appts if a.provider_id == col.provider.pk
                     and timezone.localtime(a.start_at).date() == col.day]
        midnight = _local(col.day, time.min)
        row_starts = [midnight + off for off in row_offsets]
        cells: list[Cell] = []
        current: Block | None = None
        block_end: datetime | None = None
        for row_start in row_starts:
            row_end = row_start + step
            here = [a for a in col_appts if row_start <= a.start_at < row_end]
            if current is not None and block_end is not None and row_start < block_end:
                current.appointments.extend(here)
                block_end = max([block_end] + [a.end_at for a in here])
                current.rowspan += 1
                cells.append(Cell("covered"))
                continue
            current, block_end = None, None
            if here:
                current = Block(appointments=list(here))
                block_end = max(a.end_at for a in here)
                cells.append(Cell("block", block=current, start=row_start))
                continue
            working = any(_local(col.day, w_start) <= row_start and row_end <= _local(col.day, w_end)
                          for w_start, w_end in col_windows)
            off = any(t.start_at < row_end and row_start < t.end_at for t in col_off)
            cells.append(Cell("open" if working and not off else "closed", start=row_start, provider_id=col.provider.pk))
        col.cells = cells
    return [_local(first_day, time.min) + off for off in row_offsets]


def calendar_view(model_admin, request):
    if not model_admin.has_view_permission(request):
        raise PermissionDenied
    clinic = ClinicSettings.get_solo()
    mode = "week" if request.GET.get("view") == "week" else "day"
    try:
        day = date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        day = timezone.localdate()
    providers = list(Provider.objects.filter(is_active=True).order_by("display_order", "display_name"))
    provider = None
    if mode == "week":
        provider = next((p for p in providers if str(p.pk) == request.GET.get("provider")), providers[0] if providers else None)
        monday = day - timedelta(days=day.weekday())
        columns = [Column(label="", provider=provider, day=monday + timedelta(days=i)) for i in range(7)] if provider else []
        prev_day, next_day = monday - timedelta(days=7), monday + timedelta(days=7)
    else:
        columns = [Column(label=p.display_name, provider=p, day=day) for p in providers]
        prev_day, next_day = day - timedelta(days=1), day + timedelta(days=1)

    rows = build_calendar(columns, clinic.slot_step_minutes) if columns else []
    grid = [(row, [col.cells[i] for col in columns]) for i, row in enumerate(rows)]
    context = {
        **model_admin.admin_site.each_context(request),
        "opts": model_admin.model._meta,
        "title": _("Calendar"),
        "mode": mode,
        "day": day,
        "today": timezone.localdate(),
        "prev_day": prev_day,
        "next_day": next_day,
        "columns": columns,
        "grid": grid,
        "providers": providers,
        "provider": provider,
        "can_add": model_admin.has_add_permission(request),
        "quick_url": reverse("admin:scheduling_appointment_quick"),
    }
    return TemplateResponse(request, "admin/scheduling/calendar.html", context)


# --- quick booking (phone call or walk-in) -----------------------------------------------------


class QuickBookingForm(forms.Form):
    full_name = forms.CharField(label=gettext_lazy("Patient name"), max_length=120)
    phone = forms.CharField(label=gettext_lazy("Mobile number"), max_length=20,
                            help_text=gettext_lazy("8 digits, e.g. 22 123 456"))
    language = forms.ChoiceField(label=gettext_lazy("SMS language"), choices=settings.LANGUAGES, initial="fr")
    service = forms.ModelChoiceField(label=gettext_lazy("Service"), queryset=Service.objects.filter(is_active=True))
    provider = forms.ModelChoiceField(label=gettext_lazy("Doctor"), queryset=Provider.objects.filter(is_active=True))
    day = forms.DateField(label=gettext_lazy("Date"), widget=forms.DateInput(attrs={"type": "date"}))
    start_time = forms.TimeField(label=gettext_lazy("Time"), widget=forms.TimeInput(attrs={"type": "time", "step": 300}))
    source = forms.ChoiceField(
        label=gettext_lazy("Source"),
        choices=[(Appointment.Source.RECEPTION, Appointment.Source.RECEPTION.label),
                 (Appointment.Source.WALK_IN, Appointment.Source.WALK_IN.label)],
    )
    # Shown only after a same-day warning: reception confirms a second appointment that day on purpose.
    confirm_same_day = forms.BooleanField(
        label=gettext_lazy("Book anyway (this patient already has an appointment that day)"), required=False,
    )

    def clean_phone(self):
        return normalize_tn_mobile(self.cleaned_data["phone"])

    def clean(self):
        data = super().clean()
        service, provider = data.get("service"), data.get("provider")
        if service and provider and not provider.services.filter(pk=service.pk).exists():
            self.add_error("service", _("This doctor does not offer this service."))
        return data


def same_day_appointments(full_name: str, phone_e164: str, day: date) -> list[Appointment]:
    """Active appointments of the same patient (same name + phone) on `day`. Used for a soft warning."""
    return list(
        Appointment.objects.filter(
            patient__phone_e164=phone_e164,
            patient__full_name__iexact=clean_name(full_name),
            status__in=Appointment.ACTIVE_STATUSES,
            start_at__date=day,
        ).select_related("provider").order_by("start_at")
    )


def quick_booking_view(model_admin, request):
    if not model_admin.has_add_permission(request):
        raise PermissionDenied
    clinic = ClinicSettings.get_solo()
    now = timezone.localtime()
    rounded = now.replace(second=0, microsecond=0, minute=now.minute - now.minute % clinic.slot_step_minutes)
    initial = {
        "day": request.GET.get("date") or now.date().isoformat(),
        "start_time": request.GET.get("time") or rounded.strftime("%H:%M"),
        "provider": request.GET.get("provider"),
        "service": request.GET.get("service"),
        "source": request.GET.get("source") or Appointment.Source.RECEPTION,
        "language": clinic.default_language,
    }
    # Follow-up booking: "?patient=<id>" pre-fills the patient's name, phone and SMS language.
    follow_up_patient = None
    if request.GET.get("patient", "").isdigit():
        follow_up_patient = Patient.objects.filter(pk=int(request.GET["patient"])).first()
        if follow_up_patient:
            initial.update(full_name=follow_up_patient.full_name, phone=follow_up_patient.phone_e164,
                           language=follow_up_patient.preferred_language)

    form = QuickBookingForm(request.POST or None, initial=initial)
    same_day: list[Appointment] = []
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        start = timezone.make_aware(datetime.combine(d["day"], d["start_time"]), timezone.get_current_timezone())
        same_day = same_day_appointments(d["full_name"], d["phone"], d["day"])
        if same_day and not d["confirm_same_day"]:
            form.add_error(None, _("This patient already has an appointment on this day. "
                                   "Tick 'Book anyway' to add another one."))
        else:
            try:
                result = book_appointment(
                    full_name=d["full_name"], phone=d["phone"], language=d["language"],
                    service=d["service"], providers=[d["provider"]], start=start, source=d["source"],
                    actor=request.user, request=request,
                    enforce_booking_window=False, require_free_slot=False,
                )
            except SlotTaken:
                form.add_error("start_time", _("This doctor already has an appointment at that time."))
            except ValidationError as exc:
                form.add_error("phone", exc)
            else:
                messages.success(request, _("Appointment booked: %(when)s with %(doctor)s.") % {
                    "when": timezone.localtime(result.appointment.start_at).strftime("%d/%m %H:%M"),
                    "doctor": result.appointment.provider.display_name,
                })
                return redirect(reverse("admin:scheduling_appointment_calendar") + f"?date={d['day'].isoformat()}")
    context = {
        **model_admin.admin_site.each_context(request),
        "opts": model_admin.model._meta,
        "title": _("Quick booking"),
        "form": form,
        "same_day": same_day,
        "follow_up_patient": follow_up_patient,
    }
    return TemplateResponse(request, "admin/scheduling/quick_booking.html", context)


# --- printing: day list and waiting-room ticket --------------------------------------------------


def print_day_view(model_admin, request):
    """Printable list of the day's appointments (all doctors, or one). Name, time and service only:
    no phone numbers on paper that may lie around the reception desk."""
    if not model_admin.has_view_permission(request):
        raise PermissionDenied
    try:
        day = date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        day = timezone.localdate()
    appts = (
        Appointment.objects.filter(start_at__date=day, status__in=Appointment.ACTIVE_STATUSES)
        .select_related("patient", "provider", "service")
        .order_by("provider__display_order", "provider__display_name", "start_at")
    )
    provider = None
    if request.GET.get("provider", "").isdigit():
        provider = Provider.objects.filter(pk=int(request.GET["provider"])).first()
        appts = appts.filter(provider=provider)
    groups: dict[Provider, list[Appointment]] = {}
    for a in appts:
        groups.setdefault(a.provider, []).append(a)
    log_event(AuditEvent.Action.EXPORT, request=request, object_repr=f"day list {day.isoformat()}")
    return TemplateResponse(request, "admin/scheduling/print_day.html", {
        "day": day, "groups": groups, "provider": provider, "clinic": ClinicSettings.get_solo(),
    })


def ticket_view(model_admin, request, pk: int):
    """Small waiting-room ticket: clinic, doctor, queue number, time. No patient name on it."""
    appt = Appointment.objects.select_related("provider", "service").filter(pk=pk).first()
    if appt is None or not model_admin.has_view_permission(request, appt):
        raise PermissionDenied
    return TemplateResponse(request, "admin/scheduling/ticket.html", {
        "appointment": appt, "clinic": ClinicSettings.get_solo(),
    })
