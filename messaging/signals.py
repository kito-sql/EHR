from django.db.models.signals import post_save
from django.dispatch import receiver

from scheduling.models import Appointment


@receiver(post_save, sender=Appointment, dispatch_uid="messaging.sync_on_appointment_save")
def appointment_saved(sender, instance: Appointment, raw: bool = False, **kwargs):
    if raw:  # loading fixtures
        return
    from messaging.planner import sync_messages

    sync_messages(instance)
