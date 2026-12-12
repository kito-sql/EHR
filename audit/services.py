from __future__ import annotations

import hashlib
import hmac
from typing import Any

from django.conf import settings
from django.db import models
from django.http import HttpRequest

from audit.models import AuditEvent
from core.net import client_ip
from core.phone import mask_phone

# Field names whose values are masked before they enter the audit trail.
MASKED_FIELDS = {"phone_e164", "to_e164"}


def hash_ip(ip: str) -> str:
    """Keyed hash: lets you tell "same IP" apart without storing the IP itself."""
    if not ip:
        return ""
    return hmac.new(settings.SECRET_KEY.encode(), ip.encode(), hashlib.sha256).hexdigest()[:16]


def safe_value(field: str, value: Any) -> Any:
    if value is None:
        return None
    if field in MASKED_FIELDS:
        return mask_phone(str(value))
    if isinstance(value, models.Model):
        return str(value)
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def log_event(
    action: str,
    obj: models.Model | None = None,
    *,
    request: HttpRequest | None = None,
    actor=None,
    actor_kind: str | None = None,
    changes: dict[str, Any] | None = None,
    object_repr: str | None = None,
) -> AuditEvent:
    if actor is None and request is not None and getattr(request, "user", None) is not None:
        if request.user.is_authenticated:
            actor = request.user
    if actor_kind is None:
        actor_kind = AuditEvent.ActorKind.STAFF if actor else AuditEvent.ActorKind.SYSTEM

    return AuditEvent.objects.create(
        actor=actor,
        actor_label=actor.get_username() if actor else "",
        actor_kind=actor_kind,
        action=action,
        object_type=obj._meta.label_lower if obj is not None else "",
        object_id=str(obj.pk) if obj is not None and obj.pk is not None else "",
        object_repr=(object_repr if object_repr is not None else (audit_repr(obj) if obj is not None else ""))[:200],
        changes=changes or {},
        ip_hash=hash_ip(client_ip(request)) if request is not None else "",
    )


def audit_repr(obj: models.Model) -> str:
    """Objects may define audit_repr() to avoid leaking personal data into the log."""
    method = getattr(obj, "audit_repr", None)
    return method() if callable(method) else str(obj)


def form_changes(form) -> dict[str, dict[str, Any]]:
    """{field: {"from": old, "to": new}} for a bound ModelForm, with phones masked."""
    result: dict[str, dict[str, Any]] = {}
    for name in form.changed_data:
        # Prefer the instance value: model.clean() may have normalised it (e.g. phone -> E.164).
        new = getattr(form.instance, name, None)
        if new is None or hasattr(new, "all"):  # missing, or a many-to-many manager
            new = form.cleaned_data.get(name)
        result[name] = {"from": safe_value(name, form.initial.get(name)), "to": safe_value(name, new)}
    return result
