from datetime import date, time, timedelta

from django.test import TestCase

from core.models import ClinicSettings
from core.testing import local_dt, make_appointment, make_provider, make_service
from scheduling.models import AvailabilityRule, TimeOff
from scheduling.slots import available_slots, merge_any_provider

MONDAY = date(2030, 1, 7)
NOW = local_dt(2030, 1, 1, 9)  # well before MONDAY, inside the 30-day horizon


def hhmm(slots):
    return [s.local_start.strftime("%H:%M") for s in slots]


class SlotEngineTests(TestCase):
    def setUp(self):
        ClinicSettings.objects.update_or_create(pk=1, defaults={"slot_step_minutes": 30, "minimum_notice_minutes": 120, "booking_horizon_days": 30})
        self.service = make_service(30)
        self.doctor = make_provider(self.service, weekdays=[0], hours=(time(9, 0), time(11, 0)))

    def slots(self, service=None, providers=None, day=MONDAY, now=NOW, **kw):
        return available_slots(service or self.service, providers or [self.doctor], day, day, now=now, **kw)

    def test_window_is_split_by_step(self):
        self.assertEqual(hhmm(self.slots()), ["09:00", "09:30", "10:00", "10:30"])

    def test_service_must_fit_in_window(self):
        long_service = make_service(45)
        self.doctor.services.add(long_service)
        self.assertEqual(hhmm(self.slots(service=long_service)), ["09:00", "09:30", "10:00"])

    def test_no_rule_no_slots(self):
        self.assertEqual(self.slots(day=MONDAY + timedelta(days=1)), [])

    def test_booked_time_removed_cancelled_time_kept(self):
        make_appointment(self.doctor, self.service, local_dt(2030, 1, 7, 9, 30))
        make_appointment(self.doctor, self.service, local_dt(2030, 1, 7, 10, 30), status="cancelled")
        self.assertEqual(hhmm(self.slots()), ["09:00", "10:00", "10:30"])

    def test_misaligned_appointment_blocks_overlapping_slots(self):
        make_appointment(self.doctor, self.service, local_dt(2030, 1, 7, 9, 45))  # 09:45-10:15
        self.assertEqual(hhmm(self.slots()), ["09:00", "10:30"])

    def test_exclude_appointment_when_rescheduling(self):
        appt = make_appointment(self.doctor, self.service, local_dt(2030, 1, 7, 9, 30))
        self.assertIn("09:30", hhmm(self.slots(exclude_appointment_id=appt.pk)))

    def test_provider_time_off(self):
        TimeOff.objects.create(provider=self.doctor, start_at=local_dt(2030, 1, 7, 10), end_at=local_dt(2030, 1, 7, 12))
        self.assertEqual(hhmm(self.slots()), ["09:00", "09:30"])

    def test_clinic_closure_applies_to_everyone(self):
        TimeOff.objects.create(provider=None, start_at=local_dt(2030, 1, 7, 0), end_at=local_dt(2030, 1, 8, 0))
        self.assertEqual(self.slots(), [])

    def test_minimum_notice(self):
        self.assertEqual(hhmm(self.slots(now=local_dt(2030, 1, 7, 8))), ["10:00", "10:30"])

    def test_staff_ignore_booking_window(self):
        self.assertEqual(len(self.slots(now=local_dt(2030, 1, 7, 8), enforce_booking_window=False)), 4)

    def test_horizon(self):
        self.assertEqual(self.slots(now=local_dt(2029, 11, 1, 9)), [])

    def test_rule_validity_dates(self):
        AvailabilityRule.objects.update(valid_from=MONDAY + timedelta(days=1))
        self.assertEqual(self.slots(), [])
        AvailabilityRule.objects.update(valid_from=None, valid_until=MONDAY - timedelta(days=1))
        self.assertEqual(self.slots(), [])

    def test_inactive_provider_has_no_slots(self):
        self.doctor.is_active = False
        self.assertEqual(self.slots(), [])

    def test_any_doctor_merges_by_time_in_display_order(self):
        second = make_provider(self.service, weekdays=[0], hours=(time(9, 0), time(11, 0)), display_order=1)
        make_appointment(self.doctor, self.service, local_dt(2030, 1, 7, 9))
        slots = available_slots(self.service, [self.doctor, second], MONDAY, MONDAY, now=NOW)
        merged = merge_any_provider(slots, [self.doctor.pk, second.pk])
        self.assertEqual(hhmm(merged), ["09:00", "09:30", "10:00", "10:30"])
        self.assertEqual(merged[0].provider_id, second.pk)  # first doctor is busy at 09:00
        self.assertEqual(merged[1].provider_id, self.doctor.pk)

    def test_slot_times_are_utc_and_local_display_is_tunis(self):
        slot = self.slots()[0]
        self.assertEqual(slot.start.utcoffset(), timedelta(0))
        self.assertEqual(slot.local_start.strftime("%H:%M %z"), "09:00 +0100")
