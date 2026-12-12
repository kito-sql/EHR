from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class MessagingConfig(AppConfig):
    name = "messaging"
    verbose_name = _("SMS reminders")

    def ready(self):
        from messaging import signals  # noqa: F401  (keeps the outbox in step with appointments)
