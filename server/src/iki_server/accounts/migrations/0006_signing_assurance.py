from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("iki_accounts", "0005_placeholders"),
    ]

    operations = [
        migrations.AddField(
            model_name="identityprovider",
            name="signing_assurance",
            field=models.CharField(
                choices=[
                    ("re_sign_in", "Signing in again only"),
                    ("oidc_acr", "Second factor required (OpenID Connect acr)"),
                    ("oidc_amr", "Second factor required (OpenID Connect amr)"),
                    (
                        "entra_acrs",
                        "Second factor required (Microsoft Entra authentication context)",
                    ),
                    ("saml_context", "Second factor required (SAML authentication context)"),
                ],
                default="re_sign_in",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="identityprovider",
            name="signing_contexts",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
