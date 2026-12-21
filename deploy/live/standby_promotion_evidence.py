"""Save the live promotion comparison's inputs on both sides of the cutoff."""

import json
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch
from uuid import UUID

from django.core.management import call_command
from django.db import DEFAULT_DB_ALIAS

from iki_server.core import cutover_data, standby_drain, standby_verify


def owner_drain(action: Literal["begin", "abort", "end"], *, operator: str, reason: str) -> None:
    """Drive and check the same committed owner lifecycle on either provider."""
    call_command("standby_drain", action, operator=operator, reason=reason)
    if (standby_drain.current() is not None) != (action == "begin"):
        raise RuntimeError("The database write guard did not reach the requested state.")


def compare_drained(
    marker: UUID, standby: str, publication: str, *, path: Path
) -> standby_verify.Verification:
    """Record row evidence inside the caller's pinned snapshots."""
    source, source_cast = standby_verify._relations(DEFAULT_DB_ALIAS, publication)
    target, _ = standby_verify._relations(standby, None)
    missing = sorted(source.keys() - target.keys())
    read_table = cutover_data.table_evidence

    with path.open("x") as log:

        def record(row: dict[str, Any]) -> None:
            log.write(json.dumps(row, sort_keys=True) + "\n")
            log.flush()

        record(
            {
                "source_tables": sorted(source),
                "standby_tables": sorted(source.keys() & target),
                "missing_on_standby": missing,
            }
        )

        def collect(
            name: str, oid: int, *, binary_text_cast: bool, using: str = DEFAULT_DB_ALIAS
        ) -> cutover_data.TableEvidence:
            evidence = read_table(name, oid, binary_text_cast=binary_text_cast, using=using)
            side = "source" if using == DEFAULT_DB_ALIAS else "standby"
            record({"table": name, "side": side, **evidence.model_dump()})
            return evidence

        # The production comparison detects a missing relation without scanning it.
        for name in missing:
            collect(name, source[name], binary_text_cast=source_cast)
            record(
                {"table": name, "side": "standby", "missing": True, "rows": None, "sha256": None}
            )
        with patch.object(cutover_data, "table_evidence", new=collect):
            return standby_verify.compare(marker, standby, publication)
