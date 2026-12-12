from core.models import ClinicSettings


def clinic(request):
    """Clinic name and phone for every public page."""
    try:
        settings = ClinicSettings.get_solo()
    except Exception:  # database not migrated yet
        return {"clinic_name": "", "clinic_phone": ""}
    return {"clinic_name": settings.clinic_name, "clinic_phone": settings.clinic_phone}
