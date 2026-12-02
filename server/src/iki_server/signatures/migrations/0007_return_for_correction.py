"""Allow a signature to record a return for correction (ADR 0126)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("iki_signatures", "0006_signing_policy_digest")]

    operations = [
        migrations.RemoveConstraint(model_name="signature", name="iki_signature_meaning"),
        migrations.AddConstraint(
            model_name="signature",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    meaning__in=(
                        "authorship",
                        "review",
                        "approval",
                        "verification",
                        "responsibility",
                        "witness",
                        "correction_return",
                    )
                ),
                name="iki_signature_meaning",
            ),
        ),
    ]
