from django.apps import AppConfig


class BundlesConfig(AppConfig):
    name = "iki_server.bundles"
    label = "iki_bundles"
    verbose_name = "Iki bundles"

    def ready(self) -> None:
        from iki_server.bundles import members
        from iki_spec.bundles import reading

        reading.optional_line = members.line_of
