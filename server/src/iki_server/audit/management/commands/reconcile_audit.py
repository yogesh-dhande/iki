"""``iki-server reconcile_audit COPY``: reconciles a copy of the audit log stream with the
database (ADR 0423).

``COPY`` is the lab's own copy of the ``iki.audit`` stream, as its SIEM or log archive kept
it: one JSON object a line. Each audit event the database has that occurred from the
copy's first event to its last (or from ``--from`` to ``--to``, inclusive) must be in the
copy, with the same SHA-256, and each the copy logged before the database was read must be
in the database. ``--project`` compares only one project's events. It changes nothing, and
exits 1 unless they reconcile.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import connection

from iki_server.audit import reconcile
from iki_server.audit.models import AuditEvent
from iki_server.core.postgresql import cursors
from iki_server.core.snapshots import snapshot

#: How many events are read at a time.
BATCH = 2000


def _time(text: str) -> dt.datetime:
    at = dt.datetime.fromisoformat(text)
    return at if at.tzinfo is not None else at.replace(tzinfo=dt.UTC)


class Command(BaseCommand):
    help = "Reconcile a copy of the audit log stream with the database. It changes nothing."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("copy", type=Path, help="The copy of the stream: JSON lines.")
        parser.add_argument("--project", help="Compare only this project's events, by its ID.")
        parser.add_argument(
            "--from",
            dest="start",
            type=_time,
            help="The first time to compare, ISO 8601: the copy's first event's otherwise.",
        )
        parser.add_argument(
            "--to",
            dest="end",
            type=_time,
            help="The last time to compare, inclusive: the copy's last event's otherwise.",
        )
        parser.add_argument("--json", action="store_true", help="Print the result as JSON.")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        path: Path = options["copy"]
        if not path.is_file():
            raise CommandError(f"{path} isn't a file.")
        found = reconcile.window(reconcile.read_copy(path))
        start = options["start"] or (found[0] if found else None)
        end = options["end"] or (found[1] if found else None)
        if start is None or end is None:
            raise CommandError(f"{path} has no audit events: give --from and --to.")
        project = options["project"] or ""
        if project:
            try:
                project = str(uuid.UUID(project))
            except ValueError:
                raise CommandError(f"{project} isn't a project's ID.") from None
        with snapshot():
            # What committed before then is what this reads.
            with connection.cursor() as cursor:
                cursor.execute("SELECT transaction_timestamp()")
                (cutoff,) = cursor.fetchone()
            events = AuditEvent.objects.filter(occurred_at__gte=start, occurred_at__lte=end)
            if project:
                events = events.filter(project_id=project)
            scope = reconcile.Scope(
                cutoff=cutoff, everything=not project, project=project, start=start, end=end
            )
            with cursors.rows(events.order_by("occurred_at", "id"), BATCH) as rows:
                documents: Iterator[dict[str, Any]] = (reconcile.document(e.pk, e) for e in rows)
                report = reconcile.compare(reconcile.read_copy(path), documents, scope)
        try:
            if options["json"]:
                result = {
                    "from": start.isoformat(),
                    "to": end.isoformat(),
                    "through": cutoff.isoformat(),
                    **({"project": project} if project else {}),
                    **reconcile.as_json(report),
                }
                self.stdout.write(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                self.stdout.write(
                    f"Events that occurred from {start.isoformat()} to {end.isoformat()}"
                    + (f" in project {project}" if project else "")
                    + f", read at {cutoff.isoformat()}:"
                )
                said = io.StringIO()
                reconcile.write(report, said, against="the database")
                self.stdout.write(said.getvalue(), ending="")
            if not report.reconciled:
                raise CommandError(
                    "The copy and the database don't reconcile: "
                    + ", ".join(
                        f"{n} {kind.replace('_', ' ')}" for kind, n in report.counts.items() if n
                    )
                    + "."
                )
        finally:
            report.close()
