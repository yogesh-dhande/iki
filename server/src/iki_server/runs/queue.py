"""The job queue: leasing jobs to workers, what they report, and retries (ADR 0043).

A worker leases the best queued job it can run: on its tier, that fits its
capacity, and (on the self-hosted tier) in a project its teams cover (ADR
0112). Projects with fewer jobs running go first, so one project's batch
can't starve the rest; then higher priority, then older. Rows are claimed with ``FOR UPDATE SKIP
LOCKED``, so workers never wait on each other.

Every lease has a new token and expires unless the worker's heartbeats
renew it. Every report names the token. A worker whose lease ran out (or
whose job was retried elsewhere) gets ``Stale``, so it can't change what
replaced it: a fencing token.

An attempt that ends badly is retried as a new job when the action's
``retries.on`` lists the reason and attempts remain, after a short backoff.
Otherwise the run ends. A cancelled run ends cancelled, whatever happened.

An action that's ``batchable`` runs several runs of a batch in one job
(ADR 0055). The worker leases one of them; up to ``batchable - 1`` more
queued runs of the same batch are *packed into* it, and its command gets
all their entities. Those attempts follow the one the worker holds: its
state, progress and log are theirs, and it counts once against quotas.
Its results are split back into each run's own, and each run ends, or is
retried, on its own.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import datetime, timedelta
from functools import cache, lru_cache
from typing import Any, NamedTuple

from django.conf import settings
from django.core.exceptions import EmptyResultSet
from django.db import DatabaseError, InterfaceError, connection, transaction
from django.db.models import (
    Case,
    Count,
    Exists,
    F,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
    When,
)
from django.db.models.expressions import RawSQL
from django.db.models.functions import Coalesce, Now
from django.utils import timezone
from opentelemetry import metrics

from iki_server.audit import log as audit
from iki_server.core import recovery_receipts, standby_drain
from iki_server.core.ids import uuid_array
from iki_server.entities import access, registry
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_server.runs import (
    budgets,
    catalog,
    checkpoints,
    costs,
    egress,
    endings,
    grants,
    included,
    launches,
    leases,
    live,
    outside,
    quotas,
    secrets,
    slurm,
    workers,
)
from iki_server.runs.lease_reads import JobRead, Key
from iki_server.runs.leases import HEARTBEAT_EVERY, LEASE_TTL, LogGap, Stale
from iki_server.runs.models import (
    FINISHED,
    HELD,
    ActionRun,
    Job,
    JobLog,
    JobState,
    RunApproval,
    RunInclusion,
    RunOutput,
    RunStatus,
    Worker,
    not_waiting_for_scan,
)
from iki_server.usage import execution
from iki_spec.compute import KUBERNETES

__all__ = [
    "HEARTBEAT_EVERY",
    "LEASE_TTL",
    "LogGap",
    "OutOfScope",
    "Stale",
    "append_log",
    "complete",
    "end_cancelled",
    "fail",
    "finish",
    "heartbeat",
    "heartbeats",
    "held",
    "interrupt_outside",
    "interrupt_worker",
    "lease",
    "notify",
    "outcome",
    "payload",
    "progress",
    "recover_expired",
]

#: How long each attempt waited before a worker leased it, recorded as the lease commits:
#: it sums across the pods that lease, so dashboards add them up (Compute → Overview shows
#: the queue as it is now).
queue_wait = metrics.get_meter("iki.compute").create_histogram(
    "iki.runs.queue_wait",
    unit="s",
    description="How long attempts waited in the queue before a worker leased them, by tier "
    "and, for a machine Iki started, its template.",
)

CHANNEL = "iki_jobs"
#: Retries wait this long times their attempt number, so a failing dependency gets a moment.
RETRY_BACKOFF = timedelta(seconds=10)

#: Why an attempt ended → the run's status, if it isn't retried.
_FINAL = {
    "failed": RunStatus.FAILED,
    "timed_out": RunStatus.TIMED_OUT,
    "interrupted": RunStatus.FAILED,
    "worker_lost": RunStatus.FAILED,
    "machine_unavailable": RunStatus.FAILED,
    "not_allowed": RunStatus.REJECTED,
    # A file it reads is held by its scan (ADR 0216, 0234).
    "file_quarantined": RunStatus.FAILED,
    "file_not_scanned": RunStatus.FAILED,
    # It can't go where its template says, such as a project with no Slurm account there.
    "unplaceable": RunStatus.FAILED,
    "plugin_detached": RunStatus.CANCELLED,
    # Approved, but its plugin moved on since it was asked for (ADR 0079's 2026-12-11
    # amendment): it runs what was approved or nothing.
    "action_changed": RunStatus.FAILED,
}

#: The permission running on each tier needs, as launching it did.
TIER_ACTIONS = {
    "self_hosted": Action.RUN_SELF_HOSTED,
    "backend": Action.RUN_BACKEND,
    "container": Action.RUN_CONTAINER,
    "vm": Action.RUN_VM,
    # A core action Iki runs itself (ADR 0178): what it does, as an Editor may.
    "server": Action.PROJECT_EDIT,
}


class OutOfScope(Stale):
    """A self-hosted worker holds a job in a project it no longer covers (ADR 0112)."""


def lease_ttl(worker: Worker) -> timedelta:
    """How long the worker's leases last without a heartbeat: a Slurm job outlives its
    login node's worker restarting (ADR 0133)."""
    return slurm.LEASE_TTL if worker.slurm_cluster else LEASE_TTL


def notify(tier: str) -> None:
    """Wakes workers waiting for a job on `tier`, once the transaction commits."""

    def send() -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_notify(%s, %s)", [CHANNEL, tier])

    transaction.on_commit(send)


def watch_key(job_id: uuid.UUID) -> str:
    """What a worker watching a job waits on (``POST …/jobs/{id}/watch``). Tiers are plain
    names, so the two never meet."""
    return f"job:{job_id}"


def notify_job(job_id: uuid.UUID) -> None:
    """Wakes the worker watching `job_id`, once the transaction commits: its run was
    cancelled."""
    notify(watch_key(job_id))


# --- Leasing -----------------------------------------------------------------------------------


def _fits(worker: Worker) -> Q:
    """Jobs whose resources fit the worker's capacity."""
    fits = Q()
    for key in ("cpu", "memory", "gpu_count", "gpu_memory", "scratch_disk"):
        have = worker.capacity.get(key) or 0
        # A missing key is SQL NULL. A JSON null sorts below numeric capacities, so
        # it and a zero requirement both satisfy the comparison.
        fits &= Q(**{f"resources__{key}__isnull": True}) | Q(**{f"resources__{key}__lte": have})
    return fits


def _runnable(worker: Worker) -> Q:
    """Jobs launched with plugin code the worker has, in an environment it has built. A
    local directory's code has no commit, so a worker that fetched it says which bundle it
    got, and leases none of that plugin's jobs once another is installed."""
    runnable = Q(pk__in=[])
    installed = {e["name"]: e for e in (registry.installed() or {}).get("plugins", ())}
    for plugin in worker.plugins:
        name, sha, built = plugin["name"], plugin.get("sha") or "", plugin.get("environments")
        fetched = plugin.get("bundle")
        if fetched and not sha:
            now = (installed.get(name) or {}).get("bundle") or {}
            if now.get("sha256") != fetched:
                continue
        mine = Q(environment__startswith=f"{name}.", run__plugin_sha=sha)
        if built is not None:
            mine &= Q(environment__in=[f"{name}.{env}" for env in built])
        runnable |= mine
    return runnable


def _build(worker: Worker, environment: str) -> str:
    """The digest of the worker's build of a ``plugin.environment``, if it has one."""
    name, _, env = environment.partition(".")
    for plugin in worker.plugins:
        if plugin["name"] == name:
            return str((plugin.get("environments") or {}).get(env, ""))
    return ""


#: How many of each project's best jobs a lease weighs, and how many of those, across the
#: projects, it may try to lock: workers leasing at once each skip the others' choices.
EACH = 8
TRIES = 64


def _shortlist(
    candidates: QuerySet[Job],
    tier: str,
    projects: tuple[uuid.UUID, ...] | None = None,
    labels: tuple[str, ...] | None = None,
    *,
    tries: int,
) -> RawSQL | None:
    """The best of what ``candidates`` holds, as a subquery of job IDs, or None if it holds
    nothing by definition (a worker with no plugin it may run): each project's best
    few, the projects with fewer jobs running first, then by priority, oldest first
    (ADR 0108). With `projects` (a self-hosted worker's), only theirs.

    With `labels` (a self-hosted worker's), only jobs needing none but those (ADR 0112).

    It costs as many index lookups as there are projects with jobs queued on the tier
    (times the sets of labels they need, on the self-hosted tier), however deep the queue
    or long its history. Ranking every queued job by its project's running count instead
    counted each project's jobs once per job queued. A project `projects` leaves out, and
    labels the worker hasn't got, are skipped before their jobs are read.
    """
    heads = (
        candidates.filter(
            project_id=RawSQL("queued.project_id", ()), labels=RawSQL("queued.labels", ())
        )
        .order_by("-priority", "queued_at", "id")
        .values_list("id", "priority", "queued_at")
    )
    try:
        sql, params = heads.query.sql_with_params()
    except EmptyResultSet:
        return None
    held = ", ".join(["%s"] * len(HELD))
    scoped = " AND queued.project_id = ANY(%s::uuid[])" if projects is not None else ""
    labelled = " AND queued.labels <@ %s::varchar[]" if labels is not None else ""

    # Take two keys at the same index position. If the second belongs to another
    # project or label set, LEAD sees the end of the partition and gives NULL.
    def pair(*, following: bool) -> str:
        after = (
            " AND (j.project_id, j.labels) > (queued.project_id, queued.labels)"
            if following
            else ""
        )
        return (
            "SELECT project_id, labels, lead(priority) OVER w, lead(queued_at) OVER w,"  # noqa: S608
            " lead(id) OVER w FROM ("
            " SELECT project_id, labels, priority, queued_at, id FROM iki_job j"
            f" WHERE j.state = %s AND j.tier = %s{after}"
            " ORDER BY project_id, labels, priority DESC, queued_at, id LIMIT 2"
            ") AS two WINDOW w AS (PARTITION BY project_id, labels"
            " ORDER BY priority DESC, queued_at, id)"
            " ORDER BY project_id, labels, priority DESC, queued_at, id LIMIT 1"
        )

    # Every value is a parameter; what's interpolated is Django's own compiled SQL, the
    # placeholders for HELD, and constants.
    return RawSQL(  # noqa: S611
        # The projects with a job queued on the tier, and the labels those jobs need: from
        # the lowest, each step the next one up, as a skip scan of iki_job_queued_by_labels.
        "WITH RECURSIVE queued(project_id, labels, second_priority, second_at, second_id) AS ("  # noqa: S608
        f" ({pair(following=False)}) UNION ALL"
        f" SELECT next.* FROM queued CROSS JOIN LATERAL ({pair(following=True)}) next"
        "), running AS ("
        f" SELECT project_id, count(*) AS n FROM iki_job WHERE state IN ({held})"
        "  AND packed_into_id IS NULL GROUP BY project_id"
        "), firsts AS MATERIALIZED ("
        " SELECT queued.project_id, queued.labels, head.id, head.priority, head.queued_at,"
        " queued.second_priority, queued.second_at, queued.second_id,"
        " coalesce(running.n, 0) AS active"
        f" FROM queued CROSS JOIN LATERAL ({sql} LIMIT 1) head(id, priority, queued_at)"
        " LEFT JOIN running ON running.project_id = queued.project_id"
        f" WHERE true{scoped}{labelled}"
        " ORDER BY active, head.priority DESC, head.queued_at, head.id"
        f" LIMIT {tries}"
        "), cutoff AS ("
        " SELECT active, priority, queued_at, id FROM firsts"
        f" ORDER BY active, priority DESC, queued_at, id OFFSET {tries - 1} LIMIT 1"
        # The second raw key only bounds the rank of the second eligible job.
        # Both the tail below and the lock still apply every eligibility check.
        "), expand AS MATERIALIZED ("
        " SELECT f.project_id, f.labels, f.active FROM firsts f LEFT JOIN cutoff c ON true"
        " WHERE f.second_id IS NOT NULL AND (c.id IS NULL OR"
        " (f.active, -f.second_priority::bigint, f.second_at, f.second_id)"
        " < (c.active, -c.priority::bigint, c.queued_at, c.id))"
        ") SELECT id FROM ("
        " SELECT id, priority, queued_at, active FROM firsts"
        " UNION ALL"
        " SELECT tail.id, tail.priority, tail.queued_at, queued.active FROM expand queued"
        # If a group's best candidate loses to TRIES other group heads, every other
        # candidate in that group does too. Expand only groups that can contribute.
        f" CROSS JOIN LATERAL ({sql} LIMIT {EACH - 1} OFFSET 1) tail(id, priority, queued_at)"
        ") shortlisted ORDER BY active, priority DESC, queued_at, id"
        f" LIMIT {tries}",
        (
            JobState.QUEUED,
            tier,
            JobState.QUEUED,
            tier,
            *HELD,
            *params,
            *([list(projects)] if projects is not None else []),
            *([list(labels)] if labels is not None else []),
            *params,
        ),
    )


def _requirements(worker: Worker) -> Q:
    """The ready queue for a worker's class, code, environment and capacity."""
    # A cluster's worker leases what its Slurm templates take, rather than what fits it.
    cluster = worker.slurm_cluster
    # Only a machine with the run's pinned reference data can execute it. A run
    # waiting for its first build has SQL NULL here and matches no machine.
    volumes = dict(worker.launch.volumes) if worker.launch is not None else {}
    requirements = Q(
        Q() if cluster else _fits(worker),
        _runnable(worker),
        run__volumes=volumes,
        state=JobState.QUEUED,
        tier=worker.tier,
    )
    if worker.launch is not None:
        # A machine Iki started runs its own environment's jobs (ADR 0061), and only those
        # whose actions take its kind of machine (ADR 0062).
        requirements &= Q(
            Q(lifecycle="") | Q(lifecycle=launches.lifecycle(worker.launch)),
            Q(run__environment_image="")
            | Q(
                run__environment_image=worker.launch.image,
                run__environment_image_pull_secret=worker.launch.image_pull_secret,
            ),
            environment=worker.launch.environment,
        )
    elif not cluster:
        # Customer images run on their launch or as a provisioned Slurm job, not on a
        # worker that registered its own environment under the same name.
        requirements &= Q(run__environment_image="")
    return requirements


def _candidates(requirements: Q) -> QuerySet[Job]:
    return Job.objects.filter(
        requirements,
        # Evaluate readiness at each read, including when locking a shortlisted job.
        checkpoints.ready_to_resume(),
        not_waiting_for_scan(),
        queued_at__lte=Now(),
    )


def worker_candidates(worker: Worker) -> QuerySet[Job]:
    return _candidates(_requirements(worker))


def lease(worker: Worker) -> tuple[Job, dict[str, Any]] | None:
    """Leases the best job this worker can run, with what it needs to run it; None if none.

    The job, and the jobs packed with it, are claimed in a transaction of its own, which
    holds the locks that keep limits exact (the tier's quotas', ADR 0045, and a Slurm
    cluster's, ADR 0133) only while it counts and claims: every lease they cover waits for
    them. Then, holding the pack, the lease reads what its runs read and starts them. If it
    can't start after all, as when its launcher lost their role or a record it reads left
    its project, the claim is undone, and the attempt ends or waits as it would have queued.
    """
    now = timezone.now()
    requirements = _requirements(worker)
    volumes = dict(worker.launch.volumes) if worker.launch is not None else {}
    scope: list[uuid.UUID] | None = None
    labels: list[str] | None = None
    if worker.tier == workers.SELF_HOSTED:
        # Only runs in projects its teams cover, needing no label it hasn't got (ADR 0112).
        scope = list(workers.covered(worker).values_list("pk", flat=True))
        if not scope:
            return None
        labels = list(worker.labels)
        requirements &= Q(project__in=scope, labels__contained_by=labels)
    claim = _claim(worker, requirements, scope, labels, volumes, now)
    if claim is None:
        return None
    try:
        with transaction.atomic():
            return _start(worker, claim)
    except BaseException:
        # Either all of it starts or none of it does: it waits again. Were this process to
        # die first, its lease would run out, as a lost worker's does.
        with suppress(DatabaseError, InterfaceError):
            _unclaim(claim)
        raise


#: What claiming a job sets, and undoing the claim puts back.
_CLAIMED = (
    "state",
    "worker_id",
    "worker_labels",
    "lease_token",
    "lease_expires_at",
    "started_at",
    "environment_build",
    "template",
    "volumes",
)
#: What packing a job into a claimed one sets, and undoing the claim puts back.
_PACKED = (
    "state",
    "worker_id",
    "worker_labels",
    "started_at",
    "environment_build",
    "template",
    "volumes",
    "packed_into_id",
)


class _Claim(NamedTuple):
    """A job claimed for a worker, with the jobs packed into it, and what each was before."""

    job: Job
    before: dict[str, Any]
    #: Each job packed into it, by its ID: what it was before.
    packed: dict[uuid.UUID, dict[str, Any]]


def dispatchable(candidates: QuerySet[Job], tier: str, *, lock: bool = False) -> QuerySet[Job]:
    """Filter work held by quotas or enforced budgets. Claims check again with locks."""
    return candidates.filter(_allowed(tier, lock=lock))


def _allowed(tier: str, *, lock: bool) -> Q:
    allowed = Q()
    stop = quotas.blocked(tier, lock=lock)
    if stop.organization:
        return Q(pk__in=[])
    if stop.projects:
        allowed &= ~Q(project__in=list(stop.projects))
    if stop.teams:
        allowed &= ~Q(project__team__in=list(stop.teams))
    if tier not in costs.PRICED_TIERS:
        # Runs that call priced outside APIs cost on any tier (ADR 0130).
        spent = quotas.Blocked()
        budgets.hold(spent, tier, outside=True)
        if spent.organization:
            allowed &= ~Q(outside=True)
        if spent.projects:
            allowed &= ~Q(outside=True, project__in=list(spent.projects))
        if spent.teams:
            allowed &= ~Q(outside=True, project__team__in=list(spent.teams))
    return allowed


@lru_cache(maxsize=32)
def _claim_reads(
    requirements: Q,
    tier: str,
    scope: tuple[uuid.UUID, ...] | None,
    labels: tuple[str, ...] | None,
    tries: int,
) -> tuple[RawSQL, JobRead] | None:
    """Share compilation only between identical predicates, including their values."""
    candidates = _candidates(requirements)
    shortlist = _shortlist(candidates, tier, scope, labels, tries=tries)
    if shortlist is None:
        return None
    active = (
        Job.objects.filter(project=OuterRef("project"), state__in=HELD, packed_into__isnull=True)
        .values("project")
        .annotate(n=Count("pk"))
        .values("n")
    )
    lock = JobRead.compile(
        candidates.filter(access.by_keys(Key.IDS.parameter()))
        .annotate(active=Coalesce(Subquery(active), 0))
        .order_by("active", "-priority", "queued_at", "id")
        .select_related("run")
        .select_for_update(skip_locked=True, of=("self",))
    )
    return shortlist, lock


def _claim(
    worker: Worker,
    requirements: Q,
    scope: list[uuid.UUID] | None,
    labels: list[str] | None,
    volumes: dict[str, Any],
    now: datetime,
) -> _Claim | None:
    """Claims the best job that the worker's limits leave it, and the queued
    jobs of its batch the same command can run with it (ADR 0055), then commits: the
    limits' locks are held for no longer. A pack is claimed whole, so no other lease takes
    part of it, or skips it while it's read."""
    cluster = worker.slurm_cluster
    with transaction.atomic():
        # It's still running, and an ephemeral machine's first job.
        if not launches.may_lease(worker):
            return None
        if cluster:
            # Its templates' `max_concurrent` holds across the cluster's workers (ADR 0133).
            slurm.lock(cluster)
            leasable = slurm.leasable(worker)
            if leasable is None:
                return None
            requirements &= leasable
        elif worker.tier == "container" and (theirs := slurm.taken()) is not None:
            # Nor does any other worker lease a cluster's jobs.
            requirements &= ~theirs
        # Take quota locks and resolve every current limit even on a compilation hit.
        requirements &= _allowed(worker.tier, lock=True)
        reads = _claim_reads(
            requirements,
            worker.tier,
            tuple(scope) if scope is not None else None,
            tuple(labels) if labels is not None else None,
            TRIES,
        )
        if reads is None:
            return None
        shortlist, lock = reads
        with connection.cursor() as cursor:
            # Read first, so choosing among a few dozen jobs is planned as that. Were the
            # shortlist part of the choice, its estimate would dwarf the rest, and Postgres
            # could read every queued run for each job it weighs.
            cursor.execute(shortlist.sql, shortlist.params)
            ids = [row[0] for row in cursor.fetchall()]
        if not ids:
            return None
        job = lock.first({Key.IDS: uuid_array(ids)})
        if job is None:
            return None
        before = {name: getattr(job, name) for name in _CLAIMED}
        run = job.run
        job.template = worker.launch.template if worker.launch is not None else ""
        job.environment_build = _build(worker, job.environment)
        if cluster:
            # It counts against its template's `max_concurrent` from now on: placing it
            # checks that it can go there.
            first = slurm.first(job)
            job.template = first.name if first is not None else ""
            # The image is the environment: its digest is the build it ran (ADR 0061).
            image = slurm.image_for(job)
            job.environment_build = launches.image_digest(image) if image else ""
        job.state = JobState.LEASED
        job.worker = worker
        job.worker_labels = list(worker.labels)
        job.lease_token = uuid.uuid4()
        job.lease_expires_at = now + lease_ttl(worker)
        job.started_at = now
        job.volumes = volumes
        job.save(update_fields=list(_CLAIMED))
        packed = {
            member.pk: {name: getattr(member, name) for name in _PACKED}
            for member in _pack(job, run)
        }
        if packed:
            Job.objects.filter(pk__in=list(packed)).update(
                state=JobState.LEASED,
                worker=worker,
                worker_labels=job.worker_labels,
                started_at=now,
                environment_build=job.environment_build,
                template=job.template,
                volumes=job.volumes,
                packed_into=job,
            )
    return _Claim(job, before, packed)


@cache
def _start_read() -> JobRead:
    # Preserve the job-before-run lock order used by cancellation. The scalar subquery
    # locks the claimed job before the outer query can join and lock its run.
    locked = (
        Job.objects.select_for_update(of=("self",))
        .filter(
            pk=Key.JOB.parameter(),
            state=JobState.LEASED,
            lease_token=Key.TOKEN.parameter(),
            started_at__isnull=False,
        )
        .order_by()
        .values("pk")[:1]
    )
    has_inclusions = Exists(RunInclusion.objects.filter(run_id=OuterRef("run_id")))
    return JobRead.compile(
        Job.objects.filter(pk=Subquery(locked))
        .select_related("run__requested_by", "run__project__team")
        .select_for_update(of=("self", "run"))
        .annotate(has_inclusions=has_inclusions)
        .order_by("pk")
    )


def _start(worker: Worker, claim: _Claim) -> tuple[Job, dict[str, Any]] | None:
    """Starts a job claimed for `worker`, and the runs packed with it, with what their
    command reads; or, if it can't start after all, undoes its claim and ends it as it
    would have ended queued. Call inside a transaction."""
    job = _start_read().first({Key.JOB: claim.job.pk, Key.TOKEN: claim.job.lease_token})
    if job is None or job.started_at is None:
        # It ended since it was claimed, as when its worker is revoked.
        return None
    claim = claim._replace(job=job)
    now = job.started_at
    run = job.run
    if grants.stopped(run) or (run.reproduces and grants.stopped(run.reproduces)):
        _unclaim(claim)
        fail_queued(job, "not_allowed", grants.STOPPED)
        return None
    if not permissions.can(run.requested_by, TIER_ACTIONS[run.tier], run.project):
        # Its launcher was removed, or lost the role it needs there, since: it doesn't
        # start in their name. Nor does what's packed with it, until it's leased itself.
        _unclaim(claim)
        fail_queued(
            job,
            "not_allowed",
            f"{run.requested_by.name} can no longer run actions on the {run.tier} tier in "
            f"{run.project.name}, so it didn't start.",
        )
        return None
    plugin = run.action.partition(".")[0]
    if plugin in registry.detached():
        # Queued before a deploy detached it, which the sweep hasn't reached yet.
        _unclaim(claim)
        _end_detached(job, plugin)
        return None
    # Those still packed into it: one whose run was cancelled since is already ended.
    pack = []
    if claim.packed:
        pack = list(
            Job.objects.select_for_update(of=("self",))
            .filter(pk__in=list(claim.packed), state=JobState.LEASED, packed_into=job)
            .select_related("run__project")
            .annotate(has_inclusions=Exists(RunInclusion.objects.filter(run_id=OuterRef("run_id"))))
            .order_by("queued_at", "id")
        )
    # What every run of the pack reads, read at once; each is decided as it would be alone.
    read = included.manifests(
        [run, *(member.run for member in pack)],
        with_inclusions={
            member.run_id for member in [job, *pack] if getattr(member, "has_inclusions", True)
        },
    )
    lead = read[run.pk]
    if isinstance(lead, included.Unavailable):
        _unclaim(claim)
        _unavailable(job, lead)
        return None
    if worker.slurm_cluster:
        try:
            slurm.place(job, worker)
        except slurm.Unplaceable as why:
            _unclaim(claim)
            fail_queued(job, "unplaceable", str(why))
            return None
    manifests = {run.pk: lead}
    members = []
    unavailable = []
    for member in pack:
        found = read[member.run_id]
        if isinstance(found, included.Unavailable):
            unavailable.append((member, found))
        else:
            manifests[member.run_id] = found
            members.append(member)
    # A run that can't be given what it reads isn't packed after all: it ends, or waits,
    # as it would have queued.
    _unpack(job, {member.pk: claim.packed[member.pk] for member, _ in unavailable})
    for member, unread in unavailable:
        for name, value in claim.packed[member.pk].items():
            setattr(member, name, value)
        _unavailable(member, unread)
    runs = [run]
    if members:
        runs.extend(
            ActionRun.objects.select_for_update()
            .filter(pk__in=[m.run_id for m in members])
            .order_by("id")
        )
    waits = [max((now - j.queued_at).total_seconds(), 0.0) for j in [job, *members]]
    template = job.template
    transaction.on_commit(lambda: _record_waits(job.tier, template, waits))
    # A packed command gets one seed, its first run's: each run records the seed it was
    # run with, so a reproduction gets it again (ADR 0057).
    ActionRun.objects.filter(pk__in=[each.pk for each in runs]).update(
        status=RunStatus.RUNNING, started_at=Coalesce("started_at", Value(now)), seed=run.seed
    )
    live.changed_each((each.pk, each.batch_id) for each in runs)
    return job, payload(job, run, manifests, members=None if claim.packed else [])


def _unclaim(claim: _Claim) -> None:
    """Puts back what claiming a job changed, and packing others into it, while it's
    claimed and its runs haven't started: each waits, or ends, as it would have queued."""
    job = claim.job
    _unpack(job, claim.packed)
    Job.objects.filter(
        pk=job.pk,
        state=JobState.LEASED,
        lease_token=job.lease_token,
        run__status=RunStatus.QUEUED,
    ).update(**claim.before)
    for name, value in claim.before.items():
        setattr(job, name, value)


def _unpack(job: Job, packed: Mapping[uuid.UUID, dict[str, Any]]) -> None:
    """Puts back what packing each of `packed` into `job` changed, while its run hasn't
    started: one update for each way they were before, as a batch's jobs all were."""
    alike: dict[str, tuple[dict[str, Any], list[uuid.UUID]]] = {}
    for pk, was in packed.items():
        alike.setdefault(repr(sorted(was.items())), (was, []))[1].append(pk)
    for was, pks in alike.values():
        Job.objects.filter(
            pk__in=pks, state=JobState.LEASED, packed_into=job, run__status=RunStatus.QUEUED
        ).update(**was)


def _record_waits(tier: str, template: str, waits: list[float]) -> None:
    labels = {"tier": tier, "template": template} if template else {"tier": tier}
    for wait in waits:
        queue_wait.record(wait, labels)


def _unavailable(job: Job, why: included.Unavailable) -> None:
    if isinstance(why, included.WaitingForScan):
        # Its files were pinned before they were scanned, as before an upgrade that scans
        # them: it waits for their scans, as a run launched with them does (ADR 0234).
        from iki_server.runs import scan_waits

        scan_waits.begin(job, job.run, why.pending)
    else:
        fail_queued(job, why.ends_with, str(why))


def _pack(job: Job, run: ActionRun) -> list[Job]:
    """For a ``batchable`` action: more queued jobs of the run's batch, locked, that the
    same command can run at once with `job` (ADR 0055)."""
    size = int(run.spec.get("batchable") or 1)
    if size <= 1 or run.batch_id is None:
        return []
    return list(
        Job.objects.filter(
            state=JobState.QUEUED,
            run__batch_id=run.batch_id,
            run__plugin_version=run.plugin_version,
            run__plugin_sha=run.plugin_sha,
            run__volumes=run.volumes,
            **(
                {"run__calendar": run.calendar}
                if run.calendar is not None
                else {"run__calendar__isnull": True}
            ),
            run__environment_image=run.environment_image,
            run__environment_image_pull_secret=run.environment_image_pull_secret,
            tier=job.tier,
            environment=job.environment,
            labels=job.labels,
            queued_at__lte=Now(),
        )
        .filter(not_waiting_for_scan())
        .exclude(pk=job.pk)
        .order_by("queued_at", "id")
        .select_for_update(skip_locked=True, of=("self",))[: size - 1]
    )


def packed(job: Job) -> list[Job]:
    """The attempts packed into `job`, with their runs, in the order their entities are
    given to the command."""
    return list(Job.objects.filter(packed_into=job).select_related("run").order_by("run_id"))


def payload(
    job: Job,
    run: ActionRun,
    manifests: dict[uuid.UUID, included.Manifest] | None = None,
    *,
    members: list[Job] | None = None,
) -> dict[str, Any]:
    """The command's input document assembled from the authorized pins of its runs."""
    from iki_server.runs import input_files

    if members is None:
        members = packed(job)
    runs = [run, *(m.run for m in members)]
    if manifests is None:
        manifests = {}
        read = included.manifests(runs)
        for each in runs:
            found = read[each.pk]
            if isinstance(found, included.Unavailable):
                raise found
            manifests[each.pk] = found
    inputs: dict[str, list[dict[str, Any]]] = {name: [] for name in run.spec.get("inputs", {})}
    files: set[uuid.UUID] = set()
    pack: list[dict[str, str]] = []
    for each in runs:
        manifest = manifests[each.pk]
        files.update(manifest.input_files | manifest.param_files)
        for name, items in manifest.inputs.items():
            inputs.setdefault(name, []).extend(items)
            if members:
                pack.extend(
                    {"run": str(each.pk), "hrid": each.hrid, "entity": item["id"]} for item in items
                )
    assert job.lease_token is not None and job.lease_expires_at is not None  # noqa: S101
    given = secrets.for_run(run.action.split(".")[0], run.spec.get("secrets") or [])
    if sorted(given) != job.secrets:
        job.secrets = sorted(given)
        job.save(update_fields=["secrets"])
        Job.objects.filter(packed_into=job).update(secrets=job.secrets)
    # What the run input lists is what its worker may download: one set, for both.
    allowed_files = sorted(files)
    if job.input_files != allowed_files:
        job.input_files = allowed_files
        job.save(update_fields=["input_files"])
    return {
        "apiVersion": "iki/v1",
        "kind": "RunInput",
        "run": {
            "id": str(run.pk),
            "hrid": run.hrid,
            "attempt": job.attempt,
            **({"requested_by": str(run.requested_by_id)} if not members else {}),
            **({"seed": run.seed} if run.seed is not None else {}),
            "action": run.action,
            "plugin": {
                "name": run.action.split(".")[0],
                "version": run.plugin_version,
                "sha": run.plugin_sha or None,
            },
            "project": str(run.project_id),
            **({"calendar": run.calendar} if run.calendar is not None else {}),
            **_trigger(run),
        },
        "job": {
            "id": str(job.pk),
            "lease_token": str(job.lease_token),
            "lease_expires_at": job.lease_expires_at.isoformat(),
            "heartbeat_every": int(HEARTBEAT_EVERY.total_seconds()),
            "timeout": run.timeout,
            "resources": job.resources,
            **_proxy(job, run),
            **({"secrets": given} if given else {}),
            **slurm.for_payload(job),
            **({"artifacts": run.spec["artifacts"]} if run.spec.get("artifacts") else {}),
            **({"checkpoint": saving} if (saving := checkpoints.for_payload(job, run)) else {}),
            **outside.for_payload(job, run),
        },
        "command": run.spec["command"],
        "environment": f"{run.action.split('.')[0]}.{run.environment}",
        "params": run.params,
        "settings": run.plugin_settings,
        "inputs": inputs,
        "files": input_files.describe(set(job.input_files)),
        **({"volumes": job.volumes} if job.volumes else {}),
        **({"pack": pack} if members else {}),
        **outside.for_resume(job),
    }


def _trigger(run: ActionRun) -> dict[str, Any]:
    """For a run a scheduled trigger launched: which, when for, and since when (ADR 0080)."""
    if run.via != "trigger":
        return {}
    from iki_server.runs.models import TriggerFiring

    firing = (
        TriggerFiring.objects.filter(run=run, scheduled_for__isnull=False)
        .select_related("trigger")
        .first()
    )
    if firing is None or firing.scheduled_for is None:
        return {}
    return {
        "trigger": {
            "name": firing.trigger.trigger,
            "scheduled_for": firing.scheduled_for.isoformat(),
            "since": firing.since.isoformat() if firing.since else None,
        }
    }


def _proxy(job: Job, run: ActionRun) -> dict[str, str]:
    """For an action that declares hosts, or calls outside APIs: the egress proxy, with this
    attempt's proxy-only credentials (ADR 0053, 0130). They work while
    the attempt holds its lease."""
    # VMs reach the proxy from their VPC, not the cluster's network (ADR 0074), and a Slurm
    # cluster's compute nodes from theirs (ADR 0133).
    vm = job.tier == "vm"
    url = settings.IKI_RUNS_VM_EGRESS_PROXY_URL if vm else settings.IKI_EGRESS_PROXY_URL
    if slurm.template_of(job) is not None:
        url = slurm.proxy_url(job)
    if not (run.spec.get("network") or run.spec.get("apis")) or not url:
        return {}
    assert job.lease_token is not None  # noqa: S101 - a leased attempt
    return {"proxy": egress.proxy_url(url, job.pk, job.lease_token)}


# --- Reports from the worker -------------------------------------------------------------------


def _in_scope(worker: Worker, job: Job) -> Job:
    """A self-hosted worker reports only on jobs in projects it still covers: an admin who
    narrows its teams takes those away at once (ADR 0112)."""
    if not workers.covers(worker, job.project_id):
        raise OutOfScope
    return job


def held(worker: Worker, job_id: uuid.UUID, token: uuid.UUID) -> Job:
    """The job, locked, if this worker holds its current lease."""
    found = Job.objects.select_for_update().filter(pk=job_id, worker=worker).first()
    job = leases.fenced(found, token, HELD)
    return _in_scope(worker, job)


def cancel_requested(worker: Worker, job_id: uuid.UUID, token: uuid.UUID) -> bool:
    """Whether the job's run was cancelled, if this worker holds its lease. Reads only:
    it doesn't renew the lease, as heartbeats do."""
    at = standby_drain.watch_time()
    job = leases.fenced(Job.objects.filter(pk=job_id, worker=worker).first(), token, HELD, at=at)
    return _cancelled(_in_scope(worker, job))


#: The most jobs one watch covers (``POST /worker/v1/watch``): a cluster's worker holds at
#: most this many (``IKI_SLURM_MAX_JOBS``).
MAX_WATCHED = 1000


class Watched(NamedTuple):
    """What a watch of several jobs answers."""

    #: Jobs whose runs were cancelled: the worker should stop them and report ``cancelled``.
    cancel_requested: list[uuid.UUID]
    #: Jobs this worker doesn't hold any more, as ``stale_lease`` says of one.
    stale: list[uuid.UUID]


def watched(worker: Worker, tokens: Mapping[uuid.UUID, uuid.UUID]) -> Watched:
    """Of the jobs in `tokens` (each with the lease token the worker holds it by), those
    whose runs were cancelled and those it doesn't hold, as :func:`cancel_requested` says of
    one, in as many queries however many there are. Reads only."""
    at = standby_drain.watch_time()
    found = {j.pk: j for j in Job.objects.filter(pk__in=tokens, worker=worker)}
    held, stale = _fenced_each(worker, found, tokens, at=at)
    out = set(_out_of_scope(worker, held))
    held = [j for j in held if j.pk not in out]
    stale += out
    return Watched(sorted(_cancelled_among(held)), sorted(stale))


def _fenced_each(
    worker: Worker,
    found: Mapping[uuid.UUID, Job],
    tokens: Mapping[uuid.UUID, uuid.UUID],
    *,
    at: datetime | None = None,
) -> tuple[list[Job], list[uuid.UUID]]:
    """Of `tokens`' jobs, those of `found` this worker holds by their tokens, as
    :func:`leases.fenced` says of each, and the rest."""
    held: list[Job] = []
    stale: list[uuid.UUID] = []
    for job_id, token in tokens.items():
        try:
            held.append(leases.fenced(found.get(job_id), token, HELD, at=at))
        except Stale:
            stale.append(job_id)
    return held, stale


def _out_of_scope(worker: Worker, held: list[Job]) -> list[uuid.UUID]:
    """Of `held`, those in projects a self-hosted worker no longer covers (ADR 0112), in
    one query."""
    if worker.tier != workers.SELF_HOSTED or not held:
        return []
    covered = set(
        workers.covered(worker)
        .filter(pk__in={j.project_id for j in held})
        .values_list("pk", flat=True)
    )
    return [j.pk for j in held if j.project_id not in covered]


def _cancelled_among(held: list[Job]) -> list[uuid.UUID]:
    """Of `held`, those whose command should stop, as :func:`_cancelled` says of one, in
    two queries however many there are."""
    # A job goes on while any of its runs does: its own, or one packed into it.
    going = set(
        ActionRun.objects.filter(
            pk__in=[j.run_id for j in held], cancel_requested_at__isnull=True
        ).values_list("pk", flat=True)
    )
    packing = set(
        Job.objects.filter(
            packed_into__in=[j.pk for j in held], run__cancel_requested_at__isnull=True
        ).values_list("packed_into_id", flat=True)
    )
    return [j.pk for j in held if j.run_id not in going and j.pk not in packing]


def _cancelled(job: Job) -> bool:
    """Whether the command should stop: its run was cancelled, or, for a packed job, every
    one of its runs was. Runs cancelled in a pack that goes on end cancelled when it ends,
    with nothing written."""
    runs = ActionRun.objects.filter(Q(pk=job.run_id) | Q(jobs__packed_into=job))
    return not runs.filter(cancel_requested_at__isnull=True).exists()


class Beat(NamedTuple):
    """What a heartbeat answers."""

    lease_expires_at: datetime
    #: The run's been cancelled: the worker should stop its command and report ``cancelled``.
    cancel_requested: bool
    #: How much of the log the server has: where a restarted worker sends from.
    log_offset: int


def heartbeat(
    worker: Worker,
    job_id: uuid.UUID,
    token: uuid.UUID,
    state: str | None = None,
    *,
    span: execution.Span | None = None,
) -> Beat:
    """Renews the lease, and moves the job on to `state`: :func:`heartbeats` of one job.
    Raises :class:`Stale` (or :class:`OutOfScope`) if the worker doesn't hold it, and
    ValueError if it can't go to `state`."""
    beats = heartbeats(worker, {job_id: Beating(token, state, span)})
    if job_id in beats.out_of_scope:
        raise OutOfScope
    if job_id in beats.refused:
        raise ValueError(beats.refused[job_id])
    if job_id not in beats.held:
        raise Stale
    return beats.held[job_id]


#: The most jobs one heartbeat renews (``POST /worker/v1/heartbeat``): as many as one
#: watch covers, and a cluster's worker holds.
MAX_BEATING = MAX_WATCHED


class Beating(NamedTuple):
    """What a worker says of a job it holds, as it renews its lease."""

    token: uuid.UUID
    #: Where the job has got to, if the worker says.
    state: str | None = None
    span: execution.Span | None = None


class Beats(NamedTuple):
    """What a heartbeat of several jobs answers, for each of them."""

    #: Each job whose lease it renewed, with what a heartbeat of it answers.
    held: dict[uuid.UUID, Beat]
    #: Jobs this worker doesn't hold any more, as ``stale_lease`` says of one.
    stale: list[uuid.UUID]
    #: Jobs it holds that can't go to the state it gave, with why: their leases aren't
    #: renewed.
    refused: dict[uuid.UUID, str]
    #: Of `stale`, those in projects a self-hosted worker no longer covers (ADR 0112).
    out_of_scope: list[uuid.UUID]


def heartbeats(worker: Worker, given: Mapping[uuid.UUID, Beating]) -> Beats:
    """Renews the lease on each job in `given` that this worker holds by its token, and
    moves each on to the state given for it: in one transaction, in the same few queries
    however many there are. Each job gets its own answer, as a heartbeat of it alone would
    (ADR 0440)."""
    with transaction.atomic():
        found = {
            j.pk: j
            for j in Job.objects.select_for_update()
            .filter(pk__in=given, worker=worker)
            .order_by("pk")
        }
        held, stale = _fenced_each(worker, found, {j: b.token for j, b in given.items()})
        out = set(_out_of_scope(worker, held))
        held = [j for j in held if j.pk not in out]
        refused = _move_each(worker, [(j, given[j.pk].state) for j in held])
        renewed = [j for j in held if j.pk not in refused]
        for job in renewed:
            execution.note(job, given[job.pk].span)
        expires = timezone.now() + lease_ttl(worker)
        Job.objects.filter(pk__in=[j.pk for j in renewed]).update(lease_expires_at=expires)
        cancelled = set(_cancelled_among(renewed))
        return Beats(
            {j.pk: Beat(expires, j.pk in cancelled, j.log_size) for j in renewed},
            sorted([*stale, *out]),
            refused,
            sorted(out),
        )


def _move_each(worker: Worker, moving: list[tuple[Job, str | None]]) -> dict[uuid.UUID, str]:
    """Moves each job its worker holds on to the state given for it, with the jobs packed
    into it, in a few queries for each state they go to. Returns those that can't go
    there, with why, having changed nothing of them."""
    refused: dict[uuid.UUID, str] = {}
    going: dict[str, list[Job]] = {}
    for job, state in moving:
        if state is None or state == job.state:
            continue
        # HELD is in the order a worker may report its states.
        if state not in HELD or HELD.index(JobState(state)) < HELD.index(JobState(job.state)):
            refused[job.pk] = f"A job can't go from {job.state} back to {state}."
        elif state == JobState.PENDING and not worker.slurm_cluster:
            refused[job.pk] = "Only a Slurm cluster's jobs wait in its queue."
        else:
            going.setdefault(state, []).append(job)
    changed: list[uuid.UUID] = []
    for state, jobs in going.items():
        ids = [j.pk for j in jobs]
        Job.objects.filter(pk__in=ids).update(state=state)
        members = Job.objects.filter(packed_into__in=ids)
        changed += members.values_list("run_id", flat=True)
        members.update(state=state)
        for job in jobs:
            job.state = state
            changed.append(job.run_id)
    live.changed_each((run, None) for run in changed)
    return refused


def progress(
    worker: Worker, job_id: uuid.UUID, token: uuid.UUID, fraction: float, message: str
) -> None:
    with transaction.atomic():
        job = held(worker, job_id, token)
        leases.set_progress(job, fraction, message)
        live.changed(job.run_id)
        for member in packed(job):
            member.progress, member.progress_message = job.progress, job.progress_message
            member.save(update_fields=["progress", "progress_message"])
            live.changed(member.run_id)


def append_log(worker: Worker, job_id: uuid.UUID, token: uuid.UUID, offset: int, text: str) -> int:
    """Adds a chunk at `offset` (in bytes of UTF-8) and returns where the next one goes, by
    the rules of :func:`leases.append_log`. Its run's log, and the log of each run packed
    into it, shows it live."""
    with transaction.atomic():
        job = held(worker, job_id, token)

        def keep(text: str) -> None:
            JobLog.objects.create(job=job, offset=offset, text=text)

        if leases.append_log(job, offset, text, keep):
            live.logged(job.run_id, job.attempt, job.log_size)
            for member in Job.objects.filter(packed_into=job).only("run_id", "attempt"):
                live.logged(member.run_id, member.attempt, job.log_size)
        return job.log_size


def fail(
    worker: Worker,
    job_id: uuid.UUID,
    token: uuid.UUID,
    reason: str,
    message: str,
    *,
    span: execution.Span | None = None,
) -> ActionRun:
    """The attempt ended without results: ``failed`` (the command's own error),
    ``timed_out``, ``interrupted`` (the machine was stopped) or ``cancelled``."""
    with transaction.atomic():
        job = held(worker, job_id, token)
        execution.note(job, span)
        state = {
            "failed": JobState.FAILED,
            "timed_out": JobState.TIMED_OUT,
            "interrupted": JobState.INTERRUPTED,
            "cancelled": JobState.CANCELLED,
        }[reason]
        if reason != "interrupted":
            recovery_receipts.remember_report(
                job.pk, list(job.packed.values_list("pk", flat=True)), failure=reason
            )
        return _end_pack(job, state, reason, message[:2000])


def complete(
    worker: Worker,
    job_id: uuid.UUID,
    token: uuid.UUID,
    document: dict[str, Any],
    *,
    span: execution.Span | None = None,
) -> ActionRun:
    """The command finished: write its results (ADR 0044), all or none, and end the run.

    The output is kept whatever happens. Results that don't fit what the action declared
    fail the run (``invalid_output``), unless the plugin changed since it was launched: then
    it's ``rejected`` (``schema_changed``), as is a run whose results can't be written now
    (an entity archived meanwhile, or the launcher's access gone). A run cancelled meanwhile
    writes nothing. None of these is retried: another attempt would end the same way.
    """
    from iki_server.runs import packs

    with transaction.atomic():
        job = held(worker, job_id, token)
        execution.note(job, span)
        costs.released(job, worker=worker)
        members = list(Job.objects.select_for_update().filter(packed_into=job).order_by("run_id"))
        # Only the runs: the projects, teams and launchers they're read with are shared by
        # every run of theirs, and locking those would end them one at a time.
        runs = {
            r.pk: r
            for r in ActionRun.objects.select_for_update(of=("self",))
            .select_related("project__team", "requested_by")
            .filter(pk__in=[job.run_id, *(m.run_id for m in members)])
        }
        if "park" not in document:
            recovery_receipts.remember_report(job.pk, [m.pk for m in members])
        if not members:
            return _commit(job, runs[job.run_id], document)
        attempts = [(job, runs[job.run_id]), *((m, runs[m.run_id]) for m in members)]
        parts = packs.split(document, [r for _, r in attempts])
        if isinstance(parts, packs.Unsplittable):
            error = {
                "code": "invalid_output",
                "message": "The results don't say which of the job's runs each is for.",
                "errors": parts.errors,
            }
            for attempt, run in attempts:
                RunOutput.objects.create(run=run, job=attempt, document=document)
                if run.cancel_requested_at is not None:
                    _end_attempt(
                        attempt, JobState.CANCELLED, "cancelled", "Cancelled before it ended."
                    )
                else:
                    finish(attempt, run, JobState.FAILED, RunStatus.FAILED, error)
            return runs[job.run_id]
        for (attempt, run), part in zip(attempts, parts, strict=True):
            _commit(attempt, run, part)
        return runs[job.run_id]


def _commit(job: Job, run: ActionRun, document: dict[str, Any]) -> ActionRun:
    """Keeps one run's output, writes its results or not, and ends it. Creates in a file
    are checked and written by a bulk import (ADR 0056): the job stays ``committing``."""
    from iki_server.runs import imports, results

    RunOutput.objects.create(run=run, job=job, document=document)
    if run.cancel_requested_at is not None:
        return _end_attempt(job, JobState.CANCELLED, "cancelled", "Cancelled before it ended.")
    if "park" in document:
        # It submitted an outside API's job: it waits for it, holding nothing (ADR 0130).
        return outside.park(job, run, document["park"])
    if run.reproduces_id is not None:
        # A reproduction writes nothing: it says whether its results are the same (ADR 0057).
        from iki_server.runs import reuse

        run.reproduction = reuse.compare(job, run, document)
        run.save(update_fields=["reproduction"])
        return finish(job, run, JobState.SUCCEEDED, RunStatus.SUCCEEDED, None)
    started: list[bool] = []

    def commit() -> None:
        done = results.checked(run, document)
        if done.creates_file is None:
            results.write(done)
        else:
            imports.start(job, run, done.creates_file)
            started.append(True)

    state, status, error = outcome(run, commit)
    if started:
        return run
    return finish(job, run, state, status, error)


def outcome(run: ActionRun, write: Callable[[], None]) -> tuple[str, str, dict[str, Any] | None]:
    """How the run ends once ``write`` writes its results: succeeded, or why not."""
    from iki_server.runs import results

    try:
        write()
    except results.InvalidOutput as invalid:
        changed = _plugin_changed(run)
        error = {
            "code": "schema_changed" if changed else "invalid_output",
            "message": (
                f"The {run.action.split('.')[0]} plugin changed while the run ran, and its "
                "results no longer fit. They're kept with the run."
                if changed
                else "The results don't fit what the action declares."
            ),
            "errors": invalid.errors,
        }
        if changed:
            return JobState.REJECTED, RunStatus.REJECTED, error
        return JobState.FAILED, RunStatus.FAILED, error
    except results.Rejected as rejected:
        return (
            JobState.REJECTED,
            RunStatus.REJECTED,
            {"code": rejected.code, "message": rejected.message},
        )
    except results.Failed as failed:
        return JobState.FAILED, RunStatus.FAILED, {"code": "failed", "message": failed.message}
    return JobState.SUCCEEDED, RunStatus.SUCCEEDED, None


def finish(
    job: Job, run: ActionRun, state: str, status: str, error: dict[str, Any] | None
) -> ActionRun:
    """Ends the attempt and its run, as ``state`` and ``status``. Call inside a transaction
    holding both."""
    now = timezone.now()
    job.state, job.finished_at, job.error = state, now, error
    job.lease_token = job.lease_expires_at = None
    job.save(update_fields=["state", "finished_at", "error", "lease_token", "lease_expires_at"])
    run.status, run.finished_at, run.error = status, now, error
    run.save(update_fields=["status", "finished_at", "error"])
    live.changed(run.pk, run.batch_id)
    endings.ended(run, job)
    return run


def end_detached() -> int:
    """Ends the runs of detached plugins' actions (ADR 0091): those not started at once,
    and running ones by asking their workers to stop. Each says why, and is audited.
    The maintenance job runs it. Returns how many."""
    detached = registry.detached()
    if not detached:
        return 0
    of = Q()
    for plugin in detached:
        of |= Q(action__startswith=f"{plugin}.")
    count = 0
    with transaction.atomic():
        waiting = (
            Job.objects.select_for_update(skip_locked=True)
            .filter(
                run__in=ActionRun.objects.filter(of),
                state__in=(JobState.QUEUED, JobState.AWAITING_APPROVAL),
                packed_into__isnull=True,
            )
            .order_by("run_id")
        )
        for job in waiting:
            _end_detached(job, job.environment.partition(".")[0])
            count += 1
        now = timezone.now()
        running = (
            ActionRun.objects.select_for_update(skip_locked=True)
            .filter(of, cancel_requested_at__isnull=True)
            .exclude(status__in=sorted(s.value for s in FINISHED))
            .order_by("id")
        )
        for run in running:
            run.cancel_requested_at = now
            run.save(update_fields=["cancel_requested_at"])
            audit.record(
                "run.cancel_requested",
                target=run,
                project=run.project,
                data={
                    "reason": f"The {run.action.partition('.')[0]} plugin was detached, so it "
                    "was stopped."
                },
            )
            held = run.jobs.filter(state__in=HELD).order_by("-attempt").first()
            if held is not None:
                notify_job(held.packed_into_id or held.pk)
            live.changed(run.pk, run.batch_id)
            count += 1
    return count


def _end_detached(job: Job, plugin: str) -> None:
    """Ends an attempt that hasn't started, its plugin detached. Call holding it."""
    message = f"The {plugin} plugin was detached before it started, so it didn't run."
    run = _end_attempt(job, JobState.CANCELLED, "plugin_detached", message)
    audit.record("run.cancelled", target=run, project=run.project, data={"reason": message})
    if run.approval_id is not None:
        from iki_server.runs import approvals

        approvals.settle(RunApproval.objects.select_for_update().get(pk=run.approval_id), None)


def end_cancelled(job: Job) -> ActionRun:
    """Ends an attempt whose run was cancelled. Call inside a transaction holding it."""
    return _end_attempt(job, JobState.CANCELLED, "cancelled", "Cancelled before it ended.")


def _plugin_changed(run: ActionRun) -> bool:
    from iki_server.runs.services import plugin_sha

    plugin = run.action.split(".")[0]
    installed = registry.plugins().get(plugin)
    if installed is None:
        return True
    return installed.version != run.plugin_version or plugin_sha(plugin) != run.plugin_sha


def fail_queued(job: Job, reason: str, message: str) -> ActionRun:
    """Ends a queued attempt that can't run here (no machine for it can start), and its
    run with it. Call inside a transaction, with the job locked."""
    return _end_attempt(job, JobState.FAILED, reason, message)


def interrupt_worker(worker: Worker, *, code: str) -> int:
    """Ends every attempt the worker holds as interrupted (it was revoked or went away)."""
    count = 0
    for job in Job.objects.select_for_update().filter(
        worker=worker, state__in=HELD, packed_into__isnull=True
    ):
        _end_pack(
            job,
            JobState.INTERRUPTED,
            "worker_lost",
            f"The worker was {code.removeprefix('worker_')}.",
        )
        count += 1
    return count


def interrupt_outside(worker: Worker, covered: QuerySet[Any]) -> int:
    """Ends the attempts a self-hosted worker holds in projects it no longer covers, as
    interrupted: an admin narrowed its teams or projects (ADR 0112)."""
    count = 0
    for job in (
        Job.objects.select_for_update()
        .filter(worker=worker, state__in=HELD, packed_into__isnull=True)
        .exclude(project__in=covered.values("pk"))
    ):
        _end_pack(
            job,
            JobState.INTERRUPTED,
            "worker_lost",
            "The worker was taken off this project.",
        )
        count += 1
    return count


def recover_expired() -> int:
    """Ends attempts whose lease ran out (the worker went away), and those running well past
    their timeout, as well as queued runs whose pinned pull Secret no template can use.
    The task runner calls it every few seconds. Returns how many it ended.

    Each sweep selects only what's due, soonest first, so however many long jobs are held
    within their timeouts, the ones past theirs are found. Each attempt ends in its own
    transaction (``sweeps.each``): one that can't is logged and left for the next pass."""
    now = timezone.now()
    holding = Job.objects.filter(state__in=HELD)
    ended = _each(leases.lost(holding, now), _worker_lost)
    ended += _each(_overdue(holding, now), _timed_out)
    ended += _each(_incompatible_pull_secrets(), _unplaceable)
    return ended


def _overdue(holding: QuerySet[Job], now: datetime) -> QuerySet[Job]:
    """Of the `holding` attempts, those well past their run's timeout, longest first. Packed
    attempts end with the one they're packed into. A Slurm job's time counts from when the
    cluster started it, not from waiting in its queue (ADR 0133), so one still waiting there
    isn't overdue."""
    began = Case(When(slurm__isnull=True, then=F("started_at")), default=F("slurm__started_at"))
    return leases.overdue(holding.filter(packed_into__isnull=True), began, "run__timeout", now)


def _incompatible_pull_secrets() -> QuerySet[Job]:
    """Queued attempts pinned to a Kubernetes pull Secret that no Kubernetes template their
    environment is bound to can use, oldest first."""
    compute = catalog.compute()
    kubernetes = {name for name, t in compute.templates.items() if t.provisioner in KUBERNETES}
    eligible = {
        name
        for name, binding in compute.bindings.items()
        if any(template in kubernetes for template, _ in binding.templates)
    }
    return (
        Job.objects.filter(state=JobState.QUEUED, packed_into__isnull=True)
        .exclude(run__environment_image_pull_secret="")
        .exclude(environment__in=eligible)
        .order_by("queued_at")
    )


def _each(found: QuerySet[Job], end: Callable[[Job], object]) -> int:
    """Ends each of `found`, with its run, as :func:`leases.end_each` does."""
    with_runs = found.select_related("run")
    return leases.end_each(with_runs, end, failed="job_recovery_failed", key="job")


def _worker_lost(job: Job) -> None:
    _end_pack(job, JobState.INTERRUPTED, "worker_lost", "The worker stopped sending heartbeats.")


def _timed_out(job: Job) -> None:
    _end_pack(
        job,
        JobState.TIMED_OUT,
        "timed_out",
        f"It ran past its {job.run.timeout}s timeout, and its worker didn't stop it.",
    )


def _unplaceable(job: Job) -> None:
    fail_queued(
        job,
        "unplaceable",
        "This run's pinned image uses a Kubernetes pull Secret, but the deployment "
        f"no longer binds `{job.environment}` to a Kubernetes template. Ask a compute "
        "admin to restore a Kubernetes template, or queue a new run under the current binding.",
    )


def _end_pack(job: Job, state: str, reason: str, message: str) -> ActionRun:
    """Ends the attempt a worker held and those packed into it, each run retried or ended
    under its own policy. Returns the held attempt's run. Call inside a transaction."""
    # Its machine is let go of: on a persistent one, the time it held it is its runs'.
    costs.released(job)
    members = list(Job.objects.select_for_update().filter(packed_into=job).order_by("run_id"))
    run = _end_attempt(job, state, reason, message)
    for member in members:
        _end_attempt(member, state, reason, message)
    return run


_OUTSIDE_SERVICE_ERROR = re.compile(
    r"(?P<message>.+) \[iki-service:(?P<code>outside_service_unavailable|outside_record_not_found)"
    r":(?P<service>[a-zA-Z0-9][a-zA-Z0-9 ._-]{0,79})\](?: \(exit status 1\))?"
)


def _attempt_error(reason: str, message: str) -> dict[str, Any]:
    """The action helper can tag a refusal in the worker's ordinary failure report."""
    if reason == "failed" and (outside := _OUTSIDE_SERVICE_ERROR.fullmatch(message)):
        return {
            **outside.groupdict(),
            "retryable": outside["code"] == "outside_service_unavailable",
        }
    return {"code": reason, "message": message}


def _end_attempt(job: Job, state: str, reason: str, message: str) -> ActionRun:
    """Ends this attempt, then retries the run or ends it. Call inside a transaction."""
    now = timezone.now()
    job.state = state
    job.finished_at = now
    job.error = _attempt_error(reason, message)
    job.lease_token = None
    job.lease_expires_at = None
    job.save(update_fields=["state", "finished_at", "error", "lease_token", "lease_expires_at"])
    run = ActionRun.objects.select_for_update().get(pk=job.run_id)
    live.changed(run.pk, run.batch_id)
    if run.cancel_requested_at is not None or reason == "cancelled":
        run.status = RunStatus.CANCELLED
        run.finished_at = now
        run.save(update_fields=["status", "finished_at"])
        endings.ended(run, job)
        return run
    if (
        reason in run.retry_on
        and job.attempt < run.max_attempts
        and not grants.stopped(run)
        and not (run.reproduces and grants.stopped(run.reproduces))
    ):
        Job.objects.create(
            run=run,
            attempt=job.attempt + 1,
            priority=job.priority,
            project_id=job.project_id,
            tier=job.tier,
            environment=job.environment,
            labels=job.labels,
            resources=job.resources,
            lifecycle=job.lifecycle,
            outside=job.outside,
            # The database's clock, as leasing compares with: app servers' clocks may drift.
            queued_at=Now() + RETRY_BACKOFF * job.attempt,
        )
        run.status = RunStatus.QUEUED
        run.save(update_fields=["status"])
        notify(job.tier)
        return run
    run.status = _FINAL[reason]
    run.finished_at = now
    run.error = job.error
    run.save(update_fields=["status", "finished_at", "error"])
    endings.ended(run, job)
    return run
