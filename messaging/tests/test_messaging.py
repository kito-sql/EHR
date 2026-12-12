"""Reminder engine: planning (quiet hours, gaps, reschedule/cancel) and the idempotent dispatcher."""

from __future__ import annotations

import json
import threading
from datetime import time, timedelta
from unittest import mock

from django.db import connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from core.models import ClinicSettings
from core.testing import local_dt, make_appointment, make_patient, make_provider, make_service
from messaging.channels.base import BaseChannel, Outcome, SendResult
from messaging.channels.console import ConsoleChannel
from messaging.channels.http_sms import HttpSmsChannel
from messaging.dispatcher import dispatch
from messaging.models import DispatcherHeartbeat, OutboundMessage, ReminderRule
from messaging.planner import plan_send_time, sync_messages
from messaging.texts import is_gsm7, render, sms_segments
from scheduling.services import cancel_appointment

WINDOW = (time(8), time(20))


class RecordingChannel(BaseChannel):
    name = "recording"

    def __init__(self, outcomes=None):
        self.sent: list[dict] = []
        self.outcomes = list(outcomes or [])

    def send(self, *, to_e164, text, idempotency_key):
        self.sent.append({"to": to_e164, "text": text, "key": idempotency_key})
        outcome = self.outcomes.pop(0) if self.outcomes else Outcome.SENT
        return SendResult(outcome, provider_message_id=f"id-{len(self.sent)}" if outcome == Outcome.SENT else "",
                          error="" if outcome == Outcome.SENT else "boom")


class SendTimeTests(TestCase):
    def test_inside_window_unchanged(self):
        due = local_dt(2030, 1, 9, 10)
        self.assertEqual(plan_send_time(due, due + timedelta(days=1), local_dt(2030, 1, 1, 0), WINDOW), due)

    def test_early_morning_moves_to_previous_evening(self):
        appt = local_dt(2030, 1, 10, 9)  # 24 h before = 09:00 is fine; 2 h before = 07:00 is not
        self.assertEqual(plan_send_time(appt - timedelta(hours=2), appt, local_dt(2030, 1, 1, 0), WINDOW),
                         local_dt(2030, 1, 9, 20))

    def test_late_evening_moves_earlier_same_day(self):
        appt = local_dt(2030, 1, 10, 23)  # 2 h before = 21:00 -> 20:00
        self.assertEqual(plan_send_time(appt - timedelta(hours=2), appt, local_dt(2030, 1, 1, 0), WINDOW),
                         local_dt(2030, 1, 10, 20))

    def test_past_due_sends_at_next_allowed_moment(self):
        appt = local_dt(2030, 1, 10, 16)
        now = local_dt(2030, 1, 10, 7, 30)
        self.assertEqual(plan_send_time(appt - timedelta(days=1), appt, now, WINDOW), local_dt(2030, 1, 10, 8))

    def test_skipped_when_too_close_to_appointment(self):
        appt = local_dt(2030, 1, 10, 8, 15)
        now = local_dt(2030, 1, 10, 6)  # next allowed moment 08:00 is < 30 min before
        self.assertIsNone(plan_send_time(appt - timedelta(hours=2), appt, now, WINDOW))


class PlannerTests(TestCase):
    def setUp(self):
        ClinicSettings.get_solo()
        self.service = make_service(30)
        self.doctor = make_provider(self.service, weekdays=range(7), hours=(time(7), time(22)))

    def appt(self, start, **kw):
        return make_appointment(self.doctor, self.service, start, **kw)

    def pending(self, appt):
        return list(OutboundMessage.objects.filter(appointment=appt, status="pending").order_by("scheduled_for"))

    def test_two_reminders_for_appointment_far_ahead(self):
        start = timezone.now().replace(microsecond=0) + timedelta(days=5)
        start = timezone.localtime(start).replace(hour=15, minute=0, second=0)
        appt = self.appt(start)
        times = [timezone.localtime(m.scheduled_for) for m in self.pending(appt)]
        self.assertEqual(times, [start - timedelta(days=1), start - timedelta(hours=2)])
        self.assertTrue(all(m.language == appt.patient.preferred_language for m in self.pending(appt)))

    def test_saving_again_does_not_duplicate(self):
        appt = self.appt(timezone.now() + timedelta(days=5))
        appt.save()
        sync_messages(appt)
        self.assertEqual(OutboundMessage.objects.count(), 2)

    def test_booked_late_gets_one_reminder_not_two_in_a_row(self):
        appt = self.appt(local_dt(2030, 1, 10, 9))
        OutboundMessage.objects.all().delete()
        sync_messages(appt, now=local_dt(2030, 1, 9, 19))  # 24 h mark already passed
        times = [timezone.localtime(m.scheduled_for) for m in self.pending(appt)]
        # 24 h -> now (19:00); 2 h = 07:00 -> 20:00 the evening before, only 1 h later: skipped.
        self.assertEqual(times, [local_dt(2030, 1, 9, 19)])

    def test_reschedule_cancels_old_and_plans_new(self):
        appt = self.appt(timezone.now() + timedelta(days=5))
        old_ids = {m.pk for m in self.pending(appt)}
        appt.start_at += timedelta(days=1)
        appt.end_at = None
        appt.version += 1
        appt.save()
        self.assertEqual(OutboundMessage.objects.filter(pk__in=old_ids, status="cancelled").count(), 2)
        self.assertEqual(len(self.pending(appt)), 2)
        self.assertTrue(all(m.appointment_version == appt.version for m in self.pending(appt)))

    def test_patient_cancel_cancels_reminders_without_notice(self):
        appt = self.appt(timezone.now() + timedelta(days=5))
        cancel_appointment(appt, reason="patient_online")
        self.assertEqual(self.pending(appt), [])
        self.assertFalse(OutboundMessage.objects.filter(kind="cancellation").exists())

    def test_clinic_cancel_sends_notice(self):
        appt = self.appt(timezone.now() + timedelta(days=5))
        cancel_appointment(appt, reason="doctor_absent")
        self.assertEqual([m.kind for m in self.pending(appt)], ["cancellation"])

    def test_inactive_rules_and_past_appointments_plan_nothing(self):
        ReminderRule.objects.update(is_active=False)
        self.appt(timezone.now() + timedelta(days=5))
        self.appt(timezone.now() - timedelta(days=1), status="completed")
        self.assertEqual(OutboundMessage.objects.count(), 0)

    def test_confirmation_rule_when_enabled(self):
        ReminderRule.objects.filter(kind="confirmation").update(is_active=True)
        now = timezone.now()
        appt = self.appt(now + timedelta(days=5))
        kinds = [m.kind for m in self.pending(appt)]
        self.assertIn("confirmation", kinds)


class TextTests(TestCase):
    def setUp(self):
        self.clinic = ClinicSettings.get_solo()
        self.clinic.clinic_name = "Clinique Test"
        self.clinic.save()
        self.service = make_service(30, name_fr="Echographie cardiaque")
        self.doctor = make_provider(self.service, display_name="Dr Ben Ali")
        self.doctor.show_name_in_sms = True
        self.doctor.save()

    def message(self, language="fr", kind="reminder"):
        patient = make_patient(preferred_language=language)
        appt = make_appointment(self.doctor, self.service, local_dt(2030, 1, 10, 9), patient=patient)
        return OutboundMessage(appointment=appt, appointment_version=1, kind=kind, language=language,
                               scheduled_for=local_dt(2030, 1, 9, 9), idempotency_key="k")

    def test_no_service_no_doctor_by_default(self):
        text = render(self.message(), link="https://x.tn/m/AbCdEfGhIjK", now=local_dt(2030, 1, 9, 9))
        self.assertIn("demain", text)
        self.assertIn("09:00", text)
        self.assertNotIn("Echographie", text)
        self.assertNotIn("Ben Ali", text)
        self.assertTrue(is_gsm7(text), text)
        self.assertEqual(sms_segments(text), 1, (len(text), text))

    def test_doctor_name_needs_both_switches(self):
        self.clinic.sms_include_doctor_name = True
        self.clinic.save()
        text = render(self.message(), link="https://x.tn/m/x", now=local_dt(2030, 1, 9, 9))
        self.assertIn("Ben Ali", text)

    def test_arabic_text_is_arabic_and_fits_two_segments(self):
        text = render(self.message("ar"), link="https://x.tn/m/AbCdEfGhIjK", now=local_dt(2030, 1, 9, 9))
        self.assertIn("تذكير", text)
        self.assertLessEqual(sms_segments(text), 2, (len(text), text))

    def test_segment_counting(self):
        self.assertEqual(sms_segments("a" * 160), 1)
        self.assertEqual(sms_segments("a" * 161), 2)
        self.assertEqual(sms_segments("ê" * 70), 1)  # not GSM-7 -> UCS-2
        self.assertEqual(sms_segments("ê" * 71), 2)


class DispatcherTests(TestCase):
    def setUp(self):
        ClinicSettings.get_solo()
        service = make_service(30)
        doctor = make_provider(service, weekdays=range(7), hours=(time(0), time(23, 59)))
        self.patient = make_patient(phone_e164="+21698123456")
        start = timezone.localtime(timezone.now() + timedelta(days=3)).replace(hour=15, minute=0, second=0, microsecond=0)
        self.appt = make_appointment(doctor, service, start, patient=self.patient)
        self.noon = start - timedelta(minutes=30)  # both reminders (day before 15:00, same day 13:00) are due
        self.channel = RecordingChannel()

    def run_at(self, now, channel=None):
        return dispatch(now=now, channels={"sms": channel or self.channel})

    def test_running_twice_sends_each_message_once(self):
        first = self.run_at(self.noon)
        second = self.run_at(self.noon)
        self.assertEqual((first.sent, second.sent), (2, 0))
        self.assertEqual(len(self.channel.sent), 2)
        self.assertEqual(len({s["key"] for s in self.channel.sent}), 2)
        self.assertEqual(OutboundMessage.objects.filter(status="sent").count(), 2)
        self.assertTrue(self.channel.sent[0]["text"].count("/m/") == 1)
        self.assertEqual(self.channel.sent[0]["to"], "+21698123456")

    def test_not_due_yet_is_not_sent(self):
        self.assertEqual(self.run_at(timezone.now()).sent, 0)

    def test_outside_window_is_deferred(self):
        late = self.appt.start_at - timedelta(hours=17)  # 22:00 the evening before: 24 h reminder due
        stats = self.run_at(late)
        self.assertEqual(stats.sent, 0)
        self.assertGreater(stats.deferred, 0)
        msg = OutboundMessage.objects.filter(next_attempt_at__isnull=False).first()
        self.assertEqual(timezone.localtime(msg.next_attempt_at).time(), time(8))

    def test_retry_with_backoff_then_success(self):
        channel = RecordingChannel([Outcome.RETRY, Outcome.RETRY])
        now = self.noon
        stats = self.run_at(now, channel)
        self.assertEqual(stats.retrying, 2)
        msg = OutboundMessage.objects.order_by("scheduled_for").first()
        self.assertEqual((msg.status, msg.attempts), ("pending", 1))
        self.assertEqual(msg.next_attempt_at, now + timedelta(minutes=1))
        self.assertEqual(self.run_at(now, channel).sent, 0)  # backoff not elapsed
        self.assertEqual(self.run_at(now + timedelta(minutes=2), channel).sent, 2)

    def test_gives_up_after_max_attempts(self):
        channel = RecordingChannel([Outcome.RETRY] * 20)
        now = self.appt.start_at - timedelta(hours=23, minutes=50)  # only the 24 h reminder is due
        for minutes in (0, 2, 8, 30, 100, 200):
            self.run_at(now + timedelta(minutes=minutes), channel)
        msg = OutboundMessage.objects.order_by("scheduled_for").first()
        self.assertEqual((msg.status, msg.attempts), ("failed", 5))

    def test_unknown_result_is_never_retried(self):
        channel = RecordingChannel([Outcome.UNKNOWN, Outcome.UNKNOWN])
        self.run_at(self.noon, channel)
        self.run_at(self.noon + timedelta(minutes=10), channel)
        self.assertEqual(len(channel.sent), 2)
        self.assertEqual(OutboundMessage.objects.filter(status="unknown").count(), 2)

    def test_stuck_sending_becomes_unknown(self):
        msg = OutboundMessage.objects.first()
        OutboundMessage.objects.filter(pk=msg.pk).update(status="sending", updated_at=timezone.now() - timedelta(hours=1))
        self.run_at(self.noon)
        msg.refresh_from_db()
        self.assertEqual(msg.status, "unknown")

    def test_cancelled_after_planning_is_not_sent(self):
        OutboundMessage.objects.update(status="pending")
        self.appt.status = "no_show"
        type(self.appt).objects.filter(pk=self.appt.pk).update(status="no_show")  # bypass signal
        stats = self.run_at(self.noon)
        self.assertEqual((stats.sent, stats.cancelled), (0, 2))

    def test_heartbeat_and_healthz(self):
        self.assertEqual(self.client.get("/healthz").json()["checks"]["dispatcher"], "never_run")
        self.run_at(timezone.now())
        self.assertIsNotNone(DispatcherHeartbeat.get_solo().last_ok_at)
        self.assertEqual(self.client.get("/healthz").json()["checks"]["dispatcher"], "ok")

    def test_console_channel_does_not_log_phone_or_text(self):
        ConsoleChannel.outbox.clear()
        with self.assertLogs("messaging", "INFO") as logs:
            dispatch(now=self.noon, channels={"sms": ConsoleChannel()})
        self.assertEqual(len(ConsoleChannel.outbox), 2)
        joined = "\n".join(logs.output)
        self.assertNotIn("98123456", joined)
        self.assertNotIn(ConsoleChannel.outbox[0]["text"], joined)


class ConcurrentDispatchTests(TransactionTestCase):
    """Two dispatchers started at the same time: every message still goes out exactly once."""

    def test_concurrent_runs_send_once(self):
        ClinicSettings.get_solo()
        service = make_service(30)
        doctor = make_provider(service, weekdays=range(7), hours=(time(0), time(23, 59)))
        base = timezone.localtime(timezone.now() + timedelta(days=3)).replace(hour=14, minute=0, second=0, microsecond=0)
        for i in range(10):
            make_appointment(doctor, service, base + timedelta(minutes=30 * i))
        now = base - timedelta(hours=1)  # all 24 h reminders due (2 h ones partly)
        channel = RecordingChannel()
        lock = threading.Lock()
        original = channel.send

        def slow_send(**kw):
            with lock:
                return original(**kw)

        channel.send = slow_send
        barrier = threading.Barrier(4)
        errors = []

        def worker():
            try:
                barrier.wait()
                dispatch(now=now, channels={"sms": channel}, batch_size=3)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(errors, [])
        keys = [s["key"] for s in channel.sent]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), OutboundMessage.objects.filter(status="sent").count())
        self.assertEqual(OutboundMessage.objects.filter(status__in=["sending", "pending"], scheduled_for__lte=now).count(), 0)


@override_settings(SMS_HTTP={
    "URL": "https://gateway.example/send", "FORMAT": "json", "AUTH_HEADER": "Authorization",
    "AUTH_VALUE": "Bearer t", "FIELD_TO": "to", "FIELD_TEXT": "text", "FIELD_SENDER": "from",
    "SENDER_ID": "CLINIC", "FIELD_REF": "reference", "TO_FORMAT": "intl", "RESPONSE_ID": "data.id", "TIMEOUT": 5,
})
class HttpChannelTests(TestCase):
    def test_number_and_text_go_in_the_body_not_the_url(self):
        channel = HttpSmsChannel()
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return b'{"data": {"id": "abc123"}}'

        def fake_urlopen(request, timeout):
            captured["request"] = request
            return FakeResponse()

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            result = channel.send(to_e164="+21698123456", text="Bonjour", idempotency_key="appt:1:v1:rule:1")
        request = captured["request"]
        self.assertEqual(result.outcome, Outcome.SENT)
        self.assertEqual(result.provider_message_id, "abc123")
        self.assertEqual(request.full_url, "https://gateway.example/send")
        self.assertEqual(request.get_method(), "POST")
        body = json.loads(request.data)
        self.assertEqual(body, {"to": "21698123456", "text": "Bonjour", "from": "CLINIC", "reference": "appt:1:v1:rule:1"})
        self.assertEqual(request.get_header("Authorization"), "Bearer t")

    def test_error_classification(self):
        import socket
        import urllib.error

        channel = HttpSmsChannel()
        cases = [
            (urllib.error.HTTPError("u", 503, "x", {}, None), Outcome.RETRY),
            (urllib.error.HTTPError("u", 429, "x", {}, None), Outcome.RETRY),
            (urllib.error.HTTPError("u", 400, "x", {}, None), Outcome.FAILED),
            (urllib.error.URLError(ConnectionRefusedError()), Outcome.RETRY),
            (urllib.error.URLError(socket.timeout()), Outcome.UNKNOWN),
            (TimeoutError(), Outcome.UNKNOWN),
        ]
        for exc, expected in cases:
            with mock.patch("urllib.request.urlopen", side_effect=exc):
                result = channel.send(to_e164="+21698123456", text="x", idempotency_key="k")
            self.assertEqual(result.outcome, expected, exc)
            self.assertNotIn("98123456", result.error)


@override_settings(SMS_WEBHOOK={"SECRET": "s3cret", "ID_FIELD": "message_id", "STATUS_FIELD": "status",
                                "DELIVERED": ["delivered"], "FAILED": ["failed"]})
class WebhookTests(TestCase):
    def setUp(self):
        ClinicSettings.get_solo()
        service = make_service(30)
        doctor = make_provider(service)
        appt = make_appointment(doctor, service, timezone.now() + timedelta(days=3))
        self.msg = OutboundMessage.objects.filter(appointment=appt).first()
        OutboundMessage.objects.filter(pk=self.msg.pk).update(status="sent", provider_message_id="gw-1")

    def test_delivery_report(self):
        client = Client()
        self.assertEqual(client.post("/hooks/sms-status/wrong/", {"message_id": "gw-1", "status": "delivered"}).status_code, 404)
        self.assertEqual(client.post("/hooks/sms-status/s3cret/", {"message_id": "gw-1", "status": "DELIVERED"}).status_code, 200)
        self.msg.refresh_from_db()
        self.assertEqual(self.msg.status, "delivered")
        response = client.post("/hooks/sms-status/s3cret/", json.dumps({"message_id": "gw-1", "status": "failed"}),
                               content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.msg.refresh_from_db()
        self.assertEqual(self.msg.status, "failed")
