"""The configuration a lab can keep with its qualification packet.

The page and its download use this same allowlist. No provider configuration, record
data, reasons, addresses or secrets belong in the response.
"""

import re
from collections import defaultdict
from contextlib import suppress
from datetime import datetime
from typing import Literal
from uuid import UUID

from django.conf import settings
from django.db.models import OuterRef, Q, Subquery, TextField
from django.db.models.fields.json import KT
from django.db.models.functions import Cast, JSONObject
from django.http import HttpRequest, HttpResponse
from ninja import Field, Router, Schema

from iki_server import __version__
from iki_server.accounts import signing
from iki_server.accounts.models import IdentityProvider
from iki_server.api import common
from iki_server.api.problems import Problem
from iki_server.api.recovery import InstallerRetentionOut
from iki_server.audit.models import AuditEvent
from iki_server.core import backup_health
from iki_server.core.postgresql import clock
from iki_server.core.snapshots import snapshot
from iki_server.entities import notebook_corrections, registry
from iki_server.org import lab_roles, permissions
from iki_server.org.models import Project
from iki_server.org.permissions import Action
from iki_server.reviews import pins, readiness, sync
from iki_server.reviews.models import Choice, Procedure
from iki_server.runs import catalog
from iki_server.setup import starters
from iki_server.setup.models import PersonalPasskey
from iki_server.signatures.models import Certification
from iki_spec import procedures
from iki_spec.model import ReviewProcedure

router = Router(tags=["deployment"])


class QaFreshSignInObservation(Schema):
    provider_id: UUID
    provider_name: str
    protocol: Literal["oidc", "saml"]
    enabled: bool
    source: Literal["user.signed_in"]
    observed_at: datetime | None
    result: Literal["confirmed", "not_confirmed", "not_stated", "unknown"]


class QaSessions(Schema):
    source: Literal["deployment"]
    idle_minutes: int
    absolute_hours: int
    background_refresh_counts_as_activity: bool
    waiting_for_upload_counts_as_activity: bool
    fresh_idp_login_requested_after_idle: bool
    fresh_sign_in_observations: list[QaFreshSignInObservation] = Field(default_factory=list)


class QaSignatures(Schema):
    source: Literal["signing_policy"]
    provider: Literal["oidc", "saml", "personal_passkey", "none"]
    assurance: Literal[
        "re_sign_in", "oidc_acr", "oidc_amr", "entra_acrs", "saml_context", "passkey", "unavailable"
    ]
    requires_second_factor: bool
    certification_recorded: bool


class QaStage(Schema):
    id: str
    label: str
    locks: bool
    slots: list[str]
    signatures: list[str] = Field(
        description="Required signature meanings. Parallel signatures require distinct people."
    )
    signer: str | None = Field(description="The procedure's maker or independence rule.")


class QaFlow(Schema):
    id: str
    procedure: str
    procedure_label: str
    flow: str
    label: str
    requires_second_factor: bool
    stages: list[QaStage]


class QaPreset(Schema):
    starter: str
    label: str
    entity_type: str
    flow_ids: list[str]
    suggested_flow_id: str | None


class QaChoice(Schema):
    id: UUID
    source: Literal["deployment", "project"]
    project_id: UUID | None
    entity_type: str = Field(
        description="The chosen type, possibly an ancestor of the reviewed type."
    )
    flow_id: str
    starter: str | None
    slots: dict[str, str] = Field(
        description="Lab roles bound to the slots when this choice was made."
    )
    role_labels: dict[str, str] = Field(
        default_factory=dict,
        description="The label of each bound lab role, keyed by slot as in slots.",
    )
    chosen_at: datetime


class QaReviewType(Schema):
    entity_type: str
    label: str
    pinned_at: Literal["creation", "send", "reference"]
    follows_field: str | None
    default_choice_id: UUID | None


class QaRecordedPerson(Schema):
    id: UUID
    name: str = Field(
        description="Name recorded at the change, or unknown if no name was recorded."
    )


class QaProject(Schema):
    id: UUID
    name: str
    archived: bool
    regulated: bool
    regulated_changed_by: QaRecordedPerson | None
    regulated_changed_at: datetime | None
    regulated_changed_to: bool | None = Field(
        default=None,
        description="True when last turned on, false when turned off, null without a recorded "
        "change.",
    )
    choice_overrides: dict[str, UUID] = Field(
        description="Effective project choices by reviewed type, including inherited choices. "
        "Other types use their default or follow a record. Existing records keep their pins."
    )


class QaRetention(Schema):
    source: Literal["deployment"]
    default_seconds: int
    minimum_seconds: int
    action_overrides_seconds: dict[str, int] = Field(
        description="Installed actions' declared durations before applying the deployment minimum."
    )


class QaWindow(Schema):
    source: Literal["aws", "gcp", "installer", "disabled", "unknown"]
    observed_at: datetime | None
    freshness: backup_health.Freshness
    locked_days: int | Literal["unknown"]
    point_in_time_recovery: backup_health.Pitr


class QaInstallerSchedule(Schema):
    source: Literal["installer"]
    observed_at: datetime
    every_minutes: int
    retention: InstallerRetentionOut
    restore_test_every_days: int | None


class QaRecovery(Schema):
    source: Literal["deployment"]
    registration_window_days: int
    expected_locked_days: int | None
    observation: QaWindow
    installer_schedule: QaInstallerSchedule | None


class QaScanning(Schema):
    source: Literal["deployment"]
    scanner: Literal["clamd", "custom"]
    max_bytes: int
    oversize_policy: Literal["allow", "refuse"]
    registration_policy: Literal["warn", "copy", "refuse"]


class QaNotebook(Schema):
    source: Literal["fixed"]
    draft_window_seconds: int


class QaConfigurationOut(Schema):
    schema_version: Literal[1]
    generated_at: datetime
    release: str
    build_revision: str
    plugin_lock_digest: str = Field(description="SHA-256 of the plugin lockfile, or unknown.")
    sessions: QaSessions
    presets: list[QaPreset]
    projects: list[QaProject]
    type_labels: dict[str, str] = Field(
        default_factory=dict,
        description="Labels by qualified type for all review rows, choices and presets, "
        "including ancestors.",
    )
    review_types: list[QaReviewType]
    choices: list[QaChoice]
    review_flows: list[QaFlow]
    signatures: QaSignatures
    retention: QaRetention
    recovery: QaRecovery
    scanning: QaScanning
    notebook: QaNotebook


def _fresh_sign_ins() -> list[QaFreshSignInObservation]:
    # Recovery disables earlier providers. Include those, but never a setup draft.
    enabled = AuditEvent.objects.filter(
        action="identity_provider.enabled", target_type="identityprovider"
    ).values("target_id")
    providers = list(
        IdentityProvider.objects.alias(key=Cast("pk", TextField()))
        .filter(Q(is_enabled=True) | Q(key__in=enabled))
        .only("id", "display_name", "protocol", "is_enabled")
        .order_by("-is_enabled", "display_name", "id")
    )
    if not providers:
        return []
    latest = {
        key: (observed, result)
        for key, observed, result in AuditEvent.objects.filter(
            action="user.signed_in", data__has_key="fresh_sign_in"
        )
        .annotate(provider=KT("data__identity_provider_id"))
        .order_by("provider", "-occurred_at", "-id")
        .distinct("provider")
        .values_list("provider", "occurred_at", "data__fresh_sign_in")
    }
    observations = []
    for provider in providers:
        observed, result = latest.get(str(provider.pk), (None, "unknown"))
        observations.append(
            QaFreshSignInObservation.model_validate(
                {
                    "provider_id": provider.pk,
                    "provider_name": provider.display_name,
                    "protocol": provider.protocol,
                    "enabled": provider.is_enabled,
                    "source": "user.signed_in",
                    "observed_at": observed,
                    "result": result,
                }
            )
        )
    return observations


def _signatures() -> QaSignatures:
    provider = signing.active_provider()
    method: Literal["oidc", "saml", "personal_passkey", "none"] = "none"
    assurance = "unavailable"
    if provider:
        method = "saml" if provider.is_saml else "oidc"
        if not signing.unavailable_reason(provider):
            # Invalid signing policies cannot authorize a signature.
            with suppress(ValueError):
                assurance = signing.SigningPolicy.read(provider).mode
    elif PersonalPasskey.objects.filter(
        installation__setup_profile="personal", installation__setup_completed_at__isnull=False
    ).exists():
        method, assurance = "personal_passkey", "passkey"
    return QaSignatures.model_validate(
        {
            "source": "signing_policy",
            "provider": method,
            "assurance": assurance,
            "requires_second_factor": signing.requires_second_factor(provider),
            "certification_recorded": Certification.objects.exists(),
        }
    )


def _flow(procedure: ReviewProcedure, name: str) -> QaFlow:
    flow = procedure.flows[name]
    labels = {key: state.label for key, state in procedure.states.items()}
    stages = []
    for key in flow.states:
        state = procedure.states[key]
        signer = None
        if state.maker is not None:
            signer = procedures.maker_words(state.maker, flow.open, labels)
        elif state.independent_of:
            signer = procedures.exclusion_words(state.independent_of, open=flow.open, labels=labels)
        stages.append(
            QaStage(
                id=key,
                label=state.label,
                locks=state.locks,
                slots=list(state.set_by),
                signatures=list(state.meanings),
                signer=signer,
            )
        )
    return QaFlow(
        id=f"{procedure.qualified_name}/{name}",
        procedure=procedure.qualified_name,
        procedure_label=procedure.label,
        flow=name,
        label=flow.label,
        requires_second_factor=readiness.needs_second_factor(procedure, name),
        stages=stages,
    )


def _recovery() -> QaRecovery:
    health = backup_health.status()
    source = (
        health.source if health.source in {"aws", "gcp", "installer", "disabled"} else "unknown"
    )
    installer = health.installer_backups
    schedule = None
    if installer is not None:
        schedule = QaInstallerSchedule(
            source="installer",
            observed_at=installer.last_run.at,
            every_minutes=installer.every_minutes,
            retention=InstallerRetentionOut.from_orm(installer.retention),
            restore_test_every_days=installer.restore_test_every_days,
        )
    return QaRecovery(
        installer_schedule=schedule,
        source="deployment",
        registration_window_days=settings.IKI_RECOVERY_WINDOW_DAYS,
        expected_locked_days=health.expected_recovery_window_days,
        observation=QaWindow.model_validate(
            {
                "source": source,
                "observed_at": health.observed_at,
                "freshness": health.observation,
                "point_in_time_recovery": health.pitr,
                "locked_days": health.recovery_window_days
                if health.recovery_window_days is not None
                else "unknown",
            }
        ),
    )


def _presets() -> list[QaPreset]:
    return [
        QaPreset(
            starter=f"{name}@{starter.version}",
            label=starter.label,
            entity_type=starter.governs,
            flow_ids=[f"{starter.procedure}/{flow}" for flow in starter.flows],
            suggested_flow_id=f"{starter.procedure}/{starter.suggested}"
            if starter.suggested
            else None,
        )
        for name, (starter, _) in sorted(starters.declared().items())
    ]


def _projects(
    by_project: dict[UUID | None, dict[str, Choice]],
) -> tuple[list[QaReviewType], list[QaProject]]:
    """Resolve each type's nearest choice within each scope. Keep deployment defaults
    once, even if thousands of projects use them unchanged."""

    types = []
    lineages = {}
    for name, kind in sorted(registry.types().items()):
        found = pins.review_of(name)
        if found is None:
            continue
        follows = found[1].by
        default = None
        if follows is None:
            lineages[name] = registry.effective(name).chain
            default = pins.nearest(lineages[name], by_project[None])
        types.append(
            QaReviewType(
                entity_type=name,
                label=kind.label,
                follows_field=follows,
                pinned_at="reference" if follows else "send" if pins.at_send(name) else "creation",
                default_choice_id=default.pk if default else None,
            )
        )
    projects = []
    # The switch stores its event's exact timestamp. Use the project/time index to
    # read its recorded name and direction together, without the email or reason.
    change = AuditEvent.objects.filter(
        project_id=OuterRef("pk"),
        occurred_at=OuterRef("regulated_changed_at"),
        actor_id=OuterRef("regulated_changed_by_id"),
        action="project.regulated_changed",
    ).values(details=JSONObject(name="actor_name", enabled="data__to"))
    for project in (
        Project.objects.only(
            "id", "name", "archived_at", "regulated", "regulated_changed_by", "regulated_changed_at"
        )
        .annotate(last_change=Subquery(change[:1]))
        .order_by("id")
    ):
        overrides = {}
        if rows := by_project.get(project.pk):
            overrides = {
                name: selected.pk
                for name, chain in lineages.items()
                if (selected := pins.nearest(chain, rows))
            }
        last = project.last_change or {}
        projects.append(
            QaProject(
                id=project.pk,
                name=project.name,
                archived=project.is_archived,
                regulated=project.regulated,
                regulated_changed_by=QaRecordedPerson(
                    id=project.regulated_changed_by_id, name=last.get("name") or "unknown"
                )
                if project.regulated_changed_by_id is not None
                else None,
                regulated_changed_at=project.regulated_changed_at,
                regulated_changed_to=last.get("enabled"),
                choice_overrides=overrides,
            )
        )

    return types, projects


def _report() -> QaConfigurationOut:
    generated = clock.now()
    lock = (registry.installed() or {}).get("lockfile_sha256")
    declared = sync.declared()
    by_project: dict[UUID | None, dict[str, Choice]] = defaultdict(dict)
    roles = lab_roles.labels()
    choices = []
    for choice in Choice.objects.filter(superseded_at__isnull=True).defer("reason").order_by("id"):
        by_project[choice.project_id][choice.entity_type] = choice
        choices.append(
            QaChoice(
                id=choice.pk,
                project_id=choice.project_id,
                source="project" if choice.project_id else "deployment",
                entity_type=choice.entity_type,
                flow_id=f"{choice.procedure_id}/{choice.flow}",
                starter=choice.starter or None,
                slots=choice.binding,
                role_labels={
                    slot: roles.get(role, "unknown") for slot, role in choice.binding.items()
                },
                chosen_at=choice.chosen_at,
            )
        )
    # Also cover procedures composed in Iki, brought by a bundle or from an older plugin.
    missing = {
        c.procedure_id for rows in by_project.values() for c in rows.values()
    } - declared.keys()
    for version in Procedure.objects.filter(pk__in=missing):
        declared[version.pk] = sync.from_definition(version.definition)

    types, projects = _projects(by_project)
    presets = _presets()
    # A choice can be inherited from a type without a review row of its own.
    referenced = (
        {r.entity_type for r in types}
        | {c.entity_type for c in choices}
        | {p.entity_type for p in presets}
    )
    installed = registry.types()
    detached = registry.detached()
    revision = settings.IKI_BUILD_REVISION
    return QaConfigurationOut(
        schema_version=1,
        generated_at=generated,
        release=__version__,
        build_revision=revision if re.fullmatch("[0-9a-f]{40}", revision) else "unknown",
        plugin_lock_digest=lock
        if isinstance(lock, str) and re.fullmatch("[a-f0-9]{64}", lock)
        else "unknown",
        sessions=QaSessions(
            source="deployment",
            idle_minutes=settings.SESSION_COOKIE_AGE // 60,
            absolute_hours=settings.IKI_SESSION_MAX_AGE_SECONDS // 3600,
            background_refresh_counts_as_activity=False,
            waiting_for_upload_counts_as_activity=True,
            fresh_idp_login_requested_after_idle=True,
            fresh_sign_in_observations=_fresh_sign_ins(),
        ),
        presets=presets,
        type_labels={
            name: installed[name].label if name in installed else "unknown"
            for name in sorted(referenced)
        },
        projects=projects,
        review_types=types,
        choices=choices,
        review_flows=[_flow(p, name) for _, p in sorted(declared.items()) for name in p.flows],
        signatures=_signatures(),
        retention=QaRetention(
            source="deployment",
            default_seconds=settings.IKI_FILES_ARTIFACT_RETENTION,
            minimum_seconds=settings.IKI_FILES_ARTIFACT_MIN_RETENTION,
            action_overrides_seconds={
                name: a.artifact_retention
                for name, a in catalog.actions().items()
                if a.artifact_retention is not None and a.plugin not in detached
            },
        ),
        recovery=_recovery(),
        scanning=QaScanning.model_validate(
            {
                "source": "deployment",
                "scanner": "clamd"
                if settings.IKI_FILES_SCANNER == "iki_server.files.scanner.clamd"
                else "custom",
                "max_bytes": settings.IKI_FILES_SCAN_MAX_BYTES,
                "oversize_policy": settings.IKI_FILES_SCAN_OVERSIZE_POLICY,
                "registration_policy": settings.IKI_FILES_REGISTRATION_POLICY,
            }
        ),
        notebook=QaNotebook(
            source="fixed",
            draft_window_seconds=int(notebook_corrections.DRAFT_WINDOW.total_seconds()),
        ),
    )


@router.get(
    "/qa-configuration", response=QaConfigurationOut, summary="Read the QA configuration report"
)
def qa_configuration(request: HttpRequest, response: HttpResponse) -> QaConfigurationOut:
    """For Org Admins and Auditors. Tokens need all projects and read scope, plus admin
    scope when relying on the Org Admin role. Keep this response as the JSON export."""
    user = common.caller(request)
    common.require_scope(user, "read")
    if permissions.roles_allow(user, Action.AUDIT_READ):
        common.require(user, Action.AUDIT_READ)
    else:
        common.require(user, Action.ORG_MANAGE)
    limits = permissions.token_limits(user)
    if limits is not None and limits.projects is not None:
        raise Problem(
            403, "This report needs access to all projects.", code="token_limited_to_projects"
        )
    response["Cache-Control"] = "private, no-store"
    with snapshot():
        return _report()
