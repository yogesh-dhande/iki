from django.apps import AppConfig


class OAuthConfig(AppConfig):
    name = "iki_server.oauth"
    label = "iki_oauth"
    verbose_name = "OAuth"

    def ready(self) -> None:
        from django.db.models.signals import post_save
        from oauth2_provider.models import get_refresh_token_model

        from iki_server.oauth import families

        post_save.connect(
            families.record, sender=get_refresh_token_model(), dispatch_uid="iki-token-family"
        )
