from django.contrib.admin.utils import unquote

from audit.models import AuditEvent
from audit.services import form_changes, log_event


class AuditedAdminMixin:
    """Logs create / view / change / delete performed through the admin."""

    def change_view(self, request, object_id, form_url="", extra_context=None):
        if request.method == "GET":
            obj = self.get_object(request, unquote(object_id))
            if obj is not None and self.has_view_or_change_permission(request, obj):
                log_event(AuditEvent.Action.VIEW, obj, request=request)
        return super().change_view(request, object_id, form_url, extra_context)

    def save_model(self, request, obj, form, change):
        changes = form_changes(form) if change else {}
        super().save_model(request, obj, form, change)
        if change:
            if changes:
                log_event(AuditEvent.Action.UPDATE, obj, request=request, changes=changes)
        else:
            log_event(AuditEvent.Action.CREATE, obj, request=request)

    def delete_model(self, request, obj):
        log_event(AuditEvent.Action.DELETE, obj, request=request)
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            log_event(AuditEvent.Action.DELETE, obj, request=request)
        super().delete_queryset(request, queryset)
