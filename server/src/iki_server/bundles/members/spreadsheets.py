"""``spreadsheets.ndjson`` (ADR 0378): a whole project's spreadsheet imports (ADR 0178) that
wrote records: which workbook and sheet, its rows and columns, the mapping it applied, who
imported it and why, and the run that wrote them.

Which go: each committed import whose run goes with the bundle, its records with it. The
workbook and the rows the run wrote (its creates file) go with it. One still
being mapped or previewed is its requester's draft, and one that failed or was discarded
wrote nothing: they stay where they were made. Its preview's rows don't go: an import
committed here keeps them only a fortnight, and the run's creates file is what was written.

Where it's imported, an import the project has by its ID is here already. Another whose
workbook, creates file or run is neither in the bundle nor here stays, and the plan says
why.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from django.db import IntegrityError, transaction

from iki_server.bundles import members
from iki_server.bundles.members import _setup
from iki_server.files.models import File
from iki_server.org.models import Project
from iki_server.runs.models import ActionRun
from iki_server.spreadsheets.models import ImportState, SpreadsheetImport
from iki_spec.bundles import reading

NAME = "spreadsheets"
#: What each line keeps of its import, as stored.
_KEPT = (
    "type",
    "state",
    "error",
    "kind",
    "encoding",
    "separator",
    "sheets",
    "revision",
    "sheet",
    "header_row",
    "headers",
    "first_row",
    "last_row",
    "skip",
    "locale",
    "columns",
    "mapping_source",
    "round",
    "phase",
    "progress",
    "progress_message",
    "lines",
    "size",
    "counts",
    "schema",
    "applied_mapping",
    "skip_problems",
    "reason",
)


def _runs(project: Project) -> Iterator[Any]:
    return iter(
        SpreadsheetImport.objects.filter(
            project=project, state=ImportState.COMMITTED, run__isnull=False
        ).values_list("run_id", flat=True)
    )


def _files(project: Project) -> Iterator[Any]:
    for workbook, creates in SpreadsheetImport.objects.filter(
        project=project, state=ImportState.COMMITTED
    ).values_list("file_id", "creates_id"):
        yield workbook
        if creates is not None:
            yield creates


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    if not context.whole_project:
        return
    committed = SpreadsheetImport.objects.filter(
        project=context.project, state=ImportState.COMMITTED, run_id__in=list(context.runs)
    ).order_by("pk")
    for row in committed:
        # The starter's agent belongs to the sheet. Its run keeps the confirmation's
        # channel and client, including when this deployment imported the sheet.
        assert row.run_id is not None  # noqa: S101 - selected from context.runs
        run = context.runs[row.run_id]
        context.people.add(row.requested_by_id)
        if row.agent_id is not None:
            context.agents.add(row.agent_id)
        yield {
            "id": str(row.pk),
            **{f: getattr(row, f) for f in _KEPT},
            "via": run.via,
            "client": run.client,
            "file": str(row.file_id),
            "creates": _setup.ident(row.creates_id),
            "run": str(row.run_id),
            "requested_by": str(row.requested_by_id),
            "agent": _setup.ident(row.agent_id),
            "committed_at": _setup.stamp(row.committed_at),
            "created_at": _setup.stamp(row.created_at),
            "updated_at": _setup.stamp(row.updated_at),
        }


def _plan(context: members.Planning) -> dict[str, Any]:
    section: dict[str, Any] = dict.fromkeys(("imports", "add", "here", "left"), 0)
    #: Why each that stays does, by its label.
    section["why_left"] = []
    lines = list(context.lines())
    if not lines:
        return section
    here = _setup.taken(SpreadsheetImport, [line["id"] for line in lines])
    files = {f for line in lines for f in (line["file"], line["creates"]) if f is not None}
    files = _setup.taken(File, files) | (files & _ids(context, "files.ndjson"))
    runs = {line["run"] for line in lines}
    runs = _setup.taken(ActionRun, runs) | (runs & _ids(context, "runs.ndjson"))
    for line in lines:
        section["imports"] += 1
        label = f"the spreadsheet import of {line['sheet'] or 'a sheet'} as {line['type']}"
        if line["id"] in here:
            action = "here"
        elif line["run"] not in runs:
            action = "left"
            label += ": the run that wrote it isn't in the bundle or here"
        elif any(f is not None and f not in files for f in (line["file"], line["creates"])):
            action = "left"
            label += ": its workbook isn't in the bundle or here"
        else:
            action = "add"
        section[action] += 1
        if action == "left":
            section["why_left"].append(label)
        context.decisions[line["id"]] = {"label": label, "action": action}
    return section


def _ids(context: members.Planning, path: str) -> set[str]:
    return {line["id"] for line in context.bundle.lines(path)}


def _apply(context: members.Applying) -> dict[str, int]:
    rows = []
    for line in context.lines():
        if context.decisions.get(line["id"], {}).get("action") != "add":
            continue
        requester = context.user(line["requested_by"])
        if requester is None:
            raise reading.BundleError(
                "Who imported a spreadsheet isn't among the bundle's people. Export it again "
                "from Iki."
            )
        rows.append(
            SpreadsheetImport(
                id=line["id"],
                project=context.made.project,
                **{f: line[f] for f in _KEPT},
                file_id=line["file"],
                creates_id=line["creates"],
                run_id=line["run"],
                requested_by=requester,
                agent=context.agent(line["agent"]),
                committed_at=line["committed_at"],
                created_at=line["created_at"],
                updated_at=line["updated_at"],
                # Its preview's rows stayed where it was previewed.
                rows_cleared=True,
            )
        )
    try:
        with transaction.atomic():
            SpreadsheetImport.objects.bulk_create(rows)
    except IntegrityError:
        raise reading.BundleError(
            "A spreadsheet import the bundle brings was made here while it was applied, so "
            "nothing was imported. Plan it again."
        ) from None
    return {"imports": len(rows)}


members.register(
    members.Member(
        name=NAME,
        line="spreadsheetImport",
        export=_export,
        plan=_plan,
        apply=_apply,
        names=lambda project: {*_runs(project), *_files(project)},
    )
)
