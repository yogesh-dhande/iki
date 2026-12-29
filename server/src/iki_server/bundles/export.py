"""Writes a bundle: entities from one project, with their history, files and authors (ADR 0096).

The archive is ``.tar.gz``, in the order its reader checks it (ADR 0397): ``bundle.json``,
then ``bundle.json.sig``, this deployment's Ed25519 signature of ``bundle.json``'s bytes;
then the NDJSON members ``bundle.json`` lists with their SHA-256s, ``contents.ndjson`` last;
then the members ``contents.ndjson`` lists with theirs, each file's bytes once. Every part is
bounded however large the project: a record's revisions are lines of their own, and the
files' bytes are listed in ``contents.ndjson``, not ``bundle.json``. What writes them is
bounded too (ADR 0401): it holds one record's history at a time, and writes each line as
it reads it.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime as dt
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import uuid
from collections.abc import Callable, ItemsView, Iterable, Iterator, Mapping, ValuesView
from dataclasses import asdict, dataclass, field
from itertools import batched
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any

from django.conf import settings
from django.db import connection

from iki_server.accounts.models import Kind, User
from iki_server.api.problems import Problem
from iki_server.audit import log as audit
from iki_server.audit.models import Agent
from iki_server.bundles import coverage, declarations, members
from iki_server.bundles import signing as bundle_signing
from iki_server.core import identity
from iki_server.core.postgresql import cursors
from iki_server.core.snapshots import snapshot
from iki_server.entities import access, notebook_references, notebooks, registry
from iki_server.entities import services as entity_services
from iki_server.entities.history import FieldNames
from iki_server.entities.models import Entity, Revision
from iki_server.entities.values import Part, Shape, reference_ids, shape
from iki_server.files import storage
from iki_server.files.models import Blob, File
from iki_server.files.scan_state import statuses_for_blobs
from iki_server.org.models import Project
from iki_server.org.permissions import Action, can
from iki_server.runs import output_refs
from iki_server.runs.models import (
    FINISHED,
    ActionRun,
    ApiCall,
    EntityMaking,
    ExternalOrigin,
    Job,
    JobLog,
    JobState,
    Lineage,
    MadeBy,
    RunEffect,
    RunFile,
    RunInclusion,
    RunInput,
    RunOutput,
)
from iki_server.signatures import signing_keys
from iki_server.signatures.models import Signature, Withdrawal
from iki_spec import releases
from iki_spec.bundles import keys, proof, reading
from iki_spec.model import Field, names_people, quantity_units

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

#: How much of a blob is read at a time.
CHUNK = 1024 * 1024
#: A finished run's attempts have all ended; a run still with one of these doesn't go.
_UNFINISHED_JOBS = frozenset(
    {
        JobState.AWAITING_APPROVAL,
        JobState.QUEUED,
        JobState.LEASED,
        JobState.STAGING,
        JobState.PENDING,
        JobState.RUNNING,
        JobState.UPLOADING,
        JobState.COMMITTING,
    }
)


class ExportError(Exception):
    """Why a bundle can't be made, said to the person exporting it."""


def _too_large(size: int) -> ExportError:
    return ExportError(
        f"It would come to {size:,} bytes, more than the {settings.IKI_BUNDLE_MAX_BYTES:,} "
        "a bundle may hold here (IKI_BUNDLE_MAX_BYTES). "
        "Ask your administrator to raise the limit."
    )


class _Spooled:
    """What the bundle being written has put in its work folder so far. Its members come to
    no more than the bundle may hold, and then so does its archive, so writing a bundle
    takes at most twice that of the task runner's scratch volume (ADR 0431)."""

    def __init__(self) -> None:
        self.size = 0

    def add(self, size: int) -> None:
        self.size += size
        if self.size > settings.IKI_BUNDLE_MAX_BYTES:
            raise _too_large(self.size)


#: The bundle :func:`write` is writing, whose members count against its limit as they go.
_spooled: contextvars.ContextVar[_Spooled | None] = contextvars.ContextVar(
    "bundle_spooled", default=None
)


@contextlib.contextmanager
def _spooling() -> Iterator[None]:
    token = _spooled.set(_Spooled())
    try:
        yield
    finally:
        _spooled.reset(token)


@dataclass
class Exported:
    """A bundle that was written: its ID, its archive's SHA-256 and size, what it holds, and
    the public key that signed it."""

    id: uuid.UUID
    sha256: str
    size: int
    counts: dict[str, int]
    references: set[uuid.UUID]
    scanned_blobs: set[uuid.UUID]
    key: str


class _Records(Mapping[uuid.UUID, Entity]):
    """Records going, by ID, in the order they were found. What's held of each is its ID,
    type and who made it (ADR 0401): the records themselves are read again, a few hundred
    at a time (:data:`_RECORDS`), as they're wanted, from the export's one snapshot."""

    def __init__(self, entities: Iterable[Entity] = ()) -> None:
        self._held: dict[uuid.UUID, tuple[str, Any]] = {}
        for entity in entities:
            self.add(entity)

    def add(self, entity: Entity) -> None:
        self._held[entity.pk] = (sys.intern(entity.type), entity.created_by_id)

    def __getitem__(self, pk: uuid.UUID) -> Entity:
        if pk not in self._held:
            raise KeyError(pk)
        return Entity.objects.select_related("entry").get(pk=pk)

    def __iter__(self) -> Iterator[uuid.UUID]:
        return iter(self._held)

    def __len__(self) -> int:
        return len(self._held)

    def __contains__(self, pk: object) -> bool:
        return pk in self._held

    def values(self) -> ValuesView[Entity]:
        return _Read(self)

    def items(self) -> ItemsView[uuid.UUID, Entity]:
        return _ReadItems(self)

    def types(self) -> set[str]:
        return {t for t, _ in self._held.values()}

    def typed(self, which: Callable[[str], bool]) -> list[uuid.UUID]:
        """Those of the types ``which`` picks, by ID."""
        return [pk for pk, (t, _) in self._held.items() if which(t)]

    def makers(self) -> set[Any]:
        """Who made them: their users' IDs."""
        return {made_by for _, made_by in self._held.values()}

    def read(self, ids: Iterable[uuid.UUID] | None = None) -> Iterator[Entity]:
        """The records ``ids``, or all of them, in that order."""
        for chunk in batched(self._held if ids is None else ids, _RECORDS):
            got = Entity.objects.select_related("entry").in_bulk(chunk)
            for pk in chunk:
                yield got[pk]


class _Read(ValuesView[Entity]):
    _mapping: _Records

    def __iter__(self) -> Iterator[Entity]:
        return self._mapping.read()


class _ReadItems(ItemsView[uuid.UUID, Entity]):
    _mapping: _Records

    def __iter__(self) -> Iterator[tuple[uuid.UUID, Entity]]:
        return ((e.pk, e) for e in self._mapping.read())


@dataclass
class _Found:
    """What the picked entities, and what they refer to, come to."""

    entities: _Records = field(default_factory=_Records)
    #: The registry entries of the records going (ADR 0115): their values go, and their
    #: history when the project is told all of it (:func:`_entry_histories`).
    entries: _Records = field(default_factory=_Records)
    files: set[uuid.UUID] = field(default_factory=set)
    #: Whom their values name (ADR 0122): they go as the bundle's people.
    named: set[uuid.UUID] = field(default_factory=set)
    #: Entities referred to that aren't going, and why.
    outside: dict[uuid.UUID, str] = field(default_factory=dict)
    #: The project's finished runs that made or changed them.
    runs: dict[uuid.UUID, ActionRun] = field(default_factory=dict)
    #: What only those runs refer to: their inputs, and their lineage's parents.
    run_refs: set[uuid.UUID] = field(default_factory=set)
    #: What the entities' current values refer to.
    value_refs: set[uuid.UUID] = field(default_factory=set)
    #: What optional members' lines will name (ADR 0378), such as a movement's
    #: counterpart: as a current value's, each must be in the bundle or where it's imported.
    member_refs: set[uuid.UUID] = field(default_factory=set)
    #: What ledgers' rows name (ADR 0378), such as what a draw was used in or the box a tube
    #: was put in: the project's go, and another's needn't be where it's imported, since the
    #: rows wait for it.
    ledger_refs: set[uuid.UUID] = field(default_factory=set)
    #: The runs notebook documents name (ADR 0378): the project's finished ones go.
    named_runs: set[uuid.UUID] = field(default_factory=set)
    #: What else notebook documents and members' lines name, besides records (ADR 0378):
    #: the files and runs that don't go are listed as outside (:func:`_files_and_runs`).
    named_other: set[uuid.UUID] = field(default_factory=set)
    #: Of those, what the documents name as they are now; the rest only earlier ones name.
    named_now: set[uuid.UUID] = field(default_factory=set)
    #: The files and runs named that don't go: each one's kind (``file`` or ``run``) and why.
    outside_other: dict[uuid.UUID, tuple[str, str]] = field(default_factory=dict)


def write(
    project: Project,
    picked: Iterable[Entity] | None,
    out: Path,
    *,
    by: User,
    reason: str,
    selection: str,
    agent: Agent | None = None,
    export_id: uuid.UUID | None = None,
    record_audit: bool = True,
) -> Exported:
    """Writes the bundle of ``picked`` (all owned by ``project``) and what they refer to in
    it to ``out``, and records it in the audit log. With ``picked`` None, it's the bundle of
    the whole project (ADR 0378): every record it owns that isn't purged, as it is when the
    bundle reads it."""
    reason = reason.strip()
    if not reason:
        raise ExportError("Say why you're exporting these: the bundle and the audit log keep it.")
    if not settings.IKI_BUNDLE_SIGNING_KEY:
        raise ExportError(
            "This deployment has no bundle signing key, so it can't export: set "
            "IKI_BUNDLE_SIGNING_KEY (make one with `iki-server bundle_key`)."
        )
    if not can(by, Action.PROJECT_MANAGE, project):
        raise ExportError(f"Exporting from {project.name} needs its Admin role.")
    signing, created_at = bundle_signing.key()
    bundle_id = uuid.uuid4()
    # Which deployment this is, read before the read-only snapshot: the first read may
    # have to write the ID down (ADR 0380).
    here = identity.current()
    with _spooling(), tempfile.TemporaryDirectory(prefix="iki-bundle-") as tmp:
        work = Path(tmp)
        # Everything the bundle says is read at one moment, and spooled to its members'
        # files before the files' contents are, which take longer: a change committed
        # meanwhile can't put one revision's metadata beside another's values.
        with snapshot():
            paths, blobs, manifest, references, scanned_blobs = _collect(
                project,
                None if picked is None else list(picked),
                by,
                reason,
                selection,
                signing,
                created_at,
                bundle_id,
                work,
                here,
            )
        _archive(out, work, paths, manifest, signing, blobs=blobs)
    sha, size = _digest(out)
    exported = Exported(
        bundle_id,
        sha,
        size,
        manifest["counts"],
        references,
        scanned_blobs,
        manifest["source"]["key"],
    )
    if record_audit:
        audit_written(
            exported,
            project,
            by=by,
            agent=agent,
            export_id=export_id,
            reason=reason,
            selection=manifest["selection"],
        )
    return exported


def audit_written(
    written: Exported,
    project: Project,
    *,
    by: User,
    agent: Agent | None,
    export_id: uuid.UUID | None,
    reason: str,
    selection: str,
) -> None:
    audit.record(
        "bundle.exported",
        actor=by,
        agent=agent,
        project=project,
        data={
            **({"export": str(export_id)} if export_id else {}),
            "bundle": str(written.id),
            "sha256": written.sha256,
            "size": written.size,
            # The public key that signed it: the bundle's own bundle.json names it too.
            "key": written.key,
            "selection": selection[:2000],
            "reason": reason.strip(),
            **written.counts,
        },
    )


def _archive(
    out: Path,
    work: Path,
    paths: dict[str, Path],
    manifest: dict[str, Any],
    signing: Ed25519PrivateKey,
    *,
    blobs: Iterable[Blob] = (),
    copies: dict[str, Path] | None = None,
) -> None:
    """Writes the archive to ``out``: ``manifest`` with ``contents.ndjson`` listed last,
    which lists ``blobs`` and ``copies``, signed, and then each member in the order the
    reader checks them. It's refused, and nothing is left at ``out``, if the reader
    wouldn't take it: ``bundle.json`` over its limit, or the whole over the deployment's."""
    blobs = list(blobs)
    copies = copies or {}
    listed = sorted(
        [
            *({"path": _blob_path(b.sha256), "sha256": b.sha256, "size": b.size} for b in blobs),
            *({"path": name, **_member_digest(path)} for name, path in copies.items()),
        ],
        key=lambda m: m["path"],
    )
    contents = _write_lines(work / reading.CONTENTS, reading.CONTENTS, listed)
    signed = {**manifest, "members": [*manifest["members"], contents]}
    document = json.dumps(signed, indent=2, ensure_ascii=False).encode() + b"\n"
    if len(document) > reading.MANIFEST_LIMIT:
        raise ExportError(
            f"bundle.json for {manifest['project']['name']} (bundle {manifest['id']}) "
            f"would be {len(document):,} bytes. The limit is {reading.MANIFEST_LIMIT:,} bytes."
        )
    signature = keys.sign(signing, document)
    # The reader counts every uncompressed member, including both control files.
    size = (
        sum(m["size"] for m in signed["members"])
        + sum(m["size"] for m in listed)
        + len(document)
        + len(signature)
    )
    if size > settings.IKI_BUNDLE_MAX_BYTES:
        raise _too_large(size)
    files = {**paths, reading.CONTENTS: work / reading.CONTENTS}
    by_sha = {_blob_path(b.sha256): b for b in blobs}
    try:
        with tarfile.open(out, "w:gz") as tar:
            tar.addfile(_info("bundle.json", len(document)), io.BytesIO(document))
            tar.addfile(_info("bundle.json.sig", len(signature)), io.BytesIO(signature))
            for member in [*signed["members"], *listed]:
                name = member["path"]
                if name in by_sha:
                    _add_blob(tar, by_sha[name])
                    continue
                path = files[name] if name in files else copies[name]
                with path.open("rb") as stream:
                    tar.addfile(_info(name, path.stat().st_size), stream)
    except BaseException:
        out.unlink(missing_ok=True)
        raise


def _collect(
    project: Project,
    picked: list[Entity] | None,
    by: User,
    reason: str,
    selection: str,
    signing: Ed25519PrivateKey,
    created_at: dt.datetime,
    bundle_id: uuid.UUID,
    work: Path,
    here: identity.Identity,
) -> tuple[dict[str, Path], list[Blob], dict[str, Any], set[uuid.UUID], set[uuid.UUID]]:
    """What goes, read and written to the members' files in `work`: their paths, the
    blobs whose contents go, and the manifest."""
    from iki_server.entities import notebook_amendments

    whole = picked is None
    # When the snapshot began: what committed before then is what it reads (ADR 0423).
    with connection.cursor() as cursor:
        cursor.execute("SELECT transaction_timestamp()")
        (through,) = cursor.fetchone()
    named: set[uuid.UUID] = set()
    if whole:
        for member in members.registered():
            if member.names is not None:
                with cursors.consuming(member.names(project)) as ids:
                    named.update(ids)
    found = _find(project, picked, named)
    kept = _entry_histories(project, found)
    amendments = notebook_amendments.chains(
        by, found.entities.read(found.entities.typed(notebooks.is_entry))
    )
    # Only a selection needs records. A whole project goes even with none yet: its setup,
    # saved searches and collection rules are its lab's work too (ADR 0378), and a move
    # leaves no project behind (ADR 0380).
    if not found.entities and not whole:
        raise ExportError("There's nothing to export: pick at least one entity.")
    files = list(File.objects.filter(id__in=found.files).select_related("blob"))
    from iki_server.signatures import services as signatures

    references = found.outside.keys() | found.entities.keys() | found.entries.keys()
    # What an imported run read where it ran, and didn't come here, goes with it as the
    # source's facts (:func:`_origin`): whatever of it is here since is a record the
    # exporter must be able to identify, as a trigger's recorded reason names its subject.
    elsewhere = {
        uuid.UUID(pin[key])
        for run in found.runs.values()
        if run.imported
        for part, key in (("inputs", "entity"), ("included", "entity"), ("lineage", "parent"))
        for pin in run.imported.get(part) or []
    }
    if elsewhere:
        references.update(Entity.objects.filter(pk__in=elsewhere).values_list("pk", flat=True))
    # Each member's lines are written as they're read (ADR 0401): what they name is
    # gathered as they go, and nothing holds them all.
    written: dict[str, dict[str, Any]] = {}
    named_by = _Named()
    runs = _Lines(work / "runs.ndjson", "runs.ndjson")
    try:
        with contextlib.closing(runs):
            for line in _run_lines(found):
                for pin in line.get("included", []):
                    references.update(uuid.UUID(i) for i in pin.get("covered_materials", []))
                for attempt in line["attempts"]:
                    if output := attempt["output"]:
                        references.update(output_refs.dependencies(output["document"]))
                named_by.people |= _run_people([line])
                named_by.agents |= _run_agents([line])
                runs.add(line)
        for compared in output_refs.comparison_dependencies(list(found.runs.values())).values():
            if compared is None:
                raise output_refs.Unavailable
            references.update(compared)
    except output_refs.Unavailable as error:
        raise ExportError(
            "Exporting these run results requires their reference types and source outputs."
        ) from error
    written[runs.name] = runs.listed
    signed = _Lines(work / "signatures.ndjson", "signatures.ndjson")
    keys_used: set[str] = set()
    try:
        with (
            cursors.rows(
                Signature.objects.filter(entity_id__in=found.entities)
                .select_related("withdrawal", "entity")
                .order_by("entity_id", "signed_at", "pk"),
                _ROWS,
            ) as stream,
            contextlib.closing(signed),
        ):
            for signature in stream:
                references.update(signatures.signed_references(signature))
                line = _signature(signature)
                signed.add(line)
                keys_used |= _keys_of(line)
                named_by.people.add(signature.signer_id)
                if (withdrawal := _withdrawal_of(signature)) is not None:
                    named_by.people.add(withdrawal.by_id)
    except proof.Unexplained as error:
        raise ExportError("A signature in this bundle needs verified reference history.") from error
    written[signed.name] = signed.listed
    # The optional members (ADR 0378), before the people and agents their lines name go
    # with the bundle's others, and the records they identify are checked with the rest.
    exporting = members.Exporting(
        project=project,
        whole_project=whole,
        by=by,
        entities=found.entities,
        entries=found.entries,
        runs=found.runs,
    )
    optional = [
        (m, *_write_counted(work / m.path, m.path, m.export(exporting)))
        for m in members.registered()
    ]
    references.update(exporting.references)
    if not access.all_references_readable(by, references):
        raise ExportError("This bundle refers to a record you can't read.")
    scanned_blobs = {f.blob_id for f in files}
    try:
        for scan in statuses_for_blobs(scanned_blobs).values():
            scan.require_usable()
    except Problem as error:
        raise ExportError(error.detail) from error
    # A record's line, and each of its revisions a line of its member's history (ADR 0397),
    # a record's history at a time.
    for name, records in (
        ("entries.ndjson", _entry_lines(found, kept, named_by)),
        ("entities.ndjson", _entity_lines(found, amendments, named_by)),
    ):
        for m in _write_records(work, name, records):
            written[m["path"]] = m
    people = (
        {by.pk}
        | {
            u
            for u in [
                *found.entities.makers(),
                *(f.created_by_id for f in files),
            ]
            if u is not None
        }
        | {u for u in named_by.people if u is not None}
        | found.named
        | exporting.people
    )
    agents = (
        {a for a in (f.agent_id for f in files) if a}
        | {a for a in named_by.agents if a}
        | exporting.agents
    )
    # What its values mean (ADR 0415): each type its records and entries are of.
    written[declarations.MEMBER], described = _write_counted(
        work / declarations.MEMBER,
        declarations.MEMBER,
        type_lines(found.entities.types() | found.entries.types()),
    )
    lines = {
        "people.ndjson": _people(people),
        "agents.ndjson": (_agent(a) for a in Agent.objects.filter(pk__in=agents).order_by("pk")),
        "files.ndjson": (_file(f) for f in sorted(files, key=lambda f: f.pk)),
        "outside.ndjson": iter(_outside_lines(found, by)),
    }
    for name, rows in lines.items():
        written[name] = _write_lines(work / name, name, rows)
    listed = [*(written[name] for name in _MEMBERS), *(entry for _, entry, _ in optional)]
    paths = {m["path"]: work / m["path"] for m in listed}
    blobs = sorted(
        {f.blob for f in files if not f.blob.registered_external}, key=lambda b: b.sha256
    )
    manifest: dict[str, Any] = {
        "apiVersion": "iki/v1",
        "kind": "Bundle",
        "format": reading.FORMAT,
        "id": str(bundle_id),
        "created_at": created_at.isoformat(),
        "source": {
            "deployment": settings.IKI_ENVIRONMENT,
            # Which deployment it is (ADR 0380): imports match it to earlier ones by this.
            "deployment_id": here.id,
            "label": here.label,
            "url": settings.IKI_PUBLIC_URL,
            "iki": releases.iki(),
            "key": keys.public_text(signing),
        },
        "exported_by": _person(by),
        "reason": reason,
        "project": {
            "id": str(project.pk),
            "team": project.team.name,
            "name": project.name,
            "slug": project.slug,
        },
        "selection": selection[:2000],
        **({"not_carried": coverage.not_carried(project)} if whole else {}),
        "plugins": _plugins(found),
        "signing_keys": signing_keys.bindings(keys_used),
        **_audit_scope(whole, through, optional),
        "counts": {
            "entities": len(found.entities),
            "entries": len(found.entries),
            "revisions": named_by.revisions,
            "files": len(files),
            "outside": len(found.outside) + len(found.outside_other),
            "runs": runs.count,
            "signatures": signed.count,
            "types": described,
            **{m.name: count for m, _, count in optional},
        },
        # The NDJSON members: contents.ndjson, listing the files' bytes, joins them as the
        # archive is written (:func:`_archive`).
        "members": listed,
    }
    return paths, blobs, manifest, references, scanned_blobs


def _audit_scope(
    whole: bool, through: dt.datetime, optional: list[tuple[members.Member, Any, int]]
) -> dict[str, Any]:
    """Which audit events the bundle carries, for a copy of the log stream to be reconciled
    with (ADR 0423): none said if it has no ``audit.ndjson``."""
    for member, _, count in optional:
        if member.name == "audit":
            return {
                "audit": {
                    "scope": "project" if whole else "selection",
                    "through": through.isoformat(),
                    "events": count,
                }
            }
    return {}


# --- What goes ----------------------------------------------------------------------------------


def _find(project: Project, picked: list[Entity] | None, named: set[uuid.UUID]) -> _Found:
    """What goes: ``picked``, or every record the project owns that isn't purged if it's
    None, what they refer to, and what the optional members' lines ``named`` for a whole
    project (:attr:`members.Member.names`)."""

    found = _Found()
    if picked is None:
        queue = list(
            Entity.objects.filter(owner_project=project, purged_at__isnull=True)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        found.value_refs |= set(queue)
        return _found(project, found, queue, named)
    for entity in picked:
        if entity.owner_project_id != project.pk:
            raise ExportError(
                f"{entity.hrid} belongs to another project, so it can't go from this one."
            )
        if entity.purged_at is not None:
            raise ExportError(f"{entity.hrid}'s plugin was purged: only its tombstone is left.")
    queue = [e.pk for e in picked]
    found.value_refs |= set(queue)
    return _found(project, found, queue, named)


def _found(
    project: Project, found: _Found, queue: list[uuid.UUID], named: set[uuid.UUID]
) -> _Found:
    """:func:`_find`, from the records ``queue`` picks."""
    from iki_plugin_iki__core.models import NotebookEntry_amendment

    if named:
        records = _documents_named(project, found, named)
        queue.extend(records)
        found.member_refs |= records
    referred: set[uuid.UUID] = set()
    following = [
        (m.follow, m.waits_for_follow) for m in members.registered() if m.follow is not None
    ]
    while queue or (queue := _runs(project, found)):
        batch = [
            i
            for i in dict.fromkeys(queue)
            if i not in found.entities and i not in found.outside and i not in found.entries
        ]
        queue = list(
            NotebookEntry_amendment.objects.filter(
                record_id__in=batch, entity__owner_project=project, entity__purged_at__isnull=True
            ).values_list("entity_id", flat=True)
        )
        # What notebook documents name (ADR 0378): ``writing``, as they are now; ``written``,
        # in any revision. They're followed as references are, once it's known which are
        # records, files and runs.
        writing: set[uuid.UUID] = set()
        written: set[uuid.UUID] = set()
        # A few hundred records are read at a time, and what they are is kept of each
        # (:class:`_Records`), not the records themselves (ADR 0401).
        for chunk in batched(sorted(batch), _RECORDS):
            histories: list[Entity] = []
            for entity in Entity.objects.filter(pk__in=chunk).select_related("entry"):
                if entity.purged_at is not None:
                    found.outside[entity.pk] = "purged"
                    continue
                if entity.registry_id is not None:
                    # A reference to a registry entry: the project's own record of it goes,
                    # and the entry's values with it.
                    record = Entity.objects.filter(entry=entity, owner_project=project).first()
                    if (
                        record is None
                        and entity.registry_id == project.registry_id
                        and registry.is_lab_list(entity.type)
                    ):
                        # A lab list's option (ADR 0270): the project's records name it without
                        # holding it, and it goes by its code, which the importing registry's
                        # list must have.
                        found.entries.add(entity)
                        queue.extend(_entry_refs(entity, found))
                        continue
                    if record is None:
                        found.outside[entity.pk] = "another-project"
                        continue
                    found.entries.add(entity)
                    queue.extend(_entry_refs(entity, found))
                    queue.append(record.pk)
                    continue
                if entity.owner_project_id != project.pk:
                    found.outside[entity.pk] = "another-project"
                    continue
                found.entities.add(entity)
                if entity.entry is not None and entity.entry.pk not in found.entries:
                    found.entries.add(entity.entry)
                    queue.extend(_entry_refs(entity.entry, found))
                histories.append(entity)
            # What each one's history names, read a record's history at a time and not kept:
            # the bundle's lines read it again as they're written (:func:`_with_history`).
            with cursors.consuming(
                _with_history(sorted(histories, key=lambda e: e.pk), revisions=False)
            ) as streamed:
                for entity, _, rows in streamed:
                    latest: dict[str, dict[str, Any]] = {}
                    for part, values in rows:
                        latest[part.name] = values
                        written |= _in_document(part, values)
                        found.named |= {
                            p for f, value in _named(part, values) for p in _uuids(value)
                        }
                        for f, value in _of(part, values):
                            targets = _uuids(value)
                            if f.type == "file" or (f.items is not None and f.items.type == "file"):
                                found.files |= targets
                            else:
                                referred |= targets
                    parts = {part.name: part for part in shape(entity.type).parts}
                    current = {
                        target
                        for part in parts.values()
                        if part.name in latest
                        for f, value in _of(part, latest[part.name])
                        if f.type == "ref" or (f.items is not None and f.items.type == "ref")
                        if not f.removed
                        for target in _uuids(value)
                    }
                    queue.extend(current)
                    found.value_refs |= current
                    writing |= {
                        i for p, values in latest.items() for i in _in_document(parts[p], values)
                    }
            # What a record's first revision kept of the identity as given (ADR 0138) names
            # what its values do, read as its history is.
            for type_name, submitted in Revision.objects.filter(
                entity_id__in=[e.pk for e in histories], submitted__isnull=False
            ).values_list("entity__type", "submitted"):
                referred |= reference_ids(shape(type_name).fields(removed=True), submitted or {})
        if written:
            records = _documents_named(project, found, written)
            queue.extend(writing & records)
            found.value_refs |= writing & records
            found.named_now |= writing - records
            referred |= records
        # What the optional members' lines about them will name (ADR 0378): records, as
        # references are, and the project's files and runs, as a notebook document's.
        going = [i for i in batch if i in found.entities]
        for follow, waits in following:
            if going and (named := set(follow(going))):
                records = _documents_named(project, found, named)
                found.named_now |= named - records
                queue.extend(records)
                if waits:
                    found.ledger_refs |= records
                else:
                    found.member_refs |= records
        missing = set(batch) - set(found.entities) - set(found.outside) - set(found.entries)
        for gone in missing:
            found.outside[gone] = "unreadable"
    for target in referred - set(found.entities) - set(found.outside) - set(found.entries):
        found.outside[target] = "history"
    for target, why in list(found.outside.items()):
        if (
            target in found.run_refs
            and target not in found.value_refs | found.member_refs
            and why != "history"
        ):
            # Only a run read it: the run's record keeps it, and importing doesn't need it.
            found.outside[target] = "run"
        elif (
            target in found.ledger_refs
            and target not in found.value_refs | found.member_refs
            and why == "another-project"
        ):
            # Only a ledger's rows name it: they wait for it where it's imported (ADR 0378).
            found.outside[target] = "ledger"
    _files_and_runs(project, found)
    return found


def _in_document(part: Part, row: dict[str, Any]) -> set[uuid.UUID]:
    """What a history row's notebook document names: the records, files and runs of its
    mentions, record blocks, working tables and pins, which are text, not ``ref`` values."""
    f = part.fields.get(notebooks.BODY)
    body = row.get(notebooks.BODY)
    if f is None or f.removed or not notebook_references.is_document(body):
        return set()
    return notebook_references.named(body)


def _documents_named(project: Project, found: _Found, ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """Of what notebook documents name, the records, to follow as references are. The
    project's own files they name go, as a file field's do, and its finished runs, as the
    runs that made what goes do. Another project's stay there, and are listed as outside
    (:func:`_files_and_runs`)."""
    records = set(Entity.objects.filter(pk__in=ids).values_list("pk", flat=True))
    rest = ids - records
    if rest:
        found.files |= set(
            access.project_files(project).filter(pk__in=rest).values_list("pk", flat=True)
        )
        found.named_runs |= set(
            ActionRun.objects.filter(pk__in=rest, project=project).values_list("pk", flat=True)
        )
        found.named_other |= rest
    return records


def _files_and_runs(project: Project, found: _Found) -> None:
    """The files and runs named that don't go, each with why (ADR 0378): another project's,
    a run of this one that hadn't finished, or one only earlier revisions name. They're
    listed as outside, as a record is, so the gap shows where the bundle is imported; their
    readers there show them only once they're there and readable."""
    left = found.named_other - found.files - found.runs.keys()
    if not left:
        return
    for file_id in File.objects.filter(pk__in=left).values_list("pk", flat=True):
        why = "another-project" if file_id in found.named_now else "history"
        found.outside_other[file_id] = ("file", why)
    runs = ActionRun.objects.filter(pk__in=left - found.outside_other.keys())
    for run_id, project_id in runs.values_list("pk", "project_id"):
        if run_id not in found.named_now:
            why = "history"
        elif project_id == project.pk:
            why = "unfinished"
        else:
            why = "another-project"
        found.outside_other[run_id] = ("run", why)


def _entry_values(entry: Entity) -> dict[str, Any]:
    form = shape(entry.type)
    fields = form.entry_fields()
    values = entity_services.current_values(entity_services.specific(entry))
    return {n: v for n, v in values.items() if n in fields and not fields[n].removed}


def _entry_refs(entry: Entity, found: _Found) -> list[uuid.UUID]:
    """What an entry's values refer to (its files go; its references are entries too,
    whose records go if the project has its own), noted as current values."""
    fields = shape(entry.type).entry_fields()
    refs: list[uuid.UUID] = []
    for name, value in _entry_values(entry).items():
        f = fields[name]
        if f.is_rows:
            for cell, values in _cells(f, value, ("ref", "file")):
                if cell.type == "file":
                    found.files |= _uuids(values)
                else:
                    refs.extend(_uuids(values))
            continue
        kind = f.items.type if f.type == "list" and f.items is not None else f.type
        if kind == "file":
            found.files |= _uuids(value)
        elif kind == "ref":
            refs.extend(_uuids(value))
    found.value_refs |= set(refs)
    return refs


def _runs(project: Project, found: _Found) -> list[uuid.UUID]:
    """Takes in the project's finished runs that made or changed what's going, and gives
    the entities they read that haven't been looked at yet."""
    ids = set(
        RunEffect.objects.filter(entity_id__in=list(found.entities))
        .exclude(run_id__in=list(found.runs))
        .values_list("run_id", flat=True)
    ) | (found.named_runs - found.runs.keys())
    if not ids:
        return []
    runs = list(
        ActionRun.objects.filter(pk__in=ids, project=project, status__in=list(FINISHED))
        .exclude(jobs__state__in=list(_UNFINISHED_JOBS))
        .distinct()
    )
    if not runs:
        return []
    for run in runs:
        found.runs[run.pk] = run
    read = (
        set(
            RunInput.objects.filter(run_id__in=[r.pk for r in runs]).values_list(
                "entity_id", flat=True
            )
        )
        | set(
            RunInclusion.objects.filter(run_id__in=[r.pk for r in runs]).values_list(
                "entity_id", flat=True
            )
        )
        | set(
            Lineage.objects.filter(
                run_id__in=[r.pk for r in runs], entity_id__in=list(found.entities)
            ).values_list("parent_id", flat=True)
        )
    )
    found.run_refs |= read
    origin_files = ExternalOrigin.objects.filter(
        run_id__in=[r.pk for r in runs], entity_id__in=list(found.entities), file__isnull=False
    ).values_list("file_id", flat=True)
    found.files |= set(origin_files)
    # The files they read and made (ADR 0177), so each lists them there too: those that are
    # the project's, which its readers read. One only a record elsewhere held stays there.
    used = RunFile.objects.filter(
        run_id__in=[r.pk for r in runs], file__in=access.project_files(project).values("pk")
    ).values_list("file_id", flat=True)
    found.files |= set(used)
    return [i for i in read if i not in found.entities and i not in found.outside]


def _history(
    form: Shape, entity: uuid.UUID, *, through: int | None = None
) -> list[tuple[Part, dict[str, Any]]]:
    rows: list[tuple[Part, dict[str, Any]]] = []
    for part in form.parts:
        history = part.history._default_manager.filter(entity_id=entity)
        if through is not None:
            history = history.filter(revision__lte=through)
        rows.extend((part, row) for row in history.values())
    return sorted(rows, key=lambda r: r[1]["revision"])


#: How many records' histories are read together, and how many rows each of their
#: cursors holds at a time: what a bundle's writer holds doesn't grow with the project.
_RECORDS = 500
_ROWS = 100


class _Rows:
    """A query's rows, ordered by the entity they're of, taken an entity's at a time."""

    def __init__(self, rows: Iterator[Any], entity: Callable[[Any], uuid.UUID]) -> None:
        self._rows = rows
        self._entity = entity
        self._next = next(rows, None)

    def of(self, entity_id: uuid.UUID) -> list[Any]:
        """The rows of ``entity_id``: ask for each entity in the rows' order."""
        taken = []
        while self._next is not None and self._entity(self._next) == entity_id:
            taken.append(self._next)
            self._next = next(self._rows, None)
        return taken


def _with_history(
    entities: Iterable[Entity],
    *,
    revisions: bool = True,
    having: Callable[[Entity], bool] | None = None,
) -> Iterator[tuple[Entity, list[Revision], list[tuple[Part, dict[str, Any]]]]]:
    """Each of ``entities``, given in order of ID, with its revisions, if ``revisions``,
    and its history's rows as :func:`_history` gives them: ``having`` says which have any to
    read. A few hundred records' are read together, from cursors that each hold a fixed
    number of rows, and one record's history is held at a time."""
    for chunk in batched(entities, _RECORDS):
        read = [e for e in chunk if having is None or having(e)]
        of_table: dict[Any, list[uuid.UUID]] = {}
        for e in read:
            for part in shape(e.type).parts:
                of_table.setdefault(part.history, []).append(e.pk)
        with contextlib.ExitStack() as stack:

            def streamed(query: Any, entity: Callable[[Any], uuid.UUID]) -> _Rows:  # noqa: ANN401 - a query
                return _Rows(stack.enter_context(cursors.rows(query, _ROWS)), entity)

            made = (
                streamed(
                    Revision.objects.filter(entity_id__in=[e.pk for e in read]).order_by(
                        "entity_id", "number"
                    ),
                    lambda r: r.entity_id,
                )
                if revisions and read
                else None
            )
            tables = {
                history: streamed(
                    history._default_manager.filter(entity_id__in=ids)
                    .order_by("entity_id", "revision")
                    .values(),
                    lambda row: row["entity_id"],
                )
                for history, ids in of_table.items()
            }
            for e in chunk:
                if having is not None and not having(e):
                    yield e, [], []
                    continue
                rows = [
                    (part, row)
                    for part in shape(e.type).parts
                    for row in tables[part.history].of(e.pk)
                ]
                rows.sort(key=lambda r: r[1]["revision"])
                yield e, made.of(e.pk) if made is not None else [], rows


def _of(part: Part, row: dict[str, Any]) -> Iterator[tuple[Field, Any]]:
    """Each ref or file field of a history row, with its value; a list of rows' (ADR 0137)
    as each such row field with its values in every row."""
    for name, f in part.fields.items():
        if f.type in ("ref", "file") or (f.items is not None and f.items.type in ("ref", "file")):
            yield f, row.get(name)
        elif f.is_rows:
            yield from _cells(f, row.get(name), ("ref", "file"))


def _cells(f: Field, rows: Any, kinds: tuple[str, ...]) -> Iterator[tuple[Field, Any]]:  # noqa: ANN401 - JSON
    """A list of rows' fields of these kinds, each with its values in every row."""
    assert f.items is not None  # noqa: S101 - lists have items
    for name, cell in f.items.fields.items():
        if cell.type in kinds:
            yield cell, [r.get(name) for r in rows or () if isinstance(r, dict)]


def _named(part: Part, row: dict[str, Any]) -> Iterator[tuple[Field, Any]]:
    """Each field of a history row naming people (ADR 0122), with its value."""
    for name, f in part.fields.items():
        if names_people(f):
            yield f, row.get(name)
        elif f.is_rows:
            yield from _cells(f, row.get(name), ("person",))


def _uuids(value: Any) -> set[uuid.UUID]:  # noqa: ANN401 - a column's value
    if value is None:
        return set()
    if isinstance(value, list):
        return {v if isinstance(v, uuid.UUID) else uuid.UUID(str(v)) for v in value if v}
    return {value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))}


def _plugins(found: _Found) -> list[dict[str, Any]]:
    """Each plugin with types or extensions in the bundle, as installed."""
    types: dict[str, dict[str, Any]] = {}
    for type_name in sorted(found.entities.types()):
        for name in registry.effective(type_name).chain:
            t = registry.types()[name]
            types[name] = {
                "schema_version": t.schema_version,
                "units": quantity_units(t.fields),
            }
    extensions: dict[str, dict[str, Any]] = {}
    for e in registry.extensions():
        if e.adds_to in types:
            extensions.setdefault(e.plugin, {})[e.adds_to] = {"units": quantity_units(e.fields)}
    entries = {e["name"]: e for e in (registry.installed() or {}).get("plugins", ())}
    out = []
    for name, plugin in registry.plugins().items():
        mine = {k: v for k, v in types.items() if k.split(".", 1)[0] == name}
        if mine or name in extensions:
            sha = entries.get(name, {}).get("sha") or ""
            out.append(
                {
                    "name": name,
                    "version": plugin.version,
                    "sha": "" if sha == registry.LOCAL else sha,
                    "types": dict(sorted(mine.items())),
                    "extensions": dict(sorted(extensions.get(name, {}).items())),
                }
            )
    return out


def type_lines(type_names: Iterable[str]) -> Iterator[dict[str, Any]]:
    """``types.ndjson``'s lines (ADR 0415): each of the types, as this deployment's compiled
    declarations have it, with each table its records' history names."""
    for name in sorted(type_names):
        form = shape(name)
        yield declarations.describe(form.entity_type, [(p.name, p.fields) for p in form.parts])


# --- Lines --------------------------------------------------------------------------------------


def _json(value: Any) -> Any:  # noqa: ANN401 - a column's value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, list):
        return [_json(v) for v in value]
    if isinstance(value, dict):
        # A list's row (ADR 0137).
        return {k: _json(v) for k, v in value.items()}
    return value


def _people(people: Iterable[uuid.UUID]) -> Iterator[dict[str, Any]]:
    """Each person, and how this deployment knows them (ADR 0382): what its identity
    provider vouched for, so where they're imported can tell who they are there."""
    from allauth.socialaccount.models import SocialAccount

    from iki_server.accounts.models import IdentityProvider
    from iki_server.setup.models import PersonalPasskey

    users = list(
        User.objects.filter(pk__in=people).select_related("email_verified_by").order_by("pk")
    )
    pks = [u.pk for u in users]
    providers = {p.provider_id: p for p in IdentityProvider.objects.all()}
    enabled = next((p for p in providers.values() if p.is_enabled), None)
    accounts: dict[uuid.UUID, list[SocialAccount]] = {}
    for account in SocialAccount.objects.filter(user_id__in=pks).order_by("pk"):
        accounts.setdefault(account.user_id, []).append(account)
    owners = set(
        PersonalPasskey.objects.filter(owner_id__in=pks).values_list("owner_id", flat=True)
    )
    for user in users:
        yield _identified(user, accounts.get(user.pk, []), providers, enabled, user.pk in owners)


def _person(user: User) -> dict[str, Any]:
    return {
        "id": str(user.pk),
        "kind": "service" if user.kind == Kind.SERVICE else "person",
        "email": user.email,
        "name": user.name,
    }


def _identified(
    user: User,
    accounts: list[Any],
    providers: dict[str, Any],
    enabled: Any,  # noqa: ANN401 - the enabled IdentityProvider, or None
    passkey_owner: bool,
) -> dict[str, Any]:
    """A person's line, with what vouches for who they are (ADR 0382)."""
    line = _person(user)
    if user.kind == Kind.SERVICE:
        return line
    if user.is_placeholder:
        # Who its source knew them as, passed on as that source vouched for it.
        known = user.imported_identity
        line["email"] = known.get("email") or user.email
        for key in ("email_verified_by", "email_typed", "identities"):
            if known.get(key):
                line[key] = known[key]
        return line
    if user.email_verified_by is not None:
        line["email_verified_by"] = {
            "issuer": user.email_verified_by.issuer,
            "protocol": user.email_verified_by.protocol,
        }
    elif passkey_owner:
        line["email_typed"] = True
    identities: dict[tuple[str, str], dict[str, Any]] = {}

    def at(issuer: str, protocol: str) -> dict[str, Any]:
        return identities.setdefault(
            (issuer, protocol), {"issuer": issuer, "protocol": protocol, "ids": []}
        )

    from iki_server.accounts import linking

    for account in accounts:
        provider = providers.get(account.provider)
        if provider is None or not account.uid:
            continue
        found = at(provider.issuer, provider.protocol)
        ids = {str(account.uid)}
        if not provider.is_saml:
            data = account.extra_data or {}
            claims = {**data.get("id_token", {}), **data.get("userinfo", {}), "sub": account.uid}
            ids |= linking.from_oidc(claims, provider).ids
        found["ids"] = sorted({*found["ids"], *ids})
    if enabled is not None and (user.scim_external_id or user.scim_user_name):
        found = at(enabled.issuer, "scim")
        if user.scim_external_id:
            found["ids"] = sorted({*found["ids"], user.scim_external_id})
        if user.scim_user_name:
            found["user_name"] = user.scim_user_name
    kept = [
        {**i, "ids": i["ids"][:10]} for i in identities.values() if i["ids"] or i.get("user_name")
    ]
    if kept:
        line["identities"] = kept[:20]
    return line


def _agent(agent: Agent) -> dict[str, Any]:
    return {
        "id": str(agent.pk),
        "key": agent.key,
        "client_id": agent.client_id,
        "client_name": agent.client_name,
        "grant": _json(agent.grant),
        "session": agent.session,
        "software": agent.software,
        "model": agent.model,
        "first_seen_at": agent.first_seen_at.isoformat(),
    }


def _file(f: File) -> dict[str, Any]:
    blob = f.blob
    return {
        "id": str(f.pk),
        "name": f.name,
        "media_type": f.media_type,
        "created_at": f.created_at.isoformat(),
        "created_by": _json(f.created_by_id),
        "agent": _json(f.agent_id),
        "sha256": blob.sha256,
        "size": blob.size,
        "registered": (
            {"uri": blob.storage_uri, "version": blob.object_version}
            if blob.registered_external
            else None
        ),
        "acquired": (
            {"on": f.acquired_on.isoformat(), "at": f.acquired_at, "source": f.acquired_from}
            if f.acquired_on is not None
            else None
        ),
        # What it states about its instrument and read groups, as read when added (ADR 0224).
        "facts": f.facts,
        "read_groups": f.read_groups,
    }


def _entity(
    entity: Entity,
    revisions: list[Revision],
    rows: list[tuple[Part, dict[str, Any]]],
    names: FieldNames | None = None,
) -> dict[str, Any]:
    names = names or FieldNames.for_type(entity.type, entry=entity.registry_id is not None)
    return {
        "id": str(entity.pk),
        "type": entity.type,
        "hrid": entity.hrid,
        "created_at": entity.created_at.isoformat(),
        "created_by": _json(entity.created_by_id),
        "archived_at": _json(entity.archived_at),
        "has_been_locked": entity.has_been_locked,
        **({"entry": str(entity.entry_id)} if entity.entry_id is not None else {}),
        "revisions": [_revision(r, names) for r in revisions],
        "history": _history_lines(rows),
    }


def _revision(r: Revision, names: FieldNames) -> dict[str, Any]:
    """A revision, an entity's or a registry entry's: who made it, when, how and why. Its
    fields and state field are named as it was written (ADR 0148), and ``renamed`` maps each
    name a plugin's migration has renamed since to its name now (``names``), as its record's
    history and values name it: so an import names them as the type does there, whose schema
    is this one's. A record's first, of an entry its identity found, keeps the identity as
    given (``submitted``, ADR 0138); a record that moved names the entry it held before
    (``moved_from``, ADR 0115)."""
    written = [*r.changed_fields, *([r.state_field] if r.state_field else [])]
    renamed = {
        name: now for name in written if (now := names.current(name, r.history_seen)) != name
    }
    return {
        "id": str(r.pk),
        "number": r.number,
        "kind": r.kind,
        "changed_fields": list(r.changed_fields),
        "user": _json(r.user_id),
        "user_name": r.user_name,
        "user_email": r.user_email,
        "project_name": r.project_name,
        "via": r.via,
        "client": r.client,
        "agent": _json(r.agent_id),
        "reason": r.reason,
        **({"date_rules": r.date_rules} if r.date_rules else {}),
        "created_at": r.created_at.isoformat(),
        **(
            {"state": {"field": r.state_field, "from": r.state_from, "to": r.state_to}}
            if r.state_field
            else {}
        ),
        **({"signatures": [str(i) for i in r.signatures]} if r.signatures else {}),
        **({"renamed": renamed} if renamed else {}),
        **({"submitted": _json(r.submitted)} if r.submitted is not None else {}),
        **({"moved_from": str(r.moved_from_id)} if r.moved_from_id is not None else {}),
    }


def _history_lines(rows: list[tuple[Part, dict[str, Any]]]) -> list[dict[str, Any]]:
    """Each table's values at each revision that changed it, as history keeps them."""
    return [
        {
            "table": part.name,
            "revision": row["revision"],
            "values": {name: _json(row.get(name)) for name in part.fields},
        }
        for part, row in rows
    ]


def _withdrawal_of(signature: Signature) -> Withdrawal | None:
    try:
        return signature.withdrawal
    except Withdrawal.DoesNotExist:
        return None


def _signature(s: Signature) -> dict[str, Any]:
    """An electronic signature (ADR 0126), as it was signed: ``iki bundle verify`` checks
    it against the bundle's own history, offline, through ``since``: what was done to its
    record's history after it was signed (ADR 0148), as this deployment's signing key
    vouches."""
    withdrawn = _withdrawal_of(s)
    return {
        "id": str(s.pk),
        "record": str(s.entity_id),
        "revision": s.revision,
        "entry_revision": s.entry_revision,
        "field": s.field,
        "state": s.state,
        "index": s.index,
        "meaning": s.meaning,
        "signer": str(s.signer_id),
        "signed_at": s.signed_at.isoformat(),
        "deployment": s.deployment,
        "key": s.key,
        "document": s.document,
        "signature": proof.b64(bytes(s.signature)),
        "content": s.content,
        "since": _since(s),
        "withdrawn": (
            {
                "by": str(withdrawn.by_id),
                "reason": withdrawn.reason,
                "at": withdrawn.withdrawn_at.isoformat(),
            }
            if withdrawn is not None
            else None
        ),
    }


def _since(s: Signature) -> dict[str, str] | None:
    """What was done to its record's history since it was signed, in order (ADR 0148):
    plugins' migrations here, and for an imported one what it was read through when it
    came, vouched for by this deployment's signing key. None if nothing was, or if what's
    recorded here isn't what this deployment signed: then the bundle's history fails its
    check, as the record's does here."""
    from iki_server.signatures import services as signatures

    try:
        changes = signatures.since(s, s.entity)
    except proof.Unexplained:
        return None
    of = {"id": s.pk, "record": s.entity_id, "revision": s.revision}
    return signatures.read_through(of, changes) or None


def _keys_of(line: dict[str, Any]) -> set[str]:
    """The keys a signature's line names: its own, and the one vouching for ``since``. The
    bundle lists each with the deployment this one trusts it as (``signing_keys``), signed
    into ``bundle.json``, so as trusted as the bundle."""
    return {line["key"], *([line["since"]["key"]] if line["since"] else [])}


@dataclass
class _Named:
    """Whom the lines named so far, as they're written, and how many revisions of records
    they held."""

    people: set[uuid.UUID | None] = field(default_factory=set)
    agents: set[uuid.UUID | None] = field(default_factory=set)
    revisions: int = 0


#: The NDJSON members every bundle has, in the order ``bundle.json`` lists them, before
#: the optional members' (ADR 0378) and ``contents.ndjson``.
_MEMBERS = (
    declarations.MEMBER,
    "people.ndjson",
    "agents.ndjson",
    "files.ndjson",
    "entries.ndjson",
    "entry-history.ndjson",
    "entities.ndjson",
    "entity-history.ndjson",
    "outside.ndjson",
    "runs.ndjson",
    "signatures.ndjson",
)


def _entity_lines(
    found: _Found, amendments: dict[uuid.UUID, Any], named: _Named
) -> Iterator[dict[str, Any]]:
    """Each entity going, in order of ID, with its revisions and history, read as it's
    written: who made its revisions are noted in ``named``."""
    entities = found.entities.read(sorted(found.entities))
    names = _Names()
    with cursors.consuming(_with_history(entities)) as streamed:
        for e, revisions, rows in streamed:
            named.revisions += len(revisions)
            named.people.update(r.user_id for r in revisions)
            named.agents.update(r.agent_id for r in revisions)
            chain = amendments.get(e.pk)
            yield {
                **_entity(e, revisions, rows, names.of(e.type)),
                **({"amendment_chain": _json(asdict(chain))} if chain is not None else {}),
            }


def _entry_lines(found: _Found, kept: set[uuid.UUID], named: _Named) -> Iterator[dict[str, Any]]:
    """Each registry entry going, in order of ID, with its history if it goes
    (:func:`_entry_histories`): who registered it and made its revisions are noted in
    ``named``."""
    entries = found.entries.read(sorted(found.entries))
    names = _Names()
    with cursors.consuming(_with_history(entries, having=lambda e: e.pk in kept)) as streamed:
        for e, revisions, rows in streamed:
            if e.pk not in kept:
                yield _entry(e)
                continue
            named.people.add(e.created_by_id)
            named.people.update(r.user_id for r in revisions)
            named.agents.update(r.agent_id for r in revisions)
            yield _entry(e, (revisions, rows), names.of(e.type, entry=True))


@dataclass
class _Names:
    """Each type's field renames (:class:`FieldNames`), read once for every record of it."""

    read: dict[tuple[str, bool], FieldNames] = field(default_factory=dict)

    def of(self, type_name: str, *, entry: bool = False) -> FieldNames:
        key = (type_name, entry)
        if key not in self.read:
            self.read[key] = FieldNames.for_type(type_name, entry=entry)
        return self.read[key]


def _entry(
    entry: Entity,
    history: tuple[list[Revision], list[tuple[Part, dict[str, Any]]]] | None = None,
    names: FieldNames | None = None,
) -> dict[str, Any]:
    """A registry entry the bundle's records are of: its identity, derived values and facts,
    which an import registers, or finds registered, in its project's registry; and its
    history, if it goes (:func:`_entry_histories`), as an entity's goes (ADR 0378)."""
    line: dict[str, Any] = {
        "id": str(entry.pk),
        "type": entry.type,
        "hrid": entry.hrid,
        "values": {n: _json(v) for n, v in sorted(_entry_values(entry).items())},
    }
    if history is not None:
        revisions, rows = history
        line.update(
            created_at=entry.created_at.isoformat(),
            created_by=_json(entry.created_by_id),
            revisions=[
                _revision(r, names or FieldNames.for_type(entry.type, entry=True))
                for r in revisions
            ],
            history=_history_lines(rows),
        )
    return line


def _entry_histories(project: Project, found: _Found) -> set[uuid.UUID]:
    """The registry entries whose history goes with them (ADR 0378), by ID: their
    revisions and their tables' rows, as an entity's go. The files their past values named
    go too, and the people they named, and what else they referred to is listed as outside,
    as an entity's history's is. The history is read here a record's at a time and not
    kept: :func:`_entry_lines` reads it again as it writes it.

    An entry goes without its history, as before, when the history isn't the project's to
    give:

    - a lab list's option (ADR 0270) goes by its code: its history is its curators', of a
      list the deployment configures, and the importing registry's list has its own;
    - a superseded entry: an import registers an identity afresh, never one superseded;
    - an entry with a revision made through another project: who made that, and when, is
      told only to that project (ADR 0115), and a bundle tells no more than its project's
      readers are told."""
    ids = [
        pk
        for pk, entry in found.entries.items()
        if entry.superseded_by_id is None and not registry.is_lab_list(entry.type)
    ]
    if not ids:
        return set()
    withheld = set(
        Revision.objects.filter(entity_id__in=ids)
        .exclude(entity_services.disclosing([project.pk]))
        .values_list("entity_id", flat=True)
        .distinct()
    )
    kept = set(
        Revision.objects.filter(entity_id__in=set(ids) - withheld)
        .values_list("entity_id", flat=True)
        .distinct()
    )
    referred: set[uuid.UUID] = set()
    entries = found.entries.read(sorted(kept))
    with cursors.consuming(_with_history(entries, revisions=False)) as streamed:
        for _, _, rows in streamed:
            for part, values in rows:
                found.named |= {p for _, value in _named(part, values) for p in _uuids(value)}
                for f, value in _of(part, values):
                    if f.type == "file" or (f.items is not None and f.items.type == "file"):
                        found.files |= _uuids(value)
                    else:
                        referred |= _uuids(value)
    for target in referred - set(found.entities) - set(found.outside) - set(found.entries):
        found.outside[target] = "history"
    return kept


#: How many runs' lines are read and written together.
_RUNS = 100


def _run_lines(found: _Found) -> Iterator[dict[str, Any]]:
    """Each run, with what it read, its attempts and their logs, and what it did to what's
    going, oldest first: read a few runs at a time (:data:`_RUNS`)."""
    if not found.runs:
        return
    ordered = list(
        ActionRun.objects.filter(pk__in=list(found.runs))
        .order_by("created_at", "id")
        .values_list("pk", flat=True)
    )
    for chunk in batched(ordered, _RUNS):
        yield from _run_chunk(found, list(chunk))


def _run_chunk(found: _Found, ids: list[uuid.UUID]) -> list[dict[str, Any]]:
    """The lines of the runs ``ids``, in that order."""
    going = found.entities
    order = {pk: n for n, pk in enumerate(ids)}
    runs = sorted(
        ActionRun.objects.filter(pk__in=ids).select_related(
            "batch", "workflow", "reused_from", "reproduces", "follows", "approval", "consent"
        ),
        key=lambda run: order[run.pk],
    )
    inputs: dict[uuid.UUID, list[dict[str, Any]]] = {}
    read = list(RunInput.objects.filter(run_id__in=ids).order_by("run_id", "name", "position"))
    through = list(
        RunInclusion.objects.filter(run_id__in=ids).order_by(
            "run_id", "input", "position", "field", "index"
        )
    )
    entries = _entry_pins([*read, *through])
    for i in read:
        inputs.setdefault(i.run_id, []).append(
            {
                "name": i.name,
                "position": i.position,
                "entity": str(i.entity_id),
                "revision": i.revision,
                **({"entry": entries[i]} if i in entries else {}),
            }
        )
    # What their inputs' references named (ADR 0105): only runs that read any have them.
    included: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for c in through:
        included.setdefault(c.run_id, []).append(
            {
                "input": c.input,
                **(
                    {"covered_materials": c.covered_materials}
                    if c.covered_materials is not None
                    else {}
                ),
                "position": c.position,
                "field": c.field,
                "index": c.index,
                "entity": str(c.entity_id),
                "revision": c.revision,
                **({"entry": entries[c]} if c in entries else {}),
            }
        )
    effects: dict[uuid.UUID, list[dict[str, Any]]] = {}
    made = [
        e for e in RunEffect.objects.filter(run_id__in=ids).order_by("id") if e.entity_id in going
    ]
    # The revisions each made of its record's registry entry (ADR 0115), by number and ID.
    entry_ids = {
        (entry, number): str(pk)
        for entry, number, pk in Revision.objects.filter(
            entity_id__in={e.entry_id for e in made if e.entry_revisions},
            number__in={n for e in made for n in e.entry_revisions},
        ).values_list("entity_id", "number", "pk")
    }
    for e in made:
        effects.setdefault(e.run_id, []).append(
            {
                "entity": str(e.entity_id),
                "kind": e.kind,
                "revision": e.revision,
                **(
                    {
                        "entry": {
                            "id": str(e.entry_id),
                            "revisions": [
                                {"revision": n, "revision_id": entry_ids[e.entry_id, n]}
                                for n in e.entry_revisions
                                if (e.entry_id, n) in entry_ids
                            ],
                        }
                    }
                    if e.entry_id is not None
                    else {}
                ),
            }
        )
    lineage: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for row in Lineage.objects.filter(run_id__in=ids).order_by("id"):
        if row.entity_id not in going:
            continue
        lineage.setdefault(row.run_id, []).append(
            {
                "entity": str(row.entity_id),
                "parent": str(row.parent_id),
                "parent_revision": row.parent_revision,
                "input": row.input,
            }
        )
    origins: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for o in ExternalOrigin.objects.filter(run_id__in=ids).order_by("id"):
        if o.entity_id not in going:
            continue
        origins.setdefault(o.run_id, []).append(
            {
                "entity": str(o.entity_id),
                "revision": o.revision,
                "source": o.source,
                "identifier": o.identifier,
                "version": o.version,
                "url": o.url,
                "retrieved_at": _json(o.retrieved_at),
                "sha256": o.sha256,
                "file": _json(o.file_id),
                "made": o.made,
                "created_at": o.created_at.isoformat(),
            }
        )
    made_with: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for m in EntityMaking.objects.filter(run_id__in=ids, by=MadeBy.IKI).order_by("id"):
        if m.entity_id not in going:
            continue
        made_with.setdefault(m.run_id, []).append(
            {
                "entity": str(m.entity_id),
                "software": m.software,
                "version": m.version,
                "created_at": m.created_at.isoformat(),
            }
        )
    # The files each read or made, and how, of those going (ADR 0177).
    used: dict[uuid.UUID, list[dict[str, str]]] = {}
    for f in RunFile.objects.filter(run_id__in=ids).order_by("run_id", "file_id", "role"):
        if f.file_id not in found.files:
            continue
        used.setdefault(f.run_id, []).append({"file": str(f.file_id), "role": f.role})
    attempts: dict[uuid.UUID, list[dict[str, Any]]] = {}
    # Each attempt's output, as its command sent it: one that parked on an outside API's job
    # (ADR 0130) has its own, and the attempt that resumed it the results.
    outputs = {o.job_id: o for o in RunOutput.objects.filter(run_id__in=ids)}
    # An imported run's attempts resumed as they did where it ran, as its import kept.
    kept = {run.pk: run.imported.get("resumed", {}) for run in runs if run.imported}
    for job in (
        Job.objects.filter(run_id__in=ids)
        .select_related("worker", "resumed_from__job", "resumes__job")
        .order_by("attempt", "id")
    ):
        output = outputs.get(job.pk)
        log = "".join(
            JobLog.objects.filter(job=job).order_by("offset").values_list("text", flat=True)
        )
        attempts.setdefault(job.run_id, []).append(
            {
                "id": str(job.pk),
                "attempt": job.attempt,
                "state": job.state,
                "tier": job.tier,
                "environment": job.environment,
                "environment_build": job.environment_build,
                "resources": job.resources,
                "worker": job.worker.name if job.worker is not None else "",
                # Whose own computer ran it, before self-hosted workers (ADR 0112).
                "owner": None,
                "volumes": job.volumes,
                # The names of the secrets its worker was given (ADR 0054), and the labels
                # its worker had when it leased it.
                "secrets": job.secrets,
                "worker_labels": job.worker_labels,
                **_resumed(job, kept.get(job.run_id, {})),
                "queued_at": job.queued_at.isoformat(),
                "started_at": _json(job.started_at),
                "finished_at": _json(job.finished_at),
                "error": job.error,
                "log": log,
                # Bytes its worker sent: past the limit they're counted, not kept.
                "log_size": max(job.log_size, len(log.encode())),
                "output": (
                    {"document": output.document, "received_at": output.received_at.isoformat()}
                    if output is not None
                    else None
                ),
            }
        )
    # What its outside APIs said they were and answered (ADR 0130): only runs that called any.
    calls: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for a in ApiCall.objects.filter(run_id__in=ids).order_by("id"):
        calls.setdefault(a.run_id, []).append(
            {
                "job": str(a.job_id),
                "kind": a.kind,
                "api": a.api,
                "host": a.host,
                "method": a.method,
                "path": a.path,
                "status": a.status,
                "error": a.error,
                "started_at": a.started_at.isoformat(),
                "duration_ms": a.duration_ms,
                "request_bytes": a.request_bytes,
                "response_bytes": a.response_bytes,
                "request_sha256": a.request_sha256,
                "response_sha256": a.response_sha256,
                "model": a.model,
                "version": a.version,
                "parameters": a.parameters,
                "usage": a.usage,
                **(
                    {"cost": {"amount": format(a.cost, "f"), "currency": a.currency}}
                    if a.cost is not None
                    else {}
                ),
            }
        )
    return [
        _run(
            run,
            inputs=inputs.get(run.pk, []),
            **({"included": included[run.pk]} if run.pk in included else {}),
            effects=effects.get(run.pk, []),
            lineage=lineage.get(run.pk, []),
            origins=origins.get(run.pk, []),
            files=used.get(run.pk, []),
            **({"made_with": made_with[run.pk]} if run.pk in made_with else {}),
            **({"api_calls": calls[run.pk]} if run.pk in calls else {}),
            attempts=attempts.get(run.pk, []),
        )
        for run in runs
    ]


def _resumed(job: Job, kept: dict[str, dict[str, int | None]]) -> dict[str, int | None]:
    """Which earlier attempt's work an attempt carried on: the one whose checkpoint it
    resumed from (ADR 0069), and the one that parked on an outside API's job it resumes
    (ADR 0130), by attempt number, or None. An imported run's, as its import kept them."""
    if str(job.attempt) in kept:
        said = kept[str(job.attempt)]
        return {"resumed_from": said.get("resumed_from"), "resumes": said.get("resumes")}
    return {
        "resumed_from": job.resumed_from.job.attempt if job.resumed_from is not None else None,
        "resumes": job.resumes.job.attempt if job.resumes is not None else None,
    }


def _entry_pins(rows: list[RunInput | RunInclusion]) -> dict[Any, dict[str, Any]]:
    """For each input or inclusion that read a record of a registry entry (ADR 0115): the
    entry it read, as the record named it then, at the revision it read, by number and by
    the revision's ID. An import maps the ID to the entry's history there."""
    pinned = [r for r in rows if r.entry_revision is not None]
    if not pinned:
        return {}
    records = Entity.objects.in_bulk({r.entity_id for r in pinned})
    found = entity_services.entries_at(
        [(records[r.entity_id], r.revision, r.entry_revision) for r in pinned]
    )
    wanted = {at for at in found if at is not None}
    ids = {
        (entry, number): pk
        for entry, number, pk in Revision.objects.filter(
            entity_id__in={entry for entry, _ in wanted},
            number__in={number for _, number in wanted},
        ).values_list("entity_id", "number", "pk")
        if (entry, number) in wanted
    }
    return {
        row: {"id": str(at[0]), "revision": at[1], "revision_id": str(ids[at])}
        for row, at in zip(pinned, found, strict=True)
        if at is not None and at in ids
    }


def _origin(run: ActionRun) -> dict[str, Any] | None:
    """Where a run this deployment imported ran (ADR 0096), as the import kept it: the
    deployment, by label and ID, and its HRID there; the deployments it came through, each
    with its HRID there; what it read, through references and as parents, that didn't
    come here; what it was tied to and who approved and agreed to it there, by name; each
    attempt's worker there; and the entry revisions it read that no history here holds. So
    a bundle of it from here carries the facts its first bundle did. None for a run that
    ran here."""
    kept = run.imported
    if not kept:
        return None
    return {
        "deployment": kept["from"],
        "deployment_id": kept.get("deployment_id", ""),
        "hrid": kept["hrid"],
        "through": kept.get("through", []),
        "linked": kept["linked"],
        "approval": kept.get("approval"),
        "consent": kept.get("consent"),
        "inputs": kept.get("inputs", []),
        "included": kept.get("included", []),
        "lineage": kept.get("lineage", []),
        "unpinned": kept.get("unpinned", []),
        "workers": kept.get("workers", {}),
    }


def _run(run: ActionRun, **parts: list[dict[str, Any]]) -> dict[str, Any]:
    approval = run.approval
    workflow = run.workflow
    consent = run.consent
    agreed = (
        {
            "consent": {
                "given_by": _json(consent.given_by_id),
                "via": consent.via,
                "client": consent.client,
                "agent": _json(consent.agent_id),
                "statements": consent.statements,
                "given_at": consent.given_at.isoformat(),
            }
        }
        if consent is not None
        else {}
    )
    return {
        "id": str(run.pk),
        "hrid": run.hrid,
        "action": run.action,
        "plugin_version": run.plugin_version,
        "plugin_sha": run.plugin_sha,
        "spec": run.spec,
        # How its spec is written: None for a run from before the marker.
        "format_version": run.format_version,
        **({"reference_mask": run.reference_mask} if run.reference_mask else {}),
        "requested_by": _json(run.requested_by_id),
        "via": run.via,
        "client": run.client,
        "agent": _json(run.agent_id),
        "reason": run.reason,
        "tier": run.tier,
        "environment": run.environment,
        # The digest-pinned image it ran in, if the deployment supplied one: never the
        # secret it was pulled with.
        "environment_image": run.environment_image,
        "params": run.params,
        "plugin_settings": run.plugin_settings,
        **({"calendar": run.calendar} if run.calendar is not None else {}),
        "seed": run.seed,
        "status": run.status,
        "created_at": run.created_at.isoformat(),
        "started_at": _json(run.started_at),
        "finished_at": _json(run.finished_at),
        "error": run.error,
        "timeout": run.timeout,
        "max_attempts": run.max_attempts,
        "retry_on": run.retry_on,
        "reproduction": run.reproduction,
        "linked": {
            "batch": _ref(run.batch),
            "workflow": (
                {"id": str(workflow.pk), "hrid": workflow.hrid, "step": run.workflow_step}
                if workflow is not None
                else None
            ),
            "reused_from": _ref(run.reused_from),
            "reproduces": _ref(run.reproduces),
            # The run whose results a calculation's run works out from (ADR 0310).
            "follows": _ref(run.follows),
        },
        "approval": (
            {
                "state": approval.state,
                "requested_by": _json(approval.requested_by_id),
                "agent": _json(approval.agent_id),
                "client": approval.client,
                "created_at": approval.created_at.isoformat(),
                "decided_by": _json(approval.decided_by_id),
                "decided_at": _json(approval.decided_at),
                "note": approval.note,
            }
            if approval is not None
            else None
        ),
        **agreed,
        "origin": _origin(run),
        **parts,
    }


def _ref(row: Any) -> dict[str, str] | None:  # noqa: ANN401 - a batch or a run
    return {"id": str(row.pk), "hrid": row.hrid} if row is not None else None


def _run_people(runs: Iterable[dict[str, Any]]) -> set[uuid.UUID]:
    found = {r["requested_by"] for r in runs} | {
        p
        for r in runs
        if r["approval"]
        for p in (r["approval"]["requested_by"], r["approval"]["decided_by"])
    }
    return {uuid.UUID(p) for p in found if p}


def _run_agents(runs: Iterable[dict[str, Any]]) -> set[uuid.UUID]:
    found = {r["agent"] for r in runs} | {r["approval"]["agent"] for r in runs if r["approval"]}
    # Where an imported run ran, the agents that asked for its approval and its consent.
    found |= {
        said["agent"]
        for r in runs
        if r["origin"]
        for said in (r["origin"]["approval"], r["origin"]["consent"])
        if said
    }
    return {uuid.UUID(a) for a in found if a}


def _outside_lines(found: _Found, by: User) -> list[dict[str, Any]]:
    """``outside.ndjson``: the records, files and runs named that don't go, by ID."""
    lines = [_outside(i, why, by) for i, why in found.outside.items()]
    files = {i for i, (kind, _) in found.outside_other.items() if kind == "file"}
    readable_files = dict(access.readable_files(by).filter(pk__in=files).values_list("pk", "name"))
    from iki_server.runs.services import visible_runs

    run_ids = found.outside_other.keys() - files
    readable_runs = dict(visible_runs(by).filter(pk__in=run_ids).values_list("pk", "hrid"))
    for i, (kind, why) in found.outside_other.items():
        shown = (readable_files if kind == "file" else readable_runs).get(i)
        if shown is None and why == "another-project":
            why = "unreadable"
        lines.append(
            {
                "id": str(i),
                "kind": kind,
                # A file goes by its name, a run by its HRID: only if the exporter reads it.
                "hrid": shown if kind == "run" else None,
                "name": shown if kind == "file" else None,
                "type": None,
                "revision": None,
                "why": why,
            }
        )
    return sorted(lines, key=lambda line: line["id"])


def _outside(entity_id: uuid.UUID, why: str, by: User) -> dict[str, Any]:
    entity = access.visible(by).filter(pk=entity_id).only("hrid", "type", "revision").first()
    if entity is None and why == "another-project":
        why = "unreadable"
    return {
        "id": str(entity_id),
        "kind": "record",
        "hrid": entity.hrid if entity else None,
        "name": None,
        "type": entity.type if entity else None,
        # The revision it was at as the bundle was made, which a reader here can compare.
        "revision": entity.revision if entity else None,
        "why": why,
    }


# --- The archive --------------------------------------------------------------------------------


def _write_lines(path: Path, name: str, rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Writes a member's lines, and gives its entry in ``bundle.json``'s members."""
    return _write_counted(path, name, rows)[0]


def _line(row: dict[str, Any]) -> bytes:
    return json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def _line_record(row: dict[str, Any]) -> str:
    """Identify a row without including its contents in a failed export or move."""
    for key in ("hrid", "record", "entity", "id", "qualified", "sha256", "app", "type"):
        if isinstance(value := row.get(key), str) and value:
            return f" for {value}"
    return ""


class _Lines:
    """An NDJSON member as it's written: each line within the reader's limit, hashed as
    it goes."""

    def __init__(self, path: Path, name: str) -> None:
        self.name = name
        self.stream = path.open("wb")
        self.sha = hashlib.sha256()
        self.size = self.count = 0
        self.spooled = _spooled.get()

    def add(self, row: dict[str, Any], about: str | None = None) -> None:
        """Writes ``row``; ``about`` names what it's of in a refusal, if not the row."""
        line = _line(row)
        if len(line) > reading.LINE_LIMIT:
            raise ExportError(
                f"Line {self.count + 1:,} of {self.name}"
                f"{_line_record(row) if about is None else about} would be "
                f"{len(line):,} bytes. The limit is {reading.LINE_LIMIT:,} bytes."
            )
        if self.spooled is not None:
            self.spooled.add(len(line))
        self.sha.update(line)
        self.size += len(line)
        self.count += 1
        self.stream.write(line)

    @property
    def listed(self) -> dict[str, Any]:
        """Its entry in ``bundle.json``'s members."""
        return {"path": self.name, "sha256": self.sha.hexdigest(), "size": self.size}

    def close(self) -> None:
        self.stream.close()


def _write_counted(
    path: Path, name: str, rows: Iterable[dict[str, Any]]
) -> tuple[dict[str, Any], int]:
    """:func:`_write_lines`, and how many lines it wrote."""
    with cursors.consuming(rows) as source, contextlib.closing(_Lines(path, name)) as lines:
        for row in source:
            lines.add(row)
    return lines.listed, lines.count


def _write_records(work: Path, name: str, rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Writes records, each with its ``revisions`` and ``history`` as :func:`_entity` or
    :func:`_entry` gives them, to ``name`` and the member of their history (ADR 0397): the
    record's line without them, then a line for each revision, with the values of the
    tables it changed. Gives both members' entries in ``bundle.json``'s members."""
    history = reading.HISTORY[name]
    with (
        cursors.consuming(rows) as source,
        contextlib.closing(_Lines(work / name, name)) as records,
        contextlib.closing(_Lines(work / history, history)) as revisions,
    ):
        for row in source:
            line, lines = _history_lines_of(row, required=name == "entities.ndjson")
            records.add(line)
            for revision in lines:
                revisions.add(
                    revision, f" for {row['hrid']}, revision {revision['revision']['number']}"
                )
    return [records.listed, revisions.listed]


def _history_lines_of(
    record: dict[str, Any], *, required: bool
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """A record's line without its history, and a line for each of its revisions, 1 first:
    the reader's, which is refused unless they're numbered from 1 without a gap and every
    table's values are of one of them. An entry whose history doesn't go has none."""
    line = {k: v for k, v in record.items() if k not in ("revisions", "history")}
    if "revisions" not in record and not required:
        return line, []
    tables: dict[int, list[dict[str, Any]]] = {}
    for h in record["history"]:
        tables.setdefault(int(h["revision"]), []).append(
            {"table": h["table"], "values": h["values"]}
        )
    revisions = sorted(record["revisions"], key=lambda r: int(r["number"]))
    if not revisions or [int(r["number"]) for r in revisions] != list(range(1, len(revisions) + 1)):
        raise ExportError(f"{record['hrid']}'s revisions aren't numbered from 1 without a gap.")
    lines = [
        {"record": record["id"], "revision": r, "tables": tables.pop(int(r["number"]), [])}
        for r in revisions
    ]
    if tables:
        raise ExportError(
            f"{record['hrid']}'s history has values for revision {min(tables)}, which it "
            "hasn't got."
        )
    return line, lines


def _blob_path(sha256: str) -> str:
    return f"blobs/sha256/{sha256}"


def _info(name: str, size: int) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.size = size
    info.mode = 0o644
    info.mtime = 0
    return info


class _Checked(io.RawIOBase):
    """A blob's bytes as storage gives them, hashed as they're read."""

    def __init__(self, body: IO[bytes]) -> None:
        self.body = body
        self.sha = hashlib.sha256()

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        chunk = self.body.read(size if size >= 0 else CHUNK)
        self.sha.update(chunk)
        return chunk


def _add_blob(tar: tarfile.TarFile, blob: Blob) -> None:
    body = storage.open_object(blob.storage_uri, blob.object_version)
    checked = _Checked(body)
    tar.addfile(_info(_blob_path(blob.sha256), blob.size), checked)
    if checked.sha.hexdigest() != blob.sha256:
        raise ExportError(
            f"The bytes stored for {blob.sha256[:12]} don't match its SHA-256, so it can't go: "
            "tell your administrator."
        )


def _member_digest(path: Path) -> dict[str, Any]:
    sha256, size = _digest(path)
    return {"sha256": sha256, "size": size}


def _digest(path: Path) -> tuple[str, int]:
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            sha.update(chunk)
    return sha.hexdigest(), path.stat().st_size
