"""Arrived status + queue numbers, follow-up booking, same-day warning, cancellation reasons,
one-off extra hours, printable day list and ticket."""

from datetime import date, time, timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from core.models import ClinicSettings
from core.roles import RECEPTION
from core.testing import local_dt, make_appointment, make_patient, make_provider, make_service, make_staff
from scheduling.models import Appointment, ExtraHours
from scheduling.slots import available_slots

SATURDAY = date(2030, 1, 12)
NOW = local_dt(2030, 1, 1, 9)


class ExtraHoursTests(TestCase):
    def setUp(self):
        ClinicSettings.objects.update_or_create(pk=1, defaults={"slot_step_minutes": 30})
        self.service = make_service(30)
        self.doctor = make_provider(self.service, weekdays=range(0, 5), hours=(time(9), time(12)))  # Mon-Fri

    def hhmm(self, day):
        return [s.local_start.strftime("%H:%M") for s in available_slots(self.service, [self.doctor], day, day, now=NOW)]

    def test_extra_hours_add_slots_on_that_date_only(self):
        self.assertEqual(self.hhmm(SATURDAY), [])
        ExtraHours.objects.create(provider=self.doctor, date=SATURDAY, start_time=time(9), end_time=time(10))
        self.assertEqual(self.hhmm(SATURDAY), ["09:00", "09:30"])
        self.assertEqual(self.hhmm(SATURDAY + timedelta(days=7)), [])

    def test_overlapping_extra_hours_do_not_duplicate_slots(self):
        monday = SATURDAY + timedelta(days=2)
        ExtraHours.objects.create(provider=self.doctor, date=monday, start_time=time(11), end_time=time(13))
        self.assertEqual(self.hhmm(monday), ["09:00", "09:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30"])


@override_settings(SECURE_SSL_REDIRECT=False)
class ReceptionFeatureTests(TestCase):
    def setUp(self):
        ClinicSettings.get_solo()
        self.user = make_staff("rec", RECEPTION)
        self.client.force_login(self.user)
        self.service = make_service(30)
        self.doctor = make_provider(self.service, weekdays=range(7), hours=(time(8), time(18)))
        self.day = timezone.localdate() + timedelta(days=1)
        self.patient = make_patient(full_name="Hela Mansour", phone_e164="+21655000111")

    def at(self, hh, mm=0):
        return timezone.make_aware(timezone.datetime.combine(self.day, time(hh, mm)))

    def action(self, name, *appts, **extra):
        return self.client.post(reverse("admin:scheduling_appointment_changelist"),
                                {"action": name, "_selected_action": [a.pk for a in appts], **extra})

    # --- arrived + queue number ---

    def test_arrived_gives_queue_numbers_per_doctor_and_day(self):
        a1 = make_appointment(self.doctor, self.service, self.at(9))
        a2 = make_appointment(self.doctor, self.service, self.at(10))
        other_doctor = make_provider(self.service)
        b1 = make_appointment(other_doctor, self.service, self.at(9))
        self.action("mark_arrived", a2)
        self.action("mark_arrived", a1, b1)
        for appt in (a1, a2, b1):
            appt.refresh_from_db()
        self.assertEqual((a2.queue_number, a1.queue_number, b1.queue_number), (1, 2, 1))
        self.assertEqual(a1.status, "arrived")
        self.assertIsNotNone(a1.arrived_at)

    def test_arrived_still_blocks_the_slot(self):
        make_appointment(self.doctor, self.service, self.at(9), status="arrived")
        slots = available_slots(self.service, [self.doctor], self.day, self.day, enforce_booking_window=False)
        self.assertNotIn(self.at(9), [s.start for s in slots])

    def test_late_patient_marked_no_show_can_still_arrive(self):
        appt = make_appointment(self.doctor, self.service, self.at(9), status="no_show")
        self.assertTrue(appt.can_transition_to("arrived"))
        self.assertFalse(Appointment(status="cancelled").can_transition_to("arrived"))

    def test_ticket_shows_number_but_not_patient_name(self):
        appt = make_appointment(self.doctor, self.service, self.at(9), patient=self.patient)
        self.action("mark_arrived", appt)
        response = self.client.get(reverse("admin:scheduling_appointment_ticket", args=[appt.pk]))
        self.assertContains(response, 'class="number">1<')
        self.assertNotContains(response, "Hela")

    # --- follow-up and same-day warning ---

    def test_follow_up_prefills_patient(self):
        appt = make_appointment(self.doctor, self.service, self.at(9), patient=self.patient)
        change = self.client.get(reverse("admin:scheduling_appointment_change", args=[appt.pk]))
        self.assertContains(change, f"?patient={self.patient.pk}&amp;provider={self.doctor.pk}")
        form = self.client.get(reverse("admin:scheduling_appointment_quick"), {"patient": self.patient.pk}).context["form"]
        self.assertEqual(form.initial["full_name"], "Hela Mansour")
        self.assertEqual(form.initial["phone"], "+21655000111")

    def quick(self, hh, **extra):
        return self.client.post(reverse("admin:scheduling_appointment_quick"), {
            "full_name": "Hela Mansour", "phone": "55 000 111", "language": "fr", "service": self.service.pk,
            "provider": self.doctor.pk, "day": self.day.isoformat(), "start_time": f"{hh:02d}:00",
            "source": "reception", **extra,
        })

    def test_same_day_warning_then_book_anyway(self):
        make_appointment(self.doctor, self.service, self.at(9), patient=self.patient)
        response = self.quick(15)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "confirm_same_day")
        self.assertEqual(Appointment.objects.count(), 1)
        response = self.quick(15, confirm_same_day="on")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Appointment.objects.count(), 2)

    def test_no_warning_for_cancelled_or_other_days(self):
        make_appointment(self.doctor, self.service, self.at(9), patient=self.patient, status="cancelled")
        self.assertEqual(self.quick(15).status_code, 302)

    # --- cancellation reason ---

    def test_cancel_action_asks_for_reason_then_cancels(self):
        appt = make_appointment(self.doctor, self.service, self.at(9))
        page = self.action("cancel_with_reason", appt)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'name="reason"')
        appt.refresh_from_db()
        self.assertEqual(appt.status, "booked")
        self.action("cancel_with_reason", appt, apply="1", reason="doctor_absent")
        appt.refresh_from_db()
        self.assertEqual((appt.status, appt.cancellation_reason), ("cancelled", "doctor_absent"))
        self.assertEqual(AuditEvent.objects.get(action="cancel").changes["reason"], "doctor_absent")

    def test_change_form_requires_reason_when_cancelling(self):
        appt = make_appointment(self.doctor, self.service, self.at(9), patient=self.patient)
        data = {"patient": self.patient.pk, "provider": self.doctor.pk, "service": self.service.pk,
                "start_at_0": self.day.isoformat(), "start_at_1": "09:00", "status": "cancelled", "source": "reception"}
        response = self.client.post(reverse("admin:scheduling_appointment_change", args=[appt.pk]), data)
        self.assertEqual(response.status_code, 200)
        data["cancellation_reason"] = "patient"
        response = self.client.post(reverse("admin:scheduling_appointment_change", args=[appt.pk]), data)
        self.assertEqual(response.status_code, 302)

    # --- printable day list ---

    def test_print_day_list_has_names_but_no_phone_numbers(self):
        make_appointment(self.doctor, self.service, self.at(9), patient=self.patient)
        make_appointment(self.doctor, self.service, self.at(10), status="cancelled")
        response = self.client.get(reverse("admin:scheduling_appointment_print_day"), {"date": self.day.isoformat()})
        self.assertContains(response, "Hela Mansour")
        self.assertNotContains(response, "55000111")
        self.assertEqual(response.content.decode().count("<tr><td"), 1)  # cancelled one not listed
        self.assertTrue(AuditEvent.objects.filter(action="export").exists())
