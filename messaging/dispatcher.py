"""
Sends due messages from the outbox. Run every few minutes: `python manage.py dispatch_messages`.

Why a message is never sent twice, even if the dispatcher runs twice or twice at the same time:
1. A PostgreSQL advisory lock lets only one dispatcher work at a time; a second one exits at once.
2. Even without that lock, each message is claimed with SELECT ... FOR UPDATE SKIP LOCKED and moved
   pending -> sending in its own committed transaction before anything is sent. A row that is not
   "pending" is never picked up again.
3. Only failures that certainly did NOT reach the gateway are retried (with backoff). If the result
   is uncertain (timeout after sending, or the process died mid-send) the message becomes "unknown"
   and waits for a human, rather than risking a duplicate.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from core.models import ClinicSettings
from messaging.channels import get_channel
from messaging.channels.base import BaseChannel, Outcome, SendResult
from messaging.models import DispatcherHeartbeat, OutboundMessage
from messaging.planner import earliest_allowed_at_or_after, in_window
from messaging.texts import render, sms_segments

logger = logging.getLogger("messaging.dispatcher")

LOCK_KEY = (4202, 1)  # advisory lock namespace (4201 = doctor calendars)
BACKOFF_MINUTES = [1, 5, 15, 60]
MAX_ATTEMPTS = len(BACKOFF_MINUTES) + 1
STUCK_AFTER = timedelta(minutes=15)


@dataclass
class DispatchStats:
    locked_out: bool = False
    sent: int = 0
    retrying: int = 0
    failed: int = 0
    unknown: int = 0
    cancelled: int = 0
    deferred: int = 0


def _try_lock() -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", LOCK_KEY)
        return cursor.fetchone()[0]


def _unlock() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_unlock(%s, %s)", LOCK_KEY)


def dispatch(*, now: datetime | None = None, channels: dict[str, BaseChannel] | None = None,
             batch_size: int = 50, max_batches: int = 20) -> DispatchStats:
    """One dispatcher run. `channels` lets tests inject fake channels."""
    stats = DispatchStats()
    if not _try_lock():
        stats.locked_out = True
        logger.info("another dispatcher is running; exiting")
        return stats
    heartbeat = DispatcherHeartbeat.get_solo()
    heartbeat.last_run_at = timezone.now()
    try:
        now = now or timezone.now()
        _recover_stuck(now)
        cache: dict[str, BaseChannel] = dict(channels or {})
        for _ in range(max_batches):
            claimed = _claim(now, batch_size, stats)
            if not claimed:
                break
            for message in claimed:
                channel = cache.get(message.channel) or cache.setdefault(message.channel, get_channel(message.channel))
                _send(message, channel, now, stats)
        heartbeat.last_ok_at = timezone.now()
        heartbeat.last_error = ""
    except Exception as exc:
        heartbeat.last_error = f"{type(exc).__name__}"[:200]
        logger.exception("dispatcher run failed")
        raise
    finally:
        heartbeat.last_sent, heartbeat.last_failed = stats.sent, stats.failed
        heartbeat.save()
        _unlock()
    logger.info("dispatch done: sent=%d retrying=%d failed=%d unknown=%d cancelled=%d deferred=%d",
                stats.sent, stats.retrying, stats.failed, stats.unknown, stats.cancelled, stats.deferred)
    return stats


def _recover_stuck(now: datetime) -> None:
    """A message left in "sending" (process killed mid-send) may or may not have gone out."""
    count = OutboundMessage.objects.filter(
        status=OutboundMessage.Status.SENDING, updated_at__lt=now - STUCK_AFTER
    ).update(status=OutboundMessage.Status.UNKNOWN, last_error="dispatcher stopped while sending", updated_at=now)
    if count:
        logger.warning("%d message(s) marked unknown after an interrupted send", count)


def _obsolete_reason(message: OutboundMessage, now: datetime) -> str:
    appt = message.appointment
    if appt.start_at <= now:
        return "appointment already started"
    if message.kind == OutboundMessage.Kind.CANCELLATION:
        return "" if appt.status == "cancelled" else "appointment no longer cancelled"
    if appt.status not in ("booked", "confirmed"):
        return f"appointment is {appt.status}"
    if appt.version != message.appointment_version:
        return "appointment was moved"
    return ""


def _claim(now: datetime, batch_size: int, stats: DispatchStats) -> list[OutboundMessage]:
    clinic = ClinicSettings.get_solo()
    window = (clinic.send_window_start, clinic.send_window_end)
    with transaction.atomic():
        due = list(
            OutboundMessage.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related("appointment__patient", "appointment__provider")
            .filter(status=OutboundMessage.Status.PENDING, scheduled_for__lte=now)
            .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
            .order_by("scheduled_for")[:batch_size]
        )
        ready = []
        for message in due:
            reason = _obsolete_reason(message, now)
            if reason:
                message.status, message.last_error = OutboundMessage.Status.CANCELLED, reason
                stats.cancelled += 1
            elif not in_window(now, *window):
                message.next_attempt_at = earliest_allowed_at_or_after(now, *window)
                stats.deferred += 1
            else:
                message.status = OutboundMessage.Status.SENDING
                message.attempts += 1
                ready.append(message)
            message.save(update_fields=["status", "last_error", "next_attempt_at", "attempts", "updated_at"])
    return ready


def _send(message: OutboundMessage, channel: BaseChannel, now: datetime, stats: DispatchStats) -> None:
    from scheduling.tokens import issue_token

    to = message.appointment.patient.phone_e164
    try:
        if message.kind == OutboundMessage.Kind.CANCELLATION:
            link = f"{settings.PUBLIC_BASE_URL}/{message.language}/"  # book again
        else:
            link = f"{settings.PUBLIC_BASE_URL}/m/{issue_token(message.appointment)}"  # a fresh link per message
        text = render(message, link=link, now=now)
    except Exception as exc:  # a bug in rendering: nothing was sent
        logger.exception("could not render message %s", message.pk)
        result = SendResult(Outcome.FAILED, error=f"render error: {type(exc).__name__}")
        text = ""
    else:
        try:
            result = channel.send(to_e164=to, text=text, idempotency_key=message.idempotency_key)
        except Exception as exc:  # unexpected: we can't know whether it went out
            logger.exception("channel error for message %s", message.pk)
            result = SendResult(Outcome.UNKNOWN, error=f"channel error: {type(exc).__name__}")

    message.to_e164 = to
    message.segments = sms_segments(text) if text else None
    message.last_error = result.error[:200]
    if result.outcome == Outcome.SENT:
        message.status = OutboundMessage.Status.SENT
        message.sent_at = timezone.now()
        message.provider_message_id = result.provider_message_id
        stats.sent += 1
    elif result.outcome == Outcome.RETRY and message.attempts < MAX_ATTEMPTS:
        message.status = OutboundMessage.Status.PENDING
        message.next_attempt_at = now + timedelta(minutes=BACKOFF_MINUTES[message.attempts - 1])
        stats.retrying += 1
    elif result.outcome == Outcome.UNKNOWN:
        message.status = OutboundMessage.Status.UNKNOWN
        stats.unknown += 1
    else:
        message.status = OutboundMessage.Status.FAILED
        stats.failed += 1
    message.save()
    logger.info("message %s -> %s (attempt %d, %s segment(s))", message.pk, message.status, message.attempts,
                message.segments)
