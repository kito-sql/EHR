# Clinic booking & reminders

Appointment booking and SMS reminders for a single private clinic in Tunisia.
It is companion software, **not a medical record**: it stores only the patient's name, mobile number and SMS
language, plus the appointment's time, service, doctor and status.

Status: **milestone (b)**: (a) models, staff dashboard, roles and audit log, plus (b) the slot engine, the public
booking page (FR/AR/EN, RTL), patient links to cancel or reschedule, and the reception calendar with walk-in booking.
Next: (c) reminders, (d) reports, (e) deployment & backups.

## Where things are (development)

| URL | Who | What |
|---|---|---|
| http://localhost:8000/ | patients | booking page (redirects to `/fr/`, `/ar/` or `/en/` by browser language) |
| `/m/<code>` | patients | short link from SMS: view, cancel or reschedule one appointment |
| http://localhost:8000/staff/ | staff | dashboard. *Appointments → Calendar* / *Quick booking* |
| `/healthz` | monitoring | `{"status": "ok"}` when the app and database are up |

## Translations

Source strings are English. Translations live in `locale/fr` and `locale/ar` (Modern Standard Arabic).
After changing any text:

```powershell
docker compose run --rm app python manage.py makemessages -l fr -l ar --no-location -i staticfiles -i scripts
# edit locale/*/LC_MESSAGES/django.po
docker compose run --rm app python manage.py compilemessages -l fr -l ar
```

The compiled `.mo` files are committed, so a deployment needs no extra step.

## Development quick start (Windows, macOS or Linux)

Requires **Docker Desktop** only.

```powershell
copy .env.example .env              # then edit DJANGO_SECRET_KEY and POSTGRES_PASSWORD
docker compose build
docker compose run --rm app python manage.py makemigrations   # first time only, until migrations are committed
docker compose run --rm app python manage.py migrate
docker compose run --rm app python manage.py createcachetable
docker compose run --rm app python manage.py seed_fake_data
docker compose run --rm app python manage.py createsuperuser
docker compose up
```

Open http://localhost:8000/staff/. Seeded dev logins: `reception` / `dev-password-123` and `manager` / `dev-password-123`.

Run the tests (they need PostgreSQL; SQLite is not supported on purpose):

```powershell
docker compose run --rm app python manage.py test
```

Stress-test the double-booking guard (repeats the concurrent-booking tests N times):

```powershell
docker compose run --rm -T app sh scripts/stress_concurrency.sh 40
```

## Project layout

| Path | What |
|---|---|
| `config/` | settings (all from environment variables), URLs |
| `core/` | staff user model, clinic settings, roles, phone validation, log masking, optional 2FA, `/healthz` |
| `audit/` | append-only audit log + admin mixin that records create/view/change/delete |
| `patients/` | `Patient` (name, phone, SMS language) |
| `scheduling/` | doctors, services, weekly availability, time off, appointments (with the double-booking constraint), slot engine (`slots.py`), booking operations (`services.py`), patient-link tokens, reception calendar |
| `booking/` | public booking pages and patient links (templates in `booking/templates/booking/`) |

## Dependencies

| Package | Why |
|---|---|
| Django 5.2 LTS | framework. Upgrade to 6.2 LTS planned for 2027 |
| psycopg 3 | PostgreSQL driver |
| gunicorn | production web server |
| django-otp + qrcode | optional TOTP two-factor login for staff |
| Faker (dev only) | fake seed data. Real patient data is never used in development |

Rate limiting, phone validation, audit logging and CSV export are written in-house (a few dozen lines each)
to avoid extra packages.

## Key design points

* **No double booking.** A PostgreSQL exclusion constraint (`appt_no_overlap_per_provider`) refuses
  overlapping active appointments of the same doctor, regardless of how many requests race.
  Bookings also take a short per-doctor lock (`scheduling/db.py`) so that racing requests fail cleanly
  ("slot just taken") instead of deadlocking inside PostgreSQL.
* **Patient links.** A random 11-character code (64 bits), stored only as a SHA-256 hash. It works until
  the appointment starts and keeps working after a reschedule. Rate-limited per IP.
* **Anti-abuse on the booking form.** A honeypot field, a signed "form shown at" time (too-fast or forged
  submissions are rejected), a per-IP rate limit, and at most 3 upcoming online bookings per phone number
  (`MAX_UPCOMING_ONLINE_BOOKINGS_PER_PHONE`).
* **Roles.** `Reception` (daily work), `Manager` (read-only + reports + audit log), Admin = superuser.
  Defined in `core/roles.py` and re-applied after every `migrate`.
* **2FA.** Optional. Any staff member with an enrolled TOTP device must enter a code; groups listed in
  `STAFF_2FA_REQUIRED_GROUPS` are forced to use it. An admin enrols devices under *TOTP devices*.
* **Privacy.** Phone numbers are masked in logs and in the audit trail. There are no third-party scripts,
  fonts or CDNs. See `docs/` (milestone e) for the privacy notes and runbook.
