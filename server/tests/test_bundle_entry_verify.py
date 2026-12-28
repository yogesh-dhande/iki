"""``iki bundle verify`` checks a bundle's registry entries' history offline, as an import
does (ADR 0115, as ADR 0378 amends it): each entry's history must be whole and agree with its
values, and a signature pinning one of its revisions must hold that revision's values.

Imatinib mesylate, CPD-000042, registered with the free base's PubChem CID and corrected by
a registrar to the mesylate salt's, is approved as a kinase assay hit against its corrected
entry. A bundle whose entry history says otherwise, even re-signed by its deployment's own
key, doesn't check out.
"""

import argparse
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import bundle_archives
import pytest
from api_client import Api
from org_world import World
from test_bundle_entry_history import FREE_BASE_CID, HRID, imatinib, signed
from test_bundle_imports import PUBLIC, SOURCE, bundle_of, upload
from test_bundle_imports import world as world  # a fixture

from iki_cli import bundle as cli
from iki_server.entities.models import Entity

pytestmark = pytest.mark.django_db

ENTRIES = "entries.ndjson"


def approved_hit(world: World, tmp_path: Path) -> Path:
    """A bundle of the hit, approved against its entry's revision 2, from Lab A."""

    def approved() -> list[Entity]:
        record = imatinib(world)
        signed(record, world.users["admin"])
        return [record]

    return bundle_of(world, tmp_path, approved, source=SOURCE)


def verify(path: Path) -> tuple[int, str, dict[str, Any] | None]:
    """``iki bundle verify --trust lab-a=KEY [--json]`` on it: its exit code, what it said,
    and its JSON, if it printed one."""
    results = []
    for as_json in (False, True):
        out, err = io.StringIO(), io.StringIO()
        args = argparse.Namespace(bundle=path, trust=[f"{SOURCE}={PUBLIC}"], key=[], json=as_json)
        code = cli.run_verify(args, out, err)
        results.append((code, out.getvalue() + err.getvalue()))
    (code, said), (json_code, printed) = results
    assert code == json_code
    return code, said, json.loads(printed) if printed.startswith("{") else None


def resigned(path: Path, out: Path, change: Callable[[dict[str, Any]], None]) -> Path:
    """The bundle with its entry's line and history changed by ``change``, listed again in
    ``bundle.json`` and signed again by its deployment's key: what only that key's holder
    could make."""
    found = bundle_archives.members(path)
    lines = bundle_archives.records(found, ENTRIES)
    for line in lines:
        change(line)
    bundle_archives.put_records(found, ENTRIES, lines)
    return bundle_archives.signed(found, out)


def at(line: dict[str, Any], revision: int) -> dict[str, Any]:
    (row,) = [
        h for h in line["history"] if h["revision"] == revision and "pubchem_cid" in h["values"]
    ]
    values: dict[str, Any] = row["values"]
    return values


def test_an_intact_entry_history_checks_out(world: World, tmp_path: Path) -> None:
    path = approved_hit(world, tmp_path)
    code, said, body = verify(path)
    assert code == 0, said
    assert said.startswith(f"The bundle checks out, signed by {SOURCE}'s key.")
    assert body is not None and body["valid"]
    [signature] = body["signatures"]
    assert signature["entity"] and "record" not in signature
    [record] = [c for c in signature["checks"] if c["name"] == "entity"]
    assert record["ok"]
    assert record["detail"].endswith(
        "; its entry's values signed are its revision 2's, as its history came with the bundle."
    )


def test_an_altered_entry_history_fails_offline(world: World, tmp_path: Path) -> None:
    path = approved_hit(world, tmp_path)

    # Its correction undone throughout, values and history alike: the hit's approval was
    # signed against the mesylate salt's CID, which the history no longer holds.
    def uncorrected(line: dict[str, Any]) -> None:
        at(line, 2)["pubchem_cid"] = FREE_BASE_CID
        line["values"]["pubchem_cid"] = FREE_BASE_CID

    code, said, body = verify(resigned(path, tmp_path / "uncorrected.tar.gz", uncorrected))
    assert code == 1, said
    assert "FAIL" in said and "`pubchem_cid`" in said
    assert body is not None and not body["valid"]
    [signature] = body["signatures"]
    assert signature["entity"] and "record" not in signature
    [record] = [c for c in signature["checks"] if c["name"] == "entity"]
    assert not record["ok"]
    assert record["detail"] == (
        "The bundle's history of revision 1 isn't what was signed: `pubchem_cid` changed."
    )

    # Its history changed but not its values: it doesn't agree with itself.
    def history_only(line: dict[str, Any]) -> None:
        at(line, 2)["pubchem_cid"] = FREE_BASE_CID

    altered = resigned(path, tmp_path / "history-only.tar.gz", history_only)
    code, said, body = verify(altered)
    assert (code, body) == (1, None)
    assert said == (
        f"iki: {altered} doesn't check out: Registry entry {HRID}'s values aren't those of "
        "its latest revision, 2: `pubchem_cid` differ from its history.\n"
    )

    # Its registrar's correction taken out of its history.
    def unrevised(line: dict[str, Any]) -> None:
        line["revisions"] = [*line["revisions"][:1], {**line["revisions"][1], "number": 3}]

    altered = resigned(path, tmp_path / "unrevised.tar.gz", unrevised)
    code, said, _ = verify(altered)
    assert code == 1
    assert said == (
        f"iki: {altered} doesn't check out: {HRID}'s revisions in entry-history.ndjson aren't "
        "numbered from 1 without a gap: 3 follows 1.\n"
    )
    # An import refuses it alike, before it plans anything.
    made = upload(Api(world.browser("admin")), world.project, altered)
    assert made["state"] == "refused"
    assert made["error"] == (
        f"{HRID}'s revisions in entry-history.ndjson aren't numbered from 1 without a gap: "
        "3 follows 1."
    )
