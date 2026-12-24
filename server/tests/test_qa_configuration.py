"""The same read-only report for the Admin page and its qualification packet."""

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from api_client import Api, problem
from django.utils import timezone
from org_world import World, build_world
from test_declared_starters import PURITY, STARTER, applied
from test_oauth import bearer
from test_review_pins import BINDING, CORE, FINDING
from test_signatures import second_factor_provider
from test_states import REVIEWER
from test_token_reach import token_for

from iki_server import __version__
from iki_server.accounts.models import IdentityProvider
from iki_server.audit import log as audit
from iki_server.core import backup_health
from iki_server.core.models import BackupHealth
from iki_server.entities import registry
from iki_server.org.models import Project
from iki_server.org.services import set_project_regulated
from iki_server.reviews import choices, pins
from iki_server.reviews.models import Choice
from iki_server.runs import catalog

pytestmark = pytest.mark.django_db
PATH = "/qa-configuration"


def report(world: World, who: str = "auditor") -> dict[str, Any]:
    response = Api(world.browser(who)).get(PATH)
    assert response.status_code == 200, response.content
    assert {"private", "no-store"} <= set(response["Cache-Control"].split(", "))
    data: dict[str, Any] = response.json()
    return data


def test_only_organization_wide_tokens_with_the_roles_scopes_can_read_the_report() -> None:
    world = build_world()
    for role, scopes in (("auditor", ["read"]), ("org_admin", ["read", "admin"])):
        user = world.users[role]
        token = token_for(user, projects=None, scopes=scopes)
        assert bearer(token, "GET", PATH).status_code == 200
        limited = token_for(user, projects=[world.project], scopes=scopes)
        problem(bearer(limited, "GET", PATH), 403, "token_limited_to_projects")
        without_read = token_for(user, projects=None, scopes=["admin"])
        problem(bearer(without_read, "GET", PATH), 403, "insufficient_scope")
    without_admin = token_for(world.users["org_admin"], projects=None, scopes=["read"])
    problem(bearer(without_admin, "GET", PATH), 403, "insufficient_scope")


def test_the_report_explains_new_pins_and_keeps_project_regulation_separate() -> None:
    world = build_world()
    admin = world.users["admin"]
    provider = second_factor_provider()
    provider.signing_contexts = ["private-context"]
    provider.signing_assurance = "oidc_acr"
    provider.save()
    default = choices.choose(
        world.users["org_admin"],
        project=None,
        type_name=PURITY,
        procedure=CORE,
        flow="regulated_qc",
        binding=BINDING,
        reason="Private choice reason",
    )
    set_project_regulated(world.project, True, by=admin, reason="Private project reason")
    applied(world, "research", **{REVIEWER: ("admin",)})
    recorded = admin.name
    admin.name = "A different name"
    admin.save(update_fields=["name"])
    data = report(world)
    projects = {p["id"]: p for p in data["projects"]}
    here = projects[str(world.project.pk)]
    assert here["regulated"]
    assert here["regulated_changed_to"] is True
    assert here["regulated_changed_by"] == {"id": str(admin.pk), "name": recorded}
    assert datetime.fromisoformat(here["regulated_changed_at"]).tzinfo is not None
    archived = projects[str(world.archived.pk)]
    assert archived["archived"] and not archived["regulated"]
    assert archived["regulated_changed_by"] is None
    assert archived["regulated_changed_to"] is None
    assert not archived["choice_overrides"]
    types = {row["entity_type"]: row for row in data["review_types"]}
    for section in ("presets", "review_types", "choices"):
        for row in data[section]:
            name = row["entity_type"]
            assert data["type_labels"][name] == registry.types()[name].label
    assert types[PURITY]["default_choice_id"] == str(default.pk)
    assert types[FINDING]["pinned_at"] == "reference"
    assert types[FINDING]["follows_field"]
    local = pins.chosen(world.project, PURITY)
    assert local and here["choice_overrides"][PURITY] == str(local.pk)
    lookup = {row["id"]: row for row in data["choices"]}
    assert lookup[str(local.pk)]["source"] == "project"
    assert lookup[str(default.pk)]["source"] == "deployment"
    assert lookup[str(default.pk)]["slots"] == BINDING
    assert lookup[str(default.pk)]["role_labels"] == {
        "analyst": "Analyst",
        "reviewer": "Reviewer",
        "qa": "QA",
    }
    assert lookup[str(local.pk)]["starter"] == f"{STARTER}@1.0.0"
    preset = next(p for p in data["presets"] if p["starter"] == f"{STARTER}@1.0.0")
    assert lookup[str(local.pk)]["flow_id"] in preset["flow_ids"]
    flows = {row["id"]: row for row in data["review_flows"]}
    assert len(flows) == len(data["review_flows"])
    assert not flows[lookup[str(local.pk)]["flow_id"]]["requires_second_factor"]
    qc = flows[lookup[str(default.pk)]["flow_id"]]
    assert qc["requires_second_factor"]
    assert any(stage["signer"] and stage["signatures"] for stage in qc["stages"])
    assert data["signatures"]["assurance"] == "oidc_acr"
    assert data["signatures"]["requires_second_factor"]
    text = json.dumps(data)
    for private in (
        "private-context",
        "Private choice reason",
        "Private project reason",
        provider.issuer,
        admin.email,
    ):
        assert private not in text
    other = report(world, "org_admin")
    assert other.pop("generated_at") and data.pop("generated_at")
    assert other == data


def test_the_report_lists_effective_values_and_action_overrides_without_secrets(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world()
    settings.IKI_BUILD_REVISION = "a" * 40
    settings.SESSION_COOKIE_AGE = 37 * 60
    settings.IKI_SESSION_MAX_AGE_SECONDS = 12 * 3600
    settings.IKI_FILES_ARTIFACT_RETENTION = 600
    settings.IKI_FILES_ARTIFACT_MIN_RETENTION = 700
    settings.IKI_FILES_SCANNER = "internal.lab.scan"
    settings.IKI_FILES_SCAN_MAX_BYTES = 901
    settings.IKI_FILES_SCAN_OVERSIZE_POLICY = "allow"
    settings.IKI_FILES_REGISTRATION_POLICY = "copy"
    settings.IKI_RECOVERY_WINDOW_DAYS = 7
    the_action = next(iter(catalog.actions().values()))
    monkeypatch.setattr(
        catalog, "actions", lambda: {"calibrate": replace(the_action, artifact_retention=200)}
    )
    monkeypatch.setattr(
        registry, "installed", lambda: {"lockfile_sha256": "b" * 64, "key": "private-key"}
    )
    data = report(world)
    assert data["schema_version"] == 1 and data["release"] == __version__
    assert data["build_revision"] == "a" * 40
    assert data["plugin_lock_digest"] == "b" * 64
    assert datetime.fromisoformat(data["generated_at"]).tzinfo is not None
    assert data["sessions"] == {
        "source": "deployment",
        "idle_minutes": 37,
        "absolute_hours": 12,
        "background_refresh_counts_as_activity": False,
        "waiting_for_upload_counts_as_activity": True,
        "fresh_idp_login_requested_after_idle": True,
        "fresh_sign_in_observations": [],
    }
    assert data["retention"] == {
        "source": "deployment",
        "default_seconds": 600,
        "minimum_seconds": 700,
        "action_overrides_seconds": {"calibrate": 200},
    }
    assert data["notebook"] == {"source": "fixed", "draft_window_seconds": 86400}
    assert data["scanning"] == {
        "source": "deployment",
        "scanner": "custom",
        "max_bytes": 901,
        "oversize_policy": "allow",
        "registration_policy": "copy",
    }
    assert data["recovery"]["registration_window_days"] == 7
    assert "internal.lab" not in json.dumps(data)
    assert "private-key" not in json.dumps(data)


def test_only_a_current_measurement_can_supply_the_observed_recovery_window(
    settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = build_world()
    settings.IKI_BACKUP_HEALTH = {
        "provider": "aws",
        "recoveryWindowDays": 35,
        "recoveryCopy": {"bucket": "private-address"},
    }
    now = timezone.now()
    monkeypatch.setattr(backup_health, "_aws", Mock(return_value=(("enabled", now), 0, None)))
    monkeypatch.setattr(
        backup_health,
        "_aws_locked",
        Mock(return_value=backup_health.LockedReading(days=30, file_lag=4)),
    )
    first = report(world)["recovery"]
    assert first["expected_locked_days"] == 35
    assert first["observation"]["locked_days"] == "unknown"
    assert first["observation"]["observed_at"] is None
    row = backup_health.collect()
    current = report(world)
    assert "private-address" not in json.dumps(current)
    observed = current["recovery"]["observation"]
    assert observed["source"] == "aws"
    assert observed["locked_days"] == 30
    assert abs(datetime.fromisoformat(observed["observed_at"]) - row.observed_at) < timedelta(
        milliseconds=1
    )
    BackupHealth.objects.update(observed_at=now - timedelta(days=1))
    stale = report(world)["recovery"]["observation"]
    assert stale["freshness"] == "stale"
    assert stale["locked_days"] == "unknown"
    assert stale["point_in_time_recovery"] == "unknown"
    assert stale["source"] == "aws" and stale["observed_at"]


def test_freshness_is_the_last_requested_answer_for_each_provider() -> None:
    world = build_world()
    old = second_factor_provider()
    audit.record("identity_provider.enabled", target=old)
    old.is_enabled = False
    old.enabled_at = None
    old.save()
    IdentityProvider.objects.create(display_name="Private draft", issuer="https://draft.example")
    current = IdentityProvider.objects.create(
        display_name="University", protocol="saml", issuer="https://uni.example", is_enabled=True
    )
    actor = world.users["admin"]
    for result in ("confirmed", "not_confirmed"):
        event = audit.record(
            "user.signed_in",
            actor=actor,
            target=actor,
            data={"identity_provider_id": str(old.pk), "fresh_sign_in": result},
        )
    audit.record("user.signed_in", actor=actor, target=actor)
    sessions = report(world)["sessions"]
    new, previous = sessions["fresh_sign_in_observations"]
    assert new == {
        "provider_id": str(current.pk),
        "provider_name": "University",
        "protocol": "saml",
        "enabled": True,
        "source": "user.signed_in",
        "observed_at": None,
        "result": "unknown",
    }
    observed = datetime.fromisoformat(previous.pop("observed_at"))
    assert abs(observed - event.occurred_at) < timedelta(milliseconds=1)
    assert previous == {
        "provider_id": str(old.pk),
        "provider_name": old.display_name,
        "protocol": "oidc",
        "enabled": False,
        "source": "user.signed_in",
        "result": "not_confirmed",
    }
    assert actor.email not in json.dumps(sessions)


def test_queries_do_not_grow_per_project_or_flow(django_assert_max_num_queries: Any) -> None:
    world = build_world()
    Project.objects.bulk_create(
        [Project(team=world.team, name=f"Assay {i}", slug=f"assay-{i}") for i in range(80)]
    )
    client = Api(world.browser("org_admin"))
    with django_assert_max_num_queries(24):
        response = client.get(PATH)
    assert response.status_code == 200
    assert len(response.json()["projects"]) >= 82


def test_installer_schedule_omits_destinations_and_run_messages(
    settings: Any, tmp_path: Path
) -> None:
    from test_installer_backups import KEYS, NAS, record
    from test_installer_backups import report as backup

    settings.IKI_BACKUP_HEALTH = {"provider": "installer"}
    settings.IKI_RECOVERY_KEY_VERSIONS = KEYS
    now = timezone.now()
    record(tmp_path, backup(now, result="failed", message="private restore path"))
    data = report(build_world())
    schedule = data["recovery"]["installer_schedule"]
    assert schedule["every_minutes"] == 60 and schedule["restore_test_every_days"] == 7
    assert schedule["retention"] == {"hourly": 48, "daily": 35, "weekly": 26, "monthly": 24}
    assert schedule["source"] == "installer"
    assert abs(datetime.fromisoformat(schedule["observed_at"]) - now) < timedelta(milliseconds=1)
    assert NAS not in json.dumps(data)
    assert "private restore path" not in json.dumps(data)


def test_a_missing_recorded_name_never_exposes_an_address_or_a_later_name() -> None:
    world = build_world()
    admin = world.users["admin"]
    admin.name = ""
    admin.save(update_fields=["name"])
    set_project_regulated(world.project, True, by=admin, reason="Release testing")
    admin.name = "Name set after the change"
    admin.save(update_fields=["name"])
    data = report(world)
    here = next(p for p in data["projects"] if p["id"] == str(world.project.pk))
    assert here["regulated_changed_by"] == {"id": str(admin.pk), "name": "unknown"}
    assert admin.email not in json.dumps(data)


def test_the_direction_and_name_come_from_the_last_regulation_change() -> None:
    world = build_world()
    org = world.users["org_admin"]
    set_project_regulated(world.project, True, by=world.users["admin"], reason="Release")
    set_project_regulated(world.project, False, by=org, reason="Returned to research")
    here = next(p for p in report(world)["projects"] if p["id"] == str(world.project.pk))
    assert here["regulated_changed_to"] is False
    assert here["regulated_changed_by"] == {"id": str(org.pk), "name": org.name}


def test_an_inherited_choice_names_its_ancestor_even_without_a_review_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world()
    parent, child = "acme/protein.Lot", "acme/protein.GmpLot"
    # A plugin where only GMP lots now declare a review. The lab chose its
    # procedure for all lots, and the subtype still inherits that choice.
    kinds = registry.types().copy()
    kinds[child] = replace(kinds[child], review=kinds[PURITY].review)
    monkeypatch.setattr(registry, "types", lambda: kinds)
    choice = Choice.objects.create(
        project=world.project,
        entity_type=parent,
        procedure_id=CORE,
        flow="research",
        binding=BINDING,
        chosen_by=world.users["admin"],
    )
    data = report(world)
    assert parent not in {t["entity_type"] for t in data["review_types"]}
    project = next(p for p in data["projects"] if p["id"] == str(world.project.pk))
    assert project["choice_overrides"][child] == str(choice.pk)
    assert data["type_labels"][parent] == "Lot"
    assert data["type_labels"][child] == "GMP lot"
