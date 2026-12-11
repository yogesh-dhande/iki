"""Moves between deployments (ADR 0380): the outgoing move, read-only until it ends, and the
move here, with an import per project; and where each import and imported event is from,
by deployment ID."""

import django.contrib.postgres.fields
import django.db.models.deletion
import django.db.models.functions.datetime
from django.conf import settings
from django.db import migrations, models

import iki_server.core.ids


class Migration(migrations.Migration):
    dependencies = [
        ("iki_audit", "0006_via_calculation"),
        ("iki_bundles", "0011_imported_events"),
        ("iki_files", "0016_scan_decision_history"),
        ("iki_org", "0010_project_calendar"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Move",
            fields=[
                ("id", models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ("source", models.JSONField(default=dict)),
                ("source_deployment", models.CharField(max_length=100)),
                ("trusted_as", models.CharField(max_length=100)),
                ("manifest", models.BinaryField()),
                ("signature", models.BinaryField()),
                ("via", models.CharField(max_length=16)),
                ("people_mapping", models.JSONField(blank=True, default=dict)),
                ("reason", models.TextField(blank=True, default="")),
                (
                    "created_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("abandoned_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={
                "db_table": "iki_move",
                "db_table_comment": "Other deployments' work moving here, one import per project.",
            },
        ),
        migrations.CreateModel(
            name="MoveProject",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("source_project", models.UUIDField()),
                ("name", models.CharField(max_length=100)),
                ("slug", models.CharField(max_length=100)),
                (
                    "depends_on",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.UUIDField(), blank=True, default=list
                    ),
                ),
                ("position", models.PositiveIntegerField()),
                ("group", models.PositiveIntegerField()),
                ("sha256", models.CharField(max_length=64)),
                ("size", models.BigIntegerField()),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("applied", "Applied"),
                            ("failed", "Failed"),
                        ],
                        default="pending",
                        max_length=16,
                    ),
                ),
                ("why", models.TextField(blank=True, default="")),
                ("applied_at", models.DateTimeField(blank=True, null=True)),
            ],
            options={
                "db_table": "iki_move_project",
                "ordering": ("position",),
            },
        ),
        migrations.CreateModel(
            name="OutgoingMove",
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
                ("via", models.CharField(max_length=16)),
                ("reason", models.TextField()),
                ("read_only_reason", models.CharField(max_length=1000)),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("exporting", "Exporting"),
                            ("ready", "Ready"),
                            ("failed", "Failed"),
                            ("ended", "Ended"),
                            ("abandoned", "Abandoned"),
                        ],
                        default="exporting",
                        max_length=16,
                    ),
                ),
                ("error", models.TextField(blank=True, default="")),
                ("skipped", models.JSONField(blank=True, default=list)),
                ("manifest", models.BinaryField(blank=True, null=True)),
                ("signature", models.BinaryField(blank=True, null=True)),
                (
                    "started_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("sealed_at", models.DateTimeField(blank=True, null=True)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("finish_reason", models.TextField(blank=True, default="")),
                ("receipt", models.JSONField(blank=True, default=dict)),
            ],
            options={
                "db_table": "iki_move_outgoing",
                "db_table_comment": "This deployment's work moving to another, one bundle per project.",
            },
        ),
        migrations.CreateModel(
            name="OutgoingMoveProject",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
            ],
            options={
                "db_table": "iki_move_outgoing_project",
            },
        ),
        migrations.AddField(
            model_name="bundleimport",
            name="source_deployment",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="importedevent",
            name="origin_id",
            field=models.CharField(blank=True, default="", max_length=36),
        ),
        migrations.AddIndex(
            model_name="bundleimport",
            index=models.Index(
                fields=["source_deployment", "state"], name="iki_bundle_import_by_source"
            ),
        ),
        migrations.AddField(
            model_name="move",
            name="agent",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="iki_audit.agent",
            ),
        ),
        migrations.AddField(
            model_name="move",
            name="applied_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="move",
            name="requested_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="move",
            name="team",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, related_name="+", to="iki_org.team"
            ),
        ),
        migrations.AddField(
            model_name="moveproject",
            name="bundle_import",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="move_project",
                to="iki_bundles.bundleimport",
            ),
        ),
        migrations.AddField(
            model_name="moveproject",
            name="move",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="projects",
                to="iki_bundles.move",
            ),
        ),
        migrations.AddField(
            model_name="moveproject",
            name="project",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, related_name="+", to="iki_org.project"
            ),
        ),
        migrations.AddField(
            model_name="outgoingmove",
            name="agent",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="iki_audit.agent",
            ),
        ),
        migrations.AddField(
            model_name="outgoingmove",
            name="finished_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="outgoingmove",
            name="started_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="outgoingmoveproject",
            name="export",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="move",
                to="iki_bundles.bundleexport",
            ),
        ),
        migrations.AddField(
            model_name="outgoingmoveproject",
            name="move",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="projects",
                to="iki_bundles.outgoingmove",
            ),
        ),
        migrations.AddField(
            model_name="outgoingmoveproject",
            name="project",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, related_name="+", to="iki_org.project"
            ),
        ),
        migrations.AddConstraint(
            model_name="moveproject",
            constraint=models.UniqueConstraint(
                fields=("move", "source_project"), name="iki_move_project_once"
            ),
        ),
        migrations.AddConstraint(
            model_name="outgoingmove",
            constraint=models.UniqueConstraint(
                models.Value(1),
                condition=models.Q(("state__in", ["exporting", "ready", "failed"])),
                name="iki_move_outgoing_one_open",
            ),
        ),
        migrations.AddConstraint(
            model_name="outgoingmove",
            constraint=models.CheckConstraint(
                condition=models.Q(("reason", ""), _negated=True), name="iki_move_outgoing_reason"
            ),
        ),
        migrations.AddConstraint(
            model_name="outgoingmoveproject",
            constraint=models.UniqueConstraint(
                fields=("move", "project"), name="iki_move_outgoing_project_once"
            ),
        ),
    ]
