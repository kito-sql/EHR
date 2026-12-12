from django.contrib.postgres.fields import DateTimeRangeField
from django.db import connection
from django.db.models import Func


class TsTzRange(Func):
    """SQL TSTZRANGE(start, end, bounds). Used by the double-booking exclusion constraint."""

    function = "TSTZRANGE"
    output_field = DateTimeRangeField()


# Arbitrary namespace so our advisory locks never collide with other uses (e.g. the dispatcher).
_PROVIDER_LOCK_NAMESPACE = 4201


def lock_provider_calendar(provider_id: int) -> None:
    """Serialise writes to one doctor's calendar until the current transaction ends.

    Without it, two simultaneous inserts that violate the exclusion constraint can
    deadlock each other inside PostgreSQL. With it, the second one simply waits a few
    milliseconds and then fails cleanly with IntegrityError. The exclusion constraint is
    still what guarantees "no double booking"; this lock only makes the loser fail cleanly.
    Must be called inside transaction.atomic().
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [_PROVIDER_LOCK_NAMESPACE, provider_id])
