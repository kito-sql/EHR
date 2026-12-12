"""
Staff roles, as Django groups with a fixed set of permissions.

* Reception: daily work. Creates and edits appointments and patients, manages time off.
  Cannot delete appointments (cancel them instead) or see the audit log.
* Manager: read-only access to everything, plus reports and the audit log.
* Admin: the developer/IT person, a Django superuser (not a group).

Kept in code so a fresh install (or a restore) always has the same roles.
`sync_roles()` runs after every `migrate` and via `manage.py sync_roles`.
"""

from __future__ import annotations

from django.contrib.auth.models import Group, Permission

RECEPTION = "Reception"
MANAGER = "Manager"

ROLE_PERMISSIONS: dict[str, dict[str, list[str]]] = {
    RECEPTION: {
        "patients.patient": ["view", "add", "change"],
        "scheduling.appointment": ["view", "add", "change"],
        "scheduling.provider": ["view"],
        "scheduling.service": ["view"],
        "scheduling.availabilityrule": ["view"],
        "scheduling.timeoff": ["view", "add", "change", "delete"],
        "scheduling.extrahours": ["view", "add", "change", "delete"],
        "messaging.outboundmessage": ["view"],
    },
    MANAGER: {
        "patients.patient": ["view"],
        "scheduling.appointment": ["view"],
        "scheduling.provider": ["view"],
        "scheduling.service": ["view"],
        "scheduling.availabilityrule": ["view"],
        "scheduling.timeoff": ["view"],
        "scheduling.extrahours": ["view"],
        "messaging.outboundmessage": ["view"],
        "messaging.reminderrule": ["view"],
        "messaging.dispatcherheartbeat": ["view"],
        "core.clinicsettings": ["view"],
        "audit.auditevent": ["view"],
    },
}


def sync_roles() -> None:
    for group_name, model_perms in ROLE_PERMISSIONS.items():
        group, _ = Group.objects.get_or_create(name=group_name)
        perms = []
        for model_label, actions in model_perms.items():
            app_label, model = model_label.split(".")
            codenames = [f"{action}_{model}" for action in actions]
            perms.extend(
                Permission.objects.filter(content_type__app_label=app_label, codename__in=codenames)
            )
        group.permissions.set(perms)
