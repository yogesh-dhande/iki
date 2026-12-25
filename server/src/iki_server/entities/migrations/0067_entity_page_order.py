from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_entities", "0066_checkpoint_supplied_reason"),
    ]

    operations = [
        migrations.RemoveIndex(
            model_name="entity",
            name="iki_entity_updated",
        ),
        migrations.RemoveIndex(
            model_name="entity",
            name="iki_entity_hrid_sorted",
        ),
        migrations.RemoveIndex(
            model_name="entity",
            name="iki_entity_changed",
        ),
        migrations.RemoveIndex(
            model_name="entity",
            name="iki_entity_hrid_id",
        ),
        migrations.AddIndex(
            model_name="entity",
            index=models.Index(
                models.F("type"),
                models.F("updated_at"),
                models.Func(
                    models.F("id"), function="uuid_send", output_field=models.BinaryField()
                ),
                name="iki_entity_updated",
            ),
        ),
        migrations.AddIndex(
            model_name="entity",
            index=models.Index(
                models.F("updated_at"),
                models.Func(
                    models.F("id"), function="uuid_send", output_field=models.BinaryField()
                ),
                name="iki_entity_changed",
            ),
        ),
        migrations.AddIndex(
            model_name="entity",
            index=models.Index(
                models.F("type"),
                models.F("hrid"),
                models.Func(
                    models.F("id"), function="uuid_send", output_field=models.BinaryField()
                ),
                include=("id",),
                name="iki_entity_hrid_sorted",
            ),
        ),
        migrations.AddIndex(
            model_name="entity",
            index=models.Index(
                models.F("hrid"),
                models.Func(
                    models.F("id"), function="uuid_send", output_field=models.BinaryField()
                ),
                include=("id",),
                name="iki_entity_hrid_id",
            ),
        ),
    ]
