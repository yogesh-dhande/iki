from django.db import migrations

from iki_server.plugins.operations import AppendOnly


class Migration(migrations.Migration):
    dependencies = [("iki_runs", "0070_versioned_run_specs")]

    operations = [
        AppendOnly("RunOutput"),
        AppendOnly("RunInclusion"),
        AppendOnly("WorkflowInput"),
        AppendOnly("ExternalOrigin"),
        AppendOnly("ApiConsent"),
        AppendOnly("SetupLog"),
    ]
