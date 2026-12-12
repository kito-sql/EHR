from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _


class AuditEvent(models.Model):
    """Append-only record of who created, viewed or changed what.

    Refers to objects by type + id (not a foreign key), so the trail survives when an
    appointment is purged. Never stores phone numbers in plaintext (see audit.services).
    """

    class Action(models.TextChoices):
        CREATE = "create", _("created")
        VIEW = "view", _("viewed")
        UPDATE = "update", _("changed")
        STATUS_CHANGE = "status_change", _("status changed")
        CANCEL = "cancel", _("cancelled")
        RESCHEDULE = "reschedule", _("rescheduled")
        DELETE = "delete", _("deleted")
        MERGE = "merge", _("merged")
        EXPORT = "export", _("exported")
        PURGE = "purge", _("purged")
        LOGIN = "login", _("logged in")
        LOGIN_FAILED = "login_failed", _("failed login")

    class ActorKind(models.TextChoices):
        STAFF = "staff", _("staff")
        PATIENT = "patient", _("patient (via link)")
        SYSTEM = "system", _("system")

    at = models.DateTimeField(_("when"), auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name=_("user"), null=True, blank=True, on_delete=models.SET_NULL
    )
    actor_label = models.CharField(_("actor"), max_length=150, blank=True)
    actor_kind = models.CharField(_("actor type"), max_length=10, choices=ActorKind.choices)
    action = models.CharField(_("action"), max_length=20, choices=Action.choices, db_index=True)
    object_type = models.CharField(_("object type"), max_length=60, blank=True)
    object_id = models.CharField(_("object id"), max_length=40, blank=True, db_index=True)
    object_repr = models.CharField(_("object"), max_length=200, blank=True)
    changes = models.JSONField(_("details"), default=dict, blank=True)
    ip_hash = models.CharField(_("IP (hashed)"), max_length=16, blank=True)

    class Meta:
        ordering = ["-at"]
        verbose_name = _("audit event")
        verbose_name_plural = _("audit log")
        indexes = [models.Index(fields=["object_type", "object_id"])]

    def __str__(self) -> str:
        return f"{self.at:%Y-%m-%d %H:%M} {self.actor_label} {self.action} {self.object_repr}"
