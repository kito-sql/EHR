import re

from django.db.models import Q

from core.phone import _DIGIT_MAP


class PhoneSearchMixin:
    """Lets staff search a phone number the way they type it ("22 123 456", "+216 22...").

    Set `phone_search_field` (e.g. "phone_e164" or "patient__phone_e164").
    Searches of 4 or more digits match the stored E.164 number by substring.
    """

    phone_search_field: str = ""

    def get_search_results(self, request, queryset, search_term):
        results, may_have_duplicates = super().get_search_results(request, queryset, search_term)
        digits = re.sub(r"\D", "", (search_term or "").translate(_DIGIT_MAP))
        if self.phone_search_field and len(digits) >= 4:
            if digits.startswith("00216"):
                digits = digits[5:]
            elif digits.startswith("216") and len(digits) > 8:
                digits = digits[3:]
            results = results | queryset.filter(Q(**{f"{self.phone_search_field}__contains": digits}))
        return results, may_have_duplicates
