from django.contrib import admin, messages
from django.utils.translation import gettext_lazy as _

from audit.models import AuditEvent
from audit.services import log_event
from messaging.models import DispatcherHeartbeat, OutboundMessage, ReminderRule


@admin.register(ReminderRule)
class ReminderRuleAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "offset_minutes", "channel", "is_active")
    list_editable = ("is_active",)


@admin.register(OutboundMessage)
class OutboundMessageAdmin(admin.ModelAdmin):
    """Read-only view of the outbox. Message texts are not stored, phone numbers are masked."""

    list_display = ("scheduled_for", "appointment", "kind", "language", "status", "attempts", "sent_at", "masked_to", "last_error")
    list_filter = ("status", "kind", "channel", "language")
    date_hierarchy = "scheduled_for"
    search_fields = ("appointment__id", "provider_message_id")
    list_select_related = ("appointment__provider", "appointment__patient")
    exclude = ("to_e164",)
    readonly_fields = [f.name for f in OutboundMessage._meta.fields if f.name != "to_e164"] + ["masked_to"]
    actions = ["retry"]

    @admin.display(description=_("sent to"))
    def masked_to(self, obj):
        return obj.masked_to

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False  # the page is read-only; the retry action has its own permission check

    def has_retry_permission(self, request):
        return request.user.is_superuser

    @admin.action(description=_("Send again (failed / unknown only, check first that it was not received)"),
                  permissions=["retry"])
    def retry(self, request, queryset):
        eligible = queryset.filter(status__in=[OutboundMessage.Status.FAILED, OutboundMessage.Status.UNKNOWN])
        for message in eligible:
            log_event(AuditEvent.Action.UPDATE, message, request=request, changes={"status": {"from": message.status, "to": "pending"}})
        count = eligible.update(status=OutboundMessage.Status.PENDING, next_attempt_at=None, attempts=0, last_error="")
        self.message_user(request, _("%(n)d message(s) queued again.") % {"n": count}, messages.SUCCESS)


@admin.register(DispatcherHeartbeat)
class DispatcherHeartbeatAdmin(admin.ModelAdmin):
    list_display = ("last_run_at", "last_ok_at", "last_sent", "last_failed", "last_error")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
