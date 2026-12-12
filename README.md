# Clinic booking & reminders

Appointment booking and SMS reminders for a single private clinic in Tunisia.
It is companion software, **not a medical record**: it stores only the patient's name, mobile number and SMS
language, plus the appointment's time, service, doctor and status.

Status: **milestone (c)**: (a) models, staff dashboard, roles and audit log; (b) the slot engine, the public
booking page (FR/AR/EN, RTL), patient links to cancel or reschedule, and the reception calendar with walk-in booking;
(c) SMS reminders through an outbox with a fake (console) SMS provider.
Next: (d) reports, (e) deployment & backups.

## Getting started (development, Windows)

Everything runs in Docker: you do **not** need Python or PostgreSQL installed.

### A. First-time setup on a new machine

1. **Install the tools**: [Docker Desktop](https://www.docker.com/products/docker-desktop/) (WSL2 backend) and
   [Git](https://git-scm.com/download/win). Open Docker Desktop once and finish its welcome screens.
2. **Get the code**
   ```powershell
   git clone https://github.com/kito-sql/EHR.git
   cd EHR
   ```
3. **Create your settings file**
   ```powershell
   copy .env.example .env
   ```
   Generate two random values (one for the secret key, one for the database password):
   ```powershell
   $b = New-Object byte[] 48; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); [Convert]::ToBase64String($b)
   ```
   Open `.env` in Notepad and paste them in place of `change-me` (`DJANGO_SECRET_KEY`) and
   `change-me-too` (`POSTGRES_PASSWORD`). Never commit `.env`.
4. **Build and prepare the database** (the first build takes a few minutes)
   ```powershell
   docker compose build
   docker compose run --rm app python manage.py migrate
   docker compose run --rm app python manage.py createcachetable
   docker compose run --rm app python manage.py seed_fake_data
   ```
   `seed_fake_data` fills the database with **fake** doctors, patients and appointments. It refuses to run
   unless debug mode is on in `.env`, so it can't run in production.
5. **Create your own admin account**
   ```powershell
   docker compose run --rm app python manage.py createsuperuser
   ```
6. Continue with section B, step 3.

### B. Daily use

1. **Start Docker Desktop** and wait until the bottom-left corner says **"Engine running"**.
2. **Open PowerShell in the project folder**, for example `cd C:\Users\kito\Desktop\Alpha`.
3. **Start the app**
   ```powershell
   docker compose up -d
   ```
   This starts three containers: the database (`db`), the web app (`app`) and the SMS dispatcher
   (`dispatcher`, sends due reminders every minute).
4. **Open it in the browser**

   | What | Address | Login |
   |---|---|---|
   | Patient booking page | http://localhost:8000/ | none |
   | Staff dashboard | http://localhost:8000/staff/ | `reception` / `dev-password-123` or `manager` / `dev-password-123` (fake dev accounts), or your superuser |
   | Health check | http://localhost:8000/healthz | none |

   In the staff dashboard, go to **Appointments → Calendar** for the day and week views, or **Quick booking**
   for walk-ins.
5. **Stop it when you're done**
   ```powershell
   docker compose down
   ```
   Your data is kept; `down` doesn't delete the database.

### C. Useful commands

| Task | Command |
|---|---|
| Run all tests (they need PostgreSQL; SQLite is not supported on purpose) | `docker compose run --rm app python manage.py test` |
| Stress-test the double-booking guard | `docker compose run --rm -T app sh scripts/stress_concurrency.sh 40` |
| Watch the app's log | `docker compose logs -f app` (Ctrl+C to stop watching) |
| Watch the "SMS" being sent (console provider: nothing really leaves the PC) | `docker compose logs -f dispatcher` |
| Send due reminders once, by hand | `docker compose run --rm app python manage.py dispatch_messages` |
| Reset the fake data | `docker compose run --rm app python manage.py seed_fake_data --reset` |
| After changing models | `docker compose run --rm app python manage.py makemigrations`, then `migrate` |
| After changing `requirements.txt` | `docker compose build`, then `docker compose up -d` |
| Wipe everything, including the database | `docker compose down -v` (**deletes all data**) |

Code changes take effect without a restart, because the dev server reloads by itself.

### D. Trying it on your phone

1. Find your PC's local IP address with `ipconfig` (for example `192.168.1.20`).
2. In `.env`, add the IP to `DJANGO_ALLOWED_HOSTS`, for example `localhost,127.0.0.1,192.168.1.20`.
3. In `compose.yml`, change `"127.0.0.1:8000:8000"` to `"8000:8000"`.
4. Run `docker compose up -d`, then open `http://192.168.1.20:8000/` on the phone, which must be on the
   same Wi-Fi.

Undo the `compose.yml` change afterwards; it exposes the dev server to your whole network.

### E. If something goes wrong

| Problem | Fix |
|---|---|
| `docker` isn't recognized | Close and reopen PowerShell after installing Docker Desktop. |
| "failed to connect to the docker API" | Docker Desktop isn't running. Start it and wait for "Engine running". |
| Port 8000 already in use | Run `docker compose down`, or close whatever else is using port 8000. |
| The page shows an error after pulling new code | Run `docker compose run --rm app python manage.py migrate`. |
| You forgot the admin password | Run `docker compose run --rm app python manage.py changepassword <username>`. |

This is the developer guide. A runbook for a non-technical IT person (deploying on a server, backups,
restores, "SMS stopped sending") comes in milestone (e).

## Where things are

| URL | Who | What |
|---|---|---|
| `/` | patients | booking page (redirects to `/fr/`, `/ar/` or `/en/` by browser language) |
| `/m/<code>` | patients | short link from SMS: view, cancel or reschedule one appointment |
| `/staff/` | staff | dashboard. *Appointments → Calendar* / *Quick booking* |
| `/healthz` | monitoring | `{"status": "ok"}` when the app and database are up; `checks.dispatcher` is `stale` if reminders stopped being sent |
| `/hooks/sms-status/<secret>/` | SMS gateway | delivery reports (only when `SMS_WEBHOOK_SECRET` is set) |

## Translations

Source strings are English. Translations live in `locale/fr` and `locale/ar` (Modern Standard Arabic).
After changing any text:

```powershell
docker compose run --rm app python manage.py makemessages -l fr -l ar --no-location -i staticfiles -i scripts
# edit locale/*/LC_MESSAGES/django.po
docker compose run --rm app python manage.py compilemessages -l fr -l ar
```

The compiled `.mo` files are committed, so a deployment needs no extra step.

## Project layout

| Path | What |
|---|---|
| `config/` | settings (all from environment variables), URLs |
| `core/` | staff user model, clinic settings, roles, phone validation, log masking, optional 2FA, `/healthz` |
| `audit/` | append-only audit log + admin mixin that records create/view/change/delete |
| `patients/` | `Patient` (name, phone, SMS language) |
| `scheduling/` | doctors, services, weekly availability, time off, appointments (with the double-booking constraint), slot engine (`slots.py`), booking operations (`services.py`), patient-link tokens, reception calendar |
| `booking/` | public booking pages and patient links (templates in `booking/templates/booking/`) |
| `messaging/` | SMS reminders: rules, outbox, planner (`planner.py`), SMS wording (`texts.py`), dispatcher, channels (`channels/`: console, generic HTTP gateway, WhatsApp placeholder) |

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
* **Reception workflow.** Statuses booked → confirmed → arrived (gives a per-doctor daily queue number
  and a printable ticket) → completed, or no-show / cancelled (cancellation reason from a fixed list).
  "Book follow-up" on an appointment, a soft warning when a patient already has an appointment that day,
  one-off extra hours per doctor, and a printable day list (no phone numbers on paper).
* **SMS reminders (outbox).** Saving an appointment plans its messages in the same database transaction
  (`messaging/planner.py`): by default 24 h and 2 h before (*SMS reminders → Reminder rules*; an optional
  booking confirmation is off by default because each SMS costs money). Messages are only sent between
  08:00 and 20:00 (clinic settings): a reminder due at 07:00 goes out at 20:00 the evening before. Two
  reminders less than 3 hours apart are merged into one. Moving an appointment replaces its reminders;
  cancelling removes them, and a cancellation by the clinic (e.g. doctor absent) sends the patient a notice.
* **Each SMS is sent once.** `dispatch_messages` (every minute in dev, every 2 minutes via a systemd timer
  in production) takes a PostgreSQL lock, claims due messages with `FOR UPDATE SKIP LOCKED` and marks them
  "sending" before calling the gateway. Errors that certainly did not reach the gateway are retried after
  1, 5, 15 and 60 minutes. If the outcome is uncertain (timeout, crash mid-send) the message becomes
  **unknown** and is never resent automatically: staff see it under *Outgoing messages*, and an admin can
  resend it after checking with the patient. Message texts are never stored or logged; they are built at
  send time and contain no service, diagnosis or specialty. The doctor's name appears only if it is enabled
  both in clinic settings and on that doctor.
* **SMS provider.** `SMS_BACKEND=console` in development. For a real gateway, `SMS_BACKEND=http` and the
  `SMS_HTTP_*` variables (`.env.example`) map our request to the provider's API. The phone number and
  text always go in the POST body, never in the URL. A provider-specific adapter can be added in
  `messaging/channels/` if their API doesn't fit.
* **Roles.** `Reception` (daily work), `Manager` (read-only + reports + audit log), Admin = superuser.
  Defined in `core/roles.py` and re-applied after every `migrate`.
* **2FA.** Optional. Any staff member with an enrolled TOTP device must enter a code; groups listed in
  `STAFF_2FA_REQUIRED_GROUPS` are forced to use it. An admin enrols devices under *TOTP devices*.
* **Privacy.** Phone numbers are masked in logs and in the audit trail. There are no third-party scripts,
  fonts or CDNs. See `docs/` (milestone e) for the privacy notes and runbook.
