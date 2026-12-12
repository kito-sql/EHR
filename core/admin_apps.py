from django.contrib.admin.apps import AdminConfig


class ClinicAdminConfig(AdminConfig):
    """Swaps Django's default admin site for core.admin_site.ClinicAdminSite."""

    default_site = "core.admin_site.ClinicAdminSite"
