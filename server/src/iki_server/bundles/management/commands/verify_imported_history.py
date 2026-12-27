"""``iki-server verify_imported_history IMPORT``: checks the source's audit events an import
brought against the bundle's signature (ADR 0378).

An applied import keeps each line of the bundle's ``audit.ndjson`` as it was signed, and
``bundle.json`` and its signature. This rehashes the lines, in order, and compares them with
the SHA-256 and size ``bundle.json`` lists for the member; checks that each row's fields are
what its line says; and checks the signature of ``bundle.json`` with the source key it names.
It says whether that key is still one this deployment trusts, under the name the import
trusted it as. It changes nothing, and exits 1 if anything doesn't match.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import uuid
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser

from iki_server.bundles import keys
from iki_server.bundles.members import audit
from iki_server.bundles.models import BundleImport, ImportedEvent, ImportState
from iki_server.core.postgresql import cursors


class Command(BaseCommand):
    help = (
        "Check the source's audit events an import brought against the bundle's signature. "
        "It changes nothing."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("import_id", type=uuid.UUID)

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ANN401 - Django's signature
        made = BundleImport.objects.filter(pk=options["import_id"]).first()
        if made is None:
            raise CommandError(f"There's no import {options['import_id']}.")
        if made.state != ImportState.APPLIED:
            raise CommandError(
                f"Import {made.pk} is {made.get_state_display().lower()}: only an applied "
                "import brought history."
            )
        if not made.manifest or not made.signature:
            raise CommandError(
                f"Import {made.pk} didn't keep its bundle.json and signature, so its history "
                "can't be checked."
            )
        manifest_bytes = bytes(made.manifest)
        manifest = json.loads(manifest_bytes)
        source = manifest["source"]
        key = source["key"]
        wrong: list[str] = []
        if not keys.verify(key, bytes(made.signature), manifest_bytes):
            wrong.append("The kept bundle.json doesn't match its signature: it was changed.")
        if str(made.bundle_id) != manifest["id"]:
            wrong.append("The kept bundle.json is of another bundle than the import's.")
        listed = next((m for m in manifest["members"] if m["path"] == audit.PATH), None)
        sha, size, count, mismatched = _rehash(made)
        if listed is None:
            if count:
                wrong.append(f"bundle.json lists no {audit.PATH}, but {count} events are kept.")
        elif (sha, size) != (listed["sha256"], listed["size"]):
            wrong.append(
                f"The {count} kept lines of {audit.PATH} come to SHA-256 {sha} and {size:,} "
                f"bytes; bundle.json says {listed['sha256']} and {listed['size']:,}: a line was "
                "changed, added or removed."
            )
        wrong.extend(f"Line {n}'s fields aren't what the line says." for n in mismatched[:5])
        if len(mismatched) > 5:
            wrong.append(f"And {len(mismatched) - 5} more lines like it.")
        trusted = key in settings.IKI_BUNDLE_TRUSTED_KEYS.get(made.trusted_as, ())
        self.stdout.write(
            f"Import {made.pk} into {made.project.name}: bundle {manifest['id']} from "
            f"{source['deployment']}, exported {manifest['created_at']}.\n"
            f"  {count} source audit events kept.\n"
            f"  Signed by {key}, which this deployment "
            + (
                f"still trusts as {made.trusted_as}."
                if trusted
                else f"no longer trusts as {made.trusted_as}."
            )
        )
        if wrong:
            raise CommandError(" ".join(wrong))
        self.stdout.write(
            f"  They match bundle.json, and bundle.json matches its signature by {key}."
        )


def _rehash(made: BundleImport) -> tuple[str, int, int, list[int]]:
    """The SHA-256 and size of the kept lines, in order, how many there are, and the numbers
    of those whose stored fields aren't what they say, or are out of their place."""
    sha = hashlib.sha256()
    size = count = 0
    mismatched = []
    rows = ImportedEvent.objects.filter(bundle_import=made).order_by("number")
    with cursors.rows(rows, audit.BATCH) as scan:
        for row in scan:
            count += 1
            text = bytes(row.line)
            sha.update(text)
            size += len(text)
            if row.number != count or not _says(row, text):
                mismatched.append(row.number)
    return sha.hexdigest(), size, count, mismatched


def _says(row: ImportedEvent, text: bytes) -> bool:
    try:
        line = json.loads(text)
        target = line["target"]
        return (
            str(row.event_id),
            row.occurred_at,
            row.action,
            row.via,
            row.target_type,
            row.target_id,
            row.target_label,
            row.data,
            row.request_id,
            row.origin,
            row.origin_id,
            row.actor_label,
            row.actor_name,
            row.project_name,
        ) == (
            line["id"],
            dt.datetime.fromisoformat(line["occurred_at"]),
            line["action"],
            line["via"],
            target["type"],
            target["id"],
            target["label"],
            line["data"],
            line["request_id"],
            line.get("deployment", ""),
            line.get("deployment_id", ""),
            line["actor_label"],
            line.get("actor_name", ""),
            line.get("project_name", ""),
        )
    except (ValueError, KeyError, TypeError):
        return False
