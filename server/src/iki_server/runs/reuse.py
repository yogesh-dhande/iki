"""Reusing an identical run's results, and reproducing a run exactly (ADR 0057).

A deterministic action's run gets a :func:`key`: a hash of everything its results
depend on. That's its plugin's commit, its params (a file param by its content), its
plugin's settings, each input's entity at the revision it reads with its type's schema
version, each output type's project review choice, and the setup build pinned for each
managed volume. If an earlier run with that key succeeded and the launcher can read
it, the new run reuses its results (:func:`find`, :func:`reuse`). It ends at once,
links the entities that run made into its own project, and runs nothing.

A reproduction runs a run again with all of that the same, and its seed too. It writes
nothing: when it ends, :func:`compare` says whether its results are the same.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.utils import timezone

from iki_server.audit import log as audit
from iki_server.entities import access, registry
from iki_server.entities.models import Entity, ProjectLink
from iki_server.files.models import File
from iki_server.runs import approvals, endings, included, input_files, live, output_reviews
from iki_server.runs.input_files import is_file_list
from iki_server.runs.models import (
    ActionRun,
    EffectKind,
    Job,
    JobState,
    RunEffect,
    RunInput,
    RunOutput,
    RunStatus,
    RunUpload,
)

if TYPE_CHECKING:
    from iki_server.accounts.models import User
    from iki_server.org.models import Project
    from iki_server.runs.models import RunBatch, WorkflowRun
    from iki_spec.model import Action

__all__ = ["MAX_EFFECTS", "blocked", "compare", "find", "key", "reproducible", "reuse"]

#: The most entities a run may have made for another to reuse its results: linking more
#: belongs in a run of its own (a bulk import is run again; its duplicates are reused).
MAX_EFFECTS = 10_000
#: The differences a reproduction lists; it counts the rest.
MAX_DIFFERENCES = 20
#: How many identical runs :func:`find` looks at, newest first.
_CANDIDATES = 5
#: What a reproduction compares: its results, not what it said about them.
COMPARED = ("creates", "creates_file", "updates", "metrics")
#: What it keeps apart from its results, as JSON pointers with ``*`` for any key: when each
#: record it created was fetched from its source. A run that fetches it again fetches it
#: at another time; what it fetched (the record's version, its SHA-256 and its values) is
#: compared. Nor are its messages compared.
NOT_COMPARED = ("#/creates/*/origin/retrieved_at", "#/messages")


def key(
    action: Action,
    sha: str,
    entities: Mapping[str, Sequence[Entity]],
    params: Mapping[str, Any],
    settings: Mapping[str, Any],
    pins: Sequence[included.Pin] = (),
    *,
    reviews: output_reviews.Choices,
    entry_revisions: Mapping[UUID, int | None],
    reference_mask: list[str],
    volumes: dict[str, Any] | None,
    image_digest: str = "",
    calendar: dict[str, str] | None = None,
) -> str:
    """The run's reuse key, or ``""`` when its results can't be reused: its action isn't
    deterministic, or its plugin is local code, which may have changed since. What its
    inputs' references name counts too, at its revisions (ADR 0105). If its volumes
    are still pending, keep the digest of the launch inputs for :func:`with_volumes`."""
    if not action.deterministic or not sha:
        return ""
    # A file param counts by its content: the same file uploaded twice is the same. A list
    # of files counts by theirs, in order.
    single = {
        name
        for name, value in params.items()
        if value is not None and name in action.params and action.params[name].type == "file"
    }
    lists = {
        name
        for name, value in params.items()
        if isinstance(value, list) and name in action.params and is_file_list(action.params[name])
    }
    wanted = [params[n] for n in single] + [v for n in lists for v in params[n]]
    contents = {
        str(pk): sha
        for pk, sha in File.objects.filter(pk__in=wanted).values_list("pk", "blob__sha256")
    }

    def counted(name: str, value: Any) -> Any:  # noqa: ANN401 - a param's JSON value
        if name in single and str(value) in contents:
            return f"sha256:{contents[str(value)]}"
        if name in lists:
            return [f"sha256:{contents[str(v)]}" if str(v) in contents else v for v in value]
        return value

    types = registry.types()
    document: dict[str, Any] = {
        "action": action.qualified_name,
        "plugin_sha": sha,
        "params": {name: counted(name, value) for name, value in sorted(params.items())},
        "settings": dict(settings),
        **({"calendar": calendar} if calendar is not None else {}),
        "inputs": {
            name: [
                [
                    str(e.pk),
                    e.revision,
                    e.type,
                    types[e.type].schema_version,
                    # A registry entry's values are the record's too (ADR 0115).
                    *([] if (at := entry_revisions[e.pk]) is None else [at]),
                ]
                for e in chosen
            ]
            for name, chosen in sorted(entities.items())
        },
    }
    if reviews:
        # Records keep these two values. Roles are resolved live (ADR 0304).
        document["output_reviews"] = {
            name: [pin.procedure, pin.flow] for name, pin in reviews.items()
        }
    if pins:
        # Only when there are any, so keys made before inputs could include stay the same.
        document["included"] = included.keyed(pins)
    if reference_mask:
        document["reference_mask"] = reference_mask
    if image_digest:
        document["image_digest"] = image_digest
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":"), default=str)
    return with_volumes(hashlib.sha256(encoded.encode()).hexdigest(), volumes)


def with_volumes(launch_key: str, volumes: dict[str, Any] | None) -> str:
    """Complete the launch digest with the immutable build ID for each managed volume."""
    if not launch_key or not volumes:
        return launch_key
    builds = {name: volume["build"] for name, volume in volumes.items()}
    encoded = json.dumps([launch_key, builds], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def find(
    user: User, reuse_key: str, project: Project, reviews: output_reviews.Choices
) -> ActionRun | None:
    """The newest run with this key that succeeded, ran (didn't reuse another), that `user`
    can read, and whose entities are all still there to reuse in `project`: none archived,
    none whose project keeps it to itself (ADR 0067), all with matching review pins,
    and no more than :data:`MAX_EFFECTS` of them."""
    if not reuse_key:
        return None
    candidates = (
        ActionRun.objects.filter(
            reuse_key=reuse_key,
            status=RunStatus.SUCCEEDED,
            reused_from__isnull=True,
            reproduces__isnull=True,
            project__in=access.readable_projects(user).values("pk"),
        )
        .exclude(reuse_key="")
        .order_by("-finished_at")[:_CANDIDATES]
    )
    for candidate in candidates:
        made = RunEffect.objects.filter(
            run=candidate, kind__in=[EffectKind.CREATED, EffectKind.REUSED]
        )
        if RunEffect.objects.filter(run=candidate)[: MAX_EFFECTS + 1].count() > MAX_EFFECTS:
            continue
        if made.exclude(entity__in=access.shareable_into(user, project).values("pk")).exists():
            continue
        records = list(
            Entity.objects.filter(pk__in=made.values("entity_id")).only(
                "type", "registry_id", "archived_at"
            )
        )
        if any(record.archived_at for record in records):
            continue
        if not output_reviews.match(project, records, reviews):
            continue
        return candidate
    return None


def reuse(
    user: User,
    action: Action,
    project: Project,
    entities: Mapping[str, Sequence[Entity]],
    params: dict[str, Any],
    settings: dict[str, Any],
    reason: str,
    original: ActionRun,
    *,
    hrid: str,
    entry_revisions: Mapping[UUID, int | None],
    batch: RunBatch | None = None,
    step: tuple[WorkflowRun, str] | None = None,
    pins: Sequence[included.Pin] = (),
) -> ActionRun:
    """A run that ends at once with `original`'s results: the entities it made (or reused)
    are linked into `project` and listed as this run's, reused. Call inside a transaction,
    with its inputs and params checked."""
    now = timezone.now()
    run = ActionRun.objects.create(
        status=RunStatus.SUCCEEDED,
        client=audit.current_oauth_client(),
        agent=audit.current_agent(),
        hrid=hrid,
        batch=batch,
        workflow=step[0] if step else None,
        workflow_step=step[1] if step else "",
        action=action.qualified_name,
        plugin_version=original.plugin_version,
        plugin_sha=original.plugin_sha,
        spec=original.spec,
        project=project,
        requested_by=user,
        via=audit.current_via(),
        reason=reason,
        tier=original.tier,
        environment=original.environment,
        environment_image=original.environment_image,
        environment_image_pull_secret=original.environment_image_pull_secret,
        params=params,
        plugin_settings=settings,
        calendar=original.calendar,
        volumes=original.volumes,
        seed=original.seed,
        reuse_key=original.reuse_key,
        reference_mask=original.reference_mask,
        reused_from=original,
        timeout=original.timeout,
        max_attempts=original.max_attempts,
        retry_on=original.retry_on,
        started_at=now,
        finished_at=now,
    )
    RunInput.objects.bulk_create(
        RunInput(
            run=run,
            name=name,
            position=index,
            entity=entity,
            revision=entity.revision,
            entry_revision=entry_revisions[entity.pk],
        )
        for name, chosen in entities.items()
        for index, entity in enumerate(chosen)
    )
    included.record(run, pins)
    input_files.record_given(run, included.manifest(run))
    made = list(
        RunEffect.objects.filter(
            run=original, kind__in=[EffectKind.CREATED, EffectKind.REUSED]
        ).order_by("id")
    )
    RunEffect.objects.bulk_create(
        RunEffect(run=run, entity_id=e.entity_id, kind=EffectKind.REUSED) for e in made
    )
    linked = set(
        ProjectLink.objects.filter(
            project=project, entity_id__in=[e.entity_id for e in made]
        ).values_list("entity_id", flat=True)
    )
    new = [e.entity_id for e in made if e.entity_id not in linked]
    ProjectLink.objects.bulk_create(
        ProjectLink(entity_id=entity_id, project=project, linked_by=user) for entity_id in new
    )
    for entity in Entity.objects.filter(pk__in=new).order_by("id"):
        audit.record("entity.linked", actor=user, target=entity, project=project)
    audit.record(
        "run.launched",
        actor=user,
        target=run,
        project=project,
        data={
            "action": action.qualified_name,
            "tier": run.tier,
            **approvals.launch_evidence(),
            "inputs": sum(len(e) for e in entities.values()),
            "reused_from": original.hrid,
            **({"calendar": run.calendar} if run.calendar is not None else {}),
            **({"batch": batch.hrid} if batch else {}),
            **({"workflow": step[0].hrid, "step": step[1]} if step else {}),
        },
    )
    endings.disposition(run)
    live.changed(run.pk, run.batch_id)
    return run


def compare(job: Job, run: ActionRun, document: dict[str, Any]) -> dict[str, Any]:
    """How a reproduction's output compares with the run it reproduces: ``matches``, and
    where they differ (a JSON pointer, and each value), files by their contents. Its
    environment's build counts too: the same commit should build the same one."""
    original = run.reproduces
    assert original is not None  # noqa: S101 - only called for reproductions
    before = (
        RunOutput.objects.filter(run=original).final().values_list("document", flat=True).first()
    )
    contents = _contents([original.pk, run.pk])
    then = _normal({k: (before or {}).get(k) for k in COMPARED}, contents)
    now = _normal({k: document.get(k) for k in COMPARED}, contents)
    fetched = _fetched_again(then, now)
    differences: list[dict[str, Any]] = []
    counted = [0]
    _diff(then, now, "", differences, counted)
    built = (
        Job.objects.filter(run=original, state=JobState.SUCCEEDED)
        .order_by("-attempt")
        .values_list("environment_build", flat=True)
        .first()
    ) or ""
    builds = {"original": built, "reproduced": job.environment_build}
    same_build = not built or not job.environment_build or built == job.environment_build
    return {
        "matches": counted[0] == 0 and same_build,
        "differences": differences,
        "more_differences": max(0, counted[0] - len(differences)),
        "environment_build": builds,
        "compared": list(COMPARED),
        "not_compared": list(NOT_COMPARED),
        "fetched_again": fetched[:MAX_DIFFERENCES],
        "more_fetched_again": max(0, len(fetched) - MAX_DIFFERENCES),
    }


def _fetched_again(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Each record both runs created from a source, at the same place in their outputs,
    that they fetched at different times: which, and when each fetched it. Its
    ``retrieved_at`` is taken out of both, so it isn't compared."""
    out: list[dict[str, Any]] = []
    then, now = before.get("creates"), after.get("creates")
    if not isinstance(then, list) or not isinstance(now, list):
        return out
    for index, (b, a) in enumerate(zip(then, now, strict=False)):
        b_origin = b.get("origin") if isinstance(b, dict) else None
        a_origin = a.get("origin") if isinstance(a, dict) else None
        b_at = b_origin.pop("retrieved_at", None) if isinstance(b_origin, dict) else None
        a_at = a_origin.pop("retrieved_at", None) if isinstance(a_origin, dict) else None
        if b_at == a_at:
            continue
        named = a_origin if isinstance(a_origin, dict) else b_origin or {}
        out.append(
            {
                "pointer": f"#/creates/{index}/origin/retrieved_at",
                "source": named.get("source"),
                "record": named.get("version") or named.get("id"),
                "original": b_at,
                "reproduced": a_at,
            }
        )
    # A create one output has and the other doesn't is a difference already: when it was
    # fetched isn't one more.
    for extra in (*then[len(now) :], *now[len(then) :]):
        if isinstance(extra, dict) and isinstance(extra.get("origin"), dict):
            extra["origin"].pop("retrieved_at", None)
    return out


def _contents(runs: list[Any]) -> dict[str, str]:
    """The files these runs' commands uploaded, by ID: their SHA-256."""
    return {
        str(file_id): sha
        for file_id, sha in RunUpload.objects.filter(
            run__in=runs, upload__file__isnull=False
        ).values_list("upload__file_id", "upload__file__blob__sha256")
    }


def _normal(value: Any, contents: dict[str, str]) -> Any:  # noqa: ANN401 - JSON
    """`value` with each file a command uploaded named by its content, not its ID."""
    if isinstance(value, dict):
        return {k: _normal(v, contents) for k, v in value.items()}
    if isinstance(value, list):
        return [_normal(v, contents) for v in value]
    if isinstance(value, str) and value in contents:
        return f"sha256:{contents[value]}"
    return value


def _diff(
    before: Any,  # noqa: ANN401 - JSON
    after: Any,  # noqa: ANN401 - JSON
    at: str,
    out: list[dict[str, Any]],
    counted: list[int],
) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        for name in sorted(before.keys() | after.keys(), key=str):
            _diff(before.get(name), after.get(name), f"{at}/{_escape(name)}", out, counted)
        return
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        for index, (b, a) in enumerate(zip(before, after, strict=True)):
            _diff(b, a, f"{at}/{index}", out, counted)
        return
    if before == after and type(before) is type(after):
        return
    counted[0] += 1
    if len(out) < MAX_DIFFERENCES:
        out.append({"pointer": f"#{at}", "original": _short(before), "reproduced": _short(after)})


def _escape(name: Any) -> str:  # noqa: ANN401 - a JSON key
    return str(name).replace("~", "~0").replace("/", "~1")


def _short(value: Any) -> Any:  # noqa: ANN401 - JSON
    """A value as a difference shows it: whole, unless it's long."""
    if isinstance(value, (dict, list)):
        text = json.dumps(value, sort_keys=True)
        return value if len(text) <= 200 else f"{text[:199]}…"
    if isinstance(value, str) and len(value) > 200:
        return f"{value[:199]}…"
    return value


def reproducible(run: ActionRun) -> ActionRun:
    """The run a reproduction of `run` reproduces: the one that ran. A run that reused
    another's results, or reproduced it, stands for that one."""
    return run.reused_from or run.reproduces or run


def blocked(original: ActionRun, sha: str, version: str) -> str | None:
    """Why `original` can't be reproduced exactly here, if it can't: the deployment runs
    other code for its plugin, or it ended without results to compare with."""
    plugin = original.action.split(".")[0]
    if original.plugin_sha != sha or original.plugin_version != version:
        ran = original.plugin_sha[:12] or "local code"
        here = sha[:12] or "local code"
        return (
            f"{original.hrid} ran the {plugin} plugin {original.plugin_version} ({ran}); this "
            f"deployment has {version} ({here}), so it can't be reproduced exactly here."
        )
    final = (
        RunOutput.objects.filter(run=original).final().values_list("document", flat=True).first()
    )
    if final is None or "park" in final:  # a parked attempt's output says where it waited
        return f"{original.hrid} ended without results to compare with."
    return None
