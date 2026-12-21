"""One attribution boundary for management commands, including call_command."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from iki_server.audit import log as audit
from iki_server.audit.models import Via


class OperatorCommand(BaseCommand):
    """Run a change under the declared person or automation identity."""

    def create_parser(self, prog_name: str, subcommand: str, **kwargs: Any) -> CommandParser:  # noqa: ANN401
        parser = super().create_parser(prog_name, subcommand, **kwargs)
        parser.add_argument("--operator", help="Name the responsible person or automation service.")
        return parser

    def changes_data(self, options: dict[str, Any]) -> bool:
        return True

    def execute(self, *args: Any, **options: Any) -> str | None:  # noqa: ANN401
        operator = (options.pop("operator", None) or "").strip()
        if self.changes_data(options) and not 1 <= len(operator) <= 254:
            raise CommandError(
                "Supply --operator with the responsible person or service (1 to 254 characters)."
            )
        with audit.cli(operator=operator):
            return super().execute(*args, **options)


class ServiceCommand(BaseCommand):
    """A scheduled job or daemon acts as the named Iki service."""

    service: str

    def execute(self, *args: Any, **options: Any) -> str | None:  # noqa: ANN401
        with audit.using(audit.Context(via=Via.SYSTEM, actor_label=self.service)):
            return super().execute(*args, **options)
