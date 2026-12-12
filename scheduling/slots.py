"""
Slot engine: which start times can be booked?

    free slot = inside a weekly availability window
              - minus the doctor's time off and clinic-wide closures
              - minus the doctor's active appointments
              and the whole service duration must fit.

Start times are spaced `slot_step_minutes` apart, counted from the start of each window.
Arithmetic is done in UTC so that a daylight-saving change (Tunisia has none today, but
it has had DST in the past) can never create or swallow a slot.

All the data is loaded in a handful of queries, then computed in Python.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from core.models import ClinicSettings
from scheduling.models import Appointment, AvailabilityRule, ExtraHours, Provider, Service, TimeOff


@dataclass(frozen=True, order=True)
class Slot:
    start: datetime  # aware, UTC
    end: datetime
    provider_id: int

    @property
    def local_start(self) -> datetime:
        return timezone.localtime(self.start)


def _overlaps(start: datetime, end: datetime, busy: list[tuple[datetime, datetime]]) -> bool:
    return any(b_start < end and start < b_end for b_start, b_end in busy)


def available_slots(
    service: Service,
    providers: Iterable[Provider],
    date_from: date,
    date_to: date,
    *,
    now: datetime | None = None,
    enforce_booking_window: bool = True,
    exclude_appointment_id: int | None = None,
    clinic: ClinicSettings | None = None,
) -> list[Slot]:
    """Free slots for `service` with any of `providers`, for local dates date_from..date_to inclusive.

    enforce_booking_window: apply minimum notice and booking horizon (patients). Staff pass False.
    exclude_appointment_id: ignore this appointment when rescheduling it.
    """
    providers = [p for p in providers if p.is_active]
    if not providers or date_to < date_from:
        return []
    clinic = clinic or ClinicSettings.get_solo()
    now = now or timezone.now()
    tz = timezone.get_current_timezone()
    duration = service.duration
    step = timedelta(minutes=clinic.slot_step_minutes)

    earliest = now
    if enforce_booking_window:
        earliest = now + timedelta(minutes=clinic.minimum_notice_minutes)
        last_day = timezone.localdate(now) + timedelta(days=clinic.booking_horizon_days)
        date_to = min(date_to, last_day)
        if date_to < date_from:
            return []

    range_start = datetime.combine(date_from, datetime.min.time(), tzinfo=tz)
    range_end = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    provider_ids = [p.pk for p in providers]

    # --- load everything once ---
    rules_by_provider: dict[int, list[AvailabilityRule]] = defaultdict(list)
    for rule in AvailabilityRule.objects.filter(provider_id__in=provider_ids):
        rules_by_provider[rule.provider_id].append(rule)
    extras_by_provider: dict[int, list[ExtraHours]] = defaultdict(list)
    for extra in ExtraHours.objects.filter(provider_id__in=provider_ids, date__gte=date_from, date__lte=date_to):
        extras_by_provider[extra.provider_id].append(extra)

    busy: dict[int | None, list[tuple[datetime, datetime]]] = defaultdict(list)
    appointments = Appointment.objects.filter(
        provider_id__in=provider_ids,
        status__in=Appointment.ACTIVE_STATUSES,
        start_at__lt=range_end,
        end_at__gt=range_start,
    )
    if exclude_appointment_id:
        appointments = appointments.exclude(pk=exclude_appointment_id)
    for provider_id, start, end in appointments.values_list("provider_id", "start_at", "end_at"):
        busy[provider_id].append((start, end))
    for provider_id, start, end in TimeOff.objects.filter(
        Q(provider_id__in=provider_ids) | Q(provider__isnull=True),
        start_at__lt=range_end,
        end_at__gt=range_start,
    ).values_list("provider_id", "start_at", "end_at"):
        busy[provider_id].append((start, end))  # provider_id None = whole clinic
    clinic_closed = busy.get(None, [])

    # --- compute ---
    slots: set[Slot] = set()  # a set: overlapping windows must not produce duplicate slots
    day = date_from
    while day <= date_to:
        for provider in providers:
            provider_busy = busy.get(provider.pk, []) + clinic_closed
            windows = working_windows(day, rules_by_provider.get(provider.pk, []), extras_by_provider.get(provider.pk, []))
            for win_start, win_end in windows:
                window_start = datetime.combine(day, win_start, tzinfo=tz).astimezone(UTC)
                window_end = datetime.combine(day, win_end, tzinfo=tz).astimezone(UTC)
                start = window_start
                while start + duration <= window_end:
                    end = start + duration
                    if start >= earliest and not _overlaps(start, end, provider_busy):
                        slots.add(Slot(start=start, end=end, provider_id=provider.pk))
                    start += step
        day += timedelta(days=1)

    return sorted(slots)


def working_windows(day: date, rules: Iterable[AvailabilityRule], extras: Iterable[ExtraHours]) -> list[tuple[time, time]]:
    """(start, end) local times a doctor works on `day`: weekly rules valid that day + one-off extra hours."""
    windows = [
        (r.start_time, r.end_time)
        for r in rules
        if r.weekday == day.weekday()
        and not (r.valid_from and day < r.valid_from)
        and not (r.valid_until and day > r.valid_until)
    ]
    windows += [(e.start_time, e.end_time) for e in extras if e.date == day]
    return sorted(windows)


def merge_any_provider(slots: list[Slot], provider_order: list[int]) -> list[Slot]:
    """For "any doctor": one slot per start time, preferring doctors in display order."""
    rank = {pid: i for i, pid in enumerate(provider_order)}
    best: dict[datetime, Slot] = {}
    for slot in slots:
        current = best.get(slot.start)
        if current is None or rank.get(slot.provider_id, 999) < rank.get(current.provider_id, 999):
            best[slot.start] = slot
    return sorted(best.values())


def group_by_local_date(slots: Iterable[Slot]) -> dict[date, list[Slot]]:
    grouped: dict[date, list[Slot]] = defaultdict(list)
    for slot in slots:
        grouped[slot.local_start.date()].append(slot)
    return dict(grouped)


def is_slot_free(
    service: Service, provider: Provider, start: datetime, *, enforce_booking_window: bool = True,
    exclude_appointment_id: int | None = None,
) -> bool:
    local_day = timezone.localtime(start).date()
    return any(
        slot.start == start and slot.provider_id == provider.pk
        for slot in available_slots(
            service, [provider], local_day, local_day,
            enforce_booking_window=enforce_booking_window,
            exclude_appointment_id=exclude_appointment_id,
        )
    )
