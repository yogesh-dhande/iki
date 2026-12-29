"""Collection uses the standard upload and registration checks before publishing evidence."""

import base64
import binascii
import datetime as dt
import hashlib
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID, uuid4

from django.db import models, transaction
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Greatest
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log
from iki_server.core.postgresql import cursors
from iki_server.entities import registry
from iki_server.entities.models import Entity
from iki_server.files import acquired, services, storage
from iki_server.files.collection_config import (
    CollectionHealthIn,
    CollectionLinkRule,
    CollectionLinkTarget,
    CollectionObservation,
    CollectionPreviewIn,
    CollectionRuleConfig,
    safe_relative_path,
)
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
from iki_server.files.models import File, Registration, Upload, UploadState
from iki_server.notifications import kinds
from iki_server.notifications.services import notify
from iki_server.org import permissions
from iki_server.org.models import Project, ProjectRole
from iki_server.org.services import Refused
from iki_server.runs import workers
from iki_server.runs.models import ActionRun, Worker, WorkerAdmission
from iki_spec.globs import matches

LEASE = dt.timedelta(seconds=120)
QUIET = kinds.register(
    kinds.Kind(
        "files.collection_quiet",
        "Instrument collection has gone quiet",
        "A watched instrument folder has not delivered a file or reported in on time.",
        "Files",
    )
)


def _validate_link(linking: CollectionLinkRule | None) -> None:
    if linking is None or linking.entity_type is None:
        return
    if linking.entity_type not in registry.types():
        raise Refused("Choose an installed record type.", field="linking")
    if linking.field is not None:
        field = registry.effective(linking.entity_type).fields.get(linking.field)
        if field is None or not isinstance(
            registry.model(linking.entity_type)._meta.get_field(linking.field),
            (models.CharField, models.TextField),
        ):
            raise Refused("Choose a text field on that record type.", field="linking")


@transaction.atomic
def configure(
    project: Project,
    actor: User,
    config: CollectionRuleConfig,
    *,
    rule_id: UUID | None = None,
    version: int = 0,
) -> CollectionRule:
    _validate_link(config.linking)
    if config.object_prefix is not None:
        services.registration_location(f"{config.object_prefix}example", project)
    if config.worker_id is not None and not any(
        workers.covers(worker, project.pk)
        for worker in Worker.objects.filter(
            admission=WorkerAdmission.APPROVED,
            pk=config.worker_id,
            tier=workers.SELF_HOSTED,
            revoked_at__isnull=True,
            collection_only=True,
        )
    ):
        raise Refused("Choose a collection worker assigned to this project.", field="worker_id")
    rule = (
        CollectionRule.objects.create(project=project)
        if rule_id is None
        else CollectionRule.objects.select_for_update().filter(pk=rule_id, project=project).first()
    )
    if rule is None:
        raise LookupError("No such collection rule.")
    if rule.version != version:
        raise Refused("The collection rule has changed. Read its current version and try again.")
    previous = rule.versions.get(version=version).config if version else None
    value = config.model_dump(mode="json")
    date_only = previous is not None and {
        key: val for key, val in previous.items() if key != "effective_from"
    } == {key: val for key, val in value.items() if key != "effective_from"}
    rule.version += 1
    # A paused rule (ADR 0378) runs again once an admin saves an edition here: its worker or
    # location is checked above, and a label is theirs to choose.
    rule.paused = ""
    if not date_only:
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
    rule.versions.create(version=rule.version, configured_by=actor, config=value)
    log.record(
        "collection.rule_configured",
        target=rule,
        actor=actor,
        project=project,
        data={"version": rule.version, "before": previous, "after": value},
    )
    return rule


def edition(rule: CollectionRule) -> CollectionRuleVersion:
    return rule.versions.select_related("configured_by").get(version=rule.version)


@transaction.atomic
def set_state(
    rule_id: UUID,
    version: int,
    actor: User,
    change: str,
) -> CollectionRule:
    """Approve a server-defined source, request a dry run, or start and stop intake."""
    rule = (
        CollectionRule.objects.select_for_update(of=("self",))
        .select_related("project")
        .get(pk=rule_id)
    )
    if rule.version != version:
        raise Refused("The collection rule has changed. Read the current version first.")
    row = edition(rule)
    config = CollectionRuleConfig.model_validate(row.config)
    now = timezone.now()
    if rule.paused and change in {"approve", "preview", "start"}:
        raise Refused(rule.paused)
    if change == "approve":
        if rule.approved_at is not None:
            return rule
        if rule.project.is_archived or not permissions.can(
            row.configured_by,
            permissions.Action.PROJECT_MANAGE,
            rule.project,
        ):
            raise Refused("The rule no longer has a project Admin's authority.")
        rule.approved_at = now
    elif rule.approved_at is None:
        raise Refused("A Compute admin must approve this rule edition first.")
    if change in {"preview", "approve"}:
        if rule.started_at is not None:
            raise Refused("Stop collection before running a dry run.")
        rule.preview_id = uuid4()
        rule.preview_at = None
        CollectionPreviewEntry.objects.filter(rule=rule).delete()
    elif change == "start":
        if rule.started_at is not None:
            return rule
        if not config.enabled or rule.project.is_archived:
            raise Refused("Only an enabled rule in an active project can start.")
        rule.started_at = now
        if rule.preview_at is None:
            rule.preview_id = None
            CollectionPreviewEntry.objects.filter(rule=rule).delete()
        rule.heartbeat_at = None
        rule.folder_missing = False
        rule.quiet_notified = False
    elif change == "stop":
        if rule.started_at is None:
            return rule
        rule.started_at = None
        if rule.preview_at is None:
            rule.preview_id = None
        rule.worker = None
        rule.heartbeat_at = None
        rule.backlog = 0
        rule.error = ""
        rule.folder_missing = False
        rule.quiet_notified = False
    rule.save()
    date = effective_date(rule, config)
    log.record(
        f"collection.rule_{change}",
        target=rule,
        actor=actor,
        project=rule.project,
        data={
            "version": version,
            "effective_from": date.isoformat() if date is not None else config.effective_from,
        },
    )
    return rule


def effective_date(rule: CollectionRule, config: CollectionRuleConfig) -> dt.datetime | None:
    if config.effective_from == "all":
        return None
    return config.effective_from or rule.started_at


def rule_status(rule: CollectionRule) -> str:
    if rule.paused:
        return "paused"
    if rule.started_at is None:
        return "stopped"
    now = timezone.now()
    if rule.heartbeat_at is None:
        return "starting" if now - rule.started_at < LEASE else "unresponsive"
    if now - rule.heartbeat_at >= LEASE:
        return "unresponsive"
    return "folder_not_found" if rule.folder_missing else "online"


def _eligible(
    worker: Worker,
    row: CollectionRuleVersion,
    config: CollectionRuleConfig,
) -> bool:
    return (
        row.rule.approved_at is not None
        and worker.tier == workers.SELF_HOSTED
        and worker.collection_only
        and worker.revoked_at is None
        and (
            config.worker_id == worker.pk
            or (config.label is not None and config.label in worker.labels)
        )
        and not row.rule.project.is_archived
        and permissions.can(row.configured_by, permissions.Action.PROJECT_MANAGE, row.rule.project)
    )


def assigned(worker: Worker) -> list[dict[str, Any]]:
    if worker.tier != workers.SELF_HOSTED or not worker.collection_only:
        return []
    editions = (
        CollectionRuleVersion.objects.select_related("rule__project__team", "configured_by")
        .filter(
            version=models.F("rule__version"),
            rule__project__in=workers.covered(worker),
            rule__approved_at__isnull=False,
        )
        .filter(
            models.Q(rule__started_at__isnull=False)
            | models.Q(rule__preview_id__isnull=False, rule__preview_at__isnull=True)
        )
        .filter(
            models.Q(config__worker_id=str(worker.pk)) | models.Q(config__label__in=worker.labels)
        )
    )
    return [
        {
            "id": row.rule_id,
            "version": row.version,
            "config": config,
            "started_at": row.rule.started_at,
            "effective_from": effective_date(row.rule, config),
            "preview_id": row.rule.preview_id if row.rule.preview_at is None else None,
        }
        for row in editions
        if _eligible(worker, row, config := CollectionRuleConfig.model_validate(row.config))
    ]


def _worker_rule(
    worker: Worker,
    rule_id: UUID,
    version: int,
    *,
    lock: bool = False,
    claim: bool = False,
    preview: bool = False,
) -> tuple[CollectionRule, CollectionRuleVersion, CollectionRuleConfig]:
    rules = CollectionRule.objects.select_related("project__team")
    if lock:
        rules = rules.select_for_update(of=("self",))
    rule = rules.filter(pk=rule_id).first()
    if rule is None or worker.tier != workers.SELF_HOSTED:
        raise LookupError("No such assigned collection rule.")
    current = Worker.objects.get(pk=worker.pk)
    row = edition(rule)
    config = CollectionRuleConfig.model_validate(row.config)
    if not workers.covers(current, rule.project_id) or not _eligible(current, row, config):
        raise LookupError("No such assigned collection rule.")
    if rule.version != version:
        raise Refused("Refresh the collection rule before reporting.")
    if not (claim or preview) and rule.started_at is None:
        raise Refused("This collection rule is stopped.")

    live = rule.heartbeat_at is not None and rule.heartbeat_at > timezone.now() - LEASE
    if (rule.worker_id != worker.pk and (live or not claim)) or (not live and not claim):
        raise Refused("This worker does not hold the collection rule.")
    return rule, row, config


@transaction.atomic
def heartbeat(worker: Worker, rule_id: UUID, report: CollectionHealthIn) -> None:
    rule, _, _ = _worker_rule(worker, rule_id, report.version, lock=True, claim=True)
    rule.worker = worker
    rule.heartbeat_at = timezone.now()
    rule.backlog = report.backlog
    rule.error = report.error
    rule.folder_missing = report.folder_missing
    rule.save(update_fields=["worker", "heartbeat_at", "backlog", "error", "folder_missing"])


def tracked(worker: Worker, rule_id: UUID, version: int) -> models.QuerySet[CollectionSource]:
    rule, _, config = _worker_rule(worker, rule_id, version)
    return rule.sources.filter(folder=config.folder, missing=False).exclude(current_sha256="")


def _included(config: CollectionRuleConfig, path: str) -> bool:
    return (
        not (config.marker_suffix and path.endswith(config.marker_suffix))
        and any(matches(pattern, path) for pattern in config.include)
        and not any(matches(pattern, path) for pattern in config.exclude)
    )


@transaction.atomic
def preview_report(worker: Worker, rule_id: UUID, report: CollectionPreviewIn) -> None:
    rule, _, config = _worker_rule(worker, rule_id, report.version, lock=True, preview=True)
    if rule.preview_id != report.preview_id or rule.started_at is not None:
        raise Refused("Refresh the rule before reporting its dry run.")
    if rule.preview_at is not None:
        return
    if report.reset:
        CollectionPreviewEntry.objects.filter(rule=rule, preview=report.preview_id).delete()
    for candidate in report.files:
        relative = safe_relative_path(candidate.relative_path)
        if not _included(config, relative):
            raise Refused("A dry-run file does not match this rule.")
        facts: dict[str, Any] = {}
        if candidate.csv_prefix and config.linking and config.linking.content_field:
            if PurePosixPath(relative).suffix.lower() != ".csv":
                raise Refused("Only the CSV reader accepts a dry-run prefix.")
            try:
                prefix = base64.b64decode(candidate.csv_prefix, validate=True)
            except (ValueError, binascii.Error) as error:
                raise Refused("The dry-run prefix must be base64.") from error
            if len(prefix) > 16 * 1024 or len(prefix) > candidate.size:
                raise Refused("The dry-run prefix is larger than the bounded reader input.")
            metadata = acquired.read_metadata("csv", acquired.BytesSource(prefix))
            facts = {
                key: {"value": fact.value}
                for key, fact in metadata.facts.items()
                if len(prefix) == candidate.size or not fact.stated_in.startswith("CSV column ")
            }
        link = _by_rule(rule.project, config.linking, relative, facts)
        CollectionPreviewEntry.objects.update_or_create(
            rule=rule,
            preview=report.preview_id,
            path_key=hashlib.sha256(relative.encode()).hexdigest(),
            defaults={
                "relative_path": relative,
                "size": candidate.size,
                "complete": candidate.complete,
                "modified_at": candidate.modified_at,
                "acquisition": config.grouping.key(relative) if config.grouping else "",
                "entity_id": link.entity_id if link else None,
                "run_id": link.run_id if link else None,
            },
        )
    if report.finished:
        rule.preview_at = timezone.now()
        rule.save(update_fields=["preview_at"])


def _flag(
    source: CollectionSource,
    row: CollectionRuleVersion,
    worker: Worker,
    report: CollectionObservation,
) -> None:
    if not source.current_sha256 or source.current_sha256 == report.sha256:
        return
    if source.missing and report.sha256 is None:
        return
    flag = CollectionFlag.objects.create(
        source=source,
        edition=row,
        worker=worker,
        worker_name=worker.name,
        kind="missing" if report.sha256 is None else "changed",
        previous_sha256=source.current_sha256,
        observed_sha256=report.sha256,
        observed_at=report.observed_at,
    )
    log.record(
        "collection.source_flagged",
        target=flag,
        project=row.rule.project,
        data={
            "rule": str(row.rule_id),
            "version": row.version,
            "worker": str(worker.pk),
            "folder": source.folder,
            "path": source.relative_path,
            "kind": flag.kind,
            "previous_sha256": flag.previous_sha256,
            "observed_sha256": flag.observed_sha256,
            "observed_at": flag.observed_at.isoformat(),
        },
    )


def transfer(found: Collection) -> dict[str, Any]:
    upload, registration = found.upload, found.registration
    if found.file_id:
        return {"id": found.pk, "state": "ready"}
    if upload is not None:
        return {
            "id": found.pk,
            "state": "failed"
            if upload.state in (UploadState.CANCELLED, UploadState.EXPIRED)
            else upload.state,
            "size": upload.size,
            "part_size": upload.part_size,
            "error": upload.error,
        }
    if registration is not None:
        return {"id": found.pk, "state": registration.state, "error": registration.error}
    raise Refused("This observation has no transfer.")


@transaction.atomic
def observe(worker: Worker, rule_id: UUID, report: CollectionObservation) -> dict[str, Any]:
    rule, row, config = _worker_rule(worker, rule_id, report.version, lock=True)
    if not _included(config, report.relative_path):
        raise Refused("That path is excluded by this collection rule.", field="relative_path")
    path_key = hashlib.sha256(f"{config.folder}\n{report.relative_path}".encode()).hexdigest()
    cutoff = effective_date(rule, config)
    before_cutoff = (
        cutoff is not None and report.modified_at is not None and report.modified_at < cutoff
    )
    if before_cutoff and not CollectionSource.objects.filter(rule=rule, path_key=path_key).exists():
        return {"id": rule.pk, "state": "skipped"}
    source, unseen = CollectionSource.objects.get_or_create(
        rule=rule,
        path_key=path_key,
        defaults={
            "folder": config.folder,
            "relative_path": report.relative_path,
            "observed_at": report.observed_at,
        },
    )
    if unseen or report.observed_at > source.observed_at:
        _flag(source, row, worker, report)
        source.observed_at = report.observed_at
        source.missing = report.sha256 is None
        if report.sha256 is not None:
            source.current_sha256 = report.sha256
        source.save(update_fields=["observed_at", "missing", "current_sha256"])
    if report.sha256 is None:
        return {"id": source.pk, "state": "missing"}
    if before_cutoff:
        return {"id": source.pk, "state": "skipped"}
    assert report.size is not None and report.modified_at is not None  # noqa: S101
    item, _ = Collection.objects.get_or_create(
        source=source,
        sha256=report.sha256,
        defaults={
            "edition": row,
            "worker": worker,
            "worker_name": worker.name,
            "size": report.size,
            "observed_at": report.observed_at,
            "source_created_at": report.created_at,
            "source_changed_at": report.changed_at,
            "first_seen_at": report.first_seen_at or report.observed_at,
            "source_modified_at": report.modified_at,
        },
    )
    if (
        item.file_id
        or item.registration_id
        or (
            item.upload is not None
            and item.upload.state not in (UploadState.EXPIRED, UploadState.CANCELLED)
        )
    ):
        return transfer(item)
    try:
        with transaction.atomic():
            _begin(item, row, config, report)
    except Refused as error:
        # Keep the observed source change even if the storage destination cannot take it.
        return {"id": item.pk, "state": "retry", "error": str(error)}
    except storage.StorageError:
        return {"id": item.pk, "state": "retry", "error": "The file store is unavailable."}
    return transfer(item)


def _begin(
    item: Collection,
    row: CollectionRuleVersion,
    config: CollectionRuleConfig,
    report: CollectionObservation,
) -> None:
    rule = row.rule
    assert report.sha256 is not None and report.size is not None  # noqa: S101
    name = PurePosixPath(report.relative_path).name
    actor = row.configured_by
    if config.mode == "in_place":
        registration = services.register(
            actor,
            rule.project,
            uri=f"{config.object_prefix}{report.relative_path}",
            name=name,
            expected_sha256=report.sha256,
            expected_size=report.size,
        )
        item.registration = registration
        item.save(update_fields=["registration"])
        if registration.file is not None:
            finish(registration.file, registration)
            item.refresh_from_db()
    else:
        item.upload = services.start(
            actor,
            rule.project,
            name=name,
            media_type="application/octet-stream",
            size=report.size,
            sha256=report.sha256,
            worker_upload=True,
        )
        item.save(update_fields=["upload"])


def uploading(worker: Worker, rule_id: UUID, item_id: UUID, version: int) -> Collection:
    rule, _, config = _worker_rule(worker, rule_id, version)
    item = (
        Collection.objects.select_related("upload", "registration", "source")
        .filter(pk=item_id, source__rule=rule, source__folder=config.folder)
        .first()
    )
    if item is None or item.upload is None or not _included(config, item.source.relative_path):
        raise LookupError("No such upload for this collection rule.")
    return item


def parts(upload: Upload, numbers: list[int]) -> list[dict[str, Any]]:
    count = storage.part_count(upload.size, upload.part_size)
    if any(not 1 <= number <= count for number in numbers):
        raise Refused(f"This upload has parts 1 to {count}.", field="numbers")
    arrived = services.arrived_parts(upload)
    if arrived is None:
        return []
    needed = [
        n
        for n in numbers
        if not any(
            size
            == (upload.part_size if n < count else upload.size - upload.part_size * (count - 1))
            for size, _ in arrived.get(n, [])
        )
    ]
    return services.parts(upload, needed, workers=True) if needed else []


def _by_rule(
    project: Project,
    linking: CollectionLinkRule | None,
    path: str,
    facts: dict[str, Any],
) -> CollectionLinkTarget | None:
    if linking is None:
        return None
    from_file = facts.get(linking.content_field, {}).get("value") if linking.content_field else None
    from_path = linking.value(path)
    for value in (from_file, from_path):
        if isinstance(value, str) and value and (target := _match_target(project, linking, value)):
            return target
    return None


def _match_target(
    project: Project, linking: CollectionLinkRule, value: str
) -> CollectionLinkTarget | None:
    if linking.entity_type is None:
        runs = ActionRun.objects.filter(project=project)
        if linking.field is None:
            runs = runs.filter(hrid=value)
        else:
            runs = runs.alias(collection_value=KeyTextTransform(linking.field, "params")).filter(
                collection_value=value,
            )
        ids = list(runs.values_list("pk", flat=True)[:2])
        return CollectionLinkTarget(run_id=ids[0]) if len(ids) == 1 else None
    entity_type = linking.entity_type
    if entity_type not in registry.types():
        return None
    entities = Entity.objects.filter(
        owner_project=project,
        type__in=registry.subtypes(entity_type),
        archived_at__isnull=True,
        purged_at__isnull=True,
    )
    if linking.field is None:
        matched = entities.filter(hrid=value)
    else:
        if linking.field not in registry.effective(entity_type).fields:
            return None
        model = registry.model(entity_type)
        values = model._default_manager.filter(**{linking.field: value}).values("pk")
        matched = entities.filter(pk__in=values)
    ids = list(matched.values_list("pk", flat=True)[:2])
    return CollectionLinkTarget(entity_id=ids[0]) if len(ids) == 1 else None


def _link(item: Collection, target: CollectionLinkTarget, actor: User | None) -> CollectionLink:
    project = item.source.rule.project
    if (
        target.run_id is not None
        and not ActionRun.objects.filter(
            pk=target.run_id,
            project=project,
        ).exists()
    ):
        raise LookupError("No such run in the collection's project.")
    if (
        target.entity_id is not None
        and not Entity.objects.filter(
            pk=target.entity_id,
            owner_project=project,
            archived_at__isnull=True,
            purged_at__isnull=True,
        ).exists()
    ):
        raise LookupError("No such active record in the collection's project.")
    link = CollectionLink.objects.create(
        collection=item,
        run_id=target.run_id,
        entity_id=target.entity_id,
    )
    reason = (target.reason or "").strip()
    log.record(
        "collection.linked",
        actor=actor,
        project=project,
        target=item,
        data={
            "file": str(item.file_id),
            **target.model_dump(mode="json", exclude={"reason"}),
            **({"reason": reason} if reason else {}),
        },
    )
    return link


@transaction.atomic
def link(
    project: Project, item_id: UUID, target: CollectionLinkTarget, actor: User
) -> CollectionLink:
    item = (
        Collection.objects.select_for_update()
        .filter(
            pk=item_id,
            source__rule__project=project,
            file__isnull=False,
        )
        .first()
    )
    if item is None:
        raise LookupError("No such collected file.")
    if CollectionLink.objects.filter(collection=item).exists():
        raise Refused("This collection already has a link.")
    # Serialize the decision with a change to the project's setting. Links
    # made automatically by a rule have their own recorded provenance.
    owner = Project.objects.select_for_update(no_key=True).get(pk=project.pk)
    if owner.regulated and not (target.reason or "").strip():
        raise Refused("Give a reason for linking this file in a regulated project.", field="reason")
    return _link(item, target, actor)


def finish(file: File, origin: Upload | Registration) -> None:
    """Publish collection provenance in the same transaction as the verified File."""
    key = "upload" if isinstance(origin, Upload) else "registration"
    item = (
        Collection.objects.select_related("source__rule__project", "edition")
        .filter(**{key: origin})
        .first()
    )
    if item is None:
        # A previously verified object can register synchronously. observe() adds the
        # relation and calls finish again before its enclosing transaction commits.
        return
    rule = item.source.rule
    # Serializes whichever verification finishes first for this source.
    CollectionRule.objects.select_for_update().get(pk=rule.pk)
    original = (
        item.source.collections.filter(
            file__isnull=False,
            original__isnull=True,
        )
        .order_by("collected_at", "id")
        .first()
    )
    config = CollectionRuleConfig.model_validate(item.edition.config)
    if config.grouping is not None and (key := config.grouping.key(item.source.relative_path)):
        identity = f"{item.source.folder}\n{config.grouping.by}\n{config.grouping.separator}\n{key}"
        item.acquisition, _ = CollectionAcquisition.objects.get_or_create(
            rule=rule,
            key_digest=hashlib.sha256(identity.encode()).hexdigest(),
            defaults={"folder": item.source.folder, "key": key},
        )
    item.file = file
    item.original = original
    item.collected_at = timezone.now()
    item.save(update_fields=["file", "original", "collected_at", "acquisition"])
    CollectionRule.objects.filter(pk=rule.pk).update(
        last_collection_at=Greatest("last_collection_at", item.collected_at),
    )
    log.record(
        "collection.collected",
        target=item,
        project=rule.project,
        data={
            "file": str(file.pk),
            "rule": str(rule.pk),
            "version": item.edition.version,
            "instrument": config.instrument,
            "worker": str(item.worker_id),
            "folder": item.source.folder,
            "path": item.source.relative_path,
            "size": item.size,
            "sha256": item.sha256,
            "original": str(original.pk) if original else None,
            "acquisition": str(item.acquisition_id) if item.acquisition_id else None,
            "source_created_at": item.source_created_at.isoformat()
            if item.source_created_at
            else None,
            "source_modified_at": item.source_modified_at.isoformat(),
            "source_changed_at": item.source_changed_at.isoformat()
            if item.source_changed_at
            else None,
            "first_seen_at": item.first_seen_at.isoformat() if item.first_seen_at else None,
            "observed_at": item.observed_at.isoformat(),
        },
    )
    target = _by_rule(rule.project, config.linking, item.source.relative_path, file.facts)
    if target is not None:
        _link(item, target, None)


def quiet_rules() -> int:
    """Notify once per quiet period, with either a stale heartbeat or stale intake."""
    now = timezone.now()
    sent = 0
    candidates = CollectionRuleVersion.objects.filter(
        version=models.F("rule__version"), rule__started_at__isnull=False
    )
    with cursors.rows(candidates) as scan:
        for row in scan:
            config = CollectionRuleConfig.model_validate(row.config)
            deadline = now - dt.timedelta(seconds=config.quiet_seconds)
            with transaction.atomic():
                rule = (
                    CollectionRule.objects.select_for_update(of=("self",))
                    .select_related("project")
                    .get(pk=row.rule_id)
                )
                if (
                    rule.version != row.version
                    or rule.project.is_archived
                    or rule.started_at is None
                ):
                    continue
                last = max(rule.started_at, rule.last_collection_at or rule.started_at)
                heartbeat_at = rule.heartbeat_at or rule.started_at
                quiet = min(last, heartbeat_at) < deadline
                if quiet == rule.quiet_notified:
                    continue
                rule.quiet_notified = quiet
                rule.save(update_fields=["quiet_notified"])
                if quiet:
                    admins = permissions.members_with(rule.project, ProjectRole.ADMIN)
                    notify(
                        admins,
                        QUIET,
                        title=f"Instrument collection is quiet for {config.instrument}",
                        body=f"The watched folder is {config.folder}.",
                        project=rule.project,
                        path=f"/projects/{rule.project.slug}/files/",
                    )
                    sent += 1
    return sent
