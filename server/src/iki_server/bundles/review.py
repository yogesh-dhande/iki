"""Compare the decisions stored for a reviewed import with its locked replan (ADR 0096)."""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from itertools import islice
from typing import Any
from uuid import UUID

from iki_server.bundles.models import BundleImport, ImportEntity, ImportPerson
from iki_server.core.postgresql import cursors


@dataclass(frozen=True)
class Settled:
    """What the earlier imports of the same move brought here since a plan of its next was
    reviewed (ADR 0380): the differences they alone explain don't stop it.

    - ``entities``: their records, by ID, which the plan listed as arriving with the move,
      and which are here now;
    - ``people``: who they made or found each person they share with it to be, by the
      person's ID where they're from: a placeholder the first made, the next finds;
    - ``entries``: the registry entries they registered, by their IDs in the bundles (the
      same, since the bundles are from the same deployment), and as here.
    """

    entities: frozenset[str] = frozenset()
    people: Mapping[UUID, object] = field(default_factory=dict)
    entries: frozenset[str] = frozenset()
    entries_here: frozenset[UUID] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.entities or self.people or self.entries)


@dataclass
class ReviewedPlan:
    summary: dict[str, Any]
    entities: dict[UUID, Mapping[str, object]]
    people: dict[UUID, Mapping[str, object]]

    @classmethod
    def read(cls, made: BundleImport) -> ReviewedPlan:
        entities = ImportEntity.objects.filter(bundle_import=made).values(
            "entity_id",
            "type",
            "hrid",
            "hrid_here",
            "title",
            "action",
            "revisions",
            "adds",
            "why",
            "entry_id",
            "registers",
        )
        people = ImportPerson.objects.filter(bundle_import=made).values(
            "source_id",
            "kind",
            "name",
            "email",
            "user_id",
            "matched_by",
            "claimable_by",
            "suggested_id",
        )
        with cursors.rows(entities) as records, cursors.rows(people) as users:
            return cls(
                made.plan,
                {r["entity_id"]: r for r in records},
                {p["source_id"]: p for p in users},
            )

    def difference(self, new: ReviewedPlan, *, settled: Settled | None = None) -> str:
        """Name the first changes. All decisions must agree for an empty result, but those
        ``settled`` explains, which the move's earlier imports made (ADR 0380)."""
        reviewed = self
        if settled:
            reviewed = self._settled(new, settled)
            new = replace(new, summary=_without_tallies(new.summary))
        if reviewed == new:
            return ""
        changes = list(islice(reviewed._changes(new), 6))
        if len(changes) > 5:
            changes[5] = "Other decisions changed too. Review the new plan."
        if not changes:
            # Types, counts, outside references and applicability are part of the plan too.
            return "The import summary or its requirements changed."
        return " ".join(changes)

    def _settled(self, new: ReviewedPlan, settled: Settled) -> ReviewedPlan:
        """This plan, as it would read had the move's earlier imports been applied before it
        was reviewed: only what they brought differs, row by row. Its tallies, which follow
        from the rows, aren't compared."""
        summary = copy.deepcopy(_without_tallies(self.summary))
        decisions = summary.get("members", {})
        now = new.summary.get("members", {})
        outside = decisions.get("outside", {})
        for key in settled.entities & outside.keys():
            before, after = outside[key], now.get("outside", {}).get(key)
            # Listed as arriving with the move then, and here now.
            if before.get("arriving") and after == {"label": before["label"], "here": True}:
                outside[key] = after
        entries = decisions.get("entries", {})
        for key in settled.entries & entries.keys():
            if key not in now.get("entries", {}):
                del entries[key]  # registered by an earlier import of the move: here now
        people = dict(self.people)
        for key, before in self.people.items():
            after = new.people.get(key)
            # Who an earlier import of the move made them, or found them to be: as a
            # placeholder it made, or as the account it matched (by the move's mapping, say),
            # which this import now finds by that import (``imported``).
            if (
                after is not None
                and after.get("user_id") is not None
                and after.get("user_id") == settled.people.get(key)
                and before.get("user_id") in (None, after.get("user_id"))
            ):
                people[key] = after
        entities = dict(self.entities)
        for key, row in self.entities.items():
            after = new.entities.get(key)
            if (
                after is not None
                and row.get("registers")
                and not after.get("registers")
                and after.get("entry_id") in settled.entries_here
                and {**row, "registers": False, "entry_id": after.get("entry_id")} == after
            ):
                entities[key] = after
        return ReviewedPlan(summary, entities, people)

    def _changes(self, new: ReviewedPlan) -> Iterator[str]:
        for key in self.entities.keys() | new.entities.keys():
            before, after = self.entities.get(key), new.entities.get(key)
            if before == after:
                continue
            if before is None or after is None:
                yield f"The list of records changed at {key}."
                continue
            hrid = after["hrid"]
            if before["hrid_here"] != after["hrid_here"]:
                if not after["hrid_here"]:
                    yield f"{hrid} would now be renumbered."
                elif after["hrid_here"] == hrid:
                    yield f"{hrid} would now keep its source HRID."
                else:
                    yield f"{hrid} would now use {after['hrid_here']}."
            elif before["action"] != after["action"]:
                yield f"{hrid}'s action changed from {before['action']} to {after['action']}."
            elif (
                before["entry_id"] != after["entry_id"] or before["registers"] != after["registers"]
            ):
                yield f"{hrid}'s registry entry changed."
            else:
                yield f"The planned revisions or details for {hrid} changed."
        for key in self.people.keys() | new.people.keys():
            before_person, after_person = self.people.get(key), new.people.get(key)
            if before_person == after_person:
                continue
            if not after_person:
                yield f"The bundle would no longer import the person {key}."
            elif after_person["user_id"] is None:
                yield f"{after_person['email']} would now need a placeholder."
            elif before_person and before_person["user_id"] == after_person["user_id"]:
                yield f"Who {after_person['email']} is here was decided differently."
            else:
                yield f"{after_person['email']} would now match a local account."
        old_members = self.summary.get("members", {})
        new_members = new.summary.get("members", {})
        for group in old_members.keys() | new_members.keys():
            old = old_members.get(group, {})
            current = new_members.get(group, {})
            for key in old.keys() | current.keys():
                if old.get(key) != current.get(key):
                    member = current.get(key) or old[key]
                    label = member["label"]
                    if group == "outside" and key in current:
                        status = "available" if current[key]["here"] else "missing"
                        yield f"The outside reference {label} is now {status}."
                    elif group == "files":
                        yield f"How the import stores or reuses {label} changed."
                    elif group == "runs":
                        yield f"How the import handles run {label} and its HRID changed."
                    elif group == "entries":
                        yield f"The registry decision for {label} changed."
                    else:
                        # An optional member's row (ADR 0378), such as a comment or folder.
                        yield f"What the import does with {label} changed."

        if "members" not in self.summary:
            yield "This earlier plan needs a fresh review of its members."


def _without_tallies(summary: dict[str, Any]) -> dict[str, Any]:
    """A plan's summary without what's counted from its rows, which are compared one by one."""
    return {k: v for k, v in summary.items() if k not in ("counts", "outside")}
