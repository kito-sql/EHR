from datetime import timedelta

from django.contrib import admin, messages
from django.db import IntegrityError, transaction
from django.urls import path
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from audit.admin_mixins import AuditedAdminMixin
from audit.models import AuditEvent
from audit.services import log_event
from core.admin_search import PhoneSearchMixin
from scheduling.models import Appointment, AvailabilityRule, Provider, Service, TimeOff


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ("name_fr", "name_ar", "duration_minutes", "is_bookable_online", "is_active", "display_order")
    list_editable = ("display_order",)
    list_filter = ("is_active", "is_bookable_online")


class AvailabilityInline(admin.TabularInline):
    model = AvailabilityRule
    extra = 0


@admin.register(Provider)
class ProviderAdmin(admin.ModelAdmin):
    list_display = ("display_name", "is_active", "show_name_in_sms", "display_order")
    list_filter = ("is_active",)
    filter_horizontal = ("services",)
    inlines = [AvailabilityInline]


@admin.register(TimeOff)
class TimeOffAdmin(AuditedAdminMixin, admin.ModelAdmin):
    list_display = ("__str__", "provider", "start_at", "end_at", "reason_internal")
    list_filter = ("provider",)
    date_hierarchy = "start_at"


class DayFilter(admin.SimpleListFilter):
    title = _("day")
    parameter_name = "day"

    def lookups(self, request, model_admin):
        return [("today", _("Today")), ("tomorrow", _("Tomorrow")), ("upcoming", _("Upcoming")), ("past", _("Past"))]

    def queryset(self, request, queryset):
        today = timezone.localdate()
        if self.value() == "today":
            return queryset.filter(start_at__date=today)
        if self.value() == "tomorrow":
            return queryset.filter(start_at__date=today + timedelta(days=1))
        if self.value() == "upcoming":
            return queryset.filter(start_at__gte=timezone.now())
        if self.value() == "past":
            return queryset.filter(start_at__lt=timezone.now())
        return queryset


def _status_action(new_status: str, label):
    @admin.action(description=label, permissions=["change"])
    def action(modeladmin, request, queryset):
        changed, skipped = 0, 0
        for appt in queryset:
            if not appt.can_transition_to(new_status):
                skipped += 1
                continue
            old = appt.status
            appt.status = new_status
            try:
                with transaction.atomic():
                    appt.save(update_fields=["status", "cancelled_at", "updated_at"])
            except IntegrityError:  # e.g. un-cancelling into a now-taken slot
                skipped += 1
                continue
            log_event(
                AuditEvent.Action.CANCEL if new_status == Appointment.Status.CANCELLED else AuditEvent.Action.STATUS_CHANGE,
                appt,
                request=request,
                changes={"status": {"from": old, "to": new_status}},
            )
            changed += 1
        modeladmin.message_user(request, _("%(n)d appointment(s) updated.") % {"n": changed})
        if skipped:
            modeladmin.message_user(
                request, _("%(n)d skipped (status change not allowed).") % {"n": skipped}, messages.WARNING
            )

    action.__name__ = f"mark_{new_status}"
    return action


@admin.register(Appointment)
class AppointmentAdmin(PhoneSearchMixin, AuditedAdminMixin, admin.ModelAdmin):
    list_display = ("start_at", "end_at", "provider", "patient_name", "patient_phone", "service", "status", "source")
    list_display_links = ("start_at",)
    list_filter = (DayFilter, "status", "provider", "service", "source")
    list_select_related = ("patient", "provider", "service")
    search_fields = ("patient__full_name",)
    phone_search_field = "patient__phone_e164"
    date_hierarchy = "start_at"
    autocomplete_fields = ("patient",)
    fields = ("patient", "provider", "service", "start_at", "end_at", "status", "source", "created_by", "created_at", "updated_at", "cancelled_at")
    readonly_fields = ("end_at", "created_by", "created_at", "updated_at", "cancelled_at")
    actions = [
        _status_action(Appointment.Status.CONFIRMED, _("Mark as confirmed")),
        _status_action(Appointment.Status.COMPLETED, _("Mark as completed (patient came)")),
        _status_action(Appointment.Status.NO_SHOW, _("Mark as no-show")),
        _status_action(Appointment.Status.CANCELLED, _("Cancel")),
    ]

    @admin.display(description=_("patient"), ordering="patient__full_name")
    def patient_name(self, obj):
        return obj.patient.full_name

    @admin.display(description=_("phone"))
    def patient_phone(self, obj):
        return obj.patient.phone_e164

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        elif "start_at" in form.changed_data or "provider" in form.changed_data or "service" in form.changed_data:
            obj.version += 1  # invalidates reminders scheduled for the old time (milestone c)
        super().save_model(request, obj, form, change)

    change_list_template = "admin/scheduling/appointment/change_list.html"

    def get_urls(self):
        from scheduling.admin_views import calendar_view, quick_booking_view

        custom = [
            path("calendar/", self.admin_site.admin_view(lambda r: calendar_view(self, r)),
                 name="scheduling_appointment_calendar"),
            path("quick/", self.admin_site.admin_view(lambda r: quick_booking_view(self, r)),
                 name="scheduling_appointment_quick"),
        ]
        return custom + super().get_urls()

    def has_delete_permission(self, request, obj=None):
        # Appointments are cancelled, not deleted. Only the admin (superuser) may delete,
        # and the retention purge removes old ones.
        return request.user.is_superuser
