from django.conf import settings
from django.utils.module_loading import import_string

from messaging.channels.base import BaseChannel


def get_channel(name: str) -> BaseChannel:
    """Instantiate the channel registered under `name` in settings.MESSAGE_CHANNELS."""
    path = settings.MESSAGE_CHANNELS.get(name)
    if not path:
        raise KeyError(f"No message channel named {name!r}")
    return import_string(path)()
