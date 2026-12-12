"""
Send due SMS reminders.

Production: run by a systemd timer every 2 minutes (deploy/systemd/, milestone e):
    python manage.py dispatch_messages
Development: keep it running in a loop:
    python manage.py dispatch_messages --loop 60
"""

import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from messaging.dispatcher import dispatch


class Command(BaseCommand):
    help = "Send due messages from the outbox (safe to run repeatedly or concurrently)."

    def add_arguments(self, parser):
        parser.add_argument("--loop", type=int, default=0, metavar="SECONDS",
                            help="Keep running, one pass every SECONDS (development).")

    def handle(self, *args, **options):
        while True:
            stats = dispatch()
            if stats.locked_out:
                self.stdout.write("Another dispatcher is running; nothing done.")
            else:
                self.stdout.write(
                    f"sent={stats.sent} retrying={stats.retrying} failed={stats.failed} unknown={stats.unknown} "
                    f"cancelled={stats.cancelled} deferred={stats.deferred}"
                )
            if not options["loop"]:
                return
            close_old_connections()
            time.sleep(options["loop"])
