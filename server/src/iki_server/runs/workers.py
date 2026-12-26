"""Registering workers, and the tokens they use (ADR 0043).

A compute admin makes a registration token for a tier (``iki_wreg_…``) and
gives it to that tier's workers: a Kubernetes secret for backend pods, the
launch configuration of a VM. A worker registers with it once and gets its
own token (``iki_wkr_…``), which it uses for everything else. Only SHA-256
hashes of both are stored; each is shown once. Revoking a registration
token stops new workers registering with it (and, if asked, revokes those
that did). Revoking a worker interrupts its jobs, which are retried elsewhere.

A self-hosted worker (ADR 0112) is a machine a compute admin registers for one or
more teams: an instrument's PC, a licensed workstation, an on-premises GPU. Its
registration token names the teams, and perhaps only some of their projects, and
the labels its machines get. Each worker that registers with it starts with those,
which an admin can change on it later, and it leases only runs in the projects they
cover (:func:`covered`), checked again on every report about a job.

A Slurm cluster's worker (ADR 0133) runs on the cluster's login node. Its registration
token is for the cluster, as the deployment's Slurm templates name it, and so is each
worker that registers with it: it leases the container-tier jobs those templates take,
many at once.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Count, Q, QuerySet
from django.utils import timezone
from packaging.version import InvalidVersion, Version

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.core.sizes import human_size
from iki_server.org.models import Project, Team
from iki_server.org.services import Refused
from iki_server.runs import worker_auth
from iki_server.runs.models import (
    HELD,
    LABEL_PATTERN,
    MAX_LABELS,
    RegistrationToken,
    Worker,
    WorkerAdmission,
    WorkerFederation,
    WorkerFleet,
)

__all__ = [
    "REGISTRATION_PREFIX",
    "Outdated",
    "change",
    "check_version",
    "clean_labels",
    "covered",
    "covers",
    "create_registration",
    "make_scope",
    "register",
    "revoke_registration",
    "revoke_worker",
    "update_for",
]

REGISTRATION_PREFIX = "iki_wreg_"
#: ``last_seen_at`` and ``last_used_at`` are written at most this often, not on every call.
SEEN_RESOLUTION = timedelta(seconds=15)

SELF_HOSTED = "self_hosted"
_FLEET_LOCK = 0x494B49464C454554


class FleetFull(Exception):  # noqa: N818 - names a condition
    """The deployment has no slot for a newly approved self-hosted worker."""

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"The limit of {limit} approved self-hosted workers has been reached. "
            "Remove a worker or have an Organization Admin raise the limit."
        )


def _approved_self_hosted() -> QuerySet[Worker]:
    return Worker.objects.filter(
        tier=SELF_HOSTED, admission=WorkerAdmission.APPROVED, revoked_at__isnull=True
    )


def _fleet_lock() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_FLEET_LOCK])


def _fleet_limit() -> int | None:
    return WorkerFleet.objects.filter(pk=1).values_list("max_self_hosted", flat=True).first()


def fleet() -> dict[str, int | None]:
    return {
        "max_self_hosted": _fleet_limit(),
        "approved_self_hosted": _approved_self_hosted().count(),
    }


@transaction.atomic
def set_fleet_limit(limit: int | None, *, by: User) -> dict[str, int | None]:
    _fleet_lock()
    before = _fleet_limit()
    if before != limit:
        policy, _ = WorkerFleet.objects.update_or_create(pk=1, defaults={"max_self_hosted": limit})
        audit.record(
            "worker_fleet.limit_changed",
            actor=by,
            target=policy,
            data={"before": before, "after": limit},
        )
    return fleet()


def check_fleet_capacity(additions: int = 1) -> None:
    """Hold the fleet lock through the caller's transaction admitting workers."""
    _fleet_lock()
    limit = _fleet_limit()
    if limit is not None and _approved_self_hosted().count() + additions > limit:
        raise FleetFull(limit)


class Outdated(Exception):  # noqa: N818 - reads as "the worker is outdated"
    """A worker more than one minor release behind the one the server wants (ADR 0060)."""

    def __init__(self, version: str) -> None:
        wanted = settings.IKI_WORKER_VERSION
        super().__init__(
            f"iki-worker {version} is too old for this server, which takes {wanted} or the "
            "minor release before it. Update iki-worker."
        )
        self.version = version


def _parsed(version: str) -> Version | None:
    try:
        return Version(version)
    except InvalidVersion:
        return None


def check_version(version: str) -> None:
    """Refuses (with :class:`Outdated`) a worker too old for this server: it takes the
    version it wants and the minor release before it, and anything newer."""
    have, want = _parsed(version), _parsed(settings.IKI_WORKER_VERSION)
    if have is None or want is None:
        return
    oldest = (want.major, max(want.minor - 1, 0))
    if (have.major, have.minor) < oldest:
        raise Outdated(version)


def update_for(worker: Worker) -> dict[str, str] | None:
    """The release a self-hosted worker should update itself to, if any: the one the server
    wants, when that's a release and not what it runs. Workers in images (the other tiers)
    come with their deployment instead."""
    wanted = settings.IKI_WORKER_VERSION
    want, have = _parsed(wanted), _parsed(worker.version)
    if not settings.IKI_WORKER_UPDATES or worker.tier != SELF_HOSTED or want is None:
        return None
    if want.is_prerelease or want.is_devrelease or want == have:
        return None
    base = f"{settings.IKI_WORKER_DOWNLOADS}/v{wanted}/iki-worker-{wanted}-{{target}}.tar.gz"
    return {"version": wanted, "url": base, "bundle_url": f"{base}.sigstore.json"}


#: A worker not heard from for this long shows as offline.
OFFLINE_AFTER = timedelta(minutes=2)

#: What a worker reports it can give one job.
CAPACITY_KEYS = ("cpu", "memory", "gpu_count", "gpu_memory", "scratch_disk")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _token(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


_LABEL = re.compile(LABEL_PATTERN)


def clean_labels(given: list[str] | tuple[str, ...], *, field: str = "labels") -> list[str]:
    """Labels as Iki keeps them: lowercase, each once, in order. Refuses one that isn't a
    label, such as ``Lab 3``, and more than :data:`MAX_LABELS`."""
    found = sorted({label.strip().lower() for label in given})
    for label in found:
        if not _LABEL.match(label):
            raise Refused(
                f"`{label}` isn't a label: use lowercase letters, digits, dots, dashes and "
                "underscores, such as `chromeleon` or `lab-3`, up to 50 characters.",
                field=field,
            )
    if len(found) > MAX_LABELS:
        raise Refused(f"Give at most {MAX_LABELS} labels.", field=field)
    return found


@dataclass(frozen=True)
class Scope:
    """The teams a self-hosted worker takes runs for, and within a team, only these
    projects if any of the team's are listed."""

    teams: tuple[Team, ...]
    projects: tuple[Project, ...] = ()

    def data(self) -> dict[str, list[str]]:
        """For the audit log."""
        return {
            "teams": sorted(str(t.pk) for t in self.teams),
            "projects": sorted(str(p.pk) for p in self.projects),
        }


def make_scope(teams: list[Any], projects: list[Any]) -> Scope:
    """The teams and projects with these IDs, checked: at least one team, none archived,
    and each project in one of them."""
    found = list(Team.objects.filter(pk__in=teams, archived_at__isnull=True).order_by("name"))
    if not teams or len(found) != len(set(teams)):
        raise Refused(
            "Choose the teams whose runs it takes." if not teams else "No such team.",
            field="teams",
        )
    chosen = list(Project.objects.filter(pk__in=projects).order_by("name"))
    if len(chosen) != len(set(projects)):
        raise Refused("No such project.", field="projects")
    outside = [p.name for p in chosen if p.team_id not in {t.pk for t in found}]
    if outside:
        raise Refused(
            f"{', '.join(outside)} isn't in any of its teams: add its team, or leave it out.",
            field="projects",
        )
    return Scope(tuple(found), tuple(chosen))


def create_registration(
    *,
    label: str,
    tier: str,
    by: User | None,
    expires_at: datetime | None = None,
    scope: Scope | None = None,
    labels: list[str] | None = None,
    slurm_cluster: str = "",
    collection_only: bool = False,
    auto_approve: bool = False,
) -> tuple[RegistrationToken, str]:
    """A new registration token, and its value (shown once). ``by`` is None when an
    operator makes it with `iki-server create_registration_token`. A self-hosted one is
    for the teams (and projects) `scope` names, and gives its machines `labels`. One for
    a Slurm cluster's login node names the cluster."""
    if collection_only and tier != SELF_HOSTED:
        raise Refused("Only self-hosted workers can collect instrument files.", field="tier")
    if slurm_cluster:
        from iki_server.runs import slurm

        if tier != "container":
            raise Refused("A Slurm cluster runs container-tier runs.", field="tier")
        if slurm_cluster not in slurm.clusters():
            known = ", ".join(slurm.clusters()) or "none"
            raise Refused(
                f"This deployment's compute.yaml has no Slurm templates for {slurm_cluster!r} "
                f"(its clusters: {known}).",
                field="slurm_cluster",
            )
    if (tier == SELF_HOSTED) != (scope is not None):
        raise Refused(
            "A self-hosted token is for some teams' machines: choose the teams."
            if tier == SELF_HOSTED
            else "Only self-hosted workers belong to teams.",
            field="teams",
        )
    if labels and tier != SELF_HOSTED:
        raise Refused("Only self-hosted workers have labels.", field="labels")
    value = _token(REGISTRATION_PREFIX)
    with transaction.atomic():
        token = RegistrationToken.objects.create(
            label=label,
            tier=tier,
            token_hash=_hash(value),
            hint=value[-4:],
            created_by=by,
            expires_at=expires_at,
            labels=labels or [],
            slurm_cluster=slurm_cluster,
            collection_only=collection_only,
            auto_approve=auto_approve,
        )
        data: dict[str, Any] = {"tier": tier, "auto_approve": auto_approve}
        if collection_only:
            data["collection_only"] = True
        if slurm_cluster:
            data["slurm_cluster"] = slurm_cluster
        if scope is not None:
            token.teams.set(scope.teams)
            token.projects.set(scope.projects)
            data |= {**scope.data(), "labels": token.labels}
        audit.record("worker_registration.created", actor=by, target=token, data=data)
    return token, value


def covered(worker: Worker) -> QuerySet[Project]:
    """The projects a self-hosted worker runs runs in: its teams' projects, but for a team
    some of whose projects it lists, only those."""
    teams = worker.teams.values("pk")
    listed = worker.projects.filter(team__in=teams)
    return Project.objects.filter(
        Q(pk__in=listed.values("pk")) | ~Q(team__in=listed.values("team")), team__in=teams
    )


def covers(worker: Worker, project_id: Any) -> bool:  # noqa: ANN401 - a project's ID
    """Whether `worker` may run runs in the project. Workers on the other tiers run any
    project's runs on their tier."""
    return worker.tier != SELF_HOSTED or covered(worker).filter(pk=project_id).exists()


def change(
    worker: Worker, *, by: User, labels: list[str] | None = None, scope: Scope | None = None
) -> Worker:
    """Change a self-hosted worker's labels or scope (None: as they are). Audited. Jobs it
    holds in projects it no longer covers are interrupted, and retried elsewhere if their
    action allows. A job keeps running if only labels changed, as a GitHub runner's does."""
    from iki_server.runs import queue

    if worker.tier != SELF_HOSTED:
        raise Refused("Only self-hosted workers have labels and teams.")
    with transaction.atomic():
        locked = (
            Worker.objects.select_for_update(of=("self",))
            .select_related("registration", "federation")
            .get(pk=worker.pk)
        )
        if locked.revoked_at is not None:
            raise Refused(f"{locked.name} was revoked: register it again instead.")
        before = {"labels": locked.labels, **_scope_of(locked).data()}
        reached = _reach(locked)
        if labels is not None:
            locked.labels = labels
            locked.save(update_fields=["labels"])
        if scope is not None:
            locked.teams.set(scope.teams)
            locked.projects.set(scope.projects)
            if _wider(_reach(locked), reached) and by.pk in makers(locked):
                raise Refused(
                    "Another Compute admin gives it more projects' runs: you made the token "
                    "or trust it registered with.",
                    field="teams",
                )
        after = {"labels": locked.labels, **_scope_of(locked).data()}
        if after != before:
            audit.record(
                "worker.changed", actor=by, target=locked, data={"before": before, "after": after}
            )
            if scope is not None:
                queue.interrupt_outside(locked, covered(locked))
            queue.notify(SELF_HOSTED)  # it may take runs it couldn't before
    return locked


def _reach(worker: Worker) -> dict[Any, frozenset[Any] | None]:
    """Whose runs a self-hosted worker takes: for each of its teams, the projects it lists
    there, or None for the whole team, including projects made later."""
    listed: dict[Any, set[Any]] = {}
    for project in worker.projects.all():
        listed.setdefault(project.team_id, set()).add(project.pk)
    return {
        team.pk: frozenset(listed[team.pk]) if team.pk in listed else None
        for team in worker.teams.all()
    }


def _wider(
    after: dict[Any, frozenset[Any] | None], before: dict[Any, frozenset[Any] | None]
) -> bool:
    """Whether ``after`` reaches runs ``before`` doesn't: another team, a whole team where it
    listed some projects, or another project."""
    for team, projects in after.items():
        if team not in before:
            return True
        was = before[team]
        if was is not None and (projects is None or projects - was):
            return True
    return False


#: Why a queued self-hosted run waits (ADR 0112): no worker covers its project with the
#: labels it needs, those that do are offline, or they're all running other jobs.
Waiting = Literal["unregistered", "offline", "busy"]
#: What a run needs of a self-hosted worker: its project's ID, its team's, and labels.
Need = tuple[Any, Any, tuple[str, ...]]


def waiting(needs: set[Need]) -> dict[Need, Waiting | None]:
    """For each (project ID, its team's ID, labels) that queued self-hosted runs need, why
    none of the workers could take one now, or None if one could. Self-hosted workers are
    a deployment's few machines, so it weighs them all, once."""
    if not needs:
        return {}
    now = timezone.now()
    live = list(
        _approved_self_hosted()
        .filter(collection_only=False)
        .prefetch_related("teams", "projects")
        .annotate(held=Count("jobs", filter=Q(jobs__state__in=HELD)))
    )
    found: dict[Need, Waiting | None] = {}
    for need in needs:
        project, team, wanted = need
        able = [w for w in live if _would_cover(w, project, team) and set(wanted) <= set(w.labels)]
        online = [w for w in able if now - w.last_seen_at <= OFFLINE_AFTER]
        found[need] = (
            "unregistered"
            if not able
            else "offline"
            if not online
            else "busy"
            if all(w.held for w in online)
            else None
        )
    return found


def _would_cover(worker: Worker, project: Any, team: Any) -> bool:  # noqa: ANN401 - IDs
    """:func:`covers`, for a worker whose teams and projects are prefetched."""
    if team not in {t.pk for t in worker.teams.all()}:
        return False
    listed = {p.pk for p in worker.projects.all() if p.team_id == team}
    return not listed or project in listed


#: What a queued run asks of a worker, for :func:`unfit`: its tier, its project's ID,
#: its team's, its labels, and its job's resources, as sorted pairs.
Asks = tuple[str, Any, Any, tuple[str, ...], tuple[tuple[str, Any], ...]]
#: The tiers whose workers register what they can give a job before any job is queued.
SIZED_TIERS = ("backend", SELF_HOSTED)


def asks(
    tier: str,
    project: Any,  # noqa: ANN401 - an ID
    team: Any,  # noqa: ANN401 - an ID
    labels: Iterable[str],
    resources: dict[str, Any],
) -> Asks:
    """What a queued run on `tier` asks of a worker, for :func:`unfit`."""
    return (tier, project, team, tuple(labels), tuple(sorted(resources.items())))


#: Why a backend run waits on a deployment with no backend worker at all, such as a
#: one-machine installation (ADR 0400): no pool's size to weigh it against, and nothing to
#: lease it.
NO_BACKEND_WORKER = (
    "No backend worker is registered with this deployment, so nothing can run it yet. A "
    "Compute admin can register backend workers under Compute → Workers."
)


def unfit(wanted: set[Asks]) -> dict[Asks, str]:
    """For each queued backend or self-hosted run in `wanted`, why no worker that could
    take it ever could: when every one is too small, the first resource none has enough
    of, and the most any has (ADR 0399); and for a backend run, when the deployment has no
    backend worker at all (ADR 0400). It weighs the same capacity a lease does, offline
    workers too, since they may come back; and for backend runs, the managed pool's size,
    which is there even while the pool has scaled to nothing. Self-hosted runs with no such
    worker at all say so in `needs_worker` instead, and runs one fits are left out."""
    wanted = {w for w in wanted if w[0] in SIZED_TIERS}
    if not wanted:
        return {}
    usable = Worker.objects.filter(
        admission=WorkerAdmission.APPROVED,
        revoked_at__isnull=True,
        collection_only=False,
        launch__isnull=True,
        slurm_cluster="",
    )
    backend: list[dict[str, Any]] = []
    if any(w[0] == "backend" for w in wanted):
        backend = list(usable.filter(tier="backend").values_list("capacity", flat=True))
        if settings.IKI_BACKEND_DEMAND_CAPACITY:
            backend.append(settings.IKI_BACKEND_DEMAND_CAPACITY)
    hosted = (
        list(usable.filter(tier=SELF_HOSTED).prefetch_related("teams", "projects"))
        if any(w[0] == SELF_HOSTED for w in wanted)
        else []
    )
    found: dict[Asks, str] = {}
    for asked in wanted:
        tier, project, team, labels, pairs = asked
        resources = dict(pairs)
        if tier == "backend":
            capacities = backend
            who, fix = "backend worker", "A Compute admin can give the backend workers more."
        else:
            capacities = [
                w.capacity
                for w in hosted
                if _would_cover(w, project, team) and set(labels) <= set(w.labels)
            ]
            who = "self-hosted worker registered for this project"
            fix = "A Compute admin can register a larger one for its team."
        if tier == "backend" and not capacities:
            found[asked] = NO_BACKEND_WORKER
        elif capacities and not any(fits(resources, c) for c in capacities):
            found[asked] = f"{shortfall(resources, capacities, who)} {fix}"
    return found


def fits(resources: dict[str, Any], capacity: dict[str, Any]) -> bool:
    """Whether a job asking for `resources` fits a worker with `capacity`, as a lease
    weighs it (:func:`queue._fits`): each it asks for, up to what the worker says it has."""
    return all(
        resources.get(key) is None or resources[key] <= (capacity.get(key) or 0)
        for key in CAPACITY_KEYS
    )


def shortfall(resources: dict[str, Any], capacities: list[dict[str, Any]], who: str) -> str:
    """What none of `capacities` has of `resources`, for people: "No backend worker has
    64 GiB of memory; the largest has 32 GiB." If each has enough of something on its
    own, it names what no one worker has at once."""
    asked = [key for key in CAPACITY_KEYS if resources.get(key)]
    for key in asked:
        most = max(c.get(key) or 0 for c in capacities)
        if resources[key] > most:
            if not most:
                rest = "." if key == "gpu_count" else "; none says it has any."
            else:
                rest = f"; the largest has {_amount(key, most, bare=True)}."
            return f"No {who} has {_amount(key, resources[key])}{rest}"
    together = [_amount(key, resources[key]) for key in asked]
    joined = ", ".join(together[:-1]) + f" and {together[-1]}" if len(together) > 1 else together[0]
    return f"No {who} has {joined} at once."


def _amount(key: str, value: float, *, bare: bool = False) -> str:
    """`value` of a capacity key, for people: "16 CPUs", "64 GiB of memory". `bare`
    leaves out what it is, after the first mention: "8", "32 GiB"."""
    count = str(int(value)) if float(value).is_integer() else str(value)
    if key in ("cpu", "gpu_count"):
        if bare:
            return count
        if key == "gpu_count":
            return "a GPU" if value == 1 else f"{count} GPUs"
        return "1 CPU" if value == 1 else f"{count} CPUs"
    size = human_size(int(value))
    if bare:
        return size
    if key == "memory":
        return f"{size} of memory"
    if key == "gpu_memory":
        return f"{size} of memory per GPU"
    return f"{size} of scratch disk"


def _scope_of(worker: Worker) -> Scope:
    return Scope(tuple(worker.teams.order_by("name")), tuple(worker.projects.order_by("name")))


def revoke_registration(token: RegistrationToken, *, by: User, workers: bool = False) -> int:
    """Stops new workers registering with it. Workers that did keep working (as GitHub's
    runners do) unless `workers`, for a token that leaked: then they're revoked too, and
    their jobs interrupted. Returns how many workers were revoked."""
    with transaction.atomic():
        locked = RegistrationToken.objects.select_for_update().get(pk=token.pk)
        if locked.revoked_at is None:
            locked.revoked_at = timezone.now()
            locked.save(update_fields=["revoked_at"])
            audit.record("worker_registration.revoked", actor=by, target=locked)
        revoked = 0
        if workers:
            for worker in Worker.objects.filter(registration=locked, revoked_at__isnull=True):
                revoked += revoke_worker(worker, by=by)
    return revoked


def _bearer(header: str, prefix: str) -> str | None:
    scheme, _, value = header.partition(" ")
    value = value.strip()
    if scheme.lower() != "bearer" or not value.startswith(prefix) or len(value) > 200:
        return None
    return value


def registration_for(header: str) -> RegistrationToken | None:
    """The live registration token an ``Authorization: Bearer`` header names, or None."""
    value = _bearer(header, REGISTRATION_PREFIX)
    if value is None:
        return None
    token = RegistrationToken.objects.filter(
        token_hash=_hash(value), revoked_at__isnull=True
    ).first()
    if token is None or (token.expires_at is not None and token.expires_at <= timezone.now()):
        return None
    return token


def register(
    registration: RegistrationToken,
    *,
    name: str,
    version: str,
    capacity: dict[str, Any],
    plugins: list[dict[str, Any]],
    enrollment: worker_auth.Enrollment | None = None,
    federation: WorkerFederation | None = None,
) -> Worker:
    """Register a machine with the teams, projects and labels on its registration."""
    now = timezone.now()
    with transaction.atomic():
        if registration.tier == SELF_HOSTED:
            _fleet_lock()
        current = RegistrationToken.objects.select_for_update().get(pk=registration.pk)
        if (
            federation is not None
            and not WorkerFederation.objects.select_for_update()
            .filter(pk=federation.pk, registration=current, revoked_at__isnull=True)
            .exists()
        ):
            raise worker_auth.ProofError
        if current.revoked_at is not None or (
            current.expires_at is not None and current.expires_at <= now
        ):
            raise worker_auth.ProofError
        # Only the operator's own credentials approve a worker unattended: one that trusts a
        # workload identity someone added waits for another person, as any person's does.
        unattended = current.auto_approve and (
            federation is None or federation.created_by_id is None
        )
        admission = WorkerAdmission.APPROVED if unattended else WorkerAdmission.PENDING
        if enrollment is not None:
            previous = Worker.objects.filter(
                key_fingerprint=enrollment.received.key.fingerprint,
                registration=current,
                federation=federation,
                revoked_at__isnull=True,
            ).first()
            if previous is not None:
                return previous
        if registration.tier == SELF_HOSTED:
            check_fleet_capacity()
        credential = enrollment.fields(now) if enrollment is not None else {}
        worker = Worker.objects.create(
            name=name,
            tier=current.tier,
            collection_only=current.collection_only,
            registration=current,
            federation=federation,
            version=version,
            capacity={k: capacity.get(k) for k in CAPACITY_KEYS},
            plugins=plugins,
            labels=current.labels,
            slurm_cluster=current.slurm_cluster,
            last_seen_at=now,
            admission=admission,
            **credential,
        )
        data: dict[str, Any] = {
            "tier": worker.tier,
            "registration": str(current.pk),
            "version": version,
            "plugins": plugins,
            "admission": admission,
            "fingerprint": worker.key_fingerprint,
            "auto_approve": unattended,
        }
        if federation is not None:
            data["federation"] = str(federation.pk)
        if worker.collection_only:
            data["collection_only"] = True
        if worker.slurm_cluster:
            data["slurm_cluster"] = worker.slurm_cluster
        if worker.tier == SELF_HOSTED:
            worker.teams.set(current.teams.all())
            worker.projects.set(current.projects.all())
            data |= {**_scope_of(worker).data(), "labels": worker.labels}
        RegistrationToken.objects.filter(pk=current.pk).update(last_used_at=now)
        audit.record("worker.registered", target=worker, data=data)
        if enrollment is not None and admission == WorkerAdmission.APPROVED:
            audit.record("worker.approved", target=worker, data={"method": "registration_token"})
    return worker


def makers(worker: Worker) -> set[Any]:
    """The IDs of the people who made the credentials a worker registered with: its
    registration token's maker, and whoever trusted the workload identity it proved, if
    any. None of them approves it, releases it or widens whose runs it takes: a second
    Compute admin does (ADR 0404). The operator's credentials name nobody."""
    made = {
        credential.created_by_id
        for credential in (worker.registration, worker.federation)
        if credential is not None
    }
    return made - {None}


SECOND_PERSON = "Another Compute admin approves it: you made the token or trust it registered with."


def approve(
    *,
    by: User,
    reason: str,
    worker_id: UUID | None = None,
    token_id: UUID | None = None,
    compared: set[UUID] | None = None,
) -> int:
    """Approve one worker, or a pending batch from one token, atomically. A batch is the
    workers the admin ``compared``: if any of them is no longer pending from the token, none
    is approved. A quarantined worker approved again is released, and audited as that."""
    from iki_server.runs import queue

    with transaction.atomic():
        _fleet_lock()
        allowed = (
            Worker.objects.select_for_update(of=("self",))
            .select_related("registration", "federation")
            .filter(revoked_at__isnull=True)
        )
        if worker_id is not None:
            worker = allowed.filter(pk=worker_id).first()
            if worker is None:
                raise LookupError("No such worker.")
            if worker.admission not in (WorkerAdmission.PENDING, WorkerAdmission.QUARANTINED):
                raise Refused("Only pending or quarantined workers can be approved.")
            chosen = [worker]
        else:
            chosen = list(
                allowed.filter(
                    registration_id=token_id,
                    admission=WorkerAdmission.PENDING,
                    pk__in=compared or (),
                ).order_by("pk")
            )
            if not chosen or len(chosen) != len(compared or ()):
                raise Refused(
                    "The machines waiting from this token have changed. "
                    "Look at them again before approving them."
                )
        if any(by.pk in makers(worker) for worker in chosen):
            raise Refused(SECOND_PERSON)
        additions = sum(w.tier == SELF_HOSTED for w in chosen)
        if additions:
            check_fleet_capacity(additions)
        now = timezone.now()
        for worker in chosen:
            released = worker.admission == WorkerAdmission.QUARANTINED
            worker.admission = WorkerAdmission.APPROVED
            worker.last_seen_at = now
            worker.save(update_fields=["admission", "last_seen_at"])
            audit.record(
                "worker.released" if released else "worker.approved",
                actor=by,
                target=worker,
                data={
                    "fingerprint": worker.key_fingerprint,
                    "bulk": token_id is not None,
                    "reason": reason,
                },
            )
        for tier in {worker.tier for worker in chosen}:
            queue.notify(tier)
        return len(chosen)


@transaction.atomic
def reject(worker_id: UUID, *, by: User, reason: str) -> None:
    worker = (
        Worker.objects.select_for_update().filter(pk=worker_id, revoked_at__isnull=True).first()
    )
    if worker is None:
        raise LookupError("No such worker.")
    if worker.admission != WorkerAdmission.PENDING:
        raise Refused("Only a pending worker can be rejected.")
    worker.admission = WorkerAdmission.REJECTED
    worker.save(update_fields=["admission"])
    audit.record(
        "worker.rejected",
        target=worker,
        actor=by,
        data={"fingerprint": worker.key_fingerprint, "reason": reason},
    )


def quarantine_silent() -> int:
    days: int = settings.IKI_WORKER_QUARANTINE_DAYS
    if days == 0:
        return 0
    cutoff = timezone.now() - timedelta(days=days)
    with transaction.atomic():
        stale = list(
            Worker.objects.select_for_update(skip_locked=True)
            .filter(
                admission=WorkerAdmission.APPROVED,
                revoked_at__isnull=True,
                last_seen_at__lt=cutoff,
            )
            .exclude(key_fingerprint="")
            .order_by("last_seen_at", "pk")[:100]
        )
        for worker in stale:
            worker.admission = WorkerAdmission.QUARANTINED
            worker.save(update_fields=["admission"])
            audit.record(
                "worker.quarantined",
                target=worker,
                data={"last_seen": worker.last_seen_at.isoformat(), "silent_days": days},
            )
        return len(stale)


def update(
    worker: Worker, *, version: str, capacity: dict[str, Any], plugins: list[dict[str, Any]]
) -> Worker:
    """What a worker that kept its token says it is now, each time it starts: a new image
    can bring a new version, plugins or environments. Audited when it changes."""
    capacity = {k: capacity.get(k) for k in CAPACITY_KEYS}
    changed = {
        key: value
        for key, value in (("version", version), ("capacity", capacity), ("plugins", plugins))
        if getattr(worker, key) != value
    }
    with transaction.atomic():
        Worker.objects.filter(pk=worker.pk).update(**changed, last_seen_at=timezone.now())
        if changed:
            audit.record("worker.updated", target=worker, data=changed)
    for key, value in changed.items():
        setattr(worker, key, value)
    return worker


def revoke_worker(worker: Worker, *, by: User | None, reason: str = "") -> bool:
    """Revoke a worker's token. Its jobs are interrupted, and retried under their policy.
    An admin gives a reason; the system revokes a machine it is done with without one."""
    from iki_server.runs import queue

    with transaction.atomic():
        locked = Worker.objects.select_for_update().get(pk=worker.pk)
        if locked.revoked_at is not None:
            return False
        locked.revoked_at = timezone.now()
        locked.save(update_fields=["revoked_at"])
        audit.record(
            "worker.revoked", actor=by, target=locked, data={"reason": reason} if reason else None
        )
        queue.interrupt_worker(locked, code="worker_revoked")
        if locked.launch_id is not None:
            # Its machine is done with: the provisioner removes what's left of it.
            from iki_server.runs import launches

            assert locked.launch is not None  # noqa: S101 - launch_id is set
            launches.end(locked.launch, "finished")
    return True
