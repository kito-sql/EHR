"""
Fill a development database with FAKE data (Faker). Never run in production.

    python manage.py seed_fake_data            # adds data
    python manage.py seed_fake_data --reset    # wipes appointments/patients/doctors first
"""

from __future__ import annotations

import random
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core.models import ClinicSettings
from core.roles import MANAGER, RECEPTION
from patients.models import Patient
from scheduling.models import Appointment, AvailabilityRule, Provider, Service, TimeOff


class Command(BaseCommand):
    help = "Create fake doctors, services, patients and appointments for development."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete existing scheduling data first.")
        parser.add_argument("--patients", type=int, default=80)
        parser.add_argument("--seed", type=int, default=42, help="Random seed (same seed = same data).")
        parser.add_argument("--force", action="store_true", help="Allow running with DEBUG off. Don't.")

    def handle(self, *args, **opts):
        if not settings.DEBUG and not opts["force"]:
            raise CommandError("Refusing to seed fake data with DEBUG off (is this production?).")
        try:
            from faker import Faker
        except ImportError as exc:  # Faker is a dev-only dependency
            raise CommandError("Faker is not installed (requirements-dev.txt).") from exc

        random.seed(opts["seed"])
        fake_fr, fake_ar = Faker("fr_FR"), Faker("ar_AA")
        Faker.seed(opts["seed"])

        with transaction.atomic():
            if opts["reset"]:
                Appointment.objects.all().delete()
                Patient.objects.all().delete()
                TimeOff.objects.all().delete()
                AvailabilityRule.objects.all().delete()
                Provider.objects.all().delete()
                Service.objects.all().delete()

            cs = ClinicSettings.get_solo()
            cs.clinic_name = "Clinique Démo"
            cs.save()

            services = [
                Service.objects.create(name_fr="Consultation", name_ar="استشارة", name_en="Consultation", duration_minutes=20, display_order=1),
                Service.objects.create(name_fr="Contrôle", name_ar="مراقبة", name_en="Follow-up", duration_minutes=15, display_order=2),
                Service.objects.create(name_fr="Première visite", name_ar="الزيارة الأولى", name_en="First visit", duration_minutes=40, display_order=3),
            ]
            providers = []
            for i, name in enumerate(["Dr. Amel Trabelsi", "Dr. Karim Ben Salah", "Dr. Leila Gharbi"]):
                p = Provider.objects.create(display_name=name, display_order=i)
                p.services.set(services if i != 2 else services[:2])
                for weekday in range(0, 5):  # Monday–Friday
                    AvailabilityRule.objects.create(provider=p, weekday=weekday, start_time=time(8, 30), end_time=time(12, 30))
                    AvailabilityRule.objects.create(provider=p, weekday=weekday, start_time=time(14, 0), end_time=time(18, 0))
                AvailabilityRule.objects.create(provider=p, weekday=5, start_time=time(8, 30), end_time=time(12, 30))
                providers.append(p)

            patients = []
            for _i in range(opts["patients"]):
                fake = fake_ar if random.random() < 0.4 else fake_fr
                patients.append(
                    Patient.objects.create(
                        full_name=f"{fake.first_name()} {fake.last_name()}",
                        phone_e164="+216" + random.choice("2459") + f"{random.randint(0, 9_999_999):07d}",
                        preferred_language="ar" if fake is fake_ar else "fr",
                    )
                )

            count = self._appointments(providers, patients)

            for username, group in [("reception", RECEPTION), ("manager", MANAGER)]:
                user, created = get_user_model().objects.get_or_create(username=username, defaults={"is_staff": True})
                if created:
                    user.set_password("dev-password-123")
                    user.save()
                user.groups.add(Group.objects.get(name=group))

        self.stdout.write(self.style.SUCCESS(
            f"Seeded {len(services)} services, {len(providers)} doctors, {len(patients)} patients, {count} appointments.\n"
            "Staff logins (dev only): reception / dev-password-123, manager / dev-password-123"
        ))

    def _appointments(self, providers, patients) -> int:
        tz = timezone.get_current_timezone()
        today = timezone.localdate()
        now = timezone.now()
        created = 0
        for offset in range(-21, 15):
            day: date = today + timedelta(days=offset)
            for provider in providers:
                services = list(provider.services.all())
                for rule in provider.availability_rules.filter(weekday=day.weekday()):
                    cursor = datetime.combine(day, rule.start_time, tzinfo=tz)
                    window_end = datetime.combine(day, rule.end_time, tzinfo=tz)
                    while cursor < window_end:
                        service = random.choice(services)
                        end = cursor + service.duration
                        if end > window_end:
                            break
                        if random.random() < 0.55:
                            if end <= now:
                                status = random.choices(["completed", "no_show", "cancelled"], weights=[82, 10, 8])[0]
                            else:
                                status = random.choices(["booked", "confirmed", "cancelled"], weights=[60, 32, 8])[0]
                            Appointment.objects.create(
                                patient=random.choice(patients), provider=provider, service=service,
                                start_at=cursor, end_at=end, status=status,
                                source=random.choice(["online", "online", "reception", "walk_in"]),
                            )
                            created += 1
                            cursor = end
                        else:
                            cursor += timedelta(minutes=15)
        return created
