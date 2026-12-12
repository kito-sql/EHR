"""Small factory helpers for tests (no factory_boy dependency)."""

from __future__ import annotations

from datetime import datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.utils import timezone

from core.roles import sync_roles
from patients.models import Patient
from scheduling.models import Appointment, AvailabilityRule, Provider, Service

_counter = 0


def _next() -> int:
    global _counter
    _counter += 1
    return _counter


def local_dt(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=timezone.get_current_timezone())


def make_service(minutes: int = 30, **kw) -> Service:
    return Service.objects.create(name_fr=kw.pop("name_fr", f"Service {_next()}"), duration_minutes=minutes, **kw)


def make_provider(*services: Service, weekdays=range(0, 6), hours=(time(8, 0), time(17, 0)), **kw) -> Provider:
    provider = Provider.objects.create(display_name=kw.pop("display_name", f"Dr. Test {_next()}"), **kw)
    provider.services.set(services)
    for wd in weekdays:
        AvailabilityRule.objects.create(provider=provider, weekday=wd, start_time=hours[0], end_time=hours[1])
    return provider


def make_patient(**kw) -> Patient:
    n = _next()
    return Patient.objects.create(
        full_name=kw.pop("full_name", f"Patient Test {n}"),
        phone_e164=kw.pop("phone_e164", f"+21620{n:06d}"),
        **kw,
    )


def make_appointment(provider: Provider, service: Service, start: datetime, **kw) -> Appointment:
    return Appointment.objects.create(
        patient=kw.pop("patient", None) or make_patient(),
        provider=provider,
        service=service,
        start_at=start,
        end_at=start + timedelta(minutes=service.duration_minutes),
        **kw,
    )


def make_staff(username: str, group: str | None = None, **kw):
    sync_roles()
    user = get_user_model().objects.create_user(username=username, password="test-pass-123456", is_staff=True, **kw)
    if group:
        user.groups.add(Group.objects.get(name=group))
    return user
