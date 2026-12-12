from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.dispatch import receiver

from audit.models import AuditEvent
from audit.services import log_event


@receiver(user_logged_in, dispatch_uid="audit.login")
def on_login(sender, request, user, **kwargs):
    log_event(AuditEvent.Action.LOGIN, user, request=request, actor=user)


@receiver(user_login_failed, dispatch_uid="audit.login_failed")
def on_login_failed(sender, credentials, request=None, **kwargs):
    # Only the attempted username is recorded, never the password.
    log_event(
        AuditEvent.Action.LOGIN_FAILED,
        request=request,
        actor_kind=AuditEvent.ActorKind.SYSTEM,
        object_repr=str(credentials.get("username", ""))[:150],
    )
