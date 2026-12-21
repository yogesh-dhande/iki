from django.db import migrations

from iki_server.plugins.operations import AppendOnly


class Migration(migrations.Migration):
    dependencies = [("iki_entities", "0058_record_lock_transition")]

    operations = [
        AppendOnly("NotebookRunSnapshot"),
        AppendOnly("NotebookStepWork"),
        AppendOnly("RequestLineEvent"),
        AppendOnly("RequestLineResult"),
    ]
