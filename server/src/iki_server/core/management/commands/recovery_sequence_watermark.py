"""Record or restore sequence allocation evidence."""

from argparse import ArgumentParser

from django.core.management.base import CommandError
from django.db import connection

from iki_server.audit.commands import OperatorCommand
from iki_server.core import fence, standby_drain, standby_sequences
from iki_server.core.standby_operations import recorded


class Command(OperatorCommand):
    help = "Publish the final source watermark or restore the watermark after detaching."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("action", choices=("publish", "restore"))

    @recorded
    def handle(self, *, action: str, **_: object) -> None:
        try:
            with fence.background(standby_drain.LOCK, exclusive=True):
                if action == "publish":
                    standby_sequences.publish_watermark()
                else:
                    with connection.cursor() as cursor:
                        cursor.execute(
                            "SELECT EXISTS (SELECT FROM pg_subscription WHERE subdbid = "
                            "(SELECT oid FROM pg_database WHERE datname = current_database()))"
                        )
                        if cursor.fetchone()[0]:
                            raise CommandError(
                                "Detach the subscription before restoring sequences."
                            )
                    standby_sequences.restore_watermark()
        except ValueError as error:
            raise CommandError(str(error)) from error
