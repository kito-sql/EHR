"""Acceptance criterion: two (or ten) simultaneous requests for one slot -> exactly one succeeds.

TransactionTestCase so each thread really commits through its own database connection;
the PostgreSQL exclusion constraint decides the winner.
"""

import threading
from datetime import time, timedelta

from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

from core.models import ClinicSettings
from core.testing import make_provider, make_service
from scheduling.models import Appointment
from scheduling.services import SlotTaken, book_appointment
from scheduling.slots import available_slots


class ConcurrentBookingTests(TransactionTestCase):
    def setUp(self):
        ClinicSettings.get_solo()
        self.service = make_service(30)
        self.doctor = make_provider(self.service, weekdays=range(7), hours=(time(8, 0), time(18, 0)))
        day = timezone.localdate() + timedelta(days=2)
        self.slot = available_slots(self.service, [self.doctor], day, day)[0]

    def race(self, workers: int) -> tuple[int, int, list[Exception]]:
        barrier = threading.Barrier(workers)
        results: list[str] = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def attempt(i: int):
            try:
                barrier.wait()
                book_appointment(
                    full_name=f"Patient {i}", phone=f"2000{i:04d}", language="fr",
                    service=self.service, providers=[self.doctor], start=self.slot.start,
                    source=Appointment.Source.ONLINE,
                )
                outcome = "ok"
            except SlotTaken:
                outcome = "taken"
            except Exception as exc:  # anything else is a bug
                with lock:
                    errors.append(exc)
                outcome = "error"
            finally:
                connection.close()
            with lock:
                results.append(outcome)

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        return results.count("ok"), results.count("taken"), errors

    def test_two_simultaneous_requests(self):
        ok, taken, errors = self.race(2)
        self.assertEqual(errors, [])
        self.assertEqual((ok, taken), (1, 1))
        self.assertEqual(Appointment.objects.filter(provider=self.doctor, start_at=self.slot.start).count(), 1)

    def test_ten_simultaneous_requests(self):
        ok, taken, errors = self.race(10)
        self.assertEqual(errors, [])
        self.assertEqual((ok, taken), (1, 9))
        self.assertEqual(Appointment.objects.filter(provider=self.doctor).count(), 1)
