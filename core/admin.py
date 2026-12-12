from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from core.models import ClinicSettings, User


@admin.register(User)
class StaffUserAdmin(UserAdmin):
    list_display = ("username", "first_name", "last_name", "is_active", "is_superuser", "last_login")
    list_filter = ("is_active", "is_superuser", "groups")


@admin.register(ClinicSettings)
class ClinicSettingsAdmin(admin.ModelAdmin):
    fieldsets = (
        (None, {"fields": ("clinic_name", "clinic_phone", "default_language")}),
        ("Booking", {"fields": ("slot_step_minutes", "booking_horizon_days", "minimum_notice_minutes", "require_sms_consent_checkbox")}),
        ("SMS reminders", {"fields": ("send_window_start", "send_window_end", "sms_include_doctor_name")}),
        ("Data retention", {"fields": ("retention_months",)}),
    )

    def has_add_permission(self, request):
        return not ClinicSettings.objects.exists() and super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        return False
