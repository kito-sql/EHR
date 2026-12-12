from django.contrib import admin

from audit.models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    """Read-only for everyone, including superusers: the trail is append-only."""

    list_display = ("at", "actor_label", "actor_kind", "action", "object_type", "object_id", "object_repr")
    list_filter = ("action", "actor_kind", "object_type")
    search_fields = ("actor_label", "object_id")
    date_hierarchy = "at"
    readonly_fields = [f.name for f in AuditEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
