"""Synthetic lab data for performance tests and the disposable development deployment."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, cast
from uuid import UUID

from django.conf import settings
from django.db import connection, models, transaction
from psycopg import sql

from iki_server.audit import log
from iki_server.audit.models import AuditEvent, Via
from iki_server.entities import notebooks, pipeline, registry, request_lines, services
from iki_server.entities.models import (
    Entity,
    NotebookEdit,
    NotebookSearchDocument,
    NotebookSearchPassage,
    ProjectLink,
    Request,
    RequestLine,
    RequestLineEvent,
    Revision,
)
from iki_server.entities.values import shape
from iki_server.org.models import Project, ProjectMembership, ProjectRole, Team
from iki_server.reviews import choices
from iki_server.runs import catalog
from iki_server.runs.models import ActionRun, RunInput, RunStatus
from iki_server.samples import notebook_writing
from iki_server.storage.models import Container, Place
from iki_spec.model import action_to_dict

if TYPE_CHECKING:
    from collections.abc import Callable

    from iki_server.accounts.models import User


TUBE = "iki/inventory.Tube"
BOX = "iki/inventory.Box"
PLATE = "iki/plate_assays.AssayPlate"
PROTEIN = "iki/protein.Protein"
REQUEST = "iki/requests.Request"
CALCULATION = "iki/protein.compute_properties"
EPOCH = dt.datetime(2026, 1, 5, 9, tzinfo=dt.UTC)
PROTEIN_SEQUENCE = (
    "MVLSEGEWQLVLHVWAKVEADVAGHGQDILIRLFKSHPETLEKFDRFKHLKTEAEMKASEDLKKHG"
    "ATVLTALGGILKKKGHHEAELKPLAQSHATKHKIPIKYLEFISEAIIHVLHSRHPGDFGADAQGAM"
    "NKALELFRKDIAAKYKELGYQG"
)


@dataclass(frozen=True)
class Cohort:
    """A project with a known number of peer records, runs and requests."""

    key: int
    label: str
    rows: int

    @property
    def project_id(self) -> UUID:
        return _id(self.key, 0, 1)


PILOT = Cohort(1, "Pilot assay validation", 10)
SCREEN = Cohort(2, "Screen assay validation", 1_000)
ARCHIVE = Cohort(3, "Assay development archive", 12_000)
WRITING = Cohort(5, "Purification notebook", notebook_writing.ENTRIES)


def _id(cohort: int, kind: int, number: int) -> UUID:
    return UUID(f"019b8d23-0000-7{cohort:02x}{kind:x}-8000-{number:012x}")


@dataclass(frozen=True)
class Loaded:
    pilot: Project
    screen: Project
    archive: Project
    service: Project
    writing: Project
    created: bool

    def as_json(self) -> dict[str, str | bool]:
        return {
            "pilot": str(self.pilot.pk),
            "screen": str(self.screen.pk),
            "archive": str(self.archive.pk),
            "service": str(self.service.pk),
            "writing": str(self.writing.pk),
            "created": self.created,
        }


@transaction.atomic
def load(
    person: User,
    *,
    archive_rows: int = ARCHIVE.rows,
    progress: Callable[[Cohort], None] | None = None,
) -> Loaded:
    """Populate once, then give the selected person access to the same five projects.

    ``archive_rows`` sizes the archive's cohort, which also makes the protein its tubes
    hold a record that many others refer to.
    """
    if settings.IKI_ENVIRONMENT not in {"dev", "test"}:
        raise ValueError("Performance data can only be loaded in a dev or test deployment.")
    required = {TUBE, BOX, PLATE, PROTEIN, REQUEST}
    if missing := required - registry.types().keys():
        raise ValueError(f"Install the first-party record types: {', '.join(sorted(missing))}.")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended('iki.performance.seed.v1', 0))"
        )

    team, created = Team.objects.get_or_create(
        pk=_id(0, 0, 1), defaults={"name": "Performance test laboratory"}
    )
    projects = [
        Project.objects.get_or_create(
            pk=cohort.project_id,
            defaults={"team": team, "name": cohort.label, "created_by": person},
        )[0]
        for cohort in (PILOT, SCREEN, ARCHIVE, Cohort(4, "Performance assay service", 0), WRITING)
    ]
    for project in projects:
        ProjectMembership.objects.get_or_create(
            project=project,
            user=person,
            defaults={"role": ProjectRole.ADMIN, "added_by": person},
        )
    pilot, screen, archive, service, writing = projects
    if created:
        with log.cli(), pipeline.quietly():
            cohorts = (PILOT, SCREEN, replace(ARCHIVE, rows=archive_rows))
            for cohort, project in zip(cohorts, projects, strict=False):
                if progress:
                    progress(cohort)
                _write_cohort(cohort, project, service, person)
            if progress:
                progress(WRITING)
            _write_notebook(writing, person)
    return Loaded(pilot, screen, archive, service, writing, created)


def _copy(
    model: type[models.Model],
    key: str,
    source: UUID,
    last: int,
    replacements: dict[str, sql.Composable],
) -> None:
    """Clone a validated prototype with set-based inserts and the real constraints on."""
    columns = [
        str(field.column)
        for field in model._meta.local_concrete_fields
        if field.column
        and not getattr(field, "generated", False)
        and not isinstance(field, models.AutoField | models.BigAutoField | models.SmallAutoField)
    ]
    table = sql.Identifier(model._meta.db_table)
    column_list = sql.SQL(", ").join(map(sql.Identifier, columns))
    values = sql.SQL(", ").join(
        replacements.get(column, sql.Identifier("t", column)) for column in columns
    )
    statement = sql.SQL(
        "INSERT INTO {table} ({columns}) SELECT {values} "
        "FROM {table} t, generate_series(2, %s) n WHERE {key} = %s"
    ).format(table=table, columns=column_list, values=values, key=sql.Identifier("t", key))
    with connection.cursor() as cursor:
        cursor.execute(statement, [last, source])


def _copy_id(cohort: Cohort, kind: int) -> sql.Composable:
    prefix = str(_id(cohort.key, kind, 0))[:-12]
    return sql.SQL("({} || lpad(to_hex(n), 12, '0'))::uuid").format(sql.Literal(prefix))


def _numbered(label: str) -> sql.Composable:
    """``label`` and the copy's number, five digits or as many as it has: lpad would cut
    100000 to 10000."""
    return sql.SQL("{} || lpad(n::text, greatest(length(n::text), 5), '0')").format(
        sql.Literal(label)
    )


def _record_copies(
    source: Entity,
    cohort: Cohort,
    kind: int,
    last: int,
    fields: dict[str, sql.Composable],
) -> None:
    form = shape(source.type)
    if form.has_entries:
        raise ValueError("The performance seed copies project-owned record types.")
    target = _copy_id(cohort, kind)
    timestamp = sql.SQL("{} + n * interval '1 minute'").format(sql.Literal(EPOCH))
    # High numeric suffixes are in a separate range from IDs allocated by the UI.
    hrid = sql.SQL("{} || lpad(n::text, 6, '0')").format(
        sql.Literal(f"{source.hrid.split('-')[0]}-900{cohort.key}")
    )
    _copy(
        Entity,
        "id",
        source.pk,
        last,
        {"id": target, "hrid": hrid, "created_at": timestamp, "updated_at": timestamp},
    )
    _copy(
        Revision,
        "entity_id",
        source.pk,
        last,
        {"id": sql.SQL("md5(t.id::text || n)::uuid"), "entity_id": target, "created_at": timestamp},
    )
    _copy(
        ProjectLink,
        "entity_id",
        source.pk,
        last,
        {"id": sql.SQL("md5(t.id::text || n)::uuid"), "entity_id": target},
    )
    for part in form.parts:
        key = "entity_id" if part.extension else str(part.model._meta.pk.column)
        _copy(part.model, key, source.pk, last, fields | {key: target})
        _copy(part.history, "entity_id", source.pk, last, fields | {"entity_id": target})
        for name, field in part.fields.items():
            if field.type == "list" and not field.removed:
                _copy(part.list_model(name), "entity_id", source.pk, last, {"entity_id": target})


def _create(person: User, project: Project, record_type: str, **fields: object) -> Entity:
    return cast("Entity", services.create(person, record_type, project, fields).entity)


def _body(sections: int, *, assay: str = "Assay") -> list[dict[str, object]]:
    blocks: list[dict[str, object]] = []
    for index in range(sections):
        blocks.extend(
            [
                {
                    "kind": "section",
                    "date": "2026-01-05",
                    "heading": f"{assay} development batch {index + 1}",
                },
                {
                    "kind": "prose",
                    "prose": [
                        {
                            "text": (
                                f"Batch {index + 1}: record the plate map and baseline readings. "
                                "The dilution series was prepared from frozen aliquots. "
                                "The blank and positive controls were within limits. "
                                "Review the replicate variance before releasing the measurements."
                            )
                        }
                    ],
                },
            ]
        )
    return blocks


def _review_notebooks(project: Project, person: User) -> None:
    choices.choose(
        person,
        project=project,
        type_name=notebooks.ENTRY,
        procedure="iki/core.notebook_review@5",
        flow="author_signed",
        binding={
            "author": "iki/core.notebook_author",
            "reviewer": "iki/core.notebook_reviewer",
            "qa": "iki/core.notebook_qa",
        },
    )


def _notebooks(cohort: Cohort, project: Project, person: User) -> None:
    _review_notebooks(project, person)
    label = "Development batch " if cohort.key == ARCHIVE.key else "Screen batch "
    notes = _create(person, project, notebooks.ENTRY, title=f"{label}00001", body=_body(3))
    _record_copies(notes, cohort, 2, cohort.rows, {"title": _numbered(label)})
    target = _copy_id(cohort, 2)
    _copy(NotebookEdit, "entity_id", notes.pk, cohort.rows, {"entity_id": target})
    _copy(NotebookSearchDocument, "entity_id", notes.pk, cohort.rows, {"entity_id": target})
    _copy(NotebookSearchPassage, "document_id", notes.pk, cohort.rows, {"document_id": target})

    entry = _create(
        person,
        project,
        notebooks.ENTRY,
        title="Assay development log",
        body=_body(2, assay="Globulin"),
    )
    if cohort == PILOT:
        return
    # A long current notebook and ordinary, individually attributable historical revisions.
    for number in range(2, 121 if cohort.key == ARCHIVE.key else 11):
        saved = services.update(
            person,
            entry,
            {"title": f"Assay development log ({number:03d})"},
            expected_revision=entry.revision,
            reason="Recorded the next assay validation batch.",
        )
        entry = cast("Entity", saved.entity)
    services.update(
        person,
        entry,
        {"body": _body(100, assay="Globulin")},
        expected_revision=entry.revision,
        reason="Collected the assay notes for the handover.",
    )


def _write_cohort(cohort: Cohort, project: Project, service: Project, person: User) -> None:
    protein = _create(person, project, PROTEIN, name="Myoglobin control", sequence=PROTEIN_SEQUENCE)
    # Within a container name's 40 characters at every number up to 999,999, both words too.
    label = "Development stock " if cohort.key == ARCHIVE.key else "Assay aliquot "
    tube = _create(
        person,
        project,
        TUBE,
        name=f"{label}00001",
        barcode=f"PERF-{cohort.key}-00001",
        contents=str(protein.pk),
        concentration={"value": 1.25, "unit": "mg/mL"},
        prepared_on="2026-01-05",
    )
    # Across the whole deployment about 1% of tube names contain kinase.
    # Globulin occurs in both tube names and the three development logs.
    name = _numbered(label) + sql.SQL(
        " || CASE WHEN n %% 100 = 0 THEN ' kinase' ELSE '' END"
        " || CASE WHEN n %% 10 = 0 THEN ' globulin' ELSE '' END"
    )
    _record_copies(
        tube,
        cohort,
        1,
        cohort.rows,
        {"name": name, "barcode": _numbered(f"PERF-{cohort.key}-")},
    )
    _notebooks(cohort, project, person)

    count = min(cohort.rows, 1_000)
    plate = _create(person, project, PLATE, name="Screen plate 00001", size="plate_384")
    _record_copies(plate, cohort, 3, count, {"name": _numbered("Screen plate ")})
    _create(
        person,
        project,
        PLATE,
        name="Assay validation plate",
        size="plate_384",
        assignments=[
            {
                "well": f"{chr(65 + n // 24)}{1 + n % 24}",
                "sample": str(tube.pk if n == 0 else _id(cohort.key, 1, n + 1)),
            }
            for n in range(min(384, cohort.rows))
        ],
    )

    _requests(cohort, project, service, person, tube)
    _runs_and_audit(cohort, project, person, protein)


def _write_notebook(project: Project, person: User) -> None:
    """A project whose notebook is written as a lab writes one, about its own stocks."""
    protein = _create(person, project, PROTEIN, name="Reference protein", sequence=PROTEIN_SEQUENCE)
    tube = _create(
        person,
        project,
        TUBE,
        name="Purified stock 00001",
        barcode="PERF-5-00001",
        contents=str(protein.pk),
        concentration={"value": 2.5, "unit": "mg/mL"},
        prepared_on="2026-03-02",
    )
    names = {"name": _numbered("Purified stock "), "barcode": _numbered("PERF-5-")}
    _record_copies(tube, WRITING, 1, notebook_writing.TUBES, names)
    copies = Entity.objects.in_bulk(
        [_id(WRITING.key, 1, n) for n in range(2, notebook_writing.TUBES + 1)]
    )
    tubes = [tube, *(copies[_id(WRITING.key, 1, n)] for n in range(2, notebook_writing.TUBES + 1))]
    _review_notebooks(project, person)
    notebook_writing.write(project, person, tubes)


def _requests(
    cohort: Cohort, project: Project, service: Project, person: User, tube: Entity
) -> None:
    # The validation request shipped boxes of tubes. Store their positions and use the
    # production line builder so the request's snapshot names the actual boxes and wells.
    samples = [tube.pk, *(_id(cohort.key, 1, n) for n in range(2, min(cohort.rows, 1_000) + 1))]
    boxes = []
    places = []
    for start in range(0, len(samples), 100):
        box = _create(
            person,
            project,
            BOX,
            name=f"Validation shipment box {start // 100 + 1}",
            rows=10,
            columns=10,
        )
        boxes.append(box.pk)
        Container.objects.get_or_create(entity=box, defaults={"rows": 10, "columns": 10})
        for position, sample in enumerate(samples[start : start + 100]):
            row, column = divmod(position, 10)
            places.append(Place(entity_id=sample, container=box, row=row + 1, column=column + 1))
    Place.objects.bulk_create(places)
    values = {"tubes": [str(box) for box in boxes]}
    anchor = _create(person, project, REQUEST, title="Assay validation shipment", **values)
    sent = Request.objects.create(
        entity=anchor, service=service, submitted_by=person, submitted_at=EPOCH, revision=1
    )
    ProjectLink.objects.bulk_create(
        ProjectLink(entity_id=each, project=service, linked_by=person, via_request=anchor)
        for each in [anchor.pk, *boxes, *samples]
    )
    request_lines.create(person, sent, values)

    # Routine check requests exercise a large indexed lines table as well as the one
    # large shipment. They reuse the three control aliquots from this project's batch.
    controls = {"materials": [str(sample) for sample in samples[:3]]}
    instructions = (
        "Equilibrate the three control aliquots to room temperature before opening. "
        "Mix gently and record the blank, positive control and replicate readings. "
        "Keep the remaining sample frozen for repeat testing. Batch reference "
    )
    request = _create(
        person,
        project,
        REQUEST,
        title="Release testing 00001",
        instructions=instructions + "00001",
        **controls,
    )
    count = min(cohort.rows, 4_000) - 1
    _record_copies(
        request,
        cohort,
        4,
        count,
        {"title": _numbered("Release testing "), "instructions": _numbered(instructions)},
    )
    Request.objects.bulk_create(
        [
            Request(
                entity_id=request.pk if n == 1 else _id(cohort.key, 4, n),
                service=service,
                submitted_by=person,
                submitted_at=EPOCH,
                revision=1,
            )
            for n in range(1, count + 1)
        ]
    )
    ProjectLink.objects.bulk_create(
        [
            ProjectLink(
                id=_id(cohort.key, 8, n),
                entity_id=request.pk if n == 1 else _id(cohort.key, 4, n),
                project=service,
                linked_by=person,
            )
            for n in range(1, count + 1)
        ]
    )
    routine = Request.objects.get(pk=request.pk)
    lines = request_lines.create(person, routine, controls)
    request_id = _copy_id(cohort, 4)
    _copy(
        RequestLine,
        "request_id",
        routine.pk,
        count,
        {"request_id": request_id, "id": sql.SQL("md5(t.id::text || n)::uuid")},
    )
    for line in lines:
        line_id = sql.SQL("md5({} || n)::uuid").format(sql.Literal(str(line.pk)))
        _copy(
            RequestLineEvent,
            "line_id",
            line.pk,
            count,
            {"line_id": line_id, "id": sql.SQL("md5(t.id::text || n)::uuid")},
        )


def _runs_and_audit(cohort: Cohort, project: Project, person: User, protein: Entity) -> None:
    action = catalog.actions()[CALCULATION]
    spec = action_to_dict(action)
    plugin_version = registry.plugins()[action.plugin].version
    for first in range(1, cohort.rows + 1, 1_000):
        numbers = range(first, min(cohort.rows + 1, first + 1_000))
        runs = ActionRun.objects.bulk_create(
            [
                ActionRun(
                    id=_id(cohort.key, 5, n),
                    hrid=f"RUN-900{cohort.key}{n:06}",
                    action=CALCULATION,
                    plugin_version=plugin_version,
                    spec=spec,
                    project=project,
                    requested_by=person,
                    via=Via.CLI,
                    tier="backend",
                    environment="protein-tools",
                    timeout=300,
                    max_attempts=1,
                    status=RunStatus.SUCCEEDED,
                    created_at=EPOCH + dt.timedelta(minutes=n),
                    finished_at=EPOCH + dt.timedelta(minutes=n, seconds=1),
                )
                for n in numbers
            ]
        )
        RunInput.objects.bulk_create(
            [
                RunInput(
                    run=run, entity=protein, revision=protein.revision, name="protein", position=0
                )
                for run in runs
            ]
        )
        AuditEvent.objects.bulk_create(
            [
                AuditEvent(
                    id=_id(cohort.key, 6, n),
                    occurred_at=run.created_at,
                    action="run.launched",
                    actor=person,
                    actor_label=person.email,
                    via=Via.CLI,
                    target_type="actionrun",
                    target_id=str(run.pk),
                    target_label=run.hrid,
                    project=project,
                )
                for n, run in zip(numbers, runs, strict=True)
            ]
        )
