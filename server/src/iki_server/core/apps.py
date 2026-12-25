from django.apps import AppConfig
from django.db.backends.signals import connection_created


class CoreConfig(AppConfig):
    name = "iki_server.core"
    label = "iki_core"
    verbose_name = "Iki core"

    def ready(self) -> None:
        from iki_server.core import converters
        from iki_server.core.postgresql import lookups
        from iki_server.web import standby_conflict

        converters.register()
        lookups.register()
        connection_created.connect(standby_conflict.install, dispatch_uid="iki_standby_conflict")
