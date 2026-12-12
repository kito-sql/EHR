from django.contrib.postgres.operations import BtreeGistExtension
from django.db import migrations


class Migration(migrations.Migration):
    """btree_gist lets one GiST index combine "same doctor" (=) with "time ranges overlap" (&&).
    Needed by the appt_no_overlap_per_provider exclusion constraint."""

    initial = True
    dependencies = []
    operations = [BtreeGistExtension()]
