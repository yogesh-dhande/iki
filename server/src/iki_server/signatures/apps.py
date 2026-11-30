from django.apps import AppConfig


class SignaturesConfig(AppConfig):
    name = "iki_server.signatures"
    label = "iki_signatures"
    verbose_name = "Iki electronic signatures"

    def ready(self) -> None:
        from iki_server.signatures import checks  # noqa: F401
