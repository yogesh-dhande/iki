"""Canonical inspection evidence. The PDFs and the archive read the same projection."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from django.conf import settings
from django.db.models import Prefetch

from iki_server.accounts.models import User
from iki_server.audit import records as record_audit
from iki_server.audit.models import Agent, AuditEvent
from iki_server.bundles import export, inspection_batches, inspection_reasons
from iki_server.bundles import signing as bundle_signing
from iki_server.bundles.inspection import Pin, signed_pins
from iki_server.bundles.models import BundleExport, ImportedEvent
from iki_server.entities import access, comments, notebook_references
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import ids_in, shape
from iki_server.files import storage
from iki_server.files.models import Blob, File
from iki_server.files.scan_state import statuses_for_blobs
from iki_server.signatures import services as signatures
from iki_server.signatures import signing_keys
from iki_server.signatures.models import Signature, Withdrawal
from iki_spec import releases
from iki_spec.bundles import keys, proof, reading

MAX_EVIDENCE_BYTES = 512 * 1024**2


@dataclass
class Record:
    """One entity's history, exact copies of selected revisions and original proofs."""

    entity: Entity
    history: dict[str, Any]
    copies: list[dict[str, Any]]
    signatures: list[dict[str, Any]]
    references: set[UUID]
    files: set[UUID]
    people: set[UUID]
    evidence_count: int
    #: What its notebook copies mention, show as record blocks or name in working tables.
    mentions: set[UUID] = field(default_factory=set)


@dataclass
class Evidence:
    at: datetime
    withheld: int
    records: list[Record] = field(default_factory=list)
    references: set[UUID] = field(default_factory=set)
    files: dict[UUID, File] = field(default_factory=dict)
    people: dict[str, dict[str, Any]] = field(default_factory=dict)
    agents: dict[str, dict[str, Any]] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    included_blobs: set[UUID] = field(default_factory=set)
    notes: dict[str, int] = field(default_factory=dict)
    #: Files and runs its notebook copies mention, named in them: download checks them too.
    mentioned_files: set[UUID] = field(default_factory=set)
    mentioned_runs: set[UUID] = field(default_factory=set)
    #: The deployment and public key that signed a pack, to verify it with offline.
    verify_with: dict[str, str] | None = None

    #: Reading the edit ledger also requires access to the owning project.
    edit_projects: set[str] = field(default_factory=set)

    def audit_projects(self) -> set[str]:
        return self.edit_projects | {
            event["project"]
            for record in self.records
            for copy in record.copies
            for event in copy["audit"]
            if event["project"]
        }

    def summary(self) -> dict[str, Any]:
        return {
            "entities": len(self.records),
            "copies": sum(len(record.copies) for record in self.records),
            "withheld": self.withheld,
            "omissions": self.notes,
        }

    def write(self, made: BundleExport, out: Path, media_type: str) -> None:
        from iki_server.bundles import inspection_pdf

        work = out.parent
        images = inspection_pdf.Images(self)
        images.prepare(work)
        if media_type == "application/pdf":
            record = self.records[0] if self.records else None
            inspection_pdf.write(self, record, record.copies[0] if record else None, images, out)
            return

        if not settings.IKI_BUNDLE_SIGNING_KEY:
            raise export.ExportError(
                "This deployment has no bundle signing key for inspection packs."
            )
        signing, created_at = bundle_signing.key()
        self.verify_with = {
            "deployment": settings.IKI_ENVIRONMENT,
            "key": keys.public_text(signing),
        }
        paths: dict[str, Path] = {}
        pdfs: dict[str, Path] = {}
        members: list[dict[str, Any]] = []
        copies = []
        for record in self.records:
            for copy in record.copies:
                suffix = f"{copy['revision']}-{copy['entry_revision'] or 0}"
                name = f"copies/{record.history['id']}-{suffix}.pdf"
                path = work / Path(name).name
                inspection_pdf.write(self, record, copy, images, path)
                pdfs[name] = path
                copies.append({**copy, "path": name})
        signature_lines = [s for record in self.records for s in record.signatures]
        types = {record.entity.type for record in self.records}
        for name, rows in {
            # What its values mean (ADR 0415), first, as in every bundle.
            "types.ndjson": export.type_lines(types),
            "entities.ndjson": (record.history for record in self.records),
            "signatures.ndjson": iter(signature_lines),
            "people.ndjson": iter(self.people.values()),
            "agents.ndjson": iter(self.agents.values()),
            "files.ndjson": (export._file(f) for f in self.files.values()),
            "inspection.ndjson": iter(copies),
        }.items():
            written = (
                export._write_records(work, name, rows)
                if name in reading.HISTORY
                else [export._write_lines(work / name, name, rows)]
            )
            for m in written:
                paths[m["path"]] = work / m["path"]
                members.append(m)
        blobs = self.blobs()
        sizes = {
            **{m["path"]: m["size"] for m in members},
            **{name: path.stat().st_size for name, path in pdfs.items()},
            **{export._blob_path(b.sha256): b.size for b in blobs},
        }
        self._check_size(copies, sizes)
        project = made.project
        # The signed bundle manifest names this count in its own schema.
        inspection = self.summary()
        inspection["records"] = inspection.pop("entities")
        manifest = {
            "apiVersion": "iki/v1",
            "kind": "Bundle",
            "format": reading.FORMAT,
            "id": str(made.pk),
            "created_at": created_at.isoformat(),
            "source": {
                "deployment": settings.IKI_ENVIRONMENT,
                "url": settings.IKI_PUBLIC_URL,
                "iki": releases.iki(),
                "key": keys.public_text(signing),
            },
            "exported_by": export._person(made.requested_by),
            "reason": made.reason,
            "project": {
                "id": str(project.pk),
                "team": project.team.name,
                "name": project.name,
                "slug": project.slug,
            },
            "selection": made.selection,
            "plugins": export._plugins(
                export._Found(entities=export._Records(record.entity for record in self.records))
            ),
            "signing_keys": signing_keys.bindings(
                k for line in signature_lines for k in export._keys_of(line)
            ),
            "counts": {
                "entities": len(self.records),
                "entries": 0,
                "revisions": sum(len(record.history["revisions"]) for record in self.records),
                "files": len(self.files),
                "outside": self.withheld,
                "runs": 0,
                "signatures": len(signature_lines),
                "types": len(types),
            },
            "inspection": inspection,
            "members": members,
        }
        export._archive(out, work, paths, manifest, signing, blobs=blobs, copies=pdfs)

    def _check_size(self, copies: list[dict[str, Any]], sizes: dict[str, int]) -> None:
        size = sum(sizes.values())
        limit = min(MAX_EVIDENCE_BYTES, settings.IKI_BUNDLE_MAX_BYTES)
        if size > limit:
            detail = ""
            if len(self.records) == 1:
                detail = f" for {self.records[0].entity.hrid}"
            elif self.records:
                largest = self._largest_record(copies, sizes)
                detail = f" including {largest.entity.hrid} (the largest record with its evidence)"
            raise export.ExportError(
                f"The inspection pack{detail} would be {size:,} bytes of evidence. "
                f"The limit is {limit:,} bytes."
            )

    def _largest_record(self, copies: list[dict[str, Any]], sizes: dict[str, int]) -> Record:
        """Only on refusal, attribute the copies, histories, proofs and files to their
        records. Each record needs its shared files too, once per distinct blob."""
        totals = {r.entity.pk: 0 for r in self.records}
        for copy in copies:
            totals[UUID(copy["record"])] += sizes[copy["path"]] + len(export._line(copy))
        for record in self.records:
            files = [self.files[pk] for pk in record.files]
            blobs = {f.blob for f in files if f.blob_id in self.included_blobs}
            totals[record.entity.pk] += (
                len(export._line(record.history))
                + sum(len(export._line(s)) for s in record.signatures)
                + sum(len(export._line(export._file(f))) for f in files)
                + sum(b.size for b in blobs)
            )
        return max(self.records, key=lambda r: totals[r.entity.pk])

    def blobs(self) -> list[Blob]:
        return sorted(
            {
                f.blob
                for f in self.files.values()
                if not f.blob.registered_external and f.blob_id in self.included_blobs
            },
            key=lambda blob: blob.sha256,
        )


def collect(
    user: User,
    pins: Sequence[Pin],
    at: datetime,
    withheld: int,
    *,
    made: BundleExport,
    locked_records: set[str],
    comment_ids: Sequence[str] | None,
    comments_limited: bool,
    amendments: dict[str, dict[str, Any]] | None = None,
) -> Evidence:
    evidence = Evidence(at, withheld)
    if comment_ids is None:
        evidence.notes["comment_threads_unavailable"] = 1
    if comments_limited:
        evidence.notes["comment_events_limit"] = 1
    discussion: dict[str, list[dict[str, Any]]] = {}
    if comment_ids:
        records = {pin.entity for pin in pins}
        events = comments.audit_events(user, records).filter(pk__in=comment_ids)
        # And those an import brought, from where the record was discussed before it moved
        # here (ADR 0378), each with the deployment it happened at.
        brought = comments.imported_events(user, records).filter(event_id__in=comment_ids)
        found = [
            (event.occurred_at, event.target_id, {**comments.event_out(event), **_identity(event)})
            for event in comments.audit_details(events)
        ] + [
            (
                event.occurred_at,
                event.target_id,
                {**comments.imported_out(event), **_identity(event)},
            )
            for event in comments.imported_details(brought)
        ]
        if len(found) != len(comment_ids):
            evidence.notes["evidence_unavailable"] = 1
        for _, target, out in sorted(found, key=lambda event: (event[0], event[2]["id"])):
            discussion.setdefault(target, []).append(out)
    by_record: dict[UUID, list[Pin]] = {}
    for pin in pins:
        by_record.setdefault(UUID(pin.entity), []).append(pin)
    readable = access.visible(user).in_bulk(by_record)
    people: set[UUID] = set()
    omitted: set[UUID] = set()
    heads = made.inspection_plan().get("notebook_edits", {})
    owners = {
        entity.owner_project_id
        for entity in readable.values()
        if entity.owner_project_id is not None and str(entity.pk) in heads
    }
    permitted = set(
        access.readable_projects(user).filter(pk__in=owners).values_list("pk", flat=True)
    )
    budget = inspection_reasons.Budget()
    agents: set[str] = set()
    for pk, revisions in by_record.items():
        names: inspection_reasons.Names = {}
        entity = readable.get(pk)
        record = (
            _record(made, user, entity, revisions, discussion.get(str(pk), []), names)
            if entity
            else None
        )
        if record is None:
            omitted.add(pk)
            continue
        record.history["has_been_locked"] = str(pk) in locked_records
        if str(pk) in heads:
            last = heads[str(pk)]
            owner = record.entity.owner_project_id
            if last is None or owner not in permitted:
                evidence.notes["notebook_edits_withheld"] = 1
            elif inspection_reasons.include(record.history, last, names, budget, people, agents):
                evidence.edit_projects.add(str(owner))
        evidence.records.append(record)
        evidence.references.update(record.references)
        people.update(record.people)
    if len(readable) != len(by_record) or (
        sum(r.evidence_count for r in evidence.records) != made.inspection_plan()["evidence_count"]
    ):
        evidence.notes["evidence_unavailable"] = 1
    evidence.withheld += len(omitted)
    _include_amendments(user, evidence, amendments or {})
    _name_mentions(user, evidence)
    file_ids = set().union(*(r.files for r in evidence.records))
    evidence.files = dict(
        access.readable_files(user)
        .filter(pk__in=file_ids)
        .select_related("blob")
        .order_by("pk")
        .in_bulk()
    )
    evidence.people = {
        str(u.pk): {**export._person(u), "current": True}
        for u in User.objects.filter(pk__in=people).order_by("pk")
    }
    # Resolve only references in the final, disclosed copies, after omissions and pinning.
    agents.update(str(f.agent_id) for f in evidence.files.values() if f.agent_id)
    for record in evidence.records:
        agents.update(r["agent"] for r in record.history["revisions"] if r["agent"])
        for copy in record.copies:
            for section in ("audit", "comments"):
                agents.update(e["agent_id"] for e in copy[section] if e["agent_id"])
    evidence.agents = {
        str(a.pk): export._agent(a) for a in Agent.objects.filter(pk__in=agents).order_by("pk")
    }
    evidence.labels.update(
        (str(pk), hrid)
        for pk, hrid in Entity.objects.filter(pk__in=evidence.references)
        .order_by("pk")
        .values_list("pk", "hrid")
    )
    scans = statuses_for_blobs(f.blob_id for f in evidence.files.values())
    for f in evidence.files.values():
        if not scans[f.blob_id].usable:
            evidence.notes["files_held"] = evidence.notes.get("files_held", 0) + 1
        else:
            evidence.included_blobs.add(f.blob_id)
        if f.blob.registered_external:
            evidence.notes["external_files"] = evidence.notes.get("external_files", 0) + 1
    for record in evidence.records:
        for copy in record.copies:
            status = {}
            for pk in sorted(copy["content"]["files"]):
                f = evidence.files[UUID(pk)]
                if f.blob_id not in evidence.included_blobs:
                    status[pk] = "held"
                elif f.blob.registered_external:
                    status[pk] = "external"
            if status:
                copy["file_statuses"] = status
    return evidence


def _name_mentions(user: User, evidence: Evidence) -> None:
    """Name what its notebooks mention as the exporter can open it, as the entry's readers
    see it: a record by its ID, a file by its name, a run by its ID. One they can't open
    stays a mention without a name, and the copy says so."""
    from iki_server.runs.services import visible_runs

    ids = set().union(*(record.mentions for record in evidence.records))
    if not ids:
        return
    records = access.readable_reference_ids(user, ids)
    evidence.references |= records
    files = dict(access.readable_files(user).filter(pk__in=ids - records).values_list("pk", "name"))
    runs = dict(
        visible_runs(user).filter(pk__in=ids - records - files.keys()).values_list("pk", "hrid")
    )
    evidence.mentioned_files = set(files)
    evidence.mentioned_runs = set(runs)
    evidence.labels.update((str(pk), name) for pk, name in {**files, **runs}.items())
    if unnamed := len(ids - records - files.keys() - runs.keys()):
        evidence.notes["mentions_unreadable"] = unnamed


def _include_amendments(user: User, evidence: Evidence, frozen: dict[str, dict[str, Any]]) -> None:
    keys = ("amends", "amended_by", "pending", "current")
    references = {
        UUID(chain[key]["id"])
        for chain in frozen.values()
        for key in keys
        if chain[key] is not None
    }
    readable = access.readable_reference_ids(user, references) if references else set()
    for record in evidence.records:
        chain = frozen.get(str(record.entity.pk))
        if chain is None:
            continue
        shown = dict(chain)
        for key in keys:
            if (version := chain[key]) is None:
                continue
            pk = UUID(version["id"])
            if pk in readable:
                evidence.references.add(pk)
            else:
                shown[key] = None
                evidence.notes["amendments_withheld"] = 1
        if shown["amends"] is None:
            shown["reason"] = None
        for copy in record.copies:
            copy["amendment_chain"] = shown


def _record(
    made: BundleExport,
    user: User,
    entity: Entity,
    pins: list[Pin],
    discussion: list[dict[str, Any]],
    names: inspection_reasons.Names,
) -> Record | None:
    """Withhold the whole record if any exact source would disclose an unreadable ID.

    Rewriting signed history or carrying signed proofs with redacted payloads would
    give an inspection reader two different accounts of the same revision.
    """
    through = max(pin.revision for pin in pins)
    form = shape(entity.type)
    rows = export._history(form, entity.pk, through=through)
    revisions = list(Revision.objects.filter(entity=entity, number__lte=through).order_by("number"))
    if {pin.revision for pin in pins} - {r.number for r in revisions}:
        return None
    signed = list(
        Signature.objects.filter(
            entity=entity,
            revision__lte=through,
            pk__in=inspection_batches.ids(made, entity, "signature"),
        )
        .select_related("entity")
        .prefetch_related(
            Prefetch(
                "withdrawal",
                queryset=Withdrawal.objects.filter(
                    pk__in=inspection_batches.ids(made, entity, "withdrawal")
                ),
            )
        )
        .order_by("revision", "signed_at", "pk")
    )
    dependencies: dict[str, set[Any]] = {"ref": {entity.pk}, "file": set(), "person": set()}
    fields = form.fields(removed=True)
    for part, row in rows:
        _dependencies(dependencies, ids_in(part.fields, row))
    for revision in revisions:
        if revision.moved_from_id:
            dependencies["ref"].add(revision.moved_from_id)
        if revision.user_id:
            dependencies["person"].add(revision.user_id)
    try:
        for signature in signed:
            dependencies["ref"].update(signatures.signed_references(signature))
            dependencies["ref"].update(pin.entity for pin in signed_pins(signature.document))
            signed_content = proof.migrated(
                json.loads(signature.content), signatures.since(signature, entity)
            )
            _dependencies(dependencies, ids_in(fields, signed_content["values"]))
            dependencies["file"].update(signed_content["files"])
            dependencies["person"].add(signature.signer_id)
            if withdrawal := export._withdrawal_of(signature):
                dependencies["person"].add(withdrawal.by_id)
    except proof.Unexplained:
        return None
    copies: list[dict[str, Any]] = []
    mentions: set[UUID] = set()
    events = _audit_events(made, user, entity, names)
    for pin in pins:
        content = signatures.content_of(entity, pin.revision, pin.entry_revision)
        if notebook_references.is_document(body := content["values"].get("body")):
            mentions.update(
                UUID(str(reference["record_id"]))
                for reference in notebook_references.references(body)
                if reference.get("record_id")
            )
        if entry := content.get("entry"):
            dependencies["ref"].add(entry["id"])
        _dependencies(dependencies, ids_in(fields, content["values"]))
        dependencies["file"].update(content["files"])
        exchanges = [event for event in discussion if event["revision"] == pin.revision]
        trail = [
            event
            for event in events
            if event["revision"] is None or event["revision"] <= pin.revision
        ]
        # The audit line has the same fields as any other: the prose stays in "comments".
        # What an import brought isn't this deployment's audit trail: it's in "comments",
        # saying where it happened (ADR 0378).
        trail.extend(
            {
                "id": event["id"],
                "at": event["at"],
                "actor": event["actor"],
                "actor_id": event["actor_id"],
                "actor_name": event["actor_name"],
                "agent_id": event["agent_id"],
                "client": event["client"],
                "project_name": event["project_name"],
                "details": {},
                "action": event["action"],
                "via": event["via"],
                "project": None,
                "revision": event["revision"],
            }
            for event in exchanges
            if "imported_from" not in event
        )
        dependencies["person"].update(
            event["actor_id"] for event in [*trail, *exchanges] if event["actor_id"]
        )
        trail.sort(key=lambda event: (event["at"], event["id"]))
        copies.append(
            {
                "record": str(entity.pk),
                "revision": pin.revision,
                "entry_revision": pin.entry_revision,
                "content": content,
                "audit": trail,
                "comments": exchanges,
            }
        )
    # The export's entity line uses the registry entry at the frozen head.
    head = max(copies, key=lambda copy: copy["revision"])
    history = export._entity(entity, revisions, rows)
    if entry := head["content"].get("entry"):
        history["entry"] = entry["id"]
    else:
        history.pop("entry", None)
    history["archived_at"] = _archived_at(revisions)
    references = {UUID(str(pk)) for pk in dependencies["ref"]}
    files = {UUID(str(pk)) for pk in dependencies["file"]}
    if not access.all_references_readable(user, references):
        return None
    if files and access.readable_files(user).filter(pk__in=files).count() != len(files):
        return None
    lines = [export._signature(signature) for signature in signed]
    return Record(
        entity,
        history,
        copies,
        lines,
        references,
        files,
        {UUID(str(pk)) for pk in dependencies["person"]},
        len(events) + len(lines) + sum(line["withdrawn"] is not None for line in lines),
        mentions,
    )


def _dependencies(target: dict[str, set[Any]], found: dict[str, set[Any]]) -> None:
    for kind, ids in found.items():
        target[kind].update(ids)


def _archived_at(revisions: list[Revision]) -> str | None:
    for revision in reversed(revisions):
        if revision.kind == "archived":
            return revision.created_at.isoformat()
        if revision.kind == "restored":
            break
    return None


def _identity(event: AuditEvent | ImportedEvent) -> dict[str, Any]:
    return {
        "actor_id": str(event.actor_id) if event.actor_id else None,
        "actor_name": event.actor_name,
        "agent_id": str(event.agent_id) if event.agent_id else None,
        "client": event.oauth_client if isinstance(event, AuditEvent) else "",
        "project_name": event.project_name,
    }


def _audit_events(
    made: BundleExport, user: User, entity: Entity, names: inspection_reasons.Names
) -> list[dict[str, Any]]:
    events = []
    for row in record_audit.events(user, entity).filter(
        pk__in=inspection_batches.ids(made, entity, "event")
    ):
        if row.action == "notebook.autosaved" and isinstance(sequence := row.data.get("edit"), int):
            names[sequence, row.actor_id] = (row.actor_name, row.actor_label)
        events.append(
            {
                "id": str(row.pk),
                "at": row.occurred_at.isoformat(),
                "actor": row.actor_label,
                **_identity(row),
                "details": record_audit.details(row),
                "action": row.action,
                "via": row.via,
                "project": str(row.project_id) if row.project_id else None,
                "revision": row.data.get("revision")
                if isinstance(row.data.get("revision"), int)
                else None,
            }
        )
    return events


def checked_image(file: File, max_bytes: int) -> bytes | None:
    """Only decode the same content-addressed bytes the archive checks as an original."""
    blob = file.blob
    if blob.size > max_bytes:
        return None
    body = storage.open_object(blob.storage_uri, blob.object_version)
    try:
        content: bytes = body.read(max_bytes + 1)
    finally:
        body.close()
    if len(content) != blob.size or hashlib.sha256(content).hexdigest() != blob.sha256:
        raise export.ExportError("An image does not match its recorded SHA-256.")
    return content
