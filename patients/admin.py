from django.contrib import admin, messages
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from audit.admin_mixins import AuditedAdminMixin
from audit.models import AuditEvent
from audit.services import log_event
from core.admin_search import PhoneSearchMixin
from patients.models import Patient


@admin.register(Patient)
class PatientAdmin(PhoneSearchMixin, AuditedAdminMixin, admin.ModelAdmin):
    list_display = ("full_name", "phone_e164", "preferred_language", "created_at")
    list_filter = ("preferred_language",)
    search_fields = ("full_name",)
    phone_search_field = "phone_e164"
    readonly_fields = ("created_at",)
    actions = ["merge_patients"]

    @admin.action(description=_("Merge selected patients into the oldest one"), permissions=["change"])
    def merge_patients(self, request, queryset):
        patients = list(queryset.order_by("pk"))
        if len(patients) < 2:
            self.message_user(request, _("Select at least two patients to merge."), messages.WARNING)
            return
        keep, duplicates = patients[0], patients[1:]
        from scheduling.models import Appointment  # local import: apps stay loosely coupled

        with transaction.atomic():
            moved = Appointment.objects.filter(patient__in=duplicates).update(patient=keep)
            log_event(
                AuditEvent.Action.MERGE,
                keep,
                request=request,
                changes={"merged_patient_ids": [p.pk for p in duplicates], "appointments_moved": moved},
            )
            Patient.objects.filter(pk__in=[p.pk for p in duplicates]).delete()
        self.message_user(
            request, _("Merged %(n)d patient(s) into %(name)s.") % {"n": len(duplicates), "name": keep.full_name}
        )
