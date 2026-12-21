"""Poll the recovery journal without making serving availability depend on it."""

import time
from typing import Any

from django.conf import settings
from django.core.management.base import CommandError
from django.db import close_old_connections

from iki_server.audit.commands import ServiceCommand
from iki_server.core import recovery_authority, standby_sequences


class Command(ServiceCommand):
    service = "poll_recovery_authority"
    help = "Poll the recovery authority and persist a deposed source generation locally."

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's options
        health = settings.IKI_BACKUP_HEALTH
        config = health.get("authority")
        if not config:
            raise CommandError("Configure the recovery authority before starting its poller.")
        config = {"provider": health["provider"], **config}
        if config["provider"] == "aws" and not config.get("region"):
            raise CommandError("Configure the recovery authority bucket's AWS Region.")
        while True:
            started = time.monotonic()
            close_old_connections()
            recovery_authority.poll(config)
            standby_sequences.heartbeat()
            close_old_connections()
            time.sleep(max(0, recovery_authority.POLL_SECONDS - (time.monotonic() - started)))
