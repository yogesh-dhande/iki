"""A notebook project written the way a lab writes: notes, bench logs and long write-ups of
different lengths, with mentions, record blocks, working tables and attached instrument
files, each saved many times as it was typed and checkpointed between sittings.

Every checkpoint goes through the notebook's own checkpoint. The autosaves between them
are stored as the editor's saves are, each with the whole document as it stood.
"""

from __future__ import annotations

import datetime as dt
import random
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from iki_server.audit.models import Via
from iki_server.entities import notebooks, services
from iki_server.entities.models import Entity, NotebookEdit
from iki_server.files import scan_state
from iki_server.files.models import Blob, File
from iki_server.runs.models import ActionRun, ExternalOrigin, RunStatus
from iki_spec.model import action_to_dict

if TYPE_CHECKING:
    from collections.abc import Sequence

    from iki_server.accounts.models import User
    from iki_server.org.models import Project

#: How many entries, tubes and attachable instrument files the project has.
ENTRIES = 240
TUBES = 60
FILES = 24
#: The tubes imported from the first instrument file, and the entries that attach it.
IMPORTED = range(2, 10)
SOURCE_ENTRIES = (0, 7, 19)
#: The entry whose block holding that file later holds another one.
REPLACING_ENTRY = 19

_STEPS = (
    "Thaw the cell pellet on ice and resuspend in lysis buffer",
    "Clarify the lysate by centrifugation",
    "Equilibrate the column in binding buffer",
    "Load the clarified lysate",
    "Wash with ten column volumes of wash buffer",
    "Elute with the imidazole gradient",
    "Pool the peak fractions and measure A280",
    "Dialyse overnight into storage buffer",
    "Aliquot, label and freeze at -80 °C",
)
_PHRASES = (
    "Loaded {a} µL of clarified lysate at {b} mL/min",
    "the column back-pressure stayed below {c} MPa",
    "pooled fractions {d} to {e} after checking the gel",
    "A280 read {f} against the buffer blank",
    "the yield was {g} mg from {h} g of pellet",
    "diluted the stock {i}-fold into assay buffer",
    "spun at {j} × g for {k} min at 4 °C",
    "pH of the dialysis buffer measured {l}",
    "the band at {m} kDa is the expected size",
    "conductivity dropped to {n} mS/cm by the end of the wash",
    "kept {o} µL back for the activity check",
    "the replicate wells agreed within {p}%",
    "the second elution peak is probably aggregate",
    "the previous lot gave a slightly lower recovery",
    "noted a faint contaminant band just above the target",
    "re-ran the standard curve because the top point was saturated",
    "the freezer log shows no excursions since the last aliquots",
    "ordered fresh resin since this column has been regenerated many times",
)
_HEADINGS = (
    "Expression check",
    "Lysis and clarification",
    "Affinity capture",
    "Polishing step",
    "Concentration and buffer exchange",
    "Quality checks",
    "Stability follow-up",
    "Observations",
    "Next steps",
)


@dataclass
class _Writing:
    rng: random.Random
    tubes: Sequence[str]
    files: Sequence[str]
    item_fields: Sequence[str]
    #: How many days into the lab's year the latest section is dated.
    days: int = 0

    def tube(self) -> str:
        # A few stocks are in most of the lab's writing, most in a little of it.
        weights = [1 / (rank + 1) for rank in range(len(self.tubes))]
        return self.rng.choices(self.tubes, weights)[0]

    def block_id(self) -> str:
        return str(uuid.UUID(int=self.rng.getrandbits(128), version=4))

    def sentence(self) -> str:
        r = self.rng
        values = {
            "a": r.randint(50, 900),
            "b": round(r.uniform(0.3, 2.5), 1),
            "c": round(r.uniform(0.2, 0.6), 2),
            "d": r.randint(3, 12),
            "e": r.randint(13, 30),
            "f": round(r.uniform(0.05, 2.9), 3),
            "g": round(r.uniform(0.4, 45), 1),
            "h": r.randint(2, 40),
            "i": r.choice((2, 5, 10, 20, 50, 100)),
            "j": r.choice((4_000, 12_000, 20_000, 40_000)),
            "k": r.choice((10, 15, 20, 30, 45)),
            "l": round(r.uniform(6.8, 8.2), 2),
            "m": r.randint(18, 120),
            "n": round(r.uniform(1, 30), 1),
            "o": r.randint(5, 200),
            "p": r.randint(2, 15),
        }
        text = r.choice(_PHRASES).format(**values)
        return text[0].upper() + text[1:] + "."

    def stored(self, block: dict[str, Any]) -> dict[str, Any]:
        """A block as a save stores it: each of the document's cells, null when unset."""
        return {**dict.fromkeys(self.item_fields), **block}

    def prose(self, sentences: int) -> dict[str, Any]:
        spans: list[dict[str, Any]] = []
        for _ in range(sentences):
            if self.rng.random() < 0.25:
                spans.append({"text": self.rng.choice(("Used ", "Checked ", "Took "))})
                spans.append({"text": "@", "mention": self.tube()})
                spans.append({"text": ". "})
            spans.append({"text": self.sentence() + " "})
        return self.stored({"kind": "prose", "block_id": self.block_id(), "prose": spans})

    def other_file(self) -> str | None:
        """Another instrument file, or none: the first is attached only where its import
        was written up."""
        return None if self.rng.random() < 0.5 else self.rng.choice(self.files[1:])

    def block(self, position: int) -> dict[str, Any]:
        r = self.rng
        kind = r.choices(
            ("section", "prose", "checklist", "record", "working_table", "file"),
            (8, 60, 9, 8, 8, 7),
        )[0]
        if position == 0 or kind == "section":
            self.days += r.randint(0, 2)
            return self.stored(
                {
                    "kind": "section",
                    "block_id": self.block_id(),
                    "date": (dt.date(2026, 3, 2) + dt.timedelta(days=self.days)).isoformat(),
                    "heading": r.choice(_HEADINGS),
                }
            )
        if kind == "checklist":
            steps = r.sample(_STEPS, r.randint(3, len(_STEPS)))
            return self.stored(
                {
                    "kind": "checklist",
                    "block_id": self.block_id(),
                    "steps": [{"text": step, "checked": r.random() < 0.7} for step in steps],
                }
            )
        if kind == "record":
            return self.stored(
                {"kind": "record", "block_id": self.block_id(), "record_id": self.tube()}
            )
        if kind == "working_table":
            rows = [
                {
                    "id": self.block_id(),
                    "cells": {
                        "sample": {"record_id": self.tube()},
                        "volume": round(r.uniform(1, 250), 1),
                    },
                }
                for _ in range(r.randint(4, 24))
            ]
            table = {
                "columns": [
                    {"name": "sample", "label": "Sample"},
                    {"name": "volume", "label": "Volume", "unit": "uL"},
                ],
                "rows": rows,
            }
            return self.stored(
                {"kind": "working_table", "block_id": self.block_id(), "working_table": table}
            )
        if kind == "file" and (file := self.other_file()) is not None:
            caption = r.choice(("Plate reader export", "Chromatogram", "Gel image scan"))
            return self.stored(
                {"kind": "file", "block_id": self.block_id(), "file": file, "caption": caption}
            )
        return self.prose(r.randint(1, 8))


def _profile(rng: random.Random) -> tuple[int, int, tuple[int, int], bool]:
    """Blocks, sittings, saves per sitting and whether its last checkpoint is for signing."""
    kind = rng.random()
    if kind < 0.45:  # A quick note
        return rng.randint(2, 6), rng.randint(1, 2), (2, 8), False
    if kind < 0.8:  # A day's bench log
        return rng.randint(12, 40), rng.randint(2, 4), (8, 25), False
    if kind < 0.95:  # A long write-up
        return rng.randint(50, 110), rng.randint(4, 7), (15, 35), False
    return rng.randint(15, 40), rng.randint(2, 3), (8, 20), True  # Results for signature


def write(project: Project, person: User, tubes: Sequence[Entity]) -> list[Entity]:
    """Write the project's entries, newest last."""
    rng = random.Random(5)  # noqa: S311 - the same writing on every load
    files = _files(project, person)
    _imported(project, person, tubes, files[0])
    item_fields = list(cast("Any", notebooks.body_field().items).fields)
    writing = _Writing(rng, [str(t.pk) for t in tubes], [str(f.pk) for f in files], item_fields)
    return [_entry(writing, project, person, number) for number in range(ENTRIES)]


def _files(project: Project, person: User) -> list[File]:
    made = []
    for number in range(1, FILES + 1):
        digest = f"{number:064x}"
        blob, _ = Blob.objects.get_or_create(
            sha256=digest,
            registered_external=False,
            defaults={"size": 4_096 * number, "storage_uri": f"s3://iki-performance/{digest}"},
        )
        scan_state.record_result(
            blob, state="clean", scanner="performance-seed", signature_version="seed"
        )
        made.append(
            File.objects.create(
                blob=blob,
                name=f"Purification run {number:03d}.csv",
                media_type="text/csv",
                project=project,
                created_by=person,
            )
        )
    return made


def _imported(project: Project, person: User, tubes: Sequence[Entity], source: File) -> None:
    """The tubes a plate reader file's import made, as its run recorded them."""
    from iki_server.entities import registry
    from iki_server.runs import catalog
    from iki_server.samples import performance

    action = catalog.actions()[performance.CALCULATION]
    run = ActionRun.objects.create(
        hrid="RUN-9005000001",
        action=performance.CALCULATION,
        plugin_version=registry.plugins()[action.plugin].version,
        spec=action_to_dict(action),
        project=project,
        requested_by=person,
        via=Via.CLI,
        tier="backend",
        environment="protein-tools",
        timeout=300,
        max_attempts=1,
        status=RunStatus.SUCCEEDED,
    )
    ExternalOrigin.objects.bulk_create(
        ExternalOrigin(
            run=run,
            entity=tubes[n],
            revision=1,
            source="Plate reader",
            identifier=f"A{n}",
            file=source,
        )
        for n in IMPORTED
    )


def _autosave(
    entry: Entity,
    person: User,
    sequence: int,
    before: list[dict[str, Any]],
    body: list[dict[str, Any]],
) -> NotebookEdit:
    return NotebookEdit(
        entity=entry,
        sequence=sequence,
        base_revision=entry.revision,
        kind="autosave",
        user=person,
        via=Via.WEB,
        body=body,
        changes=notebooks.block_changes(before, body),
    )


def _entry(writing: _Writing, project: Project, person: User, number: int) -> Entity:
    rng = writing.rng
    blocks, sittings, (fewest, most), signing = _profile(rng)
    if number in SOURCE_ENTRIES:
        blocks, sittings = max(blocks, 20), max(sittings, 3)
    document = [writing.block(position) for position in range(blocks)]
    if number in SOURCE_ENTRIES:
        # The plate reader export its tubes were imported from, attached as it was read.
        document.insert(
            1,
            writing.stored(
                {
                    "kind": "file",
                    "block_id": writing.block_id(),
                    "file": writing.files[0],
                    "caption": "Plate reader export",
                }
            ),
        )
    title = f"{rng.choice(_HEADINGS)} {number + 1:04d}"
    # Iki names a new entry's first block, as it does each block a save adds.
    first = {**document[0], "block_id": None}
    made = services.create(person, notebooks.ENTRY, project, {"title": title, "body": [first]})
    entry = cast("Entity", made.entity)
    saved = cast("NotebookEdit", notebooks.latest(entry))
    document[0] = saved.body[0]
    current: list[dict[str, Any]] = saved.body
    last = current
    sequence = saved.sequence
    for sitting in range(1, sittings + 1):
        reached = round(len(document) * sitting / sittings)
        start = len(current)
        saves = rng.randint(fewest, most)
        edits: list[NotebookEdit] = []
        if sitting > 1 and rng.random() < 0.3:
            # A sentence added to something written at an earlier sitting.
            earlier = [i for i, b in enumerate(current) if b["kind"] == "prose"]
            if earlier:
                at = rng.choice(earlier)
                spans = [*current[at]["prose"], {"text": writing.sentence() + " "}]
                current = [*current[:at], {**current[at], "prose": spans}, *current[at + 1 :]]
        if number == REPLACING_ENTRY and sitting == sittings:
            # The plate reader export was re-exported: the block keeps its place.
            current = [
                {**b, "file": writing.files[-1]} if b.get("file") == writing.files[0] else b
                for b in current
            ]
        for save in range(1, saves + 1):
            shown = start + round((reached - start) * save / saves)
            body = [*current, *document[start:shown]]
            if save < saves and shown > start and body[-1]["kind"] == "prose":
                # The paragraph still being typed.
                spans = body[-1]["prose"]
                body[-1] = {**body[-1], "prose": spans[: max(1, len(spans) * save // saves)]}
            if body == last:
                continue  # An editor saves only what changed.
            sequence += 1
            edits.append(_autosave(entry, person, sequence, last, body))
            last = body
        if not edits:
            # A sitting that only added a line.
            last = [*last, writing.prose(1)]
            sequence += 1
            edits.append(_autosave(entry, person, sequence, current, last))
        notebooks.append(edits)
        current = last
        if sitting == sittings and number % 10 == 9:
            break  # Still being written: its last sitting's saves are its draft.
        kind = "submit" if signing and sitting == sittings else "checkpoint"
        notebooks.checkpoint(person, entry, kind, revision=entry.revision, edit=sequence, reason="")
        entry = Entity.objects.get(pk=entry.pk)
        sequence += 1
    return entry
