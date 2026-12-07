"""Loading the samples (the package's docstring says how)."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from iki_server.accounts.models import Kind, User
from iki_server.audit import log as audit
from iki_server.audit.models import AuditEvent
from iki_server.entities import notebooks, registry, services
from iki_server.entities.models import Entity
from iki_server.entities.values import Invalid
from iki_server.files import services as files
from iki_server.files.models import File
from iki_server.org import services as org
from iki_server.org.models import (
    OrgRole,
    OrgRoleAssignment,
    Project,
    ProjectMembership,
    ProjectRole,
    Registry,
    registry_of,
)
from iki_server.org.services import Refused
from iki_server.samples import tox21

log = logging.getLogger(__name__)

#: The samples a load can choose, by key.
SAMPLES = {tox21.SAMPLE.key: tox21.SAMPLE}
DEFAULT = tox21.SAMPLE.key
STARTED = "samples.started"
LOADED = "samples.loaded"
ACCOUNT = "Sample data"
TEAM = "Sample data"
#: How the sample's notebook entries are signed: each by its own author, as one person
#: works, and with nobody else to witness them on a personal installation.
PROCEDURE = "iki/core.notebook_review@4"
FLOW = "author_signed"
BINDING = {
    "author": "iki/core.notebook_author",
    "reviewer": "iki/core.notebook_reviewer",
    "qa": "iki/core.notebook_qa",
}
#: Keeps two loads from making two of anything (pg_advisory_lock's key).
LOCK = int.from_bytes(hashlib.sha256(b"iki.samples").digest()[:8], "big", signed=True)


@dataclass(frozen=True)
class Loaded:
    sample: str
    title: str
    project: Project
    registry: Registry
    #: This load made the project.
    created: bool
    #: The person archived the project: the load left it as it was.
    archived: bool
    #: Its notebook entries are there; otherwise they wait for a person (the docstring).
    complete: bool
    #: This load wrote the notebook entries, finishing the sample.
    finished: bool = False

    def as_json(self) -> dict[str, Any]:
        return {
            "sample": self.sample,
            "project_id": str(self.project.pk),
            "project": self.project.name,
            "registry_id": str(self.registry.pk),
            "registry": self.registry.name,
            "created": self.created,
            "archived": self.archived,
            "complete": self.complete,
            "finished": self.finished,
        }


def _started(key: str) -> AuditEvent | None:
    events = AuditEvent.objects.filter(action=STARTED, data__sample=key)
    return events.order_by("occurred_at").last()


def sample_projects() -> list[Project]:
    """Every sample's project, as its load recorded it."""
    ids = AuditEvent.objects.filter(action=STARTED).values_list("data__project", flat=True)
    return list(Project.objects.filter(pk__in=list(ids)).select_related("team", "registry"))


def _unique(make: Any, name: str) -> Any:  # noqa: ANN401 - whatever ``make`` makes
    """``make(name)``, or with a number after the name while that's taken."""
    for n in range(1, 100):
        candidate = name if n == 1 else f"{name} {n}"
        try:
            return make(candidate)
        except Refused:
            continue
    raise Refused(f"Couldn't find a free name for {name}.")


def _account() -> User:
    def make(name: str) -> User:
        try:
            with transaction.atomic():
                from iki_server.accounts.service_accounts import create

                account = create(name, tox21.ACCOUNT_DESCRIPTION, by=None)
        except IntegrityError as error:
            raise Refused(name) from error
        return account

    return _unique(make, ACCOUNT)  # type: ignore[no-any-return]


def _start(key: str) -> tuple[Project, bool]:
    """The sample's project, made with its account, team and registry the first time."""
    sample = SAMPLES[key]
    found = _started(key)
    if found is not None:
        project = Project.objects.filter(pk=found.data.get("project")).first()
        if project is not None:
            return project, False
    with transaction.atomic():
        account = _account()
        team = _unique(lambda name: org.create_team(name, tox21.TEAM_DESCRIPTION, by=account), TEAM)
        from iki_server.org.registries import create_registry

        chosen = _unique(
            lambda name: create_registry(
                name, sample.registry_description, all_teams=False, teams=[], by=account
            ),
            sample.registry,
        )
        # Not through org.create_project, which offers a team only its registries: no team
        # is offered this one, so it never appears when someone makes a project.
        project = Project.objects.create(
            team=team,
            name=sample.project,
            description=sample.project_description,
            created_by=account,
            registry=chosen,
        )
        ProjectMembership.objects.create(
            project=project, user=account, role=ProjectRole.ADMIN, added_by=account
        )
        audit.record("project.created", actor=account, target=project, project=project, team=team)
        audit.record(
            STARTED,
            actor=account,
            target=project,
            project=project,
            team=team,
            data={
                "sample": key,
                "project": str(project.pk),
                "registry": str(chosen.pk),
                "team": str(team.pk),
                "account": str(account.pk),
            },
        )
    return project, True


def _complete(project: Project) -> bool:
    return AuditEvent.objects.filter(action=LOADED, data__project=str(project.pk)).exists()


def _sample_account(project: Project) -> User:
    found = _started_for(project)
    return User.objects.get(pk=found.data["account"], kind=Kind.SERVICE)


def _started_for(project: Project) -> AuditEvent:
    found = AuditEvent.objects.filter(action=STARTED, data__project=str(project.pk)).first()
    if found is None:
        raise ValueError(f"{project} isn't a sample's project")
    return found


def _file(account: User, project: Project, source: Path, name: str, media_type: str) -> File:
    """The source file in the project, stored once."""
    payload = source.read_bytes()
    sha256 = hashlib.sha256(payload).hexdigest()
    existing = File.objects.filter(
        project=project, created_by=account, name=name, blob__sha256=sha256
    ).first()
    if existing is not None:
        return existing
    with TemporaryDirectory() as directory:
        copy = Path(directory) / source.name
        copy.write_bytes(payload)
        return files.add_written(
            copy, name=name, media_type=media_type, project=project, user=account, sha256=sha256
        )


def _records(account: User, project: Project) -> dict[str, Any]:
    """The files and records that need no person: made the first time, found after."""
    sample = SAMPLES[_started_for(project).data["sample"]]
    stored = {
        key: _file(account, project, source, name, media_type)
        for key, (source, name, media_type) in sample.files.items()
    }
    made: dict[str, Any] = {"files": stored}
    for key, (type_name, values) in sample.records.items():
        made[key] = _record(account, project, type_name, values)
    return made


def _record(account: User, project: Project, type_name: str, values: dict[str, Any]) -> Entity:
    """The project's record of ``type_name`` with the sample's identity: made once."""
    owner = registry.effective(type_name).identity_owner
    assert owner is not None, f"{type_name} has no identity"  # noqa: S101 - a sample's types do
    identity = {field: values[field] for field in registry.types()[owner].identity}
    try:
        entry = services.registered(account, project, type_name, identity)
    except Invalid:
        entry = None
    if entry is not None:
        found = Entity.objects.filter(owner_project=project, entry=entry).first()
        if found is not None:
            return found
    with transaction.atomic():
        made = services.create(account, type_name, project, values).entity
    return Entity.objects.get(pk=made.pk)


def _owner() -> User | None:
    """The personal installation's owner, once they've set up their passkey."""
    from iki_server.setup.models import PersonalPasskey

    found = PersonalPasskey.objects.select_related("owner").first()
    if found is None or not found.owner.is_active:
        return None
    return found.owner


def _person(for_user: User | None) -> User | None:
    """Whom the sample is for: ``for_user`` (an Org Admin, or the personal owner), else the
    personal owner, if there's one yet."""
    owner = _owner()
    if for_user is None:
        return owner
    admin = OrgRoleAssignment.objects.filter(user=for_user, role=OrgRole.ORG_ADMIN).exists()
    if (
        not for_user.is_active
        or for_user.kind != Kind.PERSON
        or for_user.is_placeholder
        or not (admin or (owner is not None and owner.pk == for_user.pk))
    ):
        raise Refused("Load samples for an active Org Admin.")
    return for_user


def _join(account: User, project: Project, person: User) -> None:
    """The person is the project's Admin and may write its notebook entries: granted once."""
    from iki_server.org import permissions

    membership = org.grant_project_role(project, ProjectRole.ADMIN, user=person, by=account)
    held = set(membership.lab_roles.values_list("role", flat=True))
    if BINDING["author"] not in held:
        org.set_lab_roles(membership, held | {BINDING["author"]}, by=account)
    permissions.forget(person)


def _entries(account: User, project: Project, person: User, made: dict[str, Any]) -> list[Entity]:
    """The person chooses how the project's entries are signed, and the sample's entries
    are written: each once."""
    from iki_server.reviews import choices, pins

    sample = SAMPLES[_started_for(project).data["sample"]]
    if pins.chosen(project, notebooks.ENTRY) is None:
        choices.choose(
            person,
            project=project,
            type_name=notebooks.ENTRY,
            procedure=PROCEDURE,
            flow=FLOW,
            binding=BINDING,
            reason=(
                "Sample data: each notebook entry in this sample project is signed by its "
                "author. Chosen when the sample was loaded for you."
            ),
        )
    model = registry.model(notebooks.ENTRY)._default_manager
    ours = Entity.objects.filter(owner_project=project, type=notebooks.ENTRY, created_by=account)
    written = []
    for entry in sample.entries(made, timezone.localdate()):
        existing = model.filter(pk__in=ours.values("pk"), title=entry["title"]).first()
        if existing is not None:
            written.append(Entity.objects.get(pk=existing.pk))
            continue
        saved = services.create(account, notebooks.ENTRY, project, entry)
        written.append(Entity.objects.get(pk=saved.entity.pk))
    return written


def load(key: str = DEFAULT, *, for_user: User | None = None) -> Loaded:
    """Loads the sample ``key``, or finishes loading it: idempotent. Call outside a
    transaction: its files are stored first."""
    if key not in SAMPLES:
        raise Refused(f"There's no sample called {key}. Choose one of: {', '.join(SAMPLES)}.")
    sample = SAMPLES[key]
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [LOCK])
    try:
        person = _person(for_user)
        project, created = _start(key)
        project.refresh_from_db()
        chosen = Registry.objects.get(pk=registry_of(project))
        if project.is_archived:
            # The person archived it: it stays as they left it.
            return Loaded(key, sample.title, project, chosen, created, True, _complete(project))
        account = _sample_account(project)
        complete = _complete(project)
        made = {} if complete else _records(account, project)
        if person is None:
            return Loaded(key, sample.title, project, chosen, created, False, complete)
        with transaction.atomic():
            _join(account, project, person)
            if complete:
                return Loaded(key, sample.title, project, chosen, created, False, True)
            entries = _entries(account, project, person, made)
            audit.record(
                LOADED,
                actor=account,
                target=project,
                project=project,
                data={
                    "sample": key,
                    "project": str(project.pk),
                    "for": str(person.pk),
                    "entries": [e.hrid for e in entries],
                    "files": sorted(str(f.pk) for f in made["files"].values()),
                },
            )
        return Loaded(key, sample.title, project, chosen, created, False, True, finished=True)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK])


def add_owner(user: User) -> None:
    """The personal owner who has just set up their passkey: they're made Admin of every
    sample loaded before then, and each is finished for them, once their setup has
    committed. Never fails their setup: what can't be done now the next load does."""
    keys = {
        event.data.get("sample")
        for event in AuditEvent.objects.filter(action=STARTED).only("data")
        if event.data.get("sample") in SAMPLES
    }
    if not keys:
        return

    def finish() -> None:
        for key in sorted(keys):
            try:
                load(key, for_user=user)
            except Exception:  # logged; the next load finishes it
                log.exception("couldn't finish the sample %s for its owner", key)

    transaction.on_commit(finish)
