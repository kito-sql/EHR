from django.contrib.postgres.fields import DateTimeRangeField
from django.db.models import Func


class TsTzRange(Func):
    """SQL TSTZRANGE(start, end, bounds). Used by the double-booking exclusion constraint."""

    function = "TSTZRANGE"
    output_field = DateTimeRangeField()
