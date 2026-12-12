from __future__ import annotations

import hashlib
import secrets

from django.utils import timezone

from scheduling.models import AccessToken, Appointment


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def issue_token(appointment: Appointment) -> str:
    """Create a new patient link token and return the raw value (shown/sent once, never stored)."""
    raw = secrets.token_urlsafe(8)  # 64 random bits -> 11 URL-safe characters
    AccessToken.objects.create(appointment=appointment, token_hash=_hash(raw))
    return raw


def resolve_token(raw: str) -> Appointment | None:
    """The appointment for a token, or None if unknown, revoked or past the appointment start."""
    if not raw or len(raw) > 64:
        return None
    token = (
        AccessToken.objects.select_related("appointment__patient", "appointment__provider", "appointment__service")
        .filter(token_hash=_hash(raw), revoked_at__isnull=True)
        .first()
    )
    if token is None or token.appointment.start_at <= timezone.now():
        return None
    return token.appointment


def revoke_tokens(appointment: Appointment) -> None:
    appointment.access_tokens.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())
