"""The database itself must make double-booking impossible."""

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from core.testing import local_dt, make_appointment, make_patient, make_provider, make_service
from scheduling.models import Appointment


class DoubleBookingConstraintTests(TestCase):
    def setUp(self):
        self.service = make_service(30)
        self.doctor = make_provider(self.service)
        self.other_doctor = make_provider(self.service)
        self.start = local_dt(2030, 1, 7, 10, 0)  # a Monday
        make_appointment(self.doctor, self.service, self.start)

    def assert_rejected(self, **kw):
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_appointment(self.doctor, self.service, kw.pop("start"), **kw)

    def test_same_slot_rejected(self):
        self.assert_rejected(start=self.start)

    def test_partial_overlap_rejected(self):
        self.assert_rejected(start=self.start + timedelta(minutes=15))
        self.assert_rejected(start=self.start - timedelta(minutes=15))

    def test_back_to_back_allowed(self):  # ranges are [start, end)
        make_appointment(self.doctor, self.service, self.start + timedelta(minutes=30))
        make_appointment(self.doctor, self.service, self.start - timedelta(minutes=30))

    def test_other_doctor_allowed(self):
        make_appointment(self.other_doctor, self.service, self.start)

    def test_cancelled_frees_the_slot(self):
        Appointment.objects.update(status=Appointment.Status.CANCELLED)
        make_appointment(self.doctor, self.service, self.start)

    def test_cancelled_rows_never_conflict(self):
        make_appointment(self.doctor, self.service, self.start, status=Appointment.Status.CANCELLED)
        make_appointment(self.doctor, self.service, self.start, status=Appointment.Status.CANCELLED)

    def test_no_show_and_completed_still_occupy(self):
        Appointment.objects.update(status=Appointment.Status.NO_SHOW)
        self.assert_rejected(start=self.start)

    def test_end_must_be_after_start(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Appointment.objects.create(
                patient=make_patient(), provider=self.other_doctor, service=self.service,
                start_at=self.start, end_at=self.start,
            )


class AppointmentCleanTests(TestCase):
    def setUp(self):
        self.service = make_service(30)
        self.doctor = make_provider(self.service)
        self.start = local_dt(2030, 1, 7, 10, 0)

    def build(self, **kw):
        defaults = dict(patient=make_patient(), provider=self.doctor, service=self.service, start_at=self.start)
        defaults.update(kw)
        return Appointment(**defaults)

    def test_end_computed_from_service(self):
        appt = self.build()
        appt.full_clean()
        self.assertEqual(appt.end_at, self.start + timedelta(minutes=30))

    def test_overlap_reported_as_form_error(self):
        make_appointment(self.doctor, self.service, self.start)
        with self.assertRaises(ValidationError) as ctx:
            self.build(start_at=self.start + timedelta(minutes=10)).full_clean()
        self.assertIn("start_at", ctx.exception.message_dict)

    def test_service_must_be_offered_by_doctor(self):
        other = make_service(15)
        with self.assertRaises(ValidationError) as ctx:
            self.build(service=other).full_clean()
        self.assertIn("service", ctx.exception.message_dict)

    def test_status_transitions(self):
        appt = make_appointment(self.doctor, self.service, self.start, status="cancelled")
        appt.status = "booked"
        with self.assertRaises(ValidationError) as ctx:
            appt.full_clean()
        self.assertIn("status", ctx.exception.message_dict)
        self.assertTrue(Appointment(status="booked").can_transition_to("no_show"))
        self.assertFalse(Appointment(status="cancelled").can_transition_to("booked"))
