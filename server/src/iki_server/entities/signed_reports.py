"""Portable copies of reports at the revisions that issued them (ADRs 0126 and 0171)."""

from __future__ import annotations

import json
from html import escape
from typing import Any
from uuid import UUID

from iki_server.accounts.models import User
from iki_server.core.postgresql import cursors
from iki_server.entities import access
from iki_server.entities.history import FieldNames
from iki_server.entities.models import Entity, Revision
from iki_server.entities.services import values_at
from iki_server.signatures import services, signing_keys
from iki_server.signatures.models import Signature
from iki_spec.bundles import proof
from iki_spec.model import ReportExport

FORMAT = "iki/signed-report/v1"


class Unissued(ValueError):  # noqa: N818 - this revision has no issuable report
    """An unsigned report or an invalid issuance, with the reason."""


def snapshot(user: User, entity: Entity, number: int, export: ReportExport) -> dict[str, Any]:
    """Read the report, and verify every carried signature of the continuous signed cycle.

    A plugin's migration may have renamed the report or its review field since (ADR 0148):
    a revision keeps the name its review field had when it was written, and a signature
    the names its record's fields had when it was signed, so both are read through what
    was done since, as verifying a signature reads them."""
    values = values_at(entity, number)
    names = FieldNames.for_type(entity.type)
    steps = Revision.objects.filter(
        names.transitioning(export.review), entity=entity, number__lte=number
    ).order_by("-number")
    with cursors.rows(steps) as revisions:
        issuance = next(revisions, None)
        if (
            issuance is None
            or values.get(export.review) not in export.issued
            or issuance.state_to != values[export.review]
            or not issuance.signatures
            or values.get(export.report) is None
        ):
            raise Unissued("This revision has no signed, issued report.")

        # An unsigned step or a verified reversal starts a new review cycle.
        # Render the report at the issuance revision even if another field changed later.
        carried = [issuance]
        for earlier in revisions:
            if not earlier.signatures or earlier.state_to != carried[-1].state_from:
                break
            carried.append(earlier)
    signatures = Signature.objects.in_bulk([pk for step in carried for pk in step.signatures])
    trusted = signing_keys.trusted()
    report = values[export.report]
    cycle = []
    references: set[UUID] = set()
    for step in carried:
        evidence = [
            _check(signatures, pk, index, entity, step, report, export, trusted, names)
            for index, pk in enumerate(step.signatures)
        ]
        approvals = [item for item in evidence if item is not None]
        if len(approvals) != len(evidence):
            if approvals or step == issuance:
                raise Unissued("A reversal cannot attest to issuance of this report.")
            break
        try:
            for pk in step.signatures:
                references.update(services.signed_references(signatures[pk]))
        except proof.Unexplained as error:
            raise Unissued("The report needs verified reference history.") from error
        cycle.append(approvals)
    if not access.all_references_readable(user, references):
        raise Unissued("The signed report refers to a record you can't read.")
    proofs = [item for approvals in reversed(cycle) for item in approvals]
    return {
        "format": FORMAT,
        "record": {
            "id": str(entity.pk),
            "hrid": entity.hrid,
            "type": entity.type,
            "issued_revision": issuance.number,
        },
        "report_field": export.report,
        "report": report,
        "signatures": proofs,
        "signing_keys": signing_keys.bindings(
            key
            for item in proofs
            for key in (item["key"], *([item["since"]["key"]] if item["since"] else []))
        ),
    }


def _check(
    found: dict[UUID, Signature],
    pk: UUID,
    index: int,
    entity: Entity,
    step: Revision,
    report: Any,  # noqa: ANN401 - arbitrary JSON report
    export: ReportExport,
    trusted: dict[str, str],
    names: FieldNames,
) -> dict[str, Any] | None:
    signature = found.get(pk)
    if signature is None:
        raise Unissued("A signature in this report's issuance could not be verified.")
    try:
        changes = services.since(signature, entity)
    except proof.Unexplained as error:
        raise Unissued("The report needs verified history of what was done to it.") from error
    if (
        signature.entity_id != step.entity_id
        or signature.revision + 1 != step.number
        or signature.index != index
        # The field it signed, and the one the revision set, as the type names them now.
        or proof.named_now(signature.field, changes)
        != names.current(step.state_field, step.history_seen)
        or signature.state != step.state_to
        or not all(check.ok for check in services.verify(signature, trusted))
    ):
        raise Unissued("A signature in this report's issuance could not be verified.")
    document = json.loads(signature.document)
    if document["signature"]["of"] != len(step.signatures):
        raise Unissued("This transition does not carry all its signatures.")
    if document["change"].get("reversal"):
        return None
    try:
        # What was signed, named and in the units as the record's fields are now.
        content = proof.migrated(json.loads(signature.content), changes)
    except proof.Unexplained as error:
        raise Unissued("The report needs verified history of what was done to it.") from error
    if proof.canonical(content["values"].get(export.report)) != proof.canonical(report):
        raise Unissued("The report differs from the one signed in its issuance.")
    of = {"id": signature.pk, "record": signature.entity_id, "revision": signature.revision}
    return {
        "manifestation": services.manifestation(document),
        "carried_by": step.number,
        "key": signature.key,
        "signature": proof.b64(bytes(signature.signature)),
        "document": signature.document,
        "content": signature.content,
        # The report field as this signature signed it, and what was done to the record's
        # history since, vouched for as a bundle's signatures.ndjson carries it (ADR 0148).
        "report_field": _as_signed(export.report, changes),
        "since": services.read_through(of, changes, at=services.last_changed(signature, entity))
        or None,
    }


def _as_signed(name: str, changes: list[dict[str, Any]]) -> str:
    """Field ``name`` as it was named before ``changes`` renamed it."""
    for change in reversed(changes):
        if change.get("kind") == "rename" and change["to"] == name:
            name = change["from"]
    return name


def json_file(snapshot: dict[str, Any]) -> bytes:
    """The deterministic machine-readable output, including the exact signature proofs."""
    return (json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def html_file(snapshot: dict[str, Any]) -> bytes:
    """A scriptless, printable copy, with electronic signature manifestations and proof."""
    record = snapshot["record"]
    report = snapshot["report"]
    title = report.get("title") if isinstance(report, dict) else None
    header = escape(title if isinstance(title, str) and title else "Signed report")
    reference = escape(f"{record['hrid']} · Issuance revision {record['issued_revision']}")
    manifestations = "".join(
        f"<li>{escape(s['manifestation'])}</li>" for s in snapshot["signatures"]
    )
    proofs = escape(json_file(snapshot).decode())
    body = _html_value(report)
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{header}</title>
<style>
body {{ font: 15px/1.5 system-ui, sans-serif; max-width: 65ch; margin: 2rem auto;
  padding: 0 1rem; overflow-wrap: anywhere; color-scheme: light dark; }}
dt {{ font-weight: 600; }}
dd {{ margin-inline-start: 1rem; margin-block-end: .35rem; }}
ol {{ padding-inline-start: 1.5rem; }}
ol > li {{ margin-block-end: .5rem; }}
pre {{ white-space: pre-wrap; }}
@media print {{ body {{ max-width: none; margin: 0; padding: 0; color: #000; }} }}
</style>
<main>
<h1>{header}</h1>
<p>{reference}</p>
{body}
<h2>Electronic signatures</h2>
<ol>{manifestations}</ol>
<details><summary>Verification data</summary><pre>{proofs}</pre></details>
</main>
</html>
""".encode()


def _html_value(value: Any) -> str:  # noqa: ANN401 - arbitrary JSON report
    if isinstance(value, dict):
        return (
            "<dl>"
            + "".join(
                f"<dt>{escape(key.replace('_', ' ').capitalize())}</dt><dd>{_html_value(item)}</dd>"
                for key, item in sorted(value.items())
            )
            + "</dl>"
        )
    if isinstance(value, list):
        return "<ol>" + "".join(f"<li>{_html_value(item)}</li>" for item in value) + "</ol>"
    if value is None:
        return "—"
    return escape(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
