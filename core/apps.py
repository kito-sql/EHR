from django.apps import AppConfig
from django.db.models.signals import post_migrate


def _sync_roles(sender, **kwargs):
    # Runs after each app's migrations; permissions of later apps appear on later calls.
    from core.roles import sync_roles

    sync_roles()


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Configuration"

    def ready(self):
        post_migrate.connect(_sync_roles, dispatch_uid="core.sync_roles")
