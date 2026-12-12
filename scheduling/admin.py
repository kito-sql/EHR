from datetime import timedelta

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.template.response import TemplateResponse
from django.db import IntegrityError, transaction
from django.urls import path
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from audit.admin_mixins import AuditedAdminMixin
from audit.models import AuditEvent
from audit.services import log_event
from core.admin_search import PhoneSearchMixin
from scheduling.models import Appointment, AvailabilityRule, ExtraHours, Provider, Service, TimeOff
from scheduling.services import cancel_appointment


@admin.register(Service)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ("name_fr", "name_ar", "duration_minutes", "is_bookable_online", "is_active", "display_order")
    list_editable = ("display_order",)
    list_filter = ("is_active", "is_bookable_online")


class ExtraHoursInline(admin.TabularInline):
    model = ExtraHours
    extra = 0
    verbose_name_plural = _("extra hours (one-off dates)")


class AvailabilityInline(admin.TabularInline):
    model = AvailabilityRule
    extra = 0


@admin.register(Provider)
class ProviderAdmin(admin.ModelAdmin):
    list_display = ("display_name", "is_active", "show_name_in_sms", "display_order")
    list_filter = ("is_active",)
    filter_horizontal = ("services",)
    inlines = [AvailabilityInline, ExtraHoursInline]


@admin.register(TimeOff)
class TimeOffAdmin(AuditedAdminMixin, admin.ModelAdmin):
    list_display = ("__str__", "provider", "start_at", "end_at", "reason_internal")
    list_filter = ("provider",)
    date_hierarchy = "start_at"


@admin.register(ExtraHours)
class ExtraHoursAdmin(AuditedAdminMixin, admin.ModelAdmin):
    list_display = ("provider", "date", "start_time", "end_time", "note")
    list_filter = ("provider",)
    date_hierarchy = "date"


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
        for appt in queryset.order_by("start_at"):
            if not appt.can_transition_to(new_status):
                skipped += 1
                continue
            old = appt.status
            appt.status = new_status
            try:
                with transaction.atomic():
                    appt.save(update_fields=["status", "updated_at"])
            except IntegrityError:
                skipped += 1
                continue
            log_event(AuditEvent.Action.STATUS_CHANGE, appt, request=request,
                      changes={"status": {"from": old, "to": new_status}})
            changed += 1
        modeladmin.message_user(request, _("%(n)d appointment(s) updated.") % {"n": changed})
        if skipped:
            modeladmin.message_user(
                request, _("%(n)d skipped (status change not allowed).") % {"n": skipped}, messages.WARNING
            )

    action.__name__ = f"mark_{new_status}"
    return action


class CancelReasonForm(forms.Form):
    reason = forms.ChoiceField(
        label=_("Cancellation reason"),
        choices=[c for c in Appointment.CancellationReason.choices if c[0] != Appointment.CancellationReason.PATIENT_ONLINE],
    )


@admin.action(description=_("Cancel…"), permissions=["change"])
def cancel_with_reason(modeladmin, request, queryset):
    """Two steps: first POST shows a page asking for the reason, second POST ("apply") cancels."""
    form = CancelReasonForm(request.POST if "apply" in request.POST else None)
    if "apply" in request.POST and form.is_valid():
        done = sum(
            cancel_appointment(appt, reason=form.cleaned_data["reason"], actor=request.user, request=request)
            for appt in queryset
        )
        modeladmin.message_user(request, _("%(n)d appointment(s) cancelled.") % {"n": done})
        if done < queryset.count():
            modeladmin.message_user(request, _("%(n)d skipped (status change not allowed).")
                                    % {"n": queryset.count() - done}, messages.WARNING)
        return None
    return TemplateResponse(request, "admin/scheduling/appointment/cancel_reason.html", {
        **modeladmin.admin_site.each_context(request),
        "opts": modeladmin.model._meta,
        "title": _("Cancel appointments"),
        "appointments": queryset.select_related("patient", "provider"),
        "form": form,
        "action_checkbox_name": ACTION_CHECKBOX_NAME,
    })


class AppointmentAdminForm(forms.ModelForm):
    class Meta:
        model = Appointment
        fields = "__all__"

    def clean(self):
        data = super().clean()
        if data.get("status") == Appointment.Status.CANCELLED and not data.get("cancellation_reason"):
            self.add_error("cancellation_reason", _("Please choose why the appointment is cancelled."))
        return data


@admin.register(Appointment)
class AppointmentAdmin(PhoneSearchMixin, AuditedAdminMixin, admin.ModelAdmin):
    form = AppointmentAdminForm
    list_display = ("start_at", "end_at", "provider", "patient_name", "patient_phone", "service", "status", "queue_number", "source")
    list_display_links = ("start_at",)
    list_filter = (DayFilter, "status", "provider", "service", "source", "cancellation_reason")
    list_select_related = ("patient", "provider", "service")
    search_fields = ("patient__full_name",)
    phone_search_field = "patient__phone_e164"
    date_hierarchy = "start_at"
    autocomplete_fields = ("patient",)
    fields = ("patient", "provider", "service", "start_at", "end_at", "status", "cancellation_reason", "source",
              "queue_number", "arrived_at", "created_by", "created_at", "updated_at", "cancelled_at")
    readonly_fields = ("end_at", "queue_number", "arrived_at", "created_by", "created_at", "updated_at", "cancelled_at")
    actions = [
        _status_action(Appointment.Status.CONFIRMED, _("Mark as confirmed")),
        _status_action(Appointment.Status.ARRIVED, _("Mark as arrived (gives a queue number)")),
        _status_action(Appointment.Status.COMPLETED, _("Mark as completed (patient seen)")),
        _status_action(Appointment.Status.NO_SHOW, _("Mark as no-show")),
        cancel_with_reason,
    ]
    change_list_template = "admin/scheduling/appointment/change_list.html"
    change_form_template = "admin/scheduling/appointment/change_form.html"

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
            obj.version += 1  # invalidates reminders scheduled for the old time
        super().save_model(request, obj, form, change)

    def get_urls(self):
        from scheduling.admin_views import calendar_view, print_day_view, quick_booking_view, ticket_view

        def view(fn):
            return self.admin_site.admin_view(lambda request, *a, **kw: fn(self, request, *a, **kw))

        custom = [
            path("calendar/", view(calendar_view), name="scheduling_appointment_calendar"),
            path("quick/", view(quick_booking_view), name="scheduling_appointment_quick"),
            path("print-day/", view(print_day_view), name="scheduling_appointment_print_day"),
            path("<int:pk>/ticket/", view(ticket_view), name="scheduling_appointment_ticket"),
        ]
        return custom + super().get_urls()

    def has_delete_permission(self, request, obj=None):
        # Appointments are cancelled, not deleted. Only the admin (superuser) may delete,
        # and the retention purge removes old ones.
        return request.user.is_superuser
