"""Operate a database cutover with JSON-only stdout."""

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.db import DatabaseError

from iki_server.core import database_cutover, recovery, recovery_mode
from iki_server.core.cutover_data import CutoverError


class Command(BaseCommand):
    help = "Seal, verify or confirm a fenced database move, or check the retained source."
    requires_system_checks = ()

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--timeout", type=int, default=600, help="Snapshot limit in seconds.")
        commands = parser.add_subparsers(dest="operation", required=True)
        seal = commands.add_parser("seal")
        seal.add_argument("--recovery-evidence", required=True)
        seal.add_argument("--operator", required=True)
        seal.add_argument("--seal-output", type=Path, required=True)
        verify = commands.add_parser("verify")
        verify.add_argument("--seal", type=Path, required=True)
        verify.add_argument("--copy-reference", required=True)
        verify.add_argument("--replayed-through", required=True)
        confirm = commands.add_parser("confirm")
        confirm.add_argument("--seal", type=Path, required=True)
        confirm.add_argument("--approval", type=Path, required=True)
        rollback = commands.add_parser("rollback")
        rollback.add_argument("--seal", type=Path, required=True)
        rollback.add_argument("--destination-stayed-fenced", action="store_true", required=True)

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        operation = options["operation"]
        report = database_cutover.Report(operation=operation)
        try:
            timeout = options["timeout"]
            if not 1 <= timeout <= 3600:
                raise CutoverError(
                    "invalid_timeout", "Choose a timeout between 1 and 3600 seconds."
                )
            if operation == "seal":
                self._seal(report, options, timeout)
            else:
                source = database_cutover.read_seal(options["seal"])
                if operation == "verify":
                    report.copy_position = database_cutover.CopyPosition(
                        reference=options["copy_reference"],
                        reached_source_lsn=options["replayed_through"],
                    )
                if operation == "confirm":
                    database_cutover.confirm(report, source, options["approval"], timeout)
                else:
                    database_cutover.check(report, source, timeout, isolated=True)
        except CutoverError as error:
            report.fail(error)
        except recovery.RecoveryError as error:
            report.fail(CutoverError("recovery_evidence", str(error)))
        except DatabaseError as error:
            state = getattr(error.__cause__, "sqlstate", None)
            if state in {"57014", "25P04", "55P03"}:
                report.fail(CutoverError("database_timeout", "The database check timed out."))
            else:
                report.fail(CutoverError("database_unavailable", "A database check could not run."))
        except ValueError:
            report.fail(
                CutoverError("invalid_evidence", "The cutover inputs are incomplete or invalid.")
            )
        except OSError:
            report.fail(
                CutoverError("artifact_unavailable", "The evidence file could not be written.")
            )
        self.stdout.write(report.model_dump_json())
        if report.verdict == "failed":
            raise SystemExit(1)

    def _seal(self, report: database_cutover.Report, options: dict[str, Any], timeout: int) -> None:
        point = recovery.read_evidence(options["recovery_evidence"])
        operator = recovery_mode.attribution(options["operator"], "Seal database")["operator"]
        # Reserve the output before committing. An interrupted seal can be repeated with a
        # fresh output path and the next copy must include its new marker.
        with options["seal_output"].open("x", encoding="utf-8") as stream:
            seal = database_cutover.seal(report, point, operator, timeout)
            stream.write(seal.model_dump_json() + "\n")
        report.verdict = "passed"
