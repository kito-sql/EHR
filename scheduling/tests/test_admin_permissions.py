"""Role-based access and the audit trail, exercised through the real admin."""

from django.test import TestCase, override_settings
from django.urls import reverse

from audit.models import AuditEvent
from core.roles import MANAGER, RECEPTION
from core.testing import local_dt, make_appointment, make_patient, make_provider, make_service, make_staff
from patients.models import Patient
from scheduling.models import Appointment


@override_settings(SECURE_SSL_REDIRECT=False)
class AdminRoleTests(TestCase):
    def setUp(self):
        self.reception = make_staff("rec", RECEPTION)
        self.manager = make_staff("mgr", MANAGER)
        self.service = make_service(30)
        self.doctor = make_provider(self.service)
        self.patient = make_patient(full_name="Sana Jaziri", phone_e164="+21655123456")
        self.appt = make_appointment(self.doctor, self.service, local_dt(2030, 1, 7, 9), patient=self.patient)

    def url(self, name, *args):
        return reverse(f"admin:{name}", args=args)

    def test_reception_can_add_appointment_and_it_is_audited(self):
        self.client.force_login(self.reception)
        response = self.client.post(self.url("scheduling_appointment_add"), {
            "patient": self.patient.pk, "provider": self.doctor.pk, "service": self.service.pk,
            "start_at_0": "2030-01-07", "start_at_1": "11:00", "status": "booked", "source": "reception",
        })
        self.assertEqual(response.status_code, 302, getattr(response, "context", None) and response.context["adminform"].form.errors)
        created = Appointment.objects.latest("pk")
        self.assertEqual(created.created_by, self.reception)
        self.assertTrue(AuditEvent.objects.filter(action="create", object_id=str(created.pk), actor=self.reception).exists())

    def test_admin_form_refuses_double_booking(self):
        self.client.force_login(self.reception)
        response = self.client.post(self.url("scheduling_appointment_add"), {
            "patient": self.patient.pk, "provider": self.doctor.pk, "service": self.service.pk,
            "start_at_0": "2030-01-07", "start_at_1": "09:15", "status": "booked", "source": "reception",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_viewing_an_appointment_is_audited(self):
        self.client.force_login(self.reception)
        self.client.get(self.url("scheduling_appointment_change", self.appt.pk))
        self.assertTrue(AuditEvent.objects.filter(action="view", object_id=str(self.appt.pk)).exists())

    def test_reception_cannot_delete_or_read_audit_log(self):
        self.client.force_login(self.reception)
        self.assertEqual(self.client.get(self.url("scheduling_appointment_delete", self.appt.pk)).status_code, 403)
        self.assertEqual(self.client.get(self.url("audit_auditevent_changelist")).status_code, 403)

    def test_manager_is_read_only(self):
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get(self.url("scheduling_appointment_changelist")).status_code, 200)
        self.assertEqual(self.client.get(self.url("audit_auditevent_changelist")).status_code, 200)
        self.assertEqual(self.client.get(self.url("scheduling_appointment_add")).status_code, 403)
        self.client.post(self.url("scheduling_appointment_change", self.appt.pk), {"status": "cancelled"})
        self.appt.refresh_from_db()
        self.assertEqual(self.appt.status, "booked")

    def test_status_action_and_audit(self):
        self.client.force_login(self.reception)
        self.client.post(self.url("scheduling_appointment_changelist"), {
            "action": "mark_no_show", "_selected_action": [self.appt.pk],
        })
        self.appt.refresh_from_db()
        self.assertEqual(self.appt.status, "no_show")
        event = AuditEvent.objects.get(action="status_change")
        self.assertEqual(event.changes["status"], {"from": "booked", "to": "no_show"})

    def test_search_by_phone_as_typed(self):
        self.client.force_login(self.reception)
        response = self.client.get(self.url("scheduling_appointment_changelist"), {"q": "55 123 456"})
        self.assertContains(response, "Sana Jaziri")
        response = self.client.get(self.url("patients_patient_changelist"), {"q": "+216 55123456"})
        self.assertContains(response, "Sana Jaziri")

    def test_patient_phone_normalised_and_masked_in_audit(self):
        self.client.force_login(self.reception)
        self.client.post(self.url("patients_patient_change", self.patient.pk), {
            "full_name": "Sana  Jaziri", "phone_e164": "22 333 444", "preferred_language": "ar",
        })
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.phone_e164, "+21622333444")
        self.assertEqual(self.patient.full_name, "Sana Jaziri")
        event = AuditEvent.objects.get(action="update", object_type="patients.patient")
        self.assertNotIn("22333444", str(event.changes))
        self.assertNotIn("55123456", str(event.changes))


class PatientMatchingTests(TestCase):
    def test_same_phone_different_names_are_different_patients(self):
        a = Patient.find_or_create("Ali Ben Ali", "22 123 456")
        b = Patient.find_or_create("Yasmine Ben Ali", "+21622123456")
        c = Patient.find_or_create("  ali  ben ALI ", "22123456", language="ar")
        self.assertNotEqual(a.pk, b.pk)
        self.assertEqual(a.pk, c.pk)
        c.refresh_from_db()
        self.assertEqual(c.preferred_language, "ar")
