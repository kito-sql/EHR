import re
from datetime import time, timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from audit.models import AuditEvent
from booking.forms import PatientDetailsForm
from core.models import ClinicSettings
from core.roles import RECEPTION
from core.testing import make_appointment, make_provider, make_service, make_staff
from scheduling.models import AccessToken, Appointment
from scheduling.slots import available_slots
from scheduling.tokens import issue_token, resolve_token


@override_settings(SECURE_SSL_REDIRECT=False, BOOKING_FORM_MIN_SECONDS=0)
class BookingFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        ClinicSettings.get_solo()
        self.service = make_service(30, name_fr="Consultation", name_ar="استشارة")
        self.other_service = make_service(15)
        self.doctor = make_provider(self.service, self.other_service, weekdays=range(7), hours=(time(8), time(18)))
        self.day = timezone.localdate() + timedelta(days=2)
        self.slot = available_slots(self.service, [self.doctor], self.day, self.day)[0]
        self.when = timezone.localtime(self.slot.start).strftime("%Y%m%d%H%M")

    def details_url(self, provider_key=None, when=None, lang="fr"):
        with translation.override(lang):
            return reverse("booking:details", args=[self.service.pk, provider_key or str(self.doctor.pk), when or self.when])

    def post_details(self, url=None, **overrides):
        url = url or self.details_url()
        form = PatientDetailsForm()
        data = {"full_name": "Amira Ben Salem", "phone": "22 123 456", "consent": "on",
                "website": "", "rendered": form.initial["rendered"], **overrides}
        return self.client.post(url, data)

    # --- pages ---

    def test_pages_render_in_french_and_arabic_rtl(self):
        response = self.client.get("/fr/")
        self.assertContains(response, 'dir="ltr"')
        self.assertContains(response, "Consultation")
        self.assertContains(response, "Pour quel motif ?")
        response = self.client.get("/ar/")
        self.assertContains(response, 'lang="ar" dir="rtl"')
        self.assertContains(response, "استشارة")
        self.assertContains(response, "ما سبب الموعد؟")
        self.assertContains(response, "30 دقيقة")

    def test_single_doctor_step_is_skipped(self):
        response = self.client.get(f"/fr/s/{self.service.pk}/")
        self.assertRedirects(response, f"/fr/s/{self.service.pk}/d/{self.doctor.pk}/")

    def test_slot_page_lists_times_and_links_to_details(self):
        response = self.client.get(f"/fr/s/{self.service.pk}/d/{self.doctor.pk}/", {"date": self.day.isoformat()})
        self.assertContains(response, self.details_url())

    def test_no_third_party_resources(self):
        html = self.client.get("/fr/").content.decode()
        self.assertEqual(re.findall(r'(?:src|href)="https?://', html), [])
        self.assertIn("default-src 'self'", self.client.get("/fr/")["Content-Security-Policy"])

    # --- booking ---

    def test_full_booking_creates_appointment_and_patient_link(self):
        response = self.post_details()
        appt = Appointment.objects.get()
        self.assertEqual(appt.patient.phone_e164, "+21622123456")
        self.assertEqual(appt.patient.preferred_language, "fr")
        self.assertEqual(appt.source, "online")
        self.assertEqual(appt.start_at, self.slot.start)
        self.assertEqual(response.status_code, 302)
        self.assertRegex(response["Location"], r"^/fr/m/[A-Za-z0-9_-]{11}/\?new=1$")
        page = self.client.get(response["Location"])
        self.assertContains(page, "Amira Ben Salem")
        self.assertTrue(AuditEvent.objects.filter(action="create", actor_kind="patient").exists())

    def test_booking_in_arabic_sets_sms_language(self):
        self.post_details(url=self.details_url(lang="ar"))
        self.assertEqual(Appointment.objects.get().patient.preferred_language, "ar")

    def test_any_doctor_books_a_free_doctor(self):
        second = make_provider(self.service, weekdays=range(7), hours=(time(8), time(18)), display_order=5)
        make_appointment(self.doctor, self.service, self.slot.start)
        self.post_details(url=self.details_url(provider_key="any"))
        self.assertEqual(Appointment.objects.filter(provider=second).count(), 1)

    def test_taken_slot_sends_patient_back_to_times(self):
        make_appointment(self.doctor, self.service, self.slot.start)
        response = self.post_details()
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"/d/{self.doctor.pk}/?date=", response["Location"])
        self.assertEqual(Appointment.objects.count(), 1)

    def test_race_lost_at_insert_time_is_handled(self):
        with mock.patch("scheduling.services.is_slot_free", return_value=True):
            make_appointment(self.doctor, self.service, self.slot.start)
            with mock.patch("booking.views._slots", return_value=[self.slot]):
                response = self.post_details()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_invalid_phone_shows_error(self):
        response = self.post_details(phone="71 123 456")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Appointment.objects.exists())
        self.assertTrue(response.context["form"].errors["phone"])

    def test_consent_required_by_default(self):
        response = self.post_details(consent="")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Appointment.objects.exists())

    def test_honeypot_blocks_bots(self):
        self.post_details(website="http://spam.example")
        self.assertFalse(Appointment.objects.exists())

    def test_forged_timestamp_blocks_bots(self):
        self.post_details(rendered="forged")
        self.assertFalse(Appointment.objects.exists())

    @override_settings(BOOKING_FORM_MIN_SECONDS=30)
    def test_too_fast_submission_blocked(self):
        self.post_details()
        self.assertFalse(Appointment.objects.exists())

    @override_settings(RATELIMIT_BOOKING_PER_IP_PER_HOUR=2)
    def test_rate_limit_per_ip(self):
        for _ in range(3):
            response = self.post_details(phone="7")  # invalid on purpose: no booking, still counted
        self.assertContains(response, "Trop de tentatives")

    @override_settings(MAX_UPCOMING_ONLINE_BOOKINGS_PER_PHONE=1)
    def test_limit_upcoming_bookings_per_phone(self):
        self.post_details()
        later = timezone.localtime(self.slot.start + timedelta(hours=2)).strftime("%Y%m%d%H%M")
        response = self.post_details(url=self.details_url(when=later))
        self.assertEqual(Appointment.objects.count(), 1)
        self.assertContains(response, "plusieurs rendez-vous à venir")

    def test_past_or_garbage_time_rejected(self):
        self.assertEqual(self.client.get(self.details_url(when="garbage")).status_code, 404)
        yesterday = (timezone.localtime() - timedelta(days=1)).strftime("%Y%m%d%H%M")
        self.assertEqual(self.client.get(self.details_url(when=yesterday)).status_code, 302)


@override_settings(SECURE_SSL_REDIRECT=False)
class PatientLinkTests(TestCase):
    def setUp(self):
        cache.clear()
        ClinicSettings.get_solo()
        self.service = make_service(30)
        self.doctor = make_provider(self.service, weekdays=range(7), hours=(time(8), time(18)))
        day = timezone.localdate() + timedelta(days=2)
        self.slots = available_slots(self.service, [self.doctor], day, day)
        self.appt = make_appointment(self.doctor, self.service, self.slots[0].start)
        self.appt.patient.preferred_language = "ar"
        self.appt.patient.save()
        self.token = issue_token(self.appt)

    def test_token_is_short_and_stored_hashed(self):
        self.assertEqual(len(self.token), 11)
        stored = AccessToken.objects.get()
        self.assertNotEqual(stored.token_hash, self.token)
        self.assertEqual(len(stored.token_hash), 64)

    def test_short_link_redirects_to_patient_language(self):
        response = self.client.get(f"/m/{self.token}")
        self.assertRedirects(response, f"/ar/m/{self.token}/")

    def test_unknown_token(self):
        self.assertEqual(self.client.get("/fr/m/AAAAAAAAAAA/").status_code, 404)

    def test_token_expires_when_appointment_starts(self):
        self.assertIsNotNone(resolve_token(self.token))
        Appointment.objects.filter(pk=self.appt.pk).update(
            start_at=timezone.now() - timedelta(minutes=1), end_at=timezone.now() + timedelta(minutes=29))
        self.assertIsNone(resolve_token(self.token))
        self.assertEqual(self.client.get(f"/fr/m/{self.token}/").status_code, 404)

    def test_revoked_token(self):
        AccessToken.objects.update(revoked_at=timezone.now())
        self.assertIsNone(resolve_token(self.token))

    def test_cancel_via_link(self):
        self.client.post(f"/fr/m/{self.token}/cancel/")
        self.appt.refresh_from_db()
        self.assertEqual(self.appt.status, "cancelled")
        self.assertTrue(AuditEvent.objects.filter(action="cancel", actor_kind="patient").exists())
        # The page still opens and offers a new booking; the slot is free again.
        self.assertContains(self.client.get(f"/fr/m/{self.token}/"), "/fr/")
        day = timezone.localtime(self.slots[0].start).date()
        self.assertEqual(available_slots(self.service, [self.doctor], day, day)[0].start, self.slots[0].start)

    def test_cancel_needs_post(self):
        self.client.get(f"/fr/m/{self.token}/cancel/")
        self.appt.refresh_from_db()
        self.assertEqual(self.appt.status, "booked")

    def test_reschedule_via_link(self):
        new = self.slots[3].start
        when = timezone.localtime(new).strftime("%Y%m%d%H%M")
        confirm = self.client.get(f"/fr/m/{self.token}/reschedule/", {"when": when})
        self.assertContains(confirm, f'value="{when}"')
        response = self.client.post(f"/fr/m/{self.token}/reschedule/", {"when": when})
        self.assertRedirects(response, f"/fr/m/{self.token}/?moved=1")
        self.appt.refresh_from_db()
        self.assertEqual(self.appt.start_at, new)
        self.assertEqual(self.appt.version, 2)
        self.assertTrue(AuditEvent.objects.filter(action="reschedule").exists())

    def test_reschedule_into_taken_slot_refused(self):
        other = self.slots[3].start
        make_appointment(self.doctor, self.service, other)
        when = timezone.localtime(other).strftime("%Y%m%d%H%M")
        self.client.post(f"/fr/m/{self.token}/reschedule/", {"when": when})
        self.appt.refresh_from_db()
        self.assertEqual(self.appt.start_at, self.slots[0].start)

    @override_settings(RATELIMIT_LINK_PER_IP_PER_10MIN=3)
    def test_link_rate_limit(self):
        for _ in range(3):
            self.assertEqual(self.client.get(f"/fr/m/{self.token}/").status_code, 200)
        self.assertEqual(self.client.get(f"/fr/m/{self.token}/").status_code, 404)


@override_settings(SECURE_SSL_REDIRECT=False)
class ReceptionCalendarTests(TestCase):
    def setUp(self):
        ClinicSettings.get_solo()
        self.user = make_staff("rec", RECEPTION)
        self.client.force_login(self.user)
        self.service = make_service(30)
        self.doctor = make_provider(self.service, weekdays=range(7), hours=(time(8), time(18)))
        self.day = timezone.localdate() + timedelta(days=1)

    def test_day_and_week_views(self):
        start = timezone.make_aware(timezone.datetime.combine(self.day, time(9, 0)))
        appt = make_appointment(self.doctor, self.service, start)
        for params in ({"date": self.day.isoformat()}, {"date": self.day.isoformat(), "view": "week", "provider": self.doctor.pk}):
            response = self.client.get(reverse("admin:scheduling_appointment_calendar"), params)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, appt.patient.full_name)
            self.assertContains(response, 'rowspan="2"')  # 30 min at a 15 min step

    def test_quick_walk_in_booking_outside_hours(self):
        response = self.client.post(reverse("admin:scheduling_appointment_quick"), {
            "full_name": "Walk In", "phone": "98 765 432", "language": "ar", "service": self.service.pk,
            "provider": self.doctor.pk, "day": self.day.isoformat(), "start_time": "19:10", "source": "walk_in",
        })
        self.assertEqual(response.status_code, 302)
        appt = Appointment.objects.get()
        self.assertEqual((appt.source, appt.created_by), ("walk_in", self.user))
        self.assertEqual(timezone.localtime(appt.start_at).strftime("%H:%M"), "19:10")

    def test_quick_booking_refuses_overlap(self):
        start = timezone.make_aware(timezone.datetime.combine(self.day, time(9, 0)))
        make_appointment(self.doctor, self.service, start)
        response = self.client.post(reverse("admin:scheduling_appointment_quick"), {
            "full_name": "Walk In", "phone": "98765432", "language": "fr", "service": self.service.pk,
            "provider": self.doctor.pk, "day": self.day.isoformat(), "start_time": "09:15", "source": "reception",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_manager_cannot_quick_book(self):
        from core.roles import MANAGER

        self.client.force_login(make_staff("mgr", MANAGER))
        self.assertEqual(self.client.get(reverse("admin:scheduling_appointment_quick")).status_code, 403)
        self.assertEqual(self.client.get(reverse("admin:scheduling_appointment_calendar")).status_code, 200)
