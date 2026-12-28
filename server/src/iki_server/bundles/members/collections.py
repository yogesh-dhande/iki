"""``collections.ndjson`` (ADR 0378): a whole project's instrument collection rules (row 62ak),
with all they collected and flagged.

A rule's lines are together, its own first:

- ``rule``: its editions, each with its config, who saved it and when; and the workers its
  editions name, by name and host, since a worker is the deployment's own;
- ``acquisition``: each acquisition its files were grouped into;
- ``source``: each path it watched, with the checksum it last saw there;
- ``collection``: each file it collected, oldest first, with where from, when, by which
  worker, its file (in ``files.ndjson``) and what it's linked to;
- ``flag``: each time a file it had collected changed or disappeared.

Only a whole project's bundle has them: a rule is the project's, not a record's. A file
still being collected doesn't go, as an upload in progress doesn't: its source's checksum
does, so a collector here takes it in once the rule runs again.

Where it's imported, a rule is added whole, keeping its IDs, its editions' authors and times,
and its collections' workers by name: they collected there, not here. It never collects as
it arrives. A Compute admin here approves it first, as any new rule, and its project's Admin
starts it. Its files stay where they are (data in place): they're registered where they
were, and since a collector reports what the rule has collected by path and checksum, a
file collected there isn't collected again here.

What it needs from this deployment:

- the worker its edition names, matched by its ID, else by its name or host: matched
  under another ID, the rule gets an edition naming it, saved by whoever imports it;
- for a label, a collector here with that label;
- for collecting in place, the bucket location allowed here.

Without one, the rule arrives paused, saying which is missing, with its history whole: it
runs again once an Admin edits it here.

A rule here already (an earlier import's) gets the editions and rows it hasn't, by ID: but
Iki won't merge two collection histories that went their own ways, and the plan says so.

Dry runs aren't carried: their listing is of the folder as a worker here saw it, and an
approval here runs a new one.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import batched
from typing import TYPE_CHECKING, Any

from django.db.models import F, Value
from django.db.models.functions import Greatest

from iki_server.audit import log
from iki_server.bundles import members
from iki_server.bundles.members._ledgers import ident, stamp
from iki_server.core.postgresql import cursors
from iki_server.entities.models import Entity
from iki_server.files import services
from iki_server.files.collection_config import CollectionRuleConfig
from iki_server.files.collection_models import (
    Collection,
    CollectionAcquisition,
    CollectionFlag,
    CollectionLink,
    CollectionPreviewEntry,
    CollectionRule,
    CollectionRuleVersion,
    CollectionSource,
)
from iki_server.files.models import File
from iki_server.org.services import Refused
from iki_server.runs import workers
from iki_server.runs.models import ActionRun, Worker, WorkerAdmission
from iki_spec.bundles import reading

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.org.models import Project

NAME = "collections"
#: How many rows are written at once.
BATCH = 1000
#: A rule's rows, by their line's ``row``, in the order they're written.
ROWS = ("acquisition", "source", "collection", "flag")


# --- Export ------------------------------------------------------------------------------------


def _names(project: Project) -> Iterator[uuid.UUID]:
    """The files the project's rules collected, and the records and runs they're linked to."""
    collected = Collection.objects.filter(source__rule__project=project, file__isnull=False)
    with cursors.rows(collected.values_list("file_id", flat=True), BATCH) as ids:
        yield from ids
    links = CollectionLink.objects.filter(collection__in=collected)
    yield from links.filter(entity__isnull=False).values_list("entity_id", flat=True)
    yield from links.filter(run__isnull=False).values_list("run_id", flat=True)


def _export(context: members.Exporting) -> Iterator[dict[str, Any]]:
    if not context.whole_project:
        return
    for rule in CollectionRule.objects.filter(project=context.project).order_by("pk"):
        yield _rule(context, rule)
        for a in CollectionAcquisition.objects.filter(rule=rule).order_by("created_at", "pk"):
            yield {
                "row": "acquisition",
                "rule": str(rule.pk),
                "id": str(a.pk),
                "folder": a.folder,
                "key": a.key,
                "key_digest": a.key_digest,
                "created_at": stamp(a.created_at),
            }
        with cursors.rows(
            CollectionSource.objects.filter(rule=rule).order_by("pk"), BATCH
        ) as sources:
            for s in sources:
                yield {
                    "row": "source",
                    "rule": str(rule.pk),
                    "id": str(s.pk),
                    "path_key": s.path_key,
                    "folder": s.folder,
                    "relative_path": s.relative_path,
                    "observed_at": stamp(s.observed_at),
                    "current_sha256": s.current_sha256,
                    "missing": s.missing,
                }
        collected = (
            Collection.objects.filter(source__rule=rule, file__isnull=False)
            .select_related("link")
            .order_by("collected_at", "pk")
        )
        with cursors.rows(collected, BATCH) as items:
            for c in items:
                link = getattr(c, "link", None)
                if link is not None and link.entity_id is not None:
                    context.references.add(link.entity_id)
                yield {
                    "row": "collection",
                    "rule": str(rule.pk),
                    "id": str(c.pk),
                    "source": str(c.source_id),
                    "edition": str(c.edition_id),
                    "worker": ident(c.worker_id),
                    "worker_name": c.worker_name,
                    "sha256": c.sha256,
                    "size": c.size,
                    "source_created_at": stamp(c.source_created_at),
                    "source_changed_at": stamp(c.source_changed_at),
                    "first_seen_at": stamp(c.first_seen_at),
                    "source_modified_at": stamp(c.source_modified_at),
                    "observed_at": stamp(c.observed_at),
                    "file": str(c.file_id),
                    "original": ident(c.original_id),
                    "collected_at": stamp(c.collected_at),
                    "acquisition": ident(c.acquisition_id),
                    "link": None
                    if link is None
                    else {
                        "id": str(link.pk),
                        "entity": ident(link.entity_id),
                        "run": ident(link.run_id),
                        "created_at": stamp(link.created_at),
                    },
                }
        for f in CollectionFlag.objects.filter(source__rule=rule).order_by("created_at", "pk"):
            yield {
                "row": "flag",
                "rule": str(rule.pk),
                "id": str(f.pk),
                "source": str(f.source_id),
                "edition": str(f.edition_id),
                "worker": ident(f.worker_id),
                "worker_name": f.worker_name,
                "kind": f.kind,
                "previous_sha256": f.previous_sha256,
                "observed_sha256": f.observed_sha256,
                "observed_at": stamp(f.observed_at),
                "created_at": stamp(f.created_at),
            }


def _rule(context: members.Exporting, rule: CollectionRule) -> dict[str, Any]:
    editions = list(rule.versions.order_by("version"))
    context.people.update(e.configured_by_id for e in editions)
    named = {e.config["worker_id"] for e in editions if e.config.get("worker_id")}
    return {
        "row": "rule",
        "id": str(rule.pk),
        "version": rule.version,
        "last_collection_at": stamp(rule.last_collection_at),
        "editions": [
            {
                "id": str(e.pk),
                "version": e.version,
                "configured_by": str(e.configured_by_id),
                "config": e.config,
                "created_at": stamp(e.created_at),
            }
            for e in editions
        ],
        "workers": [
            {"id": str(w.pk), "name": w.name, "hostname": w.hostname}
            for w in Worker.objects.filter(pk__in=named).order_by("pk")
        ],
    }


# --- What a rule needs here --------------------------------------------------------------------


@dataclass
class _Collectors:
    """The collection workers here that may collect for the project, read once."""

    project: Project
    _found: list[Worker] | None = None

    def all(self) -> list[Worker]:
        if self._found is None:
            self._found = [
                w
                for w in Worker.objects.filter(
                    tier=workers.SELF_HOSTED,
                    collection_only=True,
                    admission=WorkerAdmission.APPROVED,
                    revoked_at__isnull=True,
                ).order_by("pk")
                if workers.covers(w, self.project.pk)
            ]
        return self._found


def _needs(line: dict[str, Any], collectors: _Collectors, source: str) -> tuple[str, str | None]:
    """Whether the rule's current edition can collect here: why not (empty if it can), and
    the worker here it names under another ID, if it does."""
    current = next(e for e in line["editions"] if e["version"] == line["version"])
    config = CollectionRuleConfig.model_validate(current["config"])
    if config.object_prefix is not None:
        try:
            services.registration_location(f"{config.object_prefix}example", collectors.project)
        except Refused:
            return (
                f"Iki here doesn't register files at {config.object_prefix}, where the rule "
                f"collected in place at {source}: an administrator allows that location, "
                "then an Admin edits the rule.",
                None,
            )
    if config.label is not None:
        if any(config.label in w.labels for w in collectors.all()):
            return "", None
        return (
            f"No collection worker here that collects for this project has the label "
            f"{config.label}: give one the label, then edit the rule.",
            None,
        )
    wanted = str(config.worker_id)
    if any(str(w.pk) == wanted for w in collectors.all()):
        return "", None
    known = next((w for w in line["workers"] if w["id"] == wanted), None)
    name = known["name"] if known else wanted
    matched = [
        w
        for w in collectors.all()
        if known
        and (w.name == known["name"] or (known["hostname"] and w.hostname == known["hostname"]))
    ]
    if len(matched) == 1:
        return "", str(matched[0].pk)
    if matched:
        return (
            f"Several collection workers here are named {name}, which collected for the rule "
            f"at {source}: edit the rule to choose one.",
            None,
        )
    return (
        f"No collection worker here is {name}, which collected for the rule at {source}: "
        "register that PC's worker here, then edit the rule to choose it.",
        None,
    )


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _label(line: dict[str, Any]) -> str:
    current = next(e for e in line["editions"] if e["version"] == line["version"])
    return f"the {current['config']['instrument']} collection rule"


# --- What's here -------------------------------------------------------------------------------


@dataclass
class _Here:
    """A rule here, by the IDs and keys of what it has: what the bundle's rows add to it."""

    project: uuid.UUID | None = None
    editions: list[tuple[str, int]] = field(default_factory=list)
    ids: dict[str, set[str]] = field(default_factory=lambda: {r: set() for r in ROWS})
    #: Each row's natural key here, by row: the ID it has under that key.
    keys: dict[str, dict[Any, str]] = field(default_factory=lambda: {r: {} for r in ROWS})
    links: set[str] = field(default_factory=set)

    @classmethod
    def of(cls, rule: str) -> _Here:
        rule_id = uuid.UUID(rule)
        found = CollectionRule.objects.filter(pk=rule_id).values_list("project_id", flat=True)
        here = cls(project=found.first())
        if here.project is None:
            return here
        here.editions = [
            (str(pk), version)
            for pk, version in CollectionRuleVersion.objects.filter(rule_id=rule_id)
            .order_by("version")
            .values_list("pk", "version")
        ]
        for pk, digest in CollectionAcquisition.objects.filter(rule_id=rule_id).values_list(
            "pk", "key_digest"
        ):
            here.ids["acquisition"].add(str(pk))
            here.keys["acquisition"][digest] = str(pk)
        for pk, path_key in CollectionSource.objects.filter(rule_id=rule_id).values_list(
            "pk", "path_key"
        ):
            here.ids["source"].add(str(pk))
            here.keys["source"][path_key] = str(pk)
        for pk, source, sha, file in Collection.objects.filter(source__rule_id=rule_id).values_list(
            "pk", "source_id", "sha256", "file_id"
        ):
            here.ids["collection"].add(str(pk))
            here.keys["collection"][(str(source), sha)] = str(pk)
            if file is not None:
                here.keys["collection"][("file", str(file))] = str(pk)
        here.ids["flag"] = {
            str(pk)
            for pk in CollectionFlag.objects.filter(source__rule_id=rule_id).values_list(
                "pk", flat=True
            )
        }
        here.links = {
            str(pk)
            for pk in CollectionLink.objects.filter(
                collection__source__rule_id=rule_id
            ).values_list("collection_id", flat=True)
        }
        return here

    def clashes(self, line: dict[str, Any]) -> bool:
        """Whether the row is here under another ID: the two histories went their own ways."""
        kind = line["row"]
        if line["id"] in self.ids[kind]:
            return False
        if kind == "acquisition":
            return line["key_digest"] in self.keys[kind]
        if kind == "source":
            return line["path_key"] in self.keys[kind]
        if kind == "collection":
            return (line["source"], line["sha256"]) in self.keys[kind] or (
                "file",
                line["file"],
            ) in self.keys[kind]
        return False


def _new_editions(here: _Here, line: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The bundle's editions the rule here hasn't; None when the two went their own ways.
    One here since (such as the edition an import saved naming a worker here) is kept."""
    there = [(e["id"], e["version"]) for e in line["editions"]]
    shared = min(len(there), len(here.editions))
    if there[:shared] != here.editions[:shared]:
        return None
    editions: list[dict[str, Any]] = line["editions"]
    return editions[len(here.editions) :]


def _lines(bundle: reading.Bundle) -> Iterator[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Each rule's line, with its rows, a rule at a time."""
    rule: dict[str, Any] | None = None
    rows: list[dict[str, Any]] = []
    for line in bundle.lines(f"{NAME}.ndjson"):
        if line["row"] == "rule":
            if rule is not None:
                yield rule, rows
            rule, rows = line, []
        elif rule is None or line["rule"] != rule["id"]:
            raise reading.BundleError(
                "A collection rule's rows in the bundle aren't after its own line. Export it "
                "again from Iki."
            )
        else:
            rows.append(line)
    if rule is not None:
        yield rule, rows


# --- Plan --------------------------------------------------------------------------------------


@dataclass
class _Known:
    """What the bundle carries besides this member, read only if a row needs it."""

    bundle: reading.Bundle
    _files: set[str] | None = None
    _runs: set[str] | None = None

    def file(self, pk: str) -> bool:
        if self._files is None:
            self._files = {f["id"] for f in self.bundle.lines("files.ndjson")}
        return pk in self._files or File.objects.filter(pk=pk).exists()

    def run(self, pk: str, project: Project) -> bool:
        if self._runs is None:
            self._runs = {r["id"] for r in self.bundle.lines("runs.ndjson")}
        return pk in self._runs or ActionRun.objects.filter(pk=pk, project=project).exists()


def _plan(context: members.Planning) -> dict[str, Any]:
    section = dict.fromkeys(
        (
            "rules",
            "add",
            "extend",
            "here",
            "conflicts",
            "paused",
            "editions",
            "acquisitions",
            "sources",
            "collections",
            "flags",
            "links",
            "links_left",
        ),
        0,
    )
    project = context.made.project
    collectors = _Collectors(project)
    known = _Known(context.bundle)
    for line, rows in _lines(context.bundle):
        section["rules"] += 1
        label = _label(line)
        here = _Here.of(line["id"])
        if here.project is not None and here.project != project.pk:
            context.problems.append(
                f"{_capital(label)} is here already, in another project: Iki won't move it "
                "between projects."
            )
            context.decisions[line["id"]] = {"label": label, "action": "conflict"}
            section["conflicts"] += 1
            continue
        editions = _new_editions(here, line)
        clashing = editions is None or any(here.clashes(row) for row in rows)
        if clashing:
            context.problems.append(
                f"{_capital(label)} has been changed or has collected both here "
                "and where the bundle is from, and Iki won't merge two collection histories: "
                "import it into a project that hasn't it."
            )
            context.decisions[line["id"]] = {"label": label, "action": "conflict"}
            section["conflicts"] += 1
            continue
        assert editions is not None  # noqa: S101 - not clashing
        adds = {
            kind: [r for r in rows if r["row"] == kind and r["id"] not in here.ids[kind]]
            for kind in ROWS
        }
        links, left = 0, 0
        if any(not known.file(row["file"]) for row in adds["collection"]):
            context.problems.append(
                f"A file {label} collected isn't in the bundle or here. Export it again from Iki."
            )
        for row in adds["collection"]:
            link = row["link"]
            if link is None or row["id"] in here.links:
                continue
            if _target_here(context, known, link, project):
                links += 1
            else:
                left += 1
        decision: dict[str, Any] = {
            "label": label,
            "action": "add" if here.project is None else "extend",
            "editions": len(editions),
            **{f"{kind}s": len(adds[kind]) for kind in ROWS},
            "links": links,
            "links_left": left,
        }
        if here.project is not None and not editions and not any(adds.values()):
            decision = {"label": label, "action": "here"}
        elif here.project is None or editions:
            paused, worker = _needs(line, collectors, context.bundle.source)
            decision.update(paused=paused, worker=worker)
            section["paused"] += bool(paused)
        context.decisions[line["id"]] = decision
        section[decision["action"]] += 1
        for key in (
            "editions",
            "acquisitions",
            "sources",
            "collections",
            "flags",
            "links",
            "links_left",
        ):
            section[key] += decision.get(key, 0)
    return section


def _target_here(
    context: members.Planning, known: _Known, link: dict[str, Any], project: Project
) -> bool:
    """Whether what a collected file is linked to will be in the project: it comes with the
    bundle or is here. A purged record or an unfinished run doesn't come."""
    if link["entity"] is not None:
        return (
            context.fate(link["entity"]) is not None
            or Entity.objects.filter(
                pk=link["entity"], owner_project=project, purged_at__isnull=True
            ).exists()
        )
    return known.run(link["run"], project)


# --- Apply -------------------------------------------------------------------------------------


def _apply(context: members.Applying) -> dict[str, int]:
    written = dict.fromkeys(
        (
            "rules",
            "paused",
            "editions",
            "acquisitions",
            "sources",
            "collections",
            "flags",
            "links",
        ),
        0,
    )
    project = context.made.project
    for line, rows in _lines(context.bundle):
        decision = context.decisions.get(line["id"], {})
        action = decision.get("action")
        if action not in ("add", "extend"):
            continue
        here = _Here.of(line["id"])
        editions = _new_editions(here, line)
        if editions is None or len(editions) != decision["editions"]:
            raise reading.BundleError(
                f"{decision['label']} was changed while the import was applied, so nothing was "
                "imported. Plan it again."
            )
        if action == "add":
            CollectionRule.objects.create(
                id=line["id"],
                project=project,
                version=line["version"],
                last_collection_at=line["last_collection_at"],
                paused=decision["paused"],
            )
            written["rules"] += 1
        CollectionRuleVersion.objects.bulk_create(
            CollectionRuleVersion(
                id=e["id"],
                rule_id=line["id"],
                version=e["version"],
                configured_by=_who(context, e["configured_by"]),
                config=e["config"],
                created_at=e["created_at"],
            )
            for e in editions
        )
        written["editions"] += len(editions)
        for kind in ROWS:
            adding = [r for r in rows if r["row"] == kind and r["id"] not in here.ids[kind]]
            for batch in batched(adding, BATCH):
                _write(kind, batch, project, written)
        rule = CollectionRule.objects.select_for_update().get(pk=line["id"])
        if action == "extend" and editions:
            _restart(rule, line["version"], decision["paused"])
        if decision.get("worker") is not None:
            _name_worker(context, rule, decision["worker"])
        if line["last_collection_at"]:
            CollectionRule.objects.filter(pk=rule.pk).update(
                last_collection_at=Greatest(
                    F("last_collection_at"),
                    Value(dt.datetime.fromisoformat(line["last_collection_at"])),
                )
            )
        written["paused"] += bool(decision.get("paused"))
    return written


def _who(context: members.Applying, person: str) -> User:
    user = context.user(person)
    if user is None:
        raise reading.BundleError(
            "Who saved a collection rule's edition isn't among the bundle's people. Export it "
            "again from Iki."
        )
    return user


def _write(
    kind: str, batch: tuple[dict[str, Any], ...], project: Project, written: dict[str, int]
) -> None:
    if kind == "acquisition":
        CollectionAcquisition.objects.bulk_create(
            CollectionAcquisition(
                id=r["id"],
                rule_id=r["rule"],
                folder=r["folder"],
                key=r["key"],
                key_digest=r["key_digest"],
                created_at=r["created_at"],
            )
            for r in batch
        )
        written["acquisitions"] += len(batch)
    elif kind == "source":
        CollectionSource.objects.bulk_create(
            CollectionSource(
                id=r["id"],
                rule_id=r["rule"],
                path_key=r["path_key"],
                folder=r["folder"],
                relative_path=r["relative_path"],
                observed_at=r["observed_at"],
                current_sha256=r["current_sha256"],
                missing=r["missing"],
            )
            for r in batch
        )
        written["sources"] += len(batch)
    elif kind == "collection":
        Collection.objects.bulk_create(
            Collection(
                id=r["id"],
                source_id=r["source"],
                edition_id=r["edition"],
                # Another deployment's worker collected it: it's named, not linked.
                worker=None,
                worker_name=r["worker_name"],
                sha256=r["sha256"],
                size=r["size"],
                source_created_at=r["source_created_at"],
                source_changed_at=r["source_changed_at"],
                first_seen_at=r["first_seen_at"],
                source_modified_at=r["source_modified_at"],
                observed_at=r["observed_at"],
                file_id=r["file"],
                original_id=r["original"],
                collected_at=r["collected_at"],
                acquisition_id=r["acquisition"],
            )
            for r in batch
        )
        written["collections"] += len(batch)
        links = [r["link"] | {"collection": r["id"]} for r in batch if r["link"] is not None]
        entities = set(
            Entity.objects.filter(
                pk__in=[k["entity"] for k in links if k["entity"]],
                owner_project=project,
                purged_at__isnull=True,
            ).values_list("pk", flat=True)
        )
        runs = set(
            ActionRun.objects.filter(
                pk__in=[k["run"] for k in links if k["run"]], project=project
            ).values_list("pk", flat=True)
        )
        made = CollectionLink.objects.bulk_create(
            CollectionLink(
                id=k["id"],
                collection_id=k["collection"],
                entity_id=k["entity"],
                run_id=k["run"],
                created_at=k["created_at"],
            )
            for k in links
            if (k["entity"] and uuid.UUID(k["entity"]) in entities)
            or (k["run"] and uuid.UUID(k["run"]) in runs)
        )
        written["links"] += len(made)
    else:
        CollectionFlag.objects.bulk_create(
            CollectionFlag(
                id=r["id"],
                source_id=r["source"],
                edition_id=r["edition"],
                worker=None,
                worker_name=r["worker_name"],
                kind=r["kind"],
                previous_sha256=r["previous_sha256"],
                observed_sha256=r["observed_sha256"],
                observed_at=r["observed_at"],
                created_at=r["created_at"],
            )
            for r in batch
        )
        written["flags"] += len(batch)


def _restart(rule: CollectionRule, version: int, paused: str) -> None:
    """A rule here that the bundle brings editions to stops, as saving an edition does here,
    and waits for a Compute admin's approval of its new source."""
    rule.version = version
    rule.paused = paused
    rule.worker = None
    rule.heartbeat_at = None
    rule.backlog = 0
    rule.error = ""
    rule.quiet_notified = False
    rule.folder_missing = False
    rule.started_at = None
    rule.approved_at = None
    rule.preview_id = None
    rule.preview_at = None
    CollectionPreviewEntry.objects.filter(rule=rule).delete()
    rule.save()


def _name_worker(context: members.Applying, rule: CollectionRule, worker: str) -> None:
    """The edition, saved by whoever imports it, that names the worker here the rule's
    worker there was matched to by name or host."""
    by = context.made.applied_by
    if by is None:
        raise reading.BundleError("Nobody is applying the import.")
    current = rule.versions.get(version=rule.version)
    after = {**current.config, "worker_id": worker}
    rule.version += 1
    rule.save(update_fields=["version"])
    rule.versions.create(version=rule.version, configured_by=by, config=after)
    log.record(
        "collection.rule_configured",
        target=rule,
        actor=by,
        project=rule.project,
        data={
            "version": rule.version,
            "before": current.config,
            "after": after,
            "import": str(context.made.pk),
        },
    )


members.register(
    members.Member(
        name=NAME,
        line="collectionRow",
        export=_export,
        plan=_plan,
        apply=_apply,
        names=_names,
    )
)
