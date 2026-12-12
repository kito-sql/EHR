from django.db import migrations


def create_default_rules(apps, schema_editor):
    ReminderRule = apps.get_model("messaging", "ReminderRule")
    if ReminderRule.objects.exists():
        return
    ReminderRule.objects.create(name="24 h before", kind="reminder", offset_minutes=24 * 60, is_active=True)
    ReminderRule.objects.create(name="2 h before", kind="reminder", offset_minutes=2 * 60, is_active=True)
    # Off by default: costs one SMS per booking. Turn on in the admin if the clinic wants it.
    ReminderRule.objects.create(name="Booking confirmation", kind="confirmation", offset_minutes=0, is_active=False)


class Migration(migrations.Migration):
    dependencies = [("messaging", "0001_initial")]
    operations = [migrations.RunPython(create_default_rules, migrations.RunPython.noop)]
