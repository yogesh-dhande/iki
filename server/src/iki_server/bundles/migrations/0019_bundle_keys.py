"""The bundle signing keys this deployment signed with, and when (ADR 0425). A row is kept
for as long as the deployment is: a trigger refuses to delete one, for every role, the
table's owner included, and an update only retires a key, once."""

import django.db.models.functions.datetime
from django.db import migrations, models

import iki_server.core.ids

KEPT = """
CREATE TRIGGER iki_key_kept BEFORE UPDATE OR DELETE ON iki_bundle_key
    FOR EACH ROW EXECUTE FUNCTION iki_key_kept();
CREATE TRIGGER iki_history_no_truncate BEFORE TRUNCATE ON iki_bundle_key
    FOR EACH STATEMENT EXECUTE FUNCTION iki_refuse_history_change();
"""
NOT_KEPT = """
DROP TRIGGER iki_history_no_truncate ON iki_bundle_key;
DROP TRIGGER iki_key_kept ON iki_bundle_key;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("iki_bundles", "0018_whole_deployment_labels"),
        ("iki_signatures", "0010_keys_kept"),
    ]

    operations = [
        migrations.CreateModel(
            name="BundleKey",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=iki_server.core.ids.uuid7,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("public", models.CharField(max_length=64)),
                (
                    "first_signed_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("retired_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={
                "db_table": "iki_bundle_key",
                "db_table_comment": "The bundle signing keys this deployment signed with, and when.",
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("retired_at__isnull", True)),
                        fields=("retired_at",),
                        name="iki_bundle_key_one_current",
                        nulls_distinct=False,
                    )
                ],
            },
        ),
        migrations.RunSQL(KEPT, NOT_KEPT, hints={"iki_migration_kind": "schema"}),
    ]
