"""The API's authorization matrix: every operation against every principal.

401 means "sign in first", 404 "you can't know this exists", 403 "you can
see it but not do this". A test fails if an operation in the OpenAPI
document isn't listed here, so no endpoint ships without its row.
"""

import contextlib
import typing
from collections.abc import Callable
from functools import cache
from typing import Any
from uuid import UUID, uuid4

import pytest
from api_client import Api
from django.urls import URLPattern, get_resolver
from ninja import NinjaAPI
from org_world import PRINCIPALS, World, build_world
from pydantic import BaseModel
from test_files import run_tasks

from iki_server.accounts import service_accounts
from iki_server.api.v1 import api
from iki_server.api.worker import api as worker_api

pytestmark = pytest.mark.django_db

UNAUTHENTICATED = {"anonymous": 401, "inactive": 401}
PROJECT_VISIBLE = ("org_admin", "viewer", "editor", "runner", "admin", "via_team", "mixed")

#: Builds the request: (path, body) or (path, body, headers).
Build = Callable[[World], tuple[Any, ...]]


def row(default: int, **overrides: int) -> dict[str, int]:
    return {**dict.fromkeys(PRINCIPALS, default), **UNAUTHENTICATED, **overrides}


def visible(default_for_visible: int, **overrides: int) -> dict[str, int]:
    """A project operation: 404 unless the caller can see the project."""
    return row(404, **{**dict.fromkeys(PROJECT_VISIBLE, default_for_visible), **overrides})


def fixed(path: str, body: Any = None) -> Build:
    return lambda w: (path, body)


def viewer(suffix: str = "", body: Any = None) -> Build:
    return lambda w: (f"/users/{w.users['viewer'].pk}{suffix}", body)


def robot(body: Any = None) -> Build:
    def build(w: World) -> tuple[str, Any]:
        account = service_accounts.create("Robot", "", by=w.users["org_admin"])
        return f"/service-accounts/{account.pk}", body

    return build


def team(suffix: str = "", body: Any = None) -> Build:
    return lambda w: (f"/teams/{w.team.pk}{suffix}", body)


def project(suffix: str = "", body: Any = None) -> Build:
    return lambda w: (f"/projects/{w.project.pk}{suffix}", body)


#: The fixture plugin's action, kept as a calculation for these cases (ADR 0310).
CALCULATION = "acme/protein.compute_properties"


def calculation_change(operation: str, body: Any = None) -> Build:
    def build(w: World) -> tuple[str, Any, dict[str, str]]:
        path = f"/projects/{w.project.pk}/calculations/{CALCULATION}/{operation}"
        return path, body, {"If-None-Match": "*"}

    return build


def viewers_notification(w: World) -> tuple[str, Any]:
    from iki_server.notifications.models import Notification

    note = Notification.objects.create(
        recipient=w.users["viewer"], kind="project.added", title="Added", project=w.project
    )
    return f"/notifications/{note.pk}", {"read": True}


def folder_change(operation: str) -> Build:
    def build(w: World) -> tuple[str, Any]:
        from iki_server.entities.models import Folder

        folder = Folder.objects.create(project=w.project, name="Results")
        base = f"/projects/{w.project.pk}"
        match operation:
            case "rename":
                return f"{base}/folders/{folder.pk}", {"name": "Methods"}
            case "delete":
                return f"{base}/folders/{folder.pk}", None
            case "move":
                return f"{base}/folder-moves", {
                    "folders": [{"id": str(folder.pk), "position": 1}],
                    "parent": None,
                }
            case "place":
                return f"{base}/folder-placements", {
                    "entities": [str(_entity(w).pk)],
                    "from_folder": None,
                    "to_folder": str(folder.pk),
                }
            case _:
                raise ValueError(operation)

    return build


def viewer_grant(w: World) -> tuple[str, Any]:
    membership = w.project.memberships.get(user=w.users["viewer"])
    return f"/projects/{w.project.pk}/members/{membership.pk}", None


def viewer_lab_roles(w: World) -> tuple[str, Any]:
    membership = w.project.memberships.get(user=w.users["viewer"])
    path = f"/projects/{w.project.pk}/members/{membership.pk}/lab-roles"
    return path, {"roles": ["acme/protein.qa"]}


def starter_choice(operation: str) -> Build:
    def build(w: World) -> tuple[str, Any]:
        # The fixture deployment has no such starter. Only an authorized project Admin
        # reaches the catalog lookup.
        return f"/starters/dose-response/{operation}", {
            "project": str(w.project.pk),
            "version": "2.0.0",
            "flow": "research",
            "role_assignments": {},
            **({"plan": "0" * 64} if operation == "apply" else {}),
        }

    return build


#: The fixture deployment's reviewed type, under core's result review.
PURITY = "acme/protein.PurityCheck"


def review_choice(operation: str, *, project: bool = False) -> Build:
    def build(w: World) -> tuple[str, Any]:
        path = f"/review-choices/{PURITY}" + ("/clear" if operation == "clear" else "")
        if project:
            path += f"?project={w.project.pk}"
        if operation == "GET":
            return path, None
        if operation == "clear":
            return path, {"reason": "SOP-QA-014 retired"}
        # The lab's own SOP, played by its own roles: the fixtures have no shared ones.
        body = {
            "procedure": "acme/protein.two_person@1",
            "flow": "two_person",
            "binding": {"analyst": "acme/protein.analyst", "checker": "acme/protein.qa"},
        }
        return path, {**body, "reason": "SOP-QC-007 covers purity checks"}

    return build


def review_composition(operation: str, *, project: bool = False) -> Build:
    """A type's review stages composed in the app (ADR 0370): the project's, or the
    deployment's default, starting from the lab's own two-person SOP."""

    def build(w: World) -> tuple[str, Any]:
        from iki_server.org.services import set_lab_roles
        from iki_server.reviews import choices

        binding = {"analyst": "acme/protein.analyst", "checker": "acme/protein.qa"}
        choices.choose(
            w.users["admin" if project else "org_admin"],
            project=w.project if project else None,
            type_name=PURITY,
            procedure="acme/protein.two_person@1",
            flow="two_person",
            binding=binding,
            reason="SOP-QC-007 covers purity checks",
        )
        for who, role in (("editor", "acme/protein.analyst"), ("viewer", "acme/protein.qa")):
            set_lab_roles(w.project.memberships.get(user=w.users[who]), {role}, by=w.users["admin"])
        path = f"/review-compositions/{PURITY}" + ("/check" if operation == "check" else "")
        if project:
            path += f"?project={w.project.pk}"
        if operation == "GET":
            return path, None
        draft = {
            "label": "Two-person (SOP-QC-007 rev B)",
            "steps": [
                {
                    "key": "submitted",
                    "label": "Submitted",
                    "stages": [
                        {"label": "Authorship", "role": binding["analyst"], "meaning": "authorship"}
                    ],
                },
                {
                    "key": "released",
                    "label": "Released",
                    "stages": [
                        {"label": "Approval", "role": binding["checker"], "meaning": "approval"}
                    ],
                    "apart_from": ["submitted"],
                },
            ],
        }
        if operation == "check":
            return path, {"draft": draft}
        return path, {
            "draft": draft,
            "reason": "SOP-QC-007 revision B renames the flow",
            "based_on": "acme/protein.two_person@1",
        }

    return build


def review_assignment(suffix: str = "", *, nominate: bool = False) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        from iki_server.entities import services
        from iki_server.org.services import set_lab_roles
        from iki_server.reviews import choices

        choices.choose(
            w.users["admin"],
            project=w.project,
            type_name=PURITY,
            procedure="iki/core.result_review@1",
            flow="research",
            binding={
                "analyst": "acme/protein.analyst",
                "reviewer": "acme/protein.reviewer",
                "qa": "acme/protein.qa",
            },
        )
        person = w.users["viewer"]
        set_lab_roles(
            w.project.memberships.get(user=person), {"acme/protein.reviewer"}, by=w.users["admin"]
        )
        record = services.create(w.users["editor"], PURITY, w.project, {"purity": 98.2}).entity
        path = f"/entities/{record.pk}/review-assignments{suffix}"
        if not nominate:
            return path, None
        return (
            path,
            {
                "assignee": str(person.pk),
                "due_at": "2027-01-15T18:00:00Z",
                "version": None,
            },
            {"If-Match": '"1"'},
        )

    return build


def _webhook(w: World, *, org: bool = False) -> Any:
    from iki_server.webhooks import services as webhooks

    hook, _ = webhooks.create(
        project=None if org else w.project,
        url="https://hooks.example.com/iki",
        description="",
        chosen=["team.created"] if org else ["project.updated"],
        by=w.users["org_admin" if org else "admin"],
    )
    return hook


def webhook(suffix: str = "", body: Any = None, *, org: bool = False) -> Build:
    return lambda w: (f"/webhooks/{_webhook(w, org=org).pk}{suffix}", body)


def delivery(suffix: str = "") -> Build:
    def build(w: World) -> tuple[str, Any]:
        hook = _webhook(w)
        sent = hook.deliveries.get()  # the ping
        return f"/webhooks/{hook.pk}/deliveries/{sent.pk}{suffix}", None

    return build


def _entity(w: World) -> Any:
    from iki_server.entities import services as entities

    return entities.create(
        w.users["editor"], "acme/dna.DNASequence", w.project, {"bases": "ACGT"}
    ).entity


def plasmid_export(w: World) -> tuple[Any, ...]:
    """A type that exports a file (ADR 0171): DNASequence's fixture exports none."""
    from iki_server.entities import services as entities

    found = entities.create(w.users["editor"], "acme/dna.Plasmid", w.project, {"bases": "ACGT"})
    return f"/entities/{found.entity.pk}/export?format=genbank", None


def record_export_request(w: World) -> tuple[Any, ...]:
    """Many records as one file (ADR 0229): a plasmid, as FASTA."""
    path, _ = plasmid_export(w)
    hrid = path.split("/")[2]
    return "/entity-exports", {"format": "fasta", "entities": [hrid]}


def record_export(suffix: str = "") -> Build:
    """The viewer's export of a plasmid, written: only they see it."""

    def build(w: World) -> tuple[Any, ...]:
        from iki_server.entities.models import EntityExport

        found = _entity(w)
        made = EntityExport.objects.create(
            requested_by=w.users["viewer"],
            via="web",
            format="fasta",
            selection=found.hrid,
            entities=[[str(found.pk), found.hrid, found.revision]],
            projects=[w.project.pk],
            read_in=[w.project.pk],
            references=[found.pk],
            name="Kinase Atlas DNA sequences (1).fasta",
            state="ready",
            sha256="0" * 64,
            size=1,
        )
        return f"/entity-exports/{made.pk}{suffix}", None

    return build


def project_board(w: World) -> tuple[Any, ...]:
    return "/components/acme/protein.board/entities", {"project": str(w.project.pk)}


def sample_state(w: World) -> tuple[Any, ...]:
    """A sample's status set (ADR 0125), which needs a lab role nobody has."""
    from iki_server.entities import services as entities

    found = entities.create(w.users["editor"], "acme/protein.Sample", w.project, {"label": "S"})
    return (
        f"/entities/{found.entity.pk}/states/status",
        {"state": "in_testing", "reason": ""},
        {"If-Match": '"1"'},
    )


def _freezer(w: World, *, held: bool = False) -> Any:
    """A freezer of the project; held, by a QA member, while its alarm is looked into."""
    import uuid

    from iki_server.accounts.models import User
    from iki_server.entities import holding
    from iki_server.entities import services as entities
    from iki_server.entities.models import Entity
    from iki_server.org import permissions
    from iki_server.org.models import LabRoleGrant, ProjectMembership, ProjectRole

    found = entities.create(
        w.users["editor"], "acme/protein.Freezer", w.project, {"name": "-80 °C freezer F-07"}
    ).entity
    found = Entity.objects.get(pk=found.pk)
    if held:
        qa = User.objects.create_user(f"qa-{uuid.uuid4().hex[:8]}@example.com", "Quinn QA")
        member = ProjectMembership.objects.create(
            project=w.project, user=qa, role=ProjectRole.EDITOR
        )
        LabRoleGrant.objects.create(membership=member, role="acme/protein.qa")
        permissions.forget(qa)
        holding.hold(qa, found, "Alarmed at -62 °C overnight", expected_revision=found.revision)
        found.refresh_from_db()
    return found


def freezer_hold(w: World) -> tuple[Any, ...]:
    """A freezer put on hold (ADR 0321), which needs the QA role nobody here has."""
    found = _freezer(w)
    return (
        f"/entities/{found.pk}/hold",
        {"reason": "Alarmed at -62 °C overnight"},
        {"If-Match": f'"{found.revision}"'},
    )


def freezer_lift(w: World) -> tuple[Any, ...]:
    """A held freezer's hold lifted, which needs the QA role nobody here has."""
    found = _freezer(w, held=True)
    return (
        f"/entities/{found.pk}/hold/lift",
        {"reason": "Compressor replaced; holding -80 °C for 48 h"},
        {"If-Match": f'"{found.revision}"'},
    )


def batch_hold(w: World) -> tuple[Any, ...]:
    """A batch's hold reviewed (ADR 0127), which needs the QA role nobody has."""
    from iki_server.entities import services as entities
    from iki_server.entities.models import RuleHold

    found = entities.create(
        w.users["editor"],
        "acme/protein.Batch",
        w.project,
        {"name": "L", "purity": 50.0},
        hold_reason="Measured twice.",
    )
    hold = RuleHold.objects.get(entity_id=found.entity.pk)
    return (
        f"/entities/{found.entity.pk}/holds/{hold.pk}/review",
        {"reason": "Fine.", "review_version": "0" * 64},
        {"If-Match": f'"{hold.revision}"'},
    )


def sample_amount(suffix: str, body: Any = None) -> Build:
    """A sample with an amount (ADR 0139); a transfer's body names another."""

    def build(w: World) -> tuple[Any, ...]:
        import uuid

        from iki_server.entities import services as entities

        def made() -> Any:
            label = f"S-{uuid.uuid4().hex[:8]}"
            amount = {"value": "100", "unit": "uL"}
            return entities.create(
                w.users["editor"], "acme/protein.Sample", w.project, {"label": label}, amount=amount
            ).entity

        found = made()
        given = dict(body or {})
        if given.get("to") == "another":
            given["to"] = str(made().pk)
        if "values" in given:
            given["values"] = {"label": f"A-{uuid.uuid4().hex[:8]}"}
        if suffix == "/amount/adjust":
            from iki_server.amounts.models import Amount

            revision = Amount.objects.get(pk=found.pk).revision
            return f"/entities/{found.pk}{suffix}", given, {"If-Match": f'"{revision}"'}
        return f"/entities/{found.pk}{suffix}", given or None

    return build


def plugin_candidate(w: World) -> tuple[str, Any]:
    from iki_server.entities import registry
    from iki_spec import API_VERSION
    from iki_spec.model import plugin_to_dict

    plugin = registry.plugins()["acme/dna"]
    return f"/plugins/{plugin.name}/preflight", {
        "apiVersion": API_VERSION,
        "plugin": plugin_to_dict(plugin),
    }


def sample_take(w: World) -> tuple[Any, ...]:
    """Taking a received sample as its analyst (ADR 0122), which needs the role nobody has."""
    from iki_server.entities import services as entities

    found = entities.create(
        w.users["editor"], "acme/protein.Sample", w.project, {"label": "S-take"}
    )
    return f"/entities/{found.entity.pk}/take", {"field": "analyst"}, {"If-Match": '"1"'}


def sample_watch(label: str, body: Any = None) -> Build:
    """A sample, which tells its watchers when it's in review (ADR 0129)."""

    def build(w: World) -> tuple[Any, ...]:
        from iki_server.entities import services as entities

        found = entities.create(
            w.users["editor"], "acme/protein.Sample", w.project, {"label": label}
        )
        return f"/entities/{found.entity.pk}/watch", body

    return build


def samples_assign(w: World) -> tuple[Any, ...]:
    """Emptying a sample's analyst: each record anyone can't change is skipped, with why."""
    from iki_server.entities import services as entities

    found = entities.create(
        w.users["editor"], "acme/protein.Sample", w.project, {"label": "S-assign"}
    )
    assert found.revision is not None
    pk = str(found.entity.pk)
    body = {
        "entities": [pk],
        "expected_revisions": {pk: found.revision.number},
        "field": "analyst",
        "person": None,
    }
    return "/entities/assign", body


def _service(w: World) -> Any:
    """A core facility beside the project, taking its assay requests (ADR 0132)."""
    from iki_server.entities import requests
    from iki_server.org.models import Project

    core = Project.objects.create(team=w.team, name="Protein Core")
    requests.set_intake(
        core,
        types=["acme/protein.AssayRequest"],
        from_registry=True,
        sources=[],
        by=w.users["org_admin"],
    )
    return core


def _assay_request(w: World) -> Any:
    from iki_server.entities import services as entities

    return entities.create(
        w.users["editor"], "acme/protein.AssayRequest", w.project, {"title": "Purity"}
    ).entity


def request_submit(w: World) -> tuple[Any, ...]:
    """Sending a request to a service that takes it: the asking project's Editors send it."""
    core = _service(w)
    found = _assay_request(w)
    return f"/entities/{found.pk}/submit", {"service": str(core.pk)}, {"If-Match": '"1"'}


def request_sides(w: World) -> tuple[Any, ...]:
    from iki_server.entities import requests

    core = _service(w)
    found = _assay_request(w)
    requests.submit(w.users["editor"], found, core, expected_revision=1)
    return f"/entities/{found.pk}/request", None


def request_sent_to(w: World) -> tuple[Any, ...]:
    from iki_server.entities import requests

    requests.submit(w.users["editor"], _assay_request(w), _service(w), expected_revision=1)
    return f"/projects/{w.project.pk}/sent-to", None


def request_sent_from(w: World) -> tuple[Any, ...]:
    """The projects that sent requests to the world's project, as a service."""
    from iki_server.accounts.models import User
    from iki_server.entities import requests
    from iki_server.entities import services as entities
    from iki_server.org.models import Project, ProjectMembership, ProjectRole

    asking = Project.objects.create(team=w.team, name="Discovery")
    # One per world: the IDOR fuzzing builds a foreign one beside it.
    chemist = User.objects.create_user(f"chemist-{w.project.pk}@example.com", "Chemist")
    ProjectMembership.objects.create(project=asking, user=chemist, role=ProjectRole.EDITOR)
    requests.set_intake(
        w.project,
        types=["acme/protein.AssayRequest"],
        from_registry=True,
        sources=[],
        by=w.users["org_admin"],
    )
    found: Any = entities.create(chemist, "acme/protein.AssayRequest", asking, {"title": "Purity"})
    requests.submit(chemist, found.entity, w.project, expected_revision=1)
    return f"/projects/{w.project.pk}/sent-from", None


def served_lines(suffix: str) -> Build:
    """A request sent to the world's project as a service, with a sample's line on it (ADR
    0335): both sides read its lines, and the service's Editors set where it is."""

    def build(w: World) -> tuple[Any, ...]:
        from iki_server.accounts.models import User
        from iki_server.entities import services as entities
        from iki_server.entities.models import Request, RequestLine

        request_sent_from(w)
        chemist = User.objects.get(email=f"chemist-{w.project.pk}@example.com")
        sent = Request.objects.select_related("entity").get(service=w.project)
        asking = sent.entity.owner_project
        assert asking is not None
        made: Any = entities.create(chemist, "acme/protein.Sample", asking, {"label": "S-1"})
        line = RequestLine.objects.create(
            request=sent, number=1, sample=made.entity, item=made.entity, by_receipt=False
        )
        if not suffix:
            return f"/entities/{sent.entity_id}/request/lines", None
        body = {"lines": [{"id": str(line.pk), "revision": 1}], "state": "received"}
        return f"/entities/{sent.entity_id}/request/lines{suffix}", body

    return build


INTAKE = {"types": ["acme/protein.AssayRequest"], "from_registry": True, "projects": []}


def _signature(w: World) -> Any:
    """The editor's signature setting a lot In review (ADR 0126)."""
    from test_signatures import lot, ready, signed
    from test_states import ANALYST, roles

    ready(w)
    roles(w, editor=(ANALYST,))
    made = lot(w)
    return signed(w, "editor", made["id"], "in_review").signature


def signature(suffix: str = "", body: Any = None) -> Build:
    return lambda w: (f"/signatures/{_signature(w).pk}{suffix}", body)


def signed_lot(suffix: str = "") -> Build:
    return lambda w: (f"/entities/{_signature(w).entity_id}{suffix}", None)


def lot_signing(w: World) -> tuple[Any, ...]:
    """Signing for a lot's first state, which needs the Analyst role nobody has."""
    from test_signatures import lot, ready

    ready(w)
    made = lot(w)
    return (
        f"/entities/{made['id']}/signatures",
        {"field": "status", "state": "in_review", "acknowledge": True, "return_to": "/"},
        {"If-Match": '"1"'},
    )


def editors_signing(w: World) -> tuple[Any, ...]:
    from datetime import timedelta

    from django.utils import timezone
    from test_signatures import lot, provider

    from iki_server.signatures.models import Signing

    made = lot(w)
    found = Signing.objects.create(
        user=w.users["editor"],
        session="0" * 64,
        entity_id=made["id"],
        revision=1,
        field="status",
        state="in_review",
        index=0,
        return_to="/",
        provider=provider(),
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    return f"/signings/{found.pk}", None


def dashboard(w: World) -> tuple[Any, ...]:
    from iki_server.entities import services as entities

    spec = {
        "version": 1,
        "panels": [{"id": "hi", "component": "iki.text", "props": {"text": "Hi"}}],
    }
    made = entities.create(
        w.users["editor"], "iki/core.App", w.project, {"name": "Hi", "spec": spec}
    )
    return f"/projects/{w.project.pk}/dashboard", {"app": str(made.entity.pk)}


def app_draft(w: World) -> tuple[Any, ...]:
    from iki_server.entities import app_drafts

    spec = {
        "version": 1,
        "panels": [{"id": "hi", "component": "iki.text", "props": {"text": "Hi"}}],
    }
    made = app_drafts.create(w.users["editor"], w.project, "Hi", spec)
    return f"/apps/drafts/{made.pk}", None


def entity(suffix: str = "", body: Any = None, *, if_match: bool = False) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        found = _entity(w)
        headers = {"If-Match": f'"{found.revision}"'} if if_match else None
        return f"/entities/{found.pk}{suffix}", body, headers

    return build


def notebook(
    suffix: str,
    body: Any = None,
    *,
    checkpoint: bool = False,
    initial: list[dict[str, Any]] | None = None,
) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        from iki_server.entities import notebooks, services
        from iki_server.entities.models import Entity
        from iki_server.reviews import choices

        choices.choose(
            w.users["admin"],
            project=w.project,
            type_name=notebooks.ENTRY,
            procedure="iki/core.notebook_review@3",
            flow="author_signed",
            binding={
                "author": "iki/core.notebook_author",
                "reviewer": "iki/core.notebook_reviewer",
                "qa": "iki/core.notebook_qa",
            },
        )
        author = w.users["editor"]
        made = Entity.objects.get(
            pk=services.create(
                author,
                notebooks.ENTRY,
                w.project,
                {
                    "title": "Notebook",
                    "body": initial
                    if initial is not None
                    else [
                        {"kind": "section", "date": "2026-11-30", "heading": "Method"},
                    ],
                },
            ).entity.pk
        )
        payload = body
        query = ""
        if suffix.endswith("/start-from"):
            payload = {"project": str(w.project.pk), "title": "Copy", "section_date": "2026-12-01"}
        elif suffix.endswith("/copy-preview"):
            query = f"?project={w.project.pk}&section_date=2026-12-01"
        elif checkpoint:
            notebooks.autosave(author, made, [], revision=made.revision, edit=1, reason="")
            payload = {"edit": 2}
        return f"/notebook-entries/{made.pk}{suffix}{query}", payload, {"If-Match": '"1"'}

    return build


def notebook_mentions(w: World) -> tuple[Any, ...]:
    return f"/notebook-references/{_entity(w).pk}/mentioned-in", None


def notebook_file(operation: str) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        from test_notebook_entries import fixture_file

        from iki_server.entities.models import NotebookEdit

        attached = fixture_file(w, "text/plain", "a")
        body = [{"kind": "file", "file": str(attached.pk), "caption": "Readings"}]
        url, _, headers = notebook("", initial=body)(w)
        if operation == "attach":
            payload = {"edit": 1, "file": str(attached.pk), "caption": "Second view"}
            return url + "/file-blocks", payload, headers
        saved = NotebookEdit.objects.get(entity_id=url.rsplit("/", 1)[-1], sequence=1)
        return f"{url}/file-blocks/{saved.body[0]['block_id']}/{operation}", None

    return build


def capture_request(operation: str) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        from iki_server.entities import notebook_capture, notebooks
        from iki_server.entities.models import Entity

        type_name = "acme/protein.Sample"
        table = {
            "type": type_name,
            "columns": [{"field": "label"}],
            "rows": [{"id": str(uuid4()), "cells": ["Captured sample"]}],
        }
        root, _, headers = notebook("", initial=[{"kind": "table", "table": table}])(w)
        prefix = root + "/result-tables"
        if operation == "columns":
            return f"{prefix}/columns?type={type_name}", None
        if operation == "check":
            return f"{prefix}/check", {"table": table}
        entity = Entity.objects.get(pk=root.rsplit("/", 1)[-1])
        edit, doc, _ = notebooks.draft(entity)
        block_id = doc[0]["block_id"]
        key = uuid4()
        path = f"{prefix}/{block_id}"
        if operation == "status":
            return path, None
        if operation == "submit":
            return path + "/submit", {"edit": edit}, {**headers, "Idempotency-Key": str(key)}
        saved = notebook_capture.submit(
            w.users["editor"],
            entity,
            UUID(block_id),
            revision=entity.revision,
            edit=edit,
            reason="",
        )
        entity_id = saved["rows"][0]["entity"]["id"]
        return f"/entities/{entity_id}/notebook-source", None

    return build


def _protocol_approval(w: World) -> None:
    from iki_server.entities import protocols
    from iki_server.reviews import choices

    choices.choose(
        w.users["admin"],
        project=w.project,
        type_name=protocols.VERSION,
        procedure="iki/core.notebook_protocol_review@1",
        flow="approval",
        binding={"author": "iki/core.notebook_author", "approver": "iki/core.protocol_approver"},
    )


def new_notebook_protocol(w: World) -> tuple[Any, ...]:
    _protocol_approval(w)
    first = {"version": "1", "effective_from": "2026-12-01", "body": []}
    return "/notebook-protocols", {
        "project": str(w.project.pk),
        "title": "Method",
        "first_version": first,
    }


def notebook_protocol(
    suffix: str = "", body: dict[str, Any] | None = None, *, version: bool = False
) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        from iki_server.entities import protocols
        from iki_server.org.models import LabRoleGrant

        _protocol_approval(w)
        method, made = protocols.create(
            w.users["editor"],
            w.project,
            {"title": "Method"},
            {"version": "1", "effective_from": "2026-12-01"},
        )
        if not version:
            return f"/notebook-protocols/{method.entity.pk}{suffix}", body, {"If-Match": '"1"'}
        if suffix == "/publication":
            LabRoleGrant.objects.create(
                membership=w.project.memberships.get(user=w.users["admin"]),
                role="iki/core.protocol_publisher",
            )
        body_for_request = body
        if suffix == "/start-from":
            body_for_request = {
                "project": str(w.project.pk),
                "title": "Run",
                "section_date": "2026-12-01",
            }
        return (
            f"/notebook-protocol-versions/{made.entity.pk}{suffix}",
            body_for_request,
            {"If-Match": '"1"'},
        )

    return build


def _template_manager(w: World) -> None:
    from iki_server.org.models import LabRoleGrant

    LabRoleGrant.objects.create(
        membership=w.project.memberships.get(user=w.users["editor"]),
        role="iki/core.template_manager",
    )


def new_notebook_template(w: World) -> tuple[str, Any]:
    from test_notebook_templates import choose_template
    from test_signatures import ready

    ready(w)
    choose_template(w)
    _template_manager(w)
    return "/notebook-templates", {"project": str(w.project.pk), "title": "Outline"}


def notebook_template(suffix: str = "", body: Any = None) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        from test_notebook_entries import choose
        from test_notebook_templates import choose_template, publish_template
        from test_signatures import ready

        from iki_server.entities import notebook_templates, services

        ready(w)
        choose_template(w)
        _template_manager(w)
        made = services.create(
            w.users["editor"], notebook_templates.TYPE, w.project, {"title": "Outline"}
        )
        given = body
        if suffix == "/start-from":
            choose(w, "author_signed")
            given = {
                "project": str(w.project.pk),
                "title": "From outline",
                "section_date": "2026-12-01",
            }
        number = (
            publish_template(w, str(made.entity.pk))
            if suffix in ("/start-from", "/editions")
            else 1
        )
        return f"/notebook-templates/{made.entity.pk}{suffix}", given, {"If-Match": f'"{number}"'}

    return build


def dynamic_collection(w: World) -> tuple[Any, ...]:
    from iki_server.entities import services as entities
    from iki_server.entities.models import Entity

    made = entities.create(
        w.users["editor"], "iki/core.Collection", w.project, {"name": "Kin", "search": {"q": "kin"}}
    )
    found = Entity.objects.get(pk=made.entity.pk)
    return f"/collections/{found.pk}/freeze", {}, {"If-Match": f'"{found.revision}"'}


def linked_into_archived(w: World) -> tuple[str, Any]:
    """An entity of the project, also in the archived project (whose Editors can't change it)."""
    from iki_server.entities.models import ProjectLink

    found = _entity(w)
    ProjectLink.objects.create(entity_id=found.pk, project=w.archived)
    return f"/entities/{found.pk}/projects/{w.archived.pk}", None


def export_request(w: World) -> tuple[str, Any]:
    hrid = _entity(w).hrid
    return f"/projects/{w.project.pk}/bundles", {"entities": [hrid], "reason": "For production"}


def bundle_export(suffix: str = "") -> Build:
    def build(w: World) -> tuple[str, Any]:
        from iki_server.bundles import exports
        from iki_server.bundles.models import BundleExport

        made = exports.start(
            w.users["admin"], w.project, reason="For production", entities=[_entity(w).hrid]
        )
        BundleExport.objects.filter(pk=made.pk).update(
            state="ready", sha256="0" * 64, size=1, references=made.picked, scanned_blobs=[]
        )
        return f"/bundles/{made.pk}{suffix}", None

    return build


def inspection_request(kind: str) -> Build:
    def build(w: World) -> tuple[str, Any]:
        return f"/projects/{w.project.pk}/inspection-exports", {
            "kind": kind,
            "entities": [{"entity": str(_entity(w).pk)}],
            "reason": "Inspector request",
        }

    return build


def inspection_export(suffix: str = "") -> Build:
    def build(w: World) -> tuple[str, Any]:
        from iki_server.bundles import inspection
        from iki_server.bundles.models import BundleExport

        made = inspection.start(
            w.users["viewer"],
            w.project,
            kind="copy",
            entities=[inspection.Pick(str(_entity(w).pk))],
            linked=False,
            reason="Inspector request",
        )
        BundleExport.objects.filter(pk=made.pk).update(
            state="ready",
            sha256="0" * 64,
            size=1,
            references=made.picked,
            scanned_blobs=[],
            inspection_files=[],
        )
        return f"/inspection-exports/{made.pk}{suffix}", None

    return build


def bundle_import(suffix: str = "", body: Any = None) -> Build:
    """An import someone started: nobody in the world is both an Org Admin and the
    project's Admin, as importing needs, so nobody sees it."""

    def build(w: World) -> tuple[str, Any]:
        from iki_server.bundles import imports
        from iki_server.org import permissions
        from iki_server.org.models import OrgRole, OrgRoleAssignment

        admin = w.users["admin"]
        role = OrgRoleAssignment.objects.create(user=admin, role=OrgRole.ORG_ADMIN)
        permissions.forget(admin)
        made = imports.start(admin, w.project, name="b.tar.gz", size=10, sha256="0" * 64)
        role.delete()
        permissions.forget(admin)
        return f"/imports/{made.pk}{suffix}", body

    return build


IMPORT_BODY = {"name": "b.tar.gz", "size": 10, "sha256": "0" * 64}


def outgoing_move(suffix: str = "", body: Any = None) -> Build:
    """A move of this deployment's work, its bundles still being written (ADR 0380)."""

    def build(w: World) -> tuple[str, Any]:
        from iki_server.bundles.models import OutgoingMove

        made = OutgoingMove.objects.create(
            started_by=w.users["org_admin"],
            reason="Moving to the institute's Iki",
            read_only_reason="Moving to the institute's Iki",
        )
        return f"/moves/{made.pk}{suffix}", body

    return build


def incoming_move(suffix: str = "", body: Any = None) -> Build:
    """Another deployment's move imported here, with no project of it left to apply."""

    def build(w: World) -> tuple[str, Any]:
        import uuid

        from iki_server.bundles.models import Move

        made = Move.objects.create(
            id=uuid.uuid4(),
            source={
                "deployment": "personal",
                "deployment_id": str(uuid.uuid4()),
                "label": "Alex Rivera's personal Iki (localhost:8460)",
                "url": "http://localhost:8460",
                "started_by": {"name": "Alex Rivera", "email": "alex@example.org"},
                "reason": "Joining the Ramirez lab",
                "created_at": "2026-12-11T09:00:00+00:00",
            },
            source_deployment=str(uuid.uuid4()),
            trusted_as="alex",
            manifest=b"{}",
            signature=b"",
            team=w.project.team,
            requested_by=w.users["org_admin"],
        )
        return f"/move-imports/{made.pk}{suffix}", body

    return build


MOVE_REASON = {"reason": "The institute's Iki slipped a week"}


def move_into_team(w: World) -> tuple[str, Any]:
    """A move's projects are made in a team the Org Admin is a member of: its manifest is
    then what's checked."""
    from iki_server.org.models import TeamMembership

    TeamMembership.objects.get_or_create(team=w.project.team, user=w.users["org_admin"])
    return "/move-imports", {"manifest": "{}", "signature": "", "team": str(w.project.team_id)}


def _protein(w: World) -> Any:
    from iki_server.entities import services as entities

    return entities.create(
        w.users["editor"], "acme/protein.Protein", w.project, {"sequence": "MKV"}
    ).entity


def _run(w: World) -> Any:
    from iki_server.runs import catalog
    from iki_server.runs import services as runs

    action = catalog.action("acme/protein.compute_properties")
    assert action is not None
    return runs.launch(w.users["editor"], action, w.project, {"protein": [_protein(w).pk]}, {})


def launch_run(w: World) -> tuple[str, Any]:
    body = {"project": str(w.project.pk), "inputs": {"protein": str(_protein(w).pk)}}
    return "/actions/acme/protein.compute_properties/runs", body


def check_run(w: World) -> tuple[str, Any]:
    path, body = launch_run(w)
    return f"{path}/check", body


def launch_batch(w: World) -> tuple[str, Any]:
    body = {"project": str(w.project.pk), "each": "protein", "entities": [str(_protein(w).pk)]}
    return "/actions/acme/protein.compute_properties/runs/batch", body


def start_workflow(w: World) -> tuple[str, Any]:
    kit = str(_protein(w).pk)
    body = {"project": str(w.project.pk), "inputs": {"query": kit, "target": kit}}
    return "/workflows/acme/protein.weigh_and_align/runs", body


def workflow_run(suffix: str = "", body: Any = None) -> Build:
    def build(w: World) -> tuple[str, Any]:
        from iki_server.runs import workflows

        found = workflows.workflow("acme/protein.weigh_and_align")
        assert found is not None
        kit = _protein(w).pk
        made = workflows.start(
            w.users["editor"], found, w.project, {"query": [kit], "target": [kit]}, {}
        )
        return f"/workflow-runs/{made.pk}{suffix}", body

    return build


def cancelled_workflow_run() -> Build:
    """The editor's run of weigh_and_align, cancelled: so it may be re-run."""

    def build(w: World) -> tuple[str, Any]:
        from iki_server.runs import workflows
        from iki_server.runs.models import WorkflowRun

        path, _ = workflow_run()(w)
        made = WorkflowRun.objects.get(pk=path.rsplit("/", 1)[-1])
        workflows.cancel(w.users["editor"], made)
        return f"{path}/rerun", {}

    return build


def gated_step(verb: str, body: Any) -> Build:
    """The editor's run of review_then_weigh, its weighing waiting for a Runner's approval."""

    def build(w: World) -> tuple[str, Any]:
        from iki_server.runs import workflows
        from iki_server.runs.models import ActionRun, RunStatus

        found = workflows.workflow("acme/protein.review_then_weigh")
        assert found is not None
        kit = _protein(w).pk
        made = workflows.start(
            w.users["editor"], found, w.project, {"query": [kit], "target": [kit]}, {}
        )
        ActionRun.objects.filter(workflow=made).update(status=RunStatus.SUCCEEDED)
        workflows.advance(made.pk)
        return f"/workflow-runs/{made.pk}/steps/weigh/{verb}", body

    return build


def run(suffix: str = "", body: Any = None) -> Build:
    return lambda w: (f"/runs/{_run(w).pk}{suffix}", body)


def batch(suffix: str = "", body: Any = None) -> Build:
    def build(w: World) -> tuple[str, Any]:
        from iki_server.runs import catalog
        from iki_server.runs import services as runs

        action = catalog.action("acme/protein.compute_properties")
        assert action is not None
        (made,) = runs.launch_each(
            w.users["editor"], action, w.project, "protein", [_protein(w).pk], {}, {}
        )
        return f"/batches/{made.batch_id}{suffix}", body

    return build


RUN_BUDGETS = "/run-preauthorisations"
RUN_BUDGET = RUN_BUDGETS + "/{credential}"


def _grant_key(w: World, owner: str, *, existing: bool) -> str:
    """A live grant, optionally with a VM budget set while the owner had launch rights."""
    from iki_server.oauth import services as oauth
    from iki_server.oauth.models import Client
    from iki_server.runs.models import RunPreauthorisation

    person = w.users[owner]
    grant = oauth.grant(
        person,
        Client.objects.get(client_id="iki-cli"),
        oauth.Grant(["read", "write", "run"], True, []),
    )
    key = f"grant-{grant.grant}"
    if existing:
        RunPreauthorisation.objects.get_or_create(
            credential=key,
            defaults={"authorised_by": person, "amount": 10, "currency": "USD", "kinds": ["vm"]},
        )
    return key


def grant_budgets(w: World) -> tuple[str, None]:
    for owner in ("runner", "editor"):
        _grant_key(w, owner, existing=True)
    return RUN_BUDGETS, None


def grant_budget(
    operation: typing.Literal["set", "change", "revoke"], owner: str = "runner"
) -> Build:
    def build(w: World) -> tuple[str, Any]:
        key = _grant_key(w, owner, existing=operation != "set")
        body = None if operation == "revoke" else {"amount": "20", "kinds": ["vm"]}
        return f"{RUN_BUDGETS}/{key}", body

    return build


def approval(suffix: str = "", body: Any = None) -> Build:
    """A request the runner's agent made: theirs alone to decide."""

    def build(w: World) -> tuple[str, Any]:
        from datetime import timedelta

        from django.utils import timezone

        from iki_server.runs.models import RunApproval

        found = RunApproval.objects.create(
            project=w.project,
            requested_by=w.users["runner"],
            client="Notebook",
            expires_at=timezone.now() + timedelta(days=7),
        )
        return f"/run-approvals/{found.pk}{suffix}", body

    return build


def _registration(w: World) -> Any:
    from iki_server.runs import workers

    token, _ = workers.create_registration(label="Pods", tier="backend", by=None, auto_approve=True)
    return token


def _self_hosted(w: World) -> Any:
    from iki_server.runs import workers

    # Not the Compute admin's own: whoever made a machine's token doesn't approve it.
    token, _ = workers.create_registration(
        label="Lab 3",
        tier="self_hosted",
        by=None,
        scope=workers.make_scope([w.team.pk], []),
        auto_approve=True,
    )
    return workers.register(
        token, name="hplc-pc-1", version="0.1.0", capacity={"cpu": 2}, plugins=[]
    )


def _pending_worker(w: World) -> Any:
    from iki_server.runs.models import WorkerAdmission

    worker = _self_hosted(w)
    worker.admission = WorkerAdmission.PENDING
    worker.save(update_fields=["admission"])
    return worker


def _approve_waiting(w: World) -> tuple[str, dict[str, Any]]:
    """The pending machine its token's batch approval names, as the page sends it."""
    worker = _pending_worker(w)
    path = f"/compute/registration-tokens/{worker.registration_id}/approve-workers"
    return path, {**REASON, "workers": [str(worker.pk)]}


def _federation_fields(w: World) -> dict[str, str]:
    return {
        "registration_id": str(_registration(w).pk),
        "issuer": "https://issuer.example.test",
        "keys_url": "https://issuer.example.test/jwks",
        "audience": "iki",
        "subject": "instrument-room",
    }


def _federation(w: World) -> Any:
    from iki_server.runs.models import WorkerFederation

    return WorkerFederation.objects.create(**_federation_fields(w))


def _budget(w: World) -> Any:
    from iki_server.runs.models import Budget

    return Budget.objects.create(
        project=w.project, amount=100, currency="USD", created_by=w.users["compute_admin"]
    )


def _setup(w: World, state: str = "awaiting_approval") -> Any:
    """A setup build someone other than the Compute admin asked for."""
    from iki_server.runs.models import SetupBuild

    return SetupBuild.objects.create(
        hrid="SETUP-000099",
        environment="acme/prediction.alphafold-gpu",
        plugin_version="1.0.0",
        image="ghcr.io/acme/alphafold@sha256:" + "a" * 64,
        place="iki-runs",
        template="gpu-a100",
        version=1,
        spec={"script": "setup/download_dbs.sh", "volumes": {}, "network": []},
        state=state,
        requested_by=w.users["org_admin"],
        timeout=3600,
    )


def _quota(w: World) -> Any:
    from iki_server.runs.models import RunQuota

    return RunQuota.objects.create(
        project=w.project, max_running=4, created_by=w.users["compute_admin"]
    )


def _worker(w: World) -> Any:
    from iki_server.runs import workers

    return workers.register(
        _registration(w),
        name="pod-1",
        version="0.1.0",
        capacity={"cpu": 2, "memory": 2**31},
        plugins=[],
    )


# --- Storage (ADR 0180) -------------------------------------------------------------------------


def _box(w: World, *, project: Any = None, rows: int = 2) -> Any:
    from iki_server.entities import services as entities

    return entities.create(
        w.users["editor"],
        "acme/protein.Box",
        project or w.project,
        {"name": "Box", "rows": rows, "columns": 2},
    ).entity


def _tube(w: World, *, project: Any = None, into: Any = None, out: bool = False) -> Any:
    import uuid

    from iki_server.entities import services as entities
    from iki_server.entities.models import Entity
    from iki_server.storage import services as storage

    found = entities.create(
        w.users["editor"],
        "acme/protein.Tube",
        project or w.project,
        {"barcode": f"T-{uuid.uuid4().hex[:8]}"},
        amount={"value": "10", "unit": "uL"},
    ).entity
    found = Entity.objects.get(pk=found.pk)
    if into is not None:
        storage.move(w.users["editor"], [storage.Wanted(found, into, None)], reason="Put away")
    if out:
        storage.check_out(w.users["editor"], [found], to=w.users["editor"], reason="Thawing")
    return found


def stored(suffix: str = "", body: Any = None) -> Build:
    """A tube in a box of the project."""

    def build(w: World) -> tuple[Any, ...]:
        box = _box(w)
        tube = _tube(w, into=box)
        return suffix.format(tube=tube.pk, box=box.pk), body

    return build


def storage_moves(w: World) -> tuple[Any, ...]:
    box, tube = _box(w), _tube(w)
    items = [{"entity": str(tube.pk), "to": str(box.pk), "position": "A1"}]
    return "/storage/moves", {"moves": items, "reason": "Put away"}


def storage_scan_preview(w: World) -> tuple[Any, ...]:
    container = _box(w)
    return "/storage/scan/resolve", {"scope": "box", "container": str(container.pk), "code": "T-1"}


def storage_check_out(w: World) -> tuple[Any, ...]:
    tube = _tube(w, into=_box(w))
    return "/storage/check-out", {"entities": [str(tube.pk)], "reason": "Thawing"}


def storage_check_in(w: World) -> tuple[Any, ...]:
    tube = _tube(w, into=_box(w), out=True)
    return "/storage/check-in", {"check_ins": [{"entity": str(tube.pk)}], "reason": "Done"}


def storage_hand_over(w: World) -> tuple[Any, ...]:
    tube = _tube(w, into=_box(w), out=True)
    body = {"entity": str(tube.pk), "to": str(w.users["admin"].pk), "reason": "Bench 4"}
    return "/storage/hand-over", body


def storage_labels(w: World) -> tuple[Any, ...]:
    return "/storage/labels", {"entities": [str(_tube(w).pk)], "size": "cryo", "format": "zpl"}


def stock_lots(w: World) -> tuple[str, None]:
    from iki_server.entities import services as entities

    editor = w.users["editor"]
    item = entities.create(editor, "acme/protein.Lot", w.project, {"label": "uL"}).entity
    entities.create(
        editor,
        "acme/protein.Sample",
        w.project,
        {"label": "Lot 1", "lot": str(item.pk)},
        amount={"value": "10", "unit": "uL"},
    )
    return f"/projects/{w.project.pk}/stock/items/{item.pk}/lots", None


@pytest.fixture
def stock_lot_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """Map the installed fixture types' unit and lot fields for the lot-detail request."""
    from types import SimpleNamespace

    from iki_server.amounts import stock
    from iki_spec.model import StockLots

    cfg = SimpleNamespace(
        unit="label", lots=StockLots("acme/protein.Sample", "lot", "label", "due_on")
    )
    monkeypatch.setattr(stock, "catalogues", lambda: {"acme/protein.Lot": cfg})


def _received(w: World) -> Any:
    """An assay request sending a tube to a core, whose analyst has started receiving it."""
    from iki_server.accounts.models import User
    from iki_server.entities import requests
    from iki_server.entities import services as entities
    from iki_server.entities.models import Entity
    from iki_server.org.models import LabRoleGrant, ProjectMembership, ProjectRole
    from iki_server.storage import receipts

    core = _service(w)
    tube = _tube(w)
    found = entities.create(
        w.users["editor"],
        "acme/protein.AssayRequest",
        w.project,
        {"title": "Purity", "tubes": [str(tube.pk)]},
    ).entity
    found = Entity.objects.get(pk=found.pk)
    requests.submit(w.users["editor"], found, core, expected_revision=1)
    tech = User.objects.create_user(f"tech-{w.project.pk}@example.com", "Tech")
    grant = ProjectMembership.objects.create(project=core, user=tech, role=ProjectRole.EDITOR)
    LabRoleGrant.objects.create(membership=grant, role="acme/protein.analyst")
    return found, receipts.start(tech, found)


def receipt(suffix: str = "", body: Any = None) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        found, started = _received(w)
        line = started.lines.get()
        path = suffix.format(request=found.pk, receipt=started.pk, line=line.pk)
        # Each change names the revision it replaces (ADR 0289): the line's, or the receipt's.
        if body is not None and "reason" in body and "/lines/" in path:
            return path, body, {"If-Match": f'"{line.line_revision}"'}
        if suffix.endswith("/put-away/placeable"):
            box = {"box": str(_box(w).pk)}
            return path, box, {"If-Match": f'"{started.plan_revision}"'}
        if body is not None and (
            suffix == "/receipts/{receipt}"
            or suffix.endswith(("/complete", "/cancel", "/put-away/preview"))
        ):
            return path, body, {"If-Match": f'"{started.plan_revision}"'}
        return path, body

    return build


def reconciliation(suffix: str = "", body: Any = None) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        from iki_server.storage import reconciliations

        box = _box(w)
        tube = _tube(w, into=box)
        started = reconciliations.start(w.users["editor"], box)
        line = started.lines.get(entity=tube)
        path = suffix.format(reconciliation=started.pk, line=line.pk)
        if suffix.endswith(("/complete", "/cancel")):
            return path, body, {"If-Match": f'"{started.plan_revision}"'}
        if suffix.endswith("/lines/{line}"):
            return path, body, {"If-Match": f'"{line.line_revision}"'}
        return path, body

    return build


#: Entities are read by anyone with a role in one of their projects. Org Admins see that
#: projects exist, but read their data only with a role, like everyone else.
ENTITY_READERS = ("viewer", "editor", "runner", "admin", "via_team", "mixed")
ENTITY_EDITORS = ("editor", "runner", "admin", "via_team", "mixed")


def saved(suffix: str = "", body: Any = None) -> Build:
    """A search the editor saved and shared with the project."""

    def build(w: World) -> tuple[str, Any]:
        from iki_server.searches import services

        found = services.create(
            w.users["editor"], w.project, name="Shared", query={"q": "kin"}, shared=True
        )
        return f"/saved-searches/{found.pk}{suffix}", body

    return build


def readers(status: int, **overrides: int) -> dict[str, int]:
    return row(404, **{**dict.fromkeys(ENTITY_READERS, status), **overrides})


def editors(status: int) -> dict[str, int]:
    return readers(403, **dict.fromkeys(ENTITY_EDITORS, status))


def registry(suffix: str = "", body: Any = None) -> Build:
    def build(w: World) -> tuple[Any, ...]:
        from iki_server.org.models import Registry

        return f"/registries/{Registry.default().pk}{suffix}", body

    return build


def entry(suffix: str = "", body: Any = None, *, if_match: bool = False) -> Build:
    """A registry entry (ADR 0115): the editor's DNA sequence's, which no one is a registrar
    of. Its ID alone grants nothing: only those who read a record of it see it."""

    def build(w: World) -> tuple[Any, ...]:
        from iki_server.entities.models import Entity

        record = _entity(w)
        found = Entity.objects.get(pk=record.entry_id)
        headers = {"If-Match": f'"{found.revision}"'} if if_match else None
        given = body(w, found) if callable(body) else body
        return f"/entries/{found.pk}{suffix}", given, headers

    return build


#: A lab list of the fixture plugin (ADR 0270), and one of its starting options.
LAB_LIST = "acme/protein.PurificationMethod"


def lab_list(suffix: str = "", body: Any = None, *, at: str = "project") -> Build:
    """A lab list's path, for the project's members (``at="project"``) or its registry's
    curators (``at="registry"``)."""

    def build(w: World) -> tuple[Any, ...]:
        from iki_server.org.models import Registry

        scope = (
            f"project={w.project.pk}" if at == "project" else f"registry={Registry.default().pk}"
        )
        # A change to the option names its revision, as read (ADR 0289).
        changes = ("/sec", "/sec/archive", "/sec/restore", "/sec/supersede")
        headers = {"If-Match": '"1"'} if body is not None and suffix.endswith(changes) else None
        given = body(w) if callable(body) else body
        return f"/lists/{LAB_LIST}{suffix}?{scope}", given, headers

    return build


def registry_role(w: World) -> tuple[Any, ...]:
    """The viewer's curation of the lab list, a registry role (ADR 0292)."""
    from iki_server.org.models import Registry, RegistryRole

    grant = RegistryRole.objects.create(
        registry=Registry.default(),
        user=w.users["viewer"],
        role=RegistryRole.Role.LIST_CURATOR,
        list_type=LAB_LIST,
    )
    return f"/registries/{Registry.default().pk}/roles/{grant.pk}", None


def grant_registrar(w: World) -> tuple[Any, ...]:
    path, _ = registry("/roles")(w)
    return path, {"role": "registrar", "user": str(w.users["viewer"].pk)}


def readers_of_entries(status: int, **overrides: int) -> dict[str, int]:
    """Who reads the entry: those who read a record of it; the rest get 404."""
    return readers(status, **overrides)


def _workbook(w: World) -> Any:
    """A file the editor added to the project, to import."""
    from iki_server.files import services as files
    from iki_server.files.services import EMPTY_SHA256

    upload = files.start(
        w.users["editor"],
        w.project,
        name="manifest.csv",
        media_type="text/csv",
        size=0,
        sha256=EMPTY_SHA256,
    )
    run_tasks()
    upload.refresh_from_db()
    return upload.file


def workbook_import(w: World) -> tuple[str, Any]:
    return f"/projects/{w.project.pk}/spreadsheet-imports", {
        "file": str(_workbook(w).pk),
        "type": "acme/protein.Sample",
    }


def spreadsheet_import(suffix: str = "", body: Any = None, *, if_match: bool = False) -> Build:
    """The editor's import of a manifest, its columns mapped: only they see it until it's
    committed. A change to it says the revision it was read at."""

    def build(w: World) -> tuple[Any, ...]:
        from iki_server.spreadsheets.models import SpreadsheetImport

        made = SpreadsheetImport.objects.create(
            project=w.project,
            type="acme/protein.Sample",
            file=_workbook(w),
            requested_by=w.users["editor"],
            state="mapping",
            kind="csv",
            sheets=[
                {
                    "name": "manifest",
                    "rows": 2,
                    "columns": 1,
                    "hidden": False,
                    "sample": [["Label"], ["S-1"]],
                    "cells": [["Label"], ["S-1"]],
                }
            ],
            sheet="manifest",
            columns=[{"index": 0, "field": "label"}],
        )
        headers = {"If-Match": f'"{made.revision}"'} if if_match else None
        return f"/spreadsheet-imports/{made.pk}{suffix}", body, headers

    return build


def sheet_edit(w: World) -> tuple[str, Any]:
    """A record's name changed in its project's sheet, from the revision read."""
    record = _entity(w)
    return f"/projects/{w.project.pk}/sheet-edits", {
        "type": "acme/dna.DNASequence",
        "reason": "Named after its insert",
        "rows": [
            {"key": "a", "entity": str(record.pk), "revision": 1, "values": {"name": "pUC19-ins"}}
        ],
    }


def _saved_mapping(w: World) -> Any:
    from iki_server.spreadsheets.models import SavedMapping

    return SavedMapping.objects.create(
        project=w.project,
        type="acme/protein.Sample",
        name="Plate reader",
        columns=[{"header": "Label", "field": "label"}],
        headers=["Label"],
        created_by=w.users["editor"],
        updated_by=w.users["editor"],
    )


def spreadsheet_mapping(w: World) -> tuple[Any, ...]:
    saved = _saved_mapping(w)
    return f"/spreadsheet-mappings/{saved.pk}", None, {"If-Match": f'"{saved.revision}"'}


def replaced_mapping(w: World) -> tuple[Any, ...]:
    """The editor's saved mapping, replaced with the mapping of their import: only they
    can name the import."""
    saved = _saved_mapping(w)
    path, *_ = spreadsheet_import()(w)
    imported = path.rsplit("/", 1)[1]
    from iki_server.spreadsheets.models import SpreadsheetImport

    body = {
        "name": "Plate reader",
        "import": imported,
        "import_revision": SpreadsheetImport.objects.get(pk=imported).revision,
    }
    return f"/spreadsheet-mappings/{saved.pk}", body, {"If-Match": f'"{saved.revision}"'}


PDB = b"HEADER    TEST\nEND\n"


def _upload(w: World, *, sent: bool = False) -> Any:
    import hashlib

    import requests

    from iki_server.files import services as files

    upload = files.start(
        w.users["editor"],
        w.project,
        name="1abc.pdb",
        media_type="chemical/x-pdb",
        size=len(PDB),
        sha256=hashlib.sha256(PDB).hexdigest(),
    )
    if sent:
        (part,) = files.parts(upload)
        requests.put(part["url"], data=PDB, timeout=30).raise_for_status()
    return upload


def upload(suffix: str = "", body: Any = None, *, sent: bool = False) -> Build:
    return lambda w: (f"/uploads/{_upload(w, sent=sent).pk}{suffix}", body)


def _lab_object() -> str:
    """A CSV in a versioned lab bucket that files may be registered from (see the matrix)."""
    import uuid

    from iki_server.files import storage

    s3 = storage.client()
    with contextlib.suppress(s3.exceptions.BucketAlreadyOwnedByYou):
        s3.create_bucket(Bucket="lab-data")
    s3.put_bucket_versioning(Bucket="lab-data", VersioningConfiguration={"Status": "Enabled"})
    key = f"runs/{uuid.uuid4().hex}.csv"
    s3.put_object(Bucket="lab-data", Key=key, Body=b"well,od600\n")
    return f"s3://lab-data/{key}"


def registration() -> Build:
    def build(w: World) -> tuple[Any, ...]:
        from iki_server.files import services as files

        made = files.register(w.users["editor"], w.project, uri=_lab_object())
        return f"/registrations/{made.pk}", None

    return build


def file(suffix: str = "", body: Any = None, *, draft: bool = False) -> Build:
    """An empty file, ready to use after scanning."""

    def build(w: World) -> tuple[Any, ...]:
        from iki_server.files import services as files
        from iki_server.files.services import EMPTY_SHA256

        added = files.start(
            w.users["editor"],
            w.project,
            name="e.txt",
            media_type="text/plain",
            size=0,
            sha256=EMPTY_SHA256,
            draft=draft,
        )
        run_tasks()
        added.refresh_from_db()
        return f"/files/{added.file_id}{suffix}", body

    return build


COLLECTION_CONFIG = {"instrument": "Reader", "folder": "/instrument/output", "label": "reader"}


def collection_rule(suffix: str = "", body: Any = None) -> Build:
    def build(w: World) -> tuple[str, Any]:
        from iki_server.files import instrument_collection
        from iki_server.files.collection_config import CollectionRuleConfig

        rule = instrument_collection.configure(
            w.project, w.users["admin"], CollectionRuleConfig.model_validate(COLLECTION_CONFIG)
        )
        return f"/projects/{w.project.pk}/collection-rules/{rule.pk}{suffix}", body

    return build


def file_actions(w: World) -> tuple[Any, ...]:
    path, body = file("/actions")(w)
    return f"{path}?project={w.project.pk}", body


OUTSIDE_API = "acme/protein.fold"


def outside_api_approved(w: World) -> tuple[str, Any]:
    """FoldCloud approved for the project (ADR 0130), for revoking it."""
    from iki_server.entities import registry
    from iki_server.runs import outside

    api = registry.plugins()["acme/protein"].apis["fold"]
    outside.approve(w.users["org_admin"], w.project, api, note="")
    return f"/outside-apis/{OUTSIDE_API}/approvals/{w.project.pk}", None


ORG_ADMIN_ONLY = row(403, org_admin=200)
COMPUTE_ONLY = row(403, compute_admin=200)
#: Why a Compute admin decided about a worker, as each decision must say.
REASON = {"reason": "Fingerprint matches the machine's"}
TEAM_VISIBLE = row(404, org_admin=200, team_member=200)
TEAM_MANAGE = row(404, org_admin=200, team_member=403)
PROJECT_MEMBERS = visible(403, org_admin=200, admin=200)

#: (method, OpenAPI path, how to build the request, expected status per principal)
CASES: list[tuple[str, str, Build, dict[str, int]]] = [
    ("GET", "/me", fixed("/me"), row(200)),
    ("GET", "/qa-configuration", fixed("/qa-configuration"), row(403, org_admin=200, auditor=200)),
    ("GET", "/backup-health", fixed("/backup-health"), ORG_ADMIN_ONLY),
    ("GET", "/time-zones", fixed("/time-zones"), row(200)),
    ("GET", "/deployment/calendar", fixed("/deployment/calendar"), row(200)),
    (
        "PATCH",
        "/deployment/calendar",
        fixed("/deployment/calendar", {"time_zone": "UTC"}),
        ORG_ADMIN_ONLY,
    ),
    # This matrix uses browser sessions. The dedicated tests exercise the bearer roles.
    (
        "POST",
        "/deployment/preflight",
        fixed(
            "/deployment/preflight",
            {
                "source": {
                    "image_digest": "sha256:" + "a" * 64,
                    "version": "0.1.0",
                    "build_revision": "b" * 40,
                    "plugin_lockfile_sha256": "c" * 64,
                },
                "candidate_image_digest": "sha256:" + "d" * 64,
                "candidate_plugin_lockfile_sha256": "e" * 64,
            },
        ),
        row(401),
    ),
    ("GET", "/usage", fixed("/usage"), row(401)),
    ("GET", "/users", fixed("/users"), ORG_ADMIN_ONLY),
    ("GET", "/users", fixed("/users?email=editor@example.com"), row(200)),
    ("GET", "/users/{user_id}", viewer(), row(200)),
    ("PATCH", "/users/{user_id}", viewer(body={"active": False}), ORG_ADMIN_ONLY),
    ("DELETE", "/users/{user_id}/sessions", viewer("/sessions"), row(403, org_admin=204)),
    ("GET", "/users/{user_id}/org-roles", viewer("/org-roles"), ORG_ADMIN_ONLY),
    (
        "PUT",
        "/users/{user_id}/org-roles",
        viewer("/org-roles", {"roles": ["auditor"]}),
        ORG_ADMIN_ONLY,
    ),
    ("GET", "/service-accounts", fixed("/service-accounts"), ORG_ADMIN_ONLY),
    (
        "POST",
        "/service-accounts",
        fixed("/service-accounts", {"name": "LIMS sync"}),
        row(403, org_admin=201),
    ),
    ("GET", "/service-accounts/{account_id}", robot(), ORG_ADMIN_ONLY),
    (
        "PATCH",
        "/service-accounts/{account_id}",
        robot({"description": "Plates"}),
        ORG_ADMIN_ONLY,
    ),
    ("GET", "/teams", fixed("/teams"), row(200)),
    ("POST", "/teams", fixed("/teams", {"name": "Genomics"}), row(403, org_admin=201)),
    ("GET", "/teams/{team_id}", team(), TEAM_VISIBLE),
    ("PATCH", "/teams/{team_id}", team(body={"description": "Proteins"}), TEAM_MANAGE),
    ("GET", "/teams/{team_id}/members", team("/members"), TEAM_VISIBLE),
    (
        "PUT",
        "/teams/{team_id}/members/{user_id}",
        lambda w: (f"/teams/{w.team.pk}/members/{w.users['outsider'].pk}", None),
        TEAM_MANAGE,
    ),
    (
        "DELETE",
        "/teams/{team_id}/members/{user_id}",
        lambda w: (f"/teams/{w.team.pk}/members/{w.users['team_member'].pk}", None),
        row(404, org_admin=204, team_member=403),
    ),
    (
        "PUT",
        "/teams/{team_id}/members/{user_id}/role",
        lambda w: (
            f"/teams/{w.team.pk}/members/{w.users['team_member'].pk}/role",
            {"role": "admin"},
        ),
        TEAM_MANAGE,
    ),
    (
        "POST",
        "/teams/{team_id}/members/{user_id}/preview",
        lambda w: (
            f"/teams/{w.team.pk}/members/{w.users['outsider'].pk}/preview",
            {"operation": "add"},
        ),
        TEAM_MANAGE,
    ),
    ("GET", "/projects", fixed("/projects"), row(200)),
    (
        "POST",
        "/projects",
        lambda w: ("/projects", {"team": str(w.team.pk), "name": "New Work"}),
        # Org Admins can see the team but only its members create projects in it.
        row(404, team_member=201, org_admin=403),
    ),
    ("GET", "/projects/{project_id}", project(), visible(200)),
    (
        "PATCH",
        "/projects/{project_id}",
        project(body={"description": "Kinases"}),
        visible(403, admin=200),
    ),
    ("GET", "/project-roles", fixed("/project-roles"), row(200)),
    ("GET", "/projects/{project_id}/members", project("/members"), visible(200)),
    (
        "GET",
        "/projects/{project_id}/page",
        lambda w: (f"/projects/{w.project.pk}/page", None),
        visible(200),
    ),
    ("GET", "/projects/{project_id}/overview", project("/overview"), visible(200, org_admin=403)),
    (
        "GET",
        "/projects/{project_id}/entities-page",
        project("/entities-page"),
        visible(200, org_admin=403),
    ),
    ("GET", "/projects/{project_id}/costs", project("/costs"), visible(200)),
    (
        "GET",
        "/projects/{project_id}/grantable-teams",
        project("/grantable-teams"),
        visible(403, org_admin=200, admin=200),
    ),
    (
        "PUT",
        "/projects/{project_id}/members/users/{user_id}",
        lambda w: (
            f"/projects/{w.project.pk}/members/users/{w.users['outsider'].pk}",
            {"role": "viewer"},
        ),
        PROJECT_MEMBERS,
    ),
    (
        "PUT",
        "/projects/{project_id}/members/teams/{team_id}",
        lambda w: (f"/projects/{w.project.pk}/members/teams/{w.team.pk}", {"role": "viewer"}),
        PROJECT_MEMBERS,
    ),
    (
        "DELETE",
        "/projects/{project_id}/members/{membership_id}",
        viewer_grant,
        visible(403, org_admin=204, admin=204),
    ),
    # Lab roles (ADR 0116): given with a membership, as members are.
    ("GET", "/lab-roles", fixed("/lab-roles"), row(200)),
    (
        "PUT",
        "/projects/{project_id}/members/{membership_id}/lab-roles",
        viewer_lab_roles,
        PROJECT_MEMBERS,
    ),
    # Searching everything (ADR 0176): anyone signed in, finding only what they can read.
    ("GET", "/search", fixed("/search?q=kin"), row(200)),
    # Entities: read with a role in any of their projects, changed by the owner's Editors.
    ("POST", "/plugins/{name}/preflight", plugin_candidate, row(403)),
    ("GET", "/starters", fixed("/starters"), row(200)),
    (
        "GET",
        "/starters",
        lambda w: (f"/starters?project={w.project.pk}", None),
        visible(200, org_admin=403),
    ),
    (
        "POST",
        "/starters/{name}/preview",
        starter_choice("preview"),
        visible(403, admin=404),
    ),
    (
        "POST",
        "/starters/{name}/apply",
        starter_choice("apply"),
        visible(403, admin=404),
    ),
    # A plugin starter's deployment default (ADR 0302): an Org Admin's, with a reason.
    (
        "POST",
        "/starters/{name}/default",
        fixed(
            "/starters/acme/protein.purity_review/default",
            {"version": "1.0.0", "flow": "research", "reason": "SOP-QA-014 covers purity"},
        ),
        ORG_ADMIN_ONLY,
    ),
    (
        "POST",
        "/starters/{name}/default/clear",
        fixed("/starters/acme/protein.purity_review/default/clear", {"reason": "Retired"}),
        ORG_ADMIN_ONLY,
    ),
    # Review procedures (ADR 0302): read by anyone signed in, a project's choices by its
    # members; a deployment's default is an Org Admin's to choose, a project's its Admins'.
    ("GET", "/review-procedures", fixed("/review-procedures"), row(200)),
    ("GET", "/review-choices/{name}", fixed(f"/review-choices/{PURITY}"), row(200)),
    (
        "GET",
        "/review-choices/{name}",
        review_choice("GET", project=True),
        visible(200, org_admin=403),
    ),
    ("PUT", "/review-choices/{name}", review_choice("PUT"), ORG_ADMIN_ONLY),
    ("PUT", "/review-choices/{name}", review_choice("PUT", project=True), visible(403, admin=200)),
    ("POST", "/review-choices/{name}/clear", review_choice("clear"), ORG_ADMIN_ONLY),
    (
        "POST",
        "/review-choices/{name}/clear",
        review_choice("clear", project=True),
        visible(403, admin=200),
    ),
    # Composed review stages (ADR 0370): read like the choices; checked and saved by whoever
    # makes the choice: an Org Admin for the deployment's default, a project's Admins.
    ("GET", "/review-compositions/{name}", review_composition("GET"), row(200)),
    (
        "GET",
        "/review-compositions/{name}",
        review_composition("GET", project=True),
        visible(200, org_admin=403),
    ),
    ("POST", "/review-compositions/{name}/check", review_composition("check"), ORG_ADMIN_ONLY),
    (
        "POST",
        "/review-compositions/{name}/check",
        review_composition("check", project=True),
        visible(403, admin=200),
    ),
    ("PUT", "/review-compositions/{name}", review_composition("PUT"), ORG_ADMIN_ONLY),
    (
        "PUT",
        "/review-compositions/{name}",
        review_composition("PUT", project=True),
        visible(403, admin=200),
    ),
    ("GET", "/me/review-assignments", fixed("/me/review-assignments"), row(200)),
    ("GET", "/review-assignments", fixed("/review-assignments"), row(200)),
    (
        "GET",
        "/entities/{ref}/review-assignments",
        review_assignment(),
        readers(200),
    ),
    (
        "GET",
        "/entities/{ref}/review-assignments/{stage}/eligible",
        review_assignment("/signed_off/eligible"),
        readers(403, editor=200),
    ),
    (
        "PUT",
        "/entities/{ref}/review-assignments/{stage}",
        review_assignment("/signed_off", nominate=True),
        readers(403, editor=200),
    ),
    ("GET", "/entity-types", fixed("/entity-types"), row(200)),
    ("GET", "/notebook-working-units", fixed("/notebook-working-units"), row(200)),
    ("GET", "/entity-types/{name}", fixed("/entity-types/acme/dna.DNASequence"), row(200)),
    (
        "GET",
        "/entity-types/{name}/flow",
        fixed("/entity-types/acme/dna.DNASequence/flow"),
        row(200),
    ),
    ("GET", "/entities", fixed("/entities"), row(200)),
    ("POST", "/entities/search", lambda w: ("/entities/search", {"q": "kin"}), row(200)),
    ("GET", "/entities/search.csv", fixed("/entities/search.csv?q=kin"), row(200)),
    # Over what each caller reads: anyone signed in, and in a project, those who can see it.
    ("GET", "/entities/counts", fixed("/entities/counts"), row(200)),
    (
        "GET",
        "/entities/counts",
        lambda w: (f"/entities/counts?project={w.project.pk}", None),
        visible(200),
    ),
    (
        "GET",
        "/entities/lookup",
        fixed("/entities/lookup?type=acme/protein.Protein&field=lims_id&value=LIMS-1"),
        row(200),
    ),
    # Saved searches: a project's readers save their own; the owner changes one; Admins
    # can remove shared ones.
    (
        "GET",
        "/saved-searches",
        lambda w: (f"/saved-searches?project={w.project.pk}", None),
        readers(200, org_admin=403),
    ),
    (
        "POST",
        "/saved-searches",
        lambda w: (
            "/saved-searches",
            {"project": str(w.project.pk), "name": "Mine", "query": {"q": "kin"}},
        ),
        readers(201, org_admin=403),
    ),
    # Searches of every project you can read (ADR 0176): anyone's own.
    ("GET", "/saved-searches", fixed("/saved-searches"), row(200)),
    (
        "POST",
        "/saved-searches",
        fixed("/saved-searches", {"name": "Everywhere", "query": {"q": "kin"}}),
        row(201),
    ),
    ("GET", "/saved-searches/{saved_id}", saved(), readers(200)),
    (
        "PATCH",
        "/saved-searches/{saved_id}",
        saved(body={"name": "Renamed"}),
        readers(403, editor=200),
    ),
    ("DELETE", "/saved-searches/{saved_id}", saved(), readers(403, editor=204, admin=204)),
    (
        "POST",
        "/entities",
        lambda w: (
            "/entities",
            {
                "type": "acme/dna.DNASequence",
                "project": str(w.project.pk),
                "values": {"bases": "GC"},
            },
        ),
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 201)),
    ),
    ("GET", "/entities/{ref}", entity(), readers(200)),
    ("GET", "/entities/{ref}/page", entity("/page"), readers(200)),
    ("GET", "/entities/{ref}/overview", entity("/overview"), readers(200)),
    (
        "PATCH",
        "/entities/{ref}",
        entity(body={"values": {"name": "pUC19"}}, if_match=True),
        editors(200),
    ),
    # Only those with one of a state's lab roles set it: nobody here has one.
    ("POST", "/entities/{ref}/states/{field}", sample_state, readers(403)),
    # Holds (ADR 0321): set and lifted only by a lab role the type names, which nobody
    # here has.
    ("POST", "/entities/{ref}/hold", freezer_hold, readers(403)),
    ("POST", "/entities/{ref}/hold/lift", freezer_lift, readers(403)),
    # Amounts (ADR 0139): read by readers, changed by editors.
    ("GET", "/entities/{ref}/amount", sample_amount("/amount"), readers(200)),
    ("GET", "/entities/{ref}/amount/movements", sample_amount("/amount/movements"), readers(200)),
    (
        "POST",
        "/entities/{ref}/amount/draw",
        sample_amount("/amount/draw", {"amount": {"value": 1, "unit": "uL"}}),
        editors(200),
    ),
    (
        "POST",
        "/entities/{ref}/amount/transfer",
        sample_amount("/amount/transfer", {"to": "another", "amount": {"value": 1, "unit": "uL"}}),
        editors(200),
    ),
    (
        "POST",
        "/entities/{ref}/amount/adjust",
        sample_amount(
            "/amount/adjust", {"amount": {"value": 5, "unit": "uL"}, "reason": "Recounted"}
        ),
        editors(200),
    ),
    (
        "POST",
        "/entities/{ref}/aliquots",
        sample_amount(
            "/aliquots", {"count": 1, "each": {"value": 1, "unit": "uL"}, "values": {"label": "A"}}
        ),
        editors(201),
    ),
    # Storage (ADR 0180): read by whoever reads the record; a container's contents changed
    # by its project's Editors.
    ("GET", "/storage/places", fixed("/storage/places"), row(200)),
    ("GET", "/storage/containers/{ref}", stored("/storage/containers/{box}"), readers(200)),
    ("GET", "/entities/{ref}/location", stored("/entities/{tube}/location"), readers(200)),
    (
        "GET",
        "/entities/{ref}/location/events",
        stored("/entities/{tube}/location/events"),
        readers(200),
    ),
    ("POST", "/storage/moves", storage_moves, readers(422, **dict.fromkeys(ENTITY_EDITORS, 200))),
    (
        "POST",
        "/storage/check-out",
        storage_check_out,
        readers(422, **dict.fromkeys(ENTITY_EDITORS, 200)),
    ),
    (
        "POST",
        "/storage/check-in",
        storage_check_in,
        readers(422, **dict.fromkeys(ENTITY_EDITORS, 200)),
    ),
    (
        "POST",
        "/storage/hand-over",
        storage_hand_over,
        readers(422, **dict.fromkeys(ENTITY_EDITORS, 200)),
    ),
    ("GET", "/storage/scan", fixed("/storage/scan?code=T-1"), row(200)),
    ("POST", "/storage/scan/resolve", storage_scan_preview, readers(200)),
    ("GET", "/storage/checked-out", fixed("/storage/checked-out"), row(200)),
    ("GET", "/storage/awaiting-put-away", fixed("/storage/awaiting-put-away"), row(200)),
    ("GET", "/storage/labels", fixed("/storage/labels"), row(200)),
    ("POST", "/storage/labels", storage_labels, readers(200)),
    # A request's receipts: read by its readers; received by the core's analysts alone,
    # whom this world has none of.
    ("GET", "/entities/{ref}/receipts", receipt("/entities/{request}/receipts"), readers(200)),
    ("POST", "/entities/{ref}/receipts", receipt("/entities/{request}/receipts"), readers(403)),
    ("GET", "/receipts/{receipt_id}", receipt("/receipts/{receipt}"), readers(200)),
    (
        "GET",
        "/receipts/{receipt_id}/observations",
        receipt("/receipts/{receipt}/observations"),
        readers(200),
    ),
    (
        "PATCH",
        "/receipts/{receipt_id}",
        receipt("/receipts/{receipt}", {"handed_over_by": "Courier"}),
        readers(403),
    ),
    (
        "POST",
        "/receipts/{receipt_id}/scan",
        receipt("/receipts/{receipt}/scan", {"code": "T-1"}),
        readers(403),
    ),
    (
        "PATCH",
        "/receipts/{receipt_id}/lines/{line_id}",
        receipt("/receipts/{receipt}/lines/{line}", {"outcome": "matched"}),
        readers(403),
    ),
    (
        "DELETE",
        "/receipts/{receipt_id}/lines/{line_id}",
        receipt("/receipts/{receipt}/lines/{line}", {"reason": "Duplicate observation"}),
        readers(403),
    ),
    (
        "POST",
        "/receipts/{receipt_id}/lines/{line_id}/restore",
        receipt("/receipts/{receipt}/lines/{line}/restore", {"reason": "Confirmed extra"}),
        readers(403),
    ),
    (
        "POST",
        "/receipts/{receipt_id}/put-away/preview",
        receipt("/receipts/{receipt}/put-away/preview", {}),
        readers(403),
    ),
    (
        "POST",
        "/receipts/{receipt_id}/put-away/placeable",
        receipt("/receipts/{receipt}/put-away/placeable"),
        readers(403),
    ),
    (
        "POST",
        "/receipts/{receipt_id}/complete",
        receipt("/receipts/{receipt}/complete", {"missing_rest": True}),
        readers(403),
    ),
    (
        "POST",
        "/receipts/{receipt_id}/cancel",
        receipt("/receipts/{receipt}/cancel", {"reason": "Wrong shipment"}),
        readers(403),
    ),
    # A container's reconciliations: read by its readers, made by its project's Editors.
    (
        "GET",
        "/storage/containers/{ref}/reconciliations",
        stored("/storage/containers/{box}/reconciliations"),
        readers(200),
    ),
    (
        "POST",
        "/storage/containers/{ref}/reconciliations",
        stored("/storage/containers/{box}/reconciliations"),
        editors(201),
    ),
    (
        "GET",
        "/reconciliations/{reconciliation_id}",
        reconciliation("/reconciliations/{reconciliation}"),
        readers(200),
    ),
    (
        "GET",
        "/reconciliations/{reconciliation_id}/observations",
        reconciliation("/reconciliations/{reconciliation}/observations"),
        readers(200),
    ),
    (
        "POST",
        "/reconciliations/{reconciliation_id}/scans",
        reconciliation(
            "/reconciliations/{reconciliation}/scans", {"scans": [{"position": "A2", "code": None}]}
        ),
        editors(200),
    ),
    (
        "PATCH",
        "/reconciliations/{reconciliation_id}/lines/{line_id}",
        reconciliation("/reconciliations/{reconciliation}/lines/{line}", {"resolution": None}),
        editors(200),
    ),
    (
        "POST",
        "/reconciliations/{reconciliation_id}/complete",
        reconciliation("/reconciliations/{reconciliation}/complete", {"missing_rest": True}),
        editors(200),
    ),
    (
        "POST",
        "/reconciliations/{reconciliation_id}/cancel",
        reconciliation("/reconciliations/{reconciliation}/cancel", {"reason": "Wrong box"}),
        editors(200),
    ),
    # People in records (ADR 0122). Taking open work needs its lab role too: nobody has it.
    ("POST", "/entities/{ref}/take", sample_take, readers(403)),
    # A hold is reviewed by its rule's lab roles (ADR 0127): nobody here has one.
    ("POST", "/entities/{ref}/holds/{hold_id}/review", batch_hold, readers(403)),
    # Reassigning many skips what you can't change, rather than refusing them all; what you
    # can't read is 404.
    ("POST", "/entities/assign", samples_assign, readers(200)),
    # Requests between projects (ADR 0132): what a service takes is its Admins' to choose
    # and its members' to read; a request is sent by its project's Editors.
    ("GET", "/projects/{project_id}/intake", project("/intake"), visible(200, org_admin=403)),
    ("PUT", "/projects/{project_id}/intake", project("/intake", INTAKE), visible(403, admin=200)),
    ("GET", "/projects/{project_id}/services", project("/services"), visible(200, org_admin=403)),
    ("GET", "/projects/{project_id}/sent-to", request_sent_to, visible(200, org_admin=403)),
    ("GET", "/projects/{project_id}/sent-from", request_sent_from, visible(200, org_admin=403)),
    ("POST", "/entities/{ref}/submit", request_submit, editors(200)),
    ("GET", "/entities/{ref}/request", request_sides, readers(200)),
    ("GET", "/entities/{ref}/request/lines", served_lines(""), readers(200)),
    ("POST", "/entities/{ref}/request/lines/state", served_lines("/state"), editors(200)),
    ("GET", "/entities/{ref}/request-lines", entity("/request-lines"), readers(200)),
    # Whom its records can name is its data: an Org Admin sees the project, not its people.
    ("GET", "/projects/{project_id}/people", project("/people"), readers(200, org_admin=403)),
    # Each person's work is their own: there's always some, if only none.
    ("GET", "/me/work-items", fixed("/me/work-items"), row(200)),
    ("GET", "/me/open-work-items", fixed("/me/open-work-items"), row(200)),
    # Electronic signatures (ADR 0126): read by the record's readers; given only by those
    # with the lab role, and withdrawn only by their signer, before they're carried.
    ("POST", "/entities/{ref}/signatures", lot_signing, readers(403)),
    ("GET", "/entities/{ref}/signatures", signed_lot("/signatures"), readers(200)),
    ("GET", "/signatures/{signature_id}", signature(), readers(200)),
    ("GET", "/signatures/{signature_id}/verification", signature("/verification"), readers(200)),
    (
        "POST",
        "/signatures/{signature_id}/withdrawal",
        signature("/withdrawal", {"reason": ""}),
        readers(403, editor=409),
    ),
    ("GET", "/signings/{signing_id}", editors_signing, row(404, editor=200)),
    ("GET", "/me/signing", fixed("/me/signing"), row(200)),
    ("GET", "/signing-keys", fixed("/signing-keys"), row(200)),
    ("GET", "/signatures/certification", fixed("/signatures/certification"), row(200)),
    (
        "POST",
        "/signatures/certification",
        fixed("/signatures/certification", {"submitted_on": "2026-11-01", "reference": "QA-1"}),
        ORG_ADMIN_ONLY,
    ),
    (
        "POST",
        "/users/{user_id}/signing/unlock",
        viewer("/signing/unlock", {"reason": "Checked with them"}),
        row(403, org_admin=409),
    ),
    ("GET", "/entities/{ref}/revisions", entity("/revisions"), readers(200)),
    ("GET", "/entities/{ref}/revisions/{number}", entity("/revisions/1"), readers(200)),
    ("GET", "/entities/{ref}/provenance", entity("/provenance"), readers(200)),
    # A project's latest changes: its records' history, so its members' alone (ADR 0176).
    ("GET", "/projects/{project_id}/changes", project("/changes"), visible(200, org_admin=403)),
    # Its audit trail (ADR 0176): who it can be narrowed to, and all of it as CSV.
    ("GET", "/entities/{ref}/contributors", entity("/contributors"), readers(200)),
    ("GET", "/entities/{ref}/revisions.csv", entity("/revisions.csv"), readers(200)),
    # What happened to it before it was imported (ADR 0378): read as its own trail is.
    ("GET", "/entities/{ref}/imported-history", entity("/imported-history"), readers(200)),
    ("GET", "/entities/{ref}/export", plasmid_export, readers(200)),
    ("POST", "/entity-exports", record_export_request, readers(201)),
    ("GET", "/entity-exports", fixed("/entity-exports"), row(200)),
    ("GET", "/entity-exports/{export_id}", record_export(), row(404, viewer=200)),
    ("GET", "/entity-exports/{export_id}/content", record_export("/content"), row(404, viewer=302)),
    (
        "GET",
        "/entity-exports/{export_id}/content-url",
        record_export("/content-url"),
        row(404, viewer=200),
    ),
    ("GET", "/entities/{ref}/origins", entity("/origins"), readers(200)),
    ("GET", "/entities/{ref}/makings", entity("/makings"), readers(200)),
    ("GET", "/entities/{ref}/bundles", entity("/bundles"), readers(200)),
    # Across the graph (ADR 0123): as far as each reads.
    ("GET", "/entities/{ref}/upstream", entity("/upstream"), readers(200)),
    ("GET", "/entities/{ref}/downstream", entity("/downstream"), readers(200)),
    ("GET", "/entities/{ref}/upstream.csv", entity("/upstream.csv"), readers(200)),
    ("GET", "/entities/{ref}/downstream.csv", entity("/downstream.csv"), readers(200)),
    ("GET", "/entities/{ref}/graph", entity("/graph"), readers(200)),
    ("GET", "/entities/{ref}/projects", entity("/projects"), readers(200)),
    ("GET", "/entities/{ref}/apps", entity("/apps"), readers(200)),
    (
        "PUT",
        "/entities/{ref}/projects/{project_id}",
        lambda w: (f"/entities/{_entity(w).pk}/projects/{w.project.pk}", None),
        editors(200),
    ),
    (
        "DELETE",
        "/entities/{ref}/projects/{project_id}",
        linked_into_archived,
        editors(204),
    ),
    # Collections from searches: made and frozen by the owner project's Editors.
    (
        "POST",
        "/collections",
        lambda w: (
            "/collections",
            {
                "project": str(w.project.pk),
                "name": "Kin",
                "search": {"q": "kin"},
                "keep": "members",
            },
        ),
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 201)),
    ),
    ("POST", "/collections/{ref}/freeze", dynamic_collection, editors(200)),
    # How to write an app, and checking one, are for everyone signed in: a check saves
    # nothing and reads only what the caller could.
    ("GET", "/apps/guide", fixed("/apps/guide"), row(200)),
    ("POST", "/apps/check", fixed("/apps/check", {"spec": {}}), row(200)),
    ("POST", "/helm/read", fixed("/helm/read", {"helm": ["RNA1{R(A)P}$$$$V2.0"]}), row(200)),
    # A draft: made by the project's Editors, opened only by the person it's for.
    (
        "POST",
        "/apps/drafts",
        lambda w: (
            "/apps/drafts",
            {
                "project": str(w.project.pk),
                "name": "Hi",
                "spec": {
                    "version": 1,
                    "panels": [{"id": "hi", "component": "iki.text", "props": {"text": "Hi"}}],
                },
            },
        ),
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 201)),
    ),
    ("GET", "/apps/drafts/{draft_id}", app_draft, row(404, editor=200)),
    # Actions are listed to everyone signed in. Running on the backend tier takes Editor;
    # runs are read with their project, and cancelled by whoever may run them.
    ("GET", "/actions", fixed("/actions"), row(200)),
    ("GET", "/actions/{name}", fixed("/actions/acme/protein.compute_properties"), row(200)),
    (
        "GET",
        "/actions/{name}/output-review",
        lambda w: (f"/actions/{CALCULATION}/output-review?project={w.project.pk}", None),
        readers(200, org_admin=403),
    ),
    (
        "POST",
        "/actions/{name}/runs",
        launch_run,
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 201)),
    ),
    (
        "POST",
        "/actions/{name}/runs/check",
        check_run,
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 200)),
    ),
    (
        "POST",
        "/actions/{name}/runs/batch",
        launch_batch,
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 201)),
    ),
    ("GET", "/runs", fixed("/runs"), row(200)),
    ("GET", "/runs/{ref}", run(), readers(200)),
    ("POST", "/runs/{ref}/cancel", run("/cancel", {}), editors(200)),
    # A queued run has no results to compare with yet: those who may run it are told so.
    ("POST", "/runs/{ref}/reproduce", run("/reproduce", {}), editors(409)),
    ("GET", "/runs/{ref}/effects", run("/effects"), readers(200)),
    ("GET", "/runs/{ref}/page", run("/page"), readers(200)),
    ("GET", "/runs/{ref}/attempts", run("/attempts"), readers(200)),
    ("GET", "/runs/{ref}/artifacts", run("/artifacts"), readers(200)),
    # It has none: readers learn that; others, that there's no such run.
    (
        "GET",
        "/runs/{ref}/artifacts/{artifact_id}/content",
        run("/artifacts/00000000-0000-7000-8000-000000000000/content"),
        readers(404),
    ),
    ("GET", "/batches", fixed("/batches"), row(200)),
    ("GET", "/batches/{ref}", batch(), readers(200)),
    ("POST", "/batches/{ref}/cancel", batch("/cancel", {}), editors(200)),
    ("GET", "/workflows", fixed("/workflows"), row(200)),
    ("GET", "/workflows/{name}", fixed("/workflows/acme/protein.weigh_and_align"), row(200)),
    (
        "POST",
        "/workflows/{name}/runs",
        start_workflow,
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 201)),
    ),
    ("GET", "/workflow-runs", fixed("/workflow-runs"), row(200)),
    ("GET", "/workflow-runs/{ref}", workflow_run(), readers(200)),
    ("POST", "/workflow-runs/{ref}/cancel", workflow_run("/cancel", {}), editors(200)),
    ("POST", "/workflow-runs/{ref}/rerun", cancelled_workflow_run(), editors(201)),
    # A Runner or above approves, other than whoever started it (never with a token:
    # test_workflows).
    (
        "POST",
        "/workflow-runs/{ref}/steps/{step}/approve",
        gated_step("approve", {}),
        readers(403, runner=200, admin=200, editor=409),
    ),
    (
        "POST",
        "/workflow-runs/{ref}/steps/{step}/decline",
        gated_step("decline", {"note": "Wrong pair"}),
        readers(403, runner=200, admin=200, editor=409),
    ),
    # The Runner's grant is theirs alone, even when another person could run the same VM.
    ("GET", RUN_BUDGETS, grant_budgets, row(200)),
    ("PUT", RUN_BUDGET, grant_budget("set"), row(403, runner=200)),
    ("PUT", RUN_BUDGET, grant_budget("change"), row(403, runner=200)),
    ("DELETE", RUN_BUDGET, grant_budget("revoke"), row(403, runner=204)),
    # An Editor's own grant: no VM launch rights. Revoking still stops an existing budget.
    ("PUT", RUN_BUDGET, grant_budget("set", "editor"), row(403)),
    ("PUT", RUN_BUDGET, grant_budget("change", "editor"), row(403)),
    ("DELETE", RUN_BUDGET, grant_budget("revoke", "editor"), row(403, editor=204)),
    # Only the person an agent asked for decides (and never with a token: test_run_approvals).
    ("GET", "/run-approvals/{approval_id}", approval(), readers(200)),
    (
        "POST",
        "/run-approvals/{approval_id}/approve",
        approval("/approve"),
        readers(403, runner=200),
    ),
    (
        "POST",
        "/run-approvals/{approval_id}/decline",
        approval("/decline", {"note": "No longer needed"}),
        readers(403, runner=200),
    ),
    ("GET", "/runs/{ref}/attempts/{attempt}/log", run("/attempts/1/log"), readers(200)),
    ("GET", "/runs/{ref}/attempts/{attempt}/log.txt", run("/attempts/1/log.txt"), readers(200)),
    # Workers and the tokens they register with are the Compute admin's.
    ("GET", "/compute/registration-tokens", fixed("/compute/registration-tokens"), COMPUTE_ONLY),
    (
        "GET",
        "/compute/registration-tokens/{token_id}",
        lambda w: (f"/compute/registration-tokens/{_registration(w).pk}", None),
        COMPUTE_ONLY,
    ),
    (
        "POST",
        "/compute/registration-tokens",
        lambda w: ("/compute/registration-tokens", {"label": "Lab 3", "teams": [str(w.team.pk)]}),
        row(403, compute_admin=201),
    ),
    (
        "POST",
        "/compute/registration-tokens/{token_id}/revoke",
        lambda w: (f"/compute/registration-tokens/{_registration(w).pk}/revoke", {}),
        COMPUTE_ONLY,
    ),
    (
        "GET",
        "/compute/worker-fleet",
        fixed("/compute/worker-fleet"),
        row(403, compute_admin=200, org_admin=200),
    ),
    (
        "PUT",
        "/compute/worker-fleet",
        fixed("/compute/worker-fleet", {"max_self_hosted": 1}),
        row(403, org_admin=200),
    ),
    (
        "POST",
        "/compute/registration-tokens/{token_id}/approve-workers",
        _approve_waiting,
        COMPUTE_ONLY,
    ),
    (
        "POST",
        "/compute/workers/{worker_id}/approve",
        lambda w: (f"/compute/workers/{_pending_worker(w).pk}/approve", REASON),
        COMPUTE_ONLY,
    ),
    (
        "POST",
        "/compute/workers/{worker_id}/reject",
        lambda w: (f"/compute/workers/{_pending_worker(w).pk}/reject", REASON),
        COMPUTE_ONLY,
    ),
    (
        "GET",
        "/compute/worker-federations",
        fixed("/compute/worker-federations"),
        row(403, compute_admin=200, org_admin=200),
    ),
    (
        "POST",
        "/compute/worker-federations",
        lambda w: ("/compute/worker-federations", _federation_fields(w)),
        row(403, org_admin=201),
    ),
    (
        "POST",
        "/compute/worker-federations/{federation_id}/revoke",
        lambda w: (f"/compute/worker-federations/{_federation(w).pk}/revoke", {}),
        row(403, org_admin=200),
    ),
    ("GET", "/compute/overview", fixed("/compute/overview"), COMPUTE_ONLY),
    ("GET", "/compute/image-bindings", fixed("/compute/image-bindings"), COMPUTE_ONLY),
    ("GET", "/compute/workers", fixed("/compute/workers"), COMPUTE_ONLY),
    # Environments' volumes and the setup builds that fill them (ADR 0075).
    ("GET", "/compute/volumes", fixed("/compute/volumes"), COMPUTE_ONLY),
    ("GET", "/compute/setups", fixed("/compute/setups"), COMPUTE_ONLY),
    # No template here gives alphafold-gpu's volumes from a snapshot: nowhere to build.
    (
        "POST",
        "/compute/setups",
        fixed("/compute/setups", {"environment": "acme/prediction.alphafold-gpu"}),
        row(403, compute_admin=409),
    ),
    (
        "GET",
        "/compute/setups/{ref}",
        lambda w: (f"/compute/setups/{_setup(w).hrid}", None),
        COMPUTE_ONLY,
    ),
    (
        "GET",
        "/compute/setups/{ref}/log",
        lambda w: (f"/compute/setups/{_setup(w).hrid}/log", None),
        COMPUTE_ONLY,
    ),
    (
        "POST",
        "/compute/setups/{ref}/approve",
        lambda w: (f"/compute/setups/{_setup(w).hrid}/approve", {}),
        COMPUTE_ONLY,
    ),
    (
        "POST",
        "/compute/setups/{ref}/cancel",
        lambda w: (f"/compute/setups/{_setup(w).hrid}/cancel", {}),
        COMPUTE_ONLY,
    ),
    (
        "POST",
        "/compute/setups/{ref}/retire",
        lambda w: (f"/compute/setups/{_setup(w, 'succeeded').hrid}/retire", {}),
        COMPUTE_ONLY,
    ),
    ("GET", "/compute/quotas", fixed("/compute/quotas"), COMPUTE_ONLY),
    (
        "GET",
        "/compute/quota-scopes",
        fixed("/compute/quota-scopes?kind=project"),
        COMPUTE_ONLY,
    ),
    # What runs cost: for those who answer for it (ADR 0070).
    (
        "GET",
        "/compute/costs",
        fixed("/compute/costs"),
        row(403, compute_admin=200, auditor=200, org_admin=200),
    ),
    (
        "GET",
        "/compute/budgets",
        fixed("/compute/budgets"),
        row(403, compute_admin=200, auditor=200, org_admin=200),
    ),
    # No compute template here has a price: there's nothing to budget, but only Compute
    # Admins are told so.
    (
        "GET",
        "/compute/budgets/{budget_id}",
        lambda w: (f"/compute/budgets/{_budget(w).pk}", None),
        row(403, compute_admin=200, auditor=200, org_admin=200),
    ),
    (
        "POST",
        "/compute/budgets",
        fixed("/compute/budgets", {"amount": "10"}),
        row(403, compute_admin=409),
    ),
    (
        "PATCH",
        "/compute/budgets/{budget_id}",
        lambda w: (f"/compute/budgets/{_budget(w).pk}", {"amount": "200"}),
        COMPUTE_ONLY,
    ),
    (
        "DELETE",
        "/compute/budgets/{budget_id}",
        lambda w: (f"/compute/budgets/{_budget(w).pk}", None),
        row(403, compute_admin=204),
    ),
    (
        "GET",
        "/compute/costs/records.csv",
        fixed("/compute/costs/records.csv"),
        row(403, compute_admin=200, auditor=200, org_admin=200),
    ),
    (
        "GET",
        "/compute/quotas/{quota_id}",
        lambda w: (f"/compute/quotas/{_quota(w).pk}", None),
        COMPUTE_ONLY,
    ),
    (
        "POST",
        "/compute/quotas",
        lambda w: ("/compute/quotas", {"project": str(w.project.pk), "max_running": 2}),
        row(403, compute_admin=201),
    ),
    (
        "PATCH",
        "/compute/quotas/{quota_id}",
        lambda w: (f"/compute/quotas/{_quota(w).pk}", {"max_running": 8}),
        COMPUTE_ONLY,
    ),
    (
        "DELETE",
        "/compute/quotas/{quota_id}",
        lambda w: (f"/compute/quotas/{_quota(w).pk}", None),
        row(403, compute_admin=204),
    ),
    # Slurm clusters (ADR 0133): the deployment's compute has one, hpc1.
    ("GET", "/compute/slurm-clusters", fixed("/compute/slurm-clusters"), COMPUTE_ONLY),
    (
        "GET",
        "/compute/slurm-clusters/{cluster}/accounts",
        fixed("/compute/slurm-clusters/hpc1/accounts"),
        COMPUTE_ONLY,
    ),
    (
        "PUT",
        "/compute/slurm-clusters/{cluster}/accounts/{project_id}",
        lambda w: (
            f"/compute/slurm-clusters/hpc1/accounts/{w.project.pk}",
            {"account": "rd-proteins"},
        ),
        COMPUTE_ONLY,
    ),
    (
        "DELETE",
        "/compute/slurm-clusters/{cluster}/accounts/{project_id}",
        lambda w: (f"/compute/slurm-clusters/hpc1/accounts/{w.project.pk}", None),
        row(403, compute_admin=204),
    ),
    (
        "PATCH",
        "/compute/workers/{worker_id}",
        lambda w: (f"/compute/workers/{_self_hosted(w).pk}", {"labels": ["lab-3"]}),
        COMPUTE_ONLY,
    ),
    (
        "POST",
        "/compute/workers/{worker_id}/revoke",
        lambda w: (f"/compute/workers/{_worker(w).pk}/revoke", REASON),
        COMPUTE_ONLY,
    ),
    # Uploads are their maker's; files are read through the project they were added to.
    (
        "POST",
        "/uploads",
        lambda w: (
            "/uploads",
            {
                "project": str(w.project.pk),
                "name": "a.txt",
                "media_type": "text/plain",
                "size": 1,
                "sha256": "ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb",
            },
        ),
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 201)),
    ),
    ("GET", "/uploads", fixed("/uploads"), row(200)),
    ("GET", "/uploads/limits", fixed("/uploads/limits"), row(200)),
    (
        "GET",
        "/quarantine-decisions",
        fixed("/quarantine-decisions"),
        row(403, quarantine_admin=200),
    ),
    (
        "GET",
        "/quarantine-decisions/{decision_id}",
        fixed("/quarantine-decisions/00000000-0000-0000-0000-000000000001"),
        row(403, quarantine_admin=404),
    ),
    (
        "POST",
        "/quarantine-decisions/{decision_id}/release",
        fixed(
            "/quarantine-decisions/00000000-0000-0000-0000-000000000001/release",
            {"reason": "Matched the independently verified original."},
        ),
        row(403, quarantine_admin=404),
    ),
    ("GET", "/uploads/{upload_id}", upload(), row(404, editor=200)),
    ("POST", "/uploads/{upload_id}/parts", upload("/parts", {}), row(404, editor=200)),
    (
        "POST",
        "/uploads/{upload_id}/complete",
        upload("/complete", sent=True),
        row(404, editor=202),
    ),
    ("DELETE", "/uploads/{upload_id}", upload(), row(404, editor=204)),
    (
        "POST",
        "/registrations",
        lambda w: ("/registrations", {"project": str(w.project.pk), "uri": _lab_object()}),
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 202)),
    ),
    ("GET", "/registrations", fixed("/registrations"), row(200)),
    ("GET", "/registrations/locations", fixed("/registrations/locations"), row(200)),
    ("GET", "/registrations/{registration_id}", registration(), row(404, editor=200)),
    ("GET", "/files", fixed("/files"), row(200)),
    ("GET", "/files/count", fixed("/files/count"), row(200)),
    ("GET", "/files/formats", fixed("/files/formats"), row(200)),
    ("GET", "/formats", fixed("/formats"), row(200)),
    (
        "PUT",
        "/files/{file_id}/draft-discard",
        file("/draft-discard", {"discarded": True}, draft=True),
        editors(204),
    ),
    ("GET", "/files/{file_id}", file(), readers(200)),
    ("GET", "/files/{file_id}/samples", file("/samples"), readers(200)),
    ("GET", "/files/{file_id}/entities", file("/entities"), readers(200)),
    ("GET", "/files/{file_id}/runs", file("/runs"), readers(200)),
    ("GET", "/files/{file_id}/actions", file_actions, visible(200, org_admin=403)),
    ("GET", "/files/{file_id}/content", file("/content"), readers(302)),
    ("GET", "/files/{file_id}/content-url", file("/content-url"), readers(200)),
    (
        "GET",
        "/projects/{project_id}/collection-rules",
        project("/collection-rules"),
        visible(403, admin=200),
    ),
    (
        "POST",
        "/projects/{project_id}/collection-rules",
        project("/collection-rules", COLLECTION_CONFIG),
        visible(403, admin=201),
    ),
    (
        "GET",
        "/projects/{project_id}/collection-workers",
        project("/collection-workers"),
        visible(403, admin=200),
    ),
    # What a Compute admin approves: any project's waiting rules, whoever's project it is.
    ("GET", "/compute/collection-rules", fixed("/compute/collection-rules"), COMPUTE_ONLY),
    (
        "GET",
        "/projects/{project_id}/collection-rules/{rule_id}",
        collection_rule(),
        visible(403, admin=200),
    ),
    (
        "PUT",
        "/projects/{project_id}/collection-rules/{rule_id}",
        collection_rule(body={"version": 1, "config": {**COLLECTION_CONFIG, "quiet_seconds": 90}}),
        visible(403, admin=200),
    ),
    (
        "GET",
        "/projects/{project_id}/collection-rules/{rule_id}/versions",
        collection_rule("/versions"),
        visible(403, admin=200),
    ),
    (
        "GET",
        "/projects/{project_id}/collection-rules/{rule_id}/files",
        collection_rule("/files"),
        visible(403, admin=200),
    ),
    (
        "GET",
        "/projects/{project_id}/collection-rules/{rule_id}/flags",
        collection_rule("/flags"),
        visible(403, admin=200),
    ),
    (
        "GET",
        "/projects/{project_id}/collection-rules/{rule_id}/preview",
        collection_rule("/preview"),
        visible(403, admin=200),
    ),
    (
        "GET",
        "/projects/{project_id}/collection-rules/{rule_id}/acquisitions",
        collection_rule("/acquisitions"),
        visible(403, admin=200),
    ),
    (
        "POST",
        "/projects/{project_id}/collection-rules/{rule_id}/control",
        collection_rule("/control", {"change": "approve", "version": 1}),
        row(403, compute_admin=200),
    ),
    (
        "GET",
        "/projects/{project_id}/files/{file_id}/collection",
        project("/files/00000000-0000-0000-0000-000000000001/collection"),
        visible(403, admin=404),
    ),
    (
        "POST",
        "/projects/{project_id}/collected-files/{item_id}/link",
        project(
            "/collected-files/00000000-0000-0000-0000-000000000001/link",
            {"entity_id": "00000000-0000-0000-0000-000000000001"},
        ),
        visible(403, admin=404),
    ),
    # Notifications are each person's own: nobody else's are found.
    ("GET", "/notifications", fixed("/notifications"), row(200)),
    ("GET", "/notifications/summary", fixed("/notifications/summary"), row(200)),
    ("PATCH", "/notifications/{notification_id}", viewers_notification, row(404, viewer=200)),
    ("POST", "/notifications/read", fixed("/notifications/read", {}), row(200)),
    ("GET", "/me/notification-settings", fixed("/me/notification-settings"), row(200)),
    (
        "PATCH",
        "/me/notification-settings",
        fixed("/me/notification-settings", {"kinds": {"project.added": "in_app"}}),
        row(200),
    ),
    (
        "GET",
        "/projects/{project_id}/notification-policy",
        project("/notification-policy"),
        visible(403, admin=200),
    ),
    (
        "PATCH",
        "/projects/{project_id}/notification-policy",
        project(
            "/notification-policy",
            {"kind": "acme/protein.Protein.acme/prediction.prediction_changed", "enabled": True},
        ),
        visible(403, admin=200),
    ),
    # Watching a record (ADR 0129) takes reading it; what you can't read is 404.
    ("GET", "/entities/{ref}/watch", sample_watch("S-watch"), readers(200)),
    ("PUT", "/entities/{ref}/watch", sample_watch("S-watched", {"mode": "watching"}), readers(200)),
    # Webhooks: a project's are its Admins'; the org's are Org Admins', who can also
    # see where every project's webhook sends and turn it off.
    ("GET", "/webhook-events", fixed("/webhook-events"), row(200)),
    ("GET", "/webhook-payload-versions", fixed("/webhook-payload-versions"), row(200)),
    ("GET", "/webhook-policy", fixed("/webhook-policy"), row(200)),
    (
        "PATCH",
        "/webhook-policy",
        fixed("/webhook-policy", {"project_webhooks": True}),
        ORG_ADMIN_ONLY,
    ),
    # Triggers: read with the project; turned on and off by its Admins (in the web app
    # only: test_triggers).
    ("GET", "/triggers", fixed("/triggers"), row(200)),
    # Calculations (ADR 0310): read with the project; turned off and on by its Admins,
    # from a setting never changed (If-None-Match: *).
    ("GET", "/calculations", fixed("/calculations"), row(200)),
    (
        "GET",
        "/projects/{project_id}/calculations",
        project("/calculations"),
        readers(200, org_admin=403),
    ),
    (
        "GET",
        "/projects/{project_id}/calculations/{name}",
        project(f"/calculations/{CALCULATION}"),
        readers(200, org_admin=403),
    ),
    (
        "POST",
        "/projects/{project_id}/calculations/{name}/disable",
        calculation_change("disable", {"reason": "The plate reader reports it this month"}),
        visible(403, admin=200),
    ),
    (
        "POST",
        "/projects/{project_id}/calculations/{name}/enable",
        calculation_change("enable"),
        visible(403, admin=200),
    ),
    ("GET", "/components", fixed("/components"), row(200)),
    # What fills a component's place: what its caller reads (ADR 0117).
    ("POST", "/components/{name}/entities", project_board, readers(200, org_admin=403)),
    ("GET", "/projects/{project_id}/triggers", project("/triggers"), readers(200, org_admin=403)),
    # A project's dashboard: read with the project; chosen by its Admins.
    (
        "GET",
        "/projects/{project_id}/dashboard",
        project("/dashboard"),
        readers(200, org_admin=403),
    ),
    ("PUT", "/projects/{project_id}/dashboard", dashboard, visible(403, admin=200)),
    ("DELETE", "/projects/{project_id}/dashboard", project("/dashboard"), visible(403, admin=204)),
    (
        "GET",
        "/projects/{project_id}/dashboard/choices",
        project("/dashboard/choices"),
        visible(403, admin=200),
    ),
    (
        "POST",
        "/projects/{project_id}/triggers/{name}/enable",
        project("/triggers/acme/protein.weigh_new_proteins/enable", {}),
        visible(403, admin=200),
    ),
    (
        "POST",
        "/projects/{project_id}/triggers/{name}/disable",
        project("/triggers/acme/protein.weigh_new_proteins/disable", {}),
        visible(403, admin=200),
    ),
    (
        "GET",
        "/projects/{project_id}/trigger-firings",
        project("/trigger-firings"),
        readers(200, org_admin=403),
    ),
    ("GET", "/projects/{project_id}/bundles", project("/bundles"), visible(403, admin=200)),
    ("POST", "/projects/{project_id}/bundles", export_request, visible(403, admin=202)),
    ("GET", "/bundles/{export_id}", bundle_export(), row(404, admin=200)),
    ("GET", "/bundles/{export_id}/content", bundle_export("/content"), row(404, admin=302)),
    (
        "GET",
        "/projects/{project_id}/inspection-exports",
        project("/inspection-exports"),
        readers(200, org_admin=403),
    ),
    (
        "POST",
        "/projects/{project_id}/inspection-exports",
        inspection_request("copy"),
        readers(202, org_admin=403),
    ),
    (
        "POST",
        "/projects/{project_id}/inspection-exports",
        inspection_request("pack"),
        visible(403, admin=202),
    ),
    ("GET", "/inspection-exports/{export_id}", inspection_export(), row(404, viewer=200)),
    (
        "GET",
        "/inspection-exports/{export_id}/content",
        inspection_export("/content"),
        row(404, viewer=302),
    ),
    (
        "GET",
        "/inspection-exports/{export_id}/content-url",
        inspection_export("/content-url"),
        row(404, viewer=200),
    ),
    ("GET", "/projects/{project_id}/imports", project("/imports"), visible(403)),
    ("POST", "/projects/{project_id}/imports", project("/imports", IMPORT_BODY), visible(403)),
    ("GET", "/imports/{import_id}", bundle_import(), row(404)),
    ("DELETE", "/imports/{import_id}", bundle_import(), row(404)),
    ("POST", "/imports/{import_id}/parts", bundle_import("/parts", {}), row(404)),
    ("POST", "/imports/{import_id}/complete", bundle_import("/complete"), row(404)),
    ("GET", "/imports/{import_id}/entities", bundle_import("/entities"), row(404)),
    ("GET", "/imports/{import_id}/people", bundle_import("/people"), row(404)),
    (
        "PUT",
        "/imports/{import_id}/people-mapping",
        bundle_import(
            "/people-mapping",
            {"csv": "source,target\npriya@laptop.example.com,p.sharma@institute.example.org\n"},
        ),
        row(404),
    ),
    ("DELETE", "/imports/{import_id}/people-mapping", bundle_import("/people-mapping"), row(404)),
    (
        "POST",
        "/imports/{import_id}/apply",
        bundle_import(
            "/apply", {"reason": "Moving the work", "planned_at": "2026-11-15T10:00:05Z"}
        ),
        row(404),
    ),
    ("GET", "/moves", fixed("/moves"), ORG_ADMIN_ONLY),
    # The Org Admin isn't the Admin of every project, which a move needs.
    ("POST", "/moves", fixed("/moves", MOVE_REASON), row(403, org_admin=409)),
    ("GET", "/moves/{move_id}", outgoing_move(), row(404, org_admin=200)),
    ("GET", "/moves/{move_id}/manifest", outgoing_move("/manifest"), row(404, org_admin=409)),
    (
        "POST",
        "/moves/{move_id}/end",
        outgoing_move("/end", {**MOVE_REASON, "receipt": {}}),
        row(404, org_admin=409),
    ),
    (
        "POST",
        "/moves/{move_id}/abandon",
        outgoing_move("/abandon", MOVE_REASON),
        row(404, org_admin=200),
    ),
    ("GET", "/move-imports", fixed("/move-imports"), ORG_ADMIN_ONLY),
    (
        "POST",
        "/move-imports",
        move_into_team,
        row(403, org_admin=422),
    ),
    ("GET", "/move-imports/{move_id}", incoming_move(), row(404, org_admin=200)),
    (
        "POST",
        "/move-imports/{move_id}/apply",
        incoming_move("/apply", {**MOVE_REASON, "plan": "0" * 64}),
        row(404, org_admin=409),
    ),
    # With every project applied, its people can't change.
    (
        "PUT",
        "/move-imports/{move_id}/people-mapping",
        incoming_move(
            "/people-mapping",
            {"csv": "source,target\nalex@home.example.org,arivera@institute.example.org\n"},
        ),
        row(404, org_admin=409),
    ),
    (
        "DELETE",
        "/move-imports/{move_id}/people-mapping",
        incoming_move("/people-mapping"),
        row(404, org_admin=409),
    ),
    ("POST", "/move-imports/{move_id}/retry", incoming_move("/retry"), row(404, org_admin=200)),
    (
        "POST",
        "/move-imports/{move_id}/abandon",
        incoming_move("/abandon", MOVE_REASON),
        row(404, org_admin=200),
    ),
    ("GET", "/move-imports/{move_id}/receipt", incoming_move("/receipt"), row(404, org_admin=200)),
    ("GET", "/projects/{project_id}/webhooks", project("/webhooks"), visible(403, admin=200)),
    (
        "POST",
        "/projects/{project_id}/webhooks",
        project("/webhooks", {"url": "https://hooks.example.com/a", "events": ["project.updated"]}),
        visible(403, admin=201),
    ),
    ("GET", "/webhooks", fixed("/webhooks"), ORG_ADMIN_ONLY),
    (
        "POST",
        "/webhooks",
        fixed("/webhooks", {"url": "https://hooks.example.com/b", "events": ["team.created"]}),
        row(403, org_admin=201),
    ),
    ("GET", "/project-webhooks", fixed("/project-webhooks"), ORG_ADMIN_ONLY),
    ("GET", "/webhooks/{webhook_id}", webhook(), row(404, admin=200)),
    ("GET", "/webhooks/{webhook_id}", webhook(org=True), row(404, org_admin=200)),
    (
        "PATCH",
        "/webhooks/{webhook_id}",
        webhook(body={"description": "LIMS"}),
        row(404, admin=200),
    ),
    (
        "PATCH",
        "/webhooks/{webhook_id}",
        webhook(body={"active": False}),
        row(404, admin=200, org_admin=200),
    ),
    ("DELETE", "/webhooks/{webhook_id}", webhook(), row(404, admin=204)),
    (
        "POST",
        "/webhooks/{webhook_id}/rotate-secret",
        webhook("/rotate-secret"),
        row(404, admin=200),
    ),
    ("POST", "/webhooks/{webhook_id}/ping", webhook("/ping"), row(404, admin=202)),
    (
        "GET",
        "/webhooks/{webhook_id}/deliveries",
        webhook("/deliveries"),
        row(404, admin=200),
    ),
    (
        "GET",
        "/webhooks/{webhook_id}/deliveries/{delivery_id}",
        delivery(),
        row(404, admin=200),
    ),
    (
        "POST",
        "/webhooks/{webhook_id}/deliveries/{delivery_id}/redeliver",
        delivery("/redeliver"),
        row(404, admin=202),
    ),
    # --- Registries (ADR 0115) ---
    ("GET", "/registries", fixed("/registries"), row(200)),
    (
        "POST",
        "/registries",
        fixed("/registries", {"name": "Client A", "all_teams": True}),
        row(403, org_admin=201),
    ),
    ("GET", "/registries/{registry_id}", registry(), row(200)),
    (
        "PATCH",
        "/registries/{registry_id}",
        registry(body={"description": "The organization's."}),
        row(403, org_admin=200),
    ),
    # Its roles (ADR 0292): anyone who sees it sees who holds them; Org Admins grant them.
    ("GET", "/registries/{registry_id}/roles", registry("/roles"), row(200)),
    ("POST", "/registries/{registry_id}/roles", grant_registrar, row(403, org_admin=201)),
    ("GET", "/registries/{registry_id}/roles/{role_id}", registry_role, row(200)),
    (
        "DELETE",
        "/registries/{registry_id}/roles/{role_id}",
        registry_role,
        row(403, org_admin=204),
    ),
    # --- Lab lists (ADR 0270): members read them; nobody here curates one ---
    ("GET", "/lists", lambda w: (f"/lists?project={w.project.pk}", None), readers(200)),
    ("GET", "/lists/{name}", lab_list(), readers(200)),
    ("GET", "/lists/{name}/options", lab_list("/options"), readers(200)),
    ("GET", "/lists/{name}/options/{code}", lab_list("/options/sec"), readers(200)),
    (
        "POST",
        "/lists/{name}/options",
        lab_list("/options", {"code": "hplc", "label": "HPLC"}, at="registry"),
        row(403),
    ),
    (
        "PATCH",
        "/lists/{name}/options/{code}",
        lab_list("/options/sec", {"label": "SEC", "reason": "Shorter"}, at="registry"),
        row(403),
    ),
    (
        "POST",
        "/lists/{name}/options/{code}/archive",
        lab_list("/options/sec/archive", {"reason": "Unused"}, at="registry"),
        row(403),
    ),
    (
        "POST",
        "/lists/{name}/options/{code}/restore",
        lab_list("/options/sec/restore", {"reason": "Used again"}, at="registry"),
        row(403),
    ),
    (
        "PUT",
        "/lists/{name}/order",
        lab_list(
            "/order",
            {
                "codes": ["sec", "protein_a", "dialysis"],
                "expected_revisions": {"sec": 1, "protein_a": 1, "dialysis": 1},
                "reason": "x",
            },
            at="registry",
        ),
        row(403),
    ),
    (
        "POST",
        "/lists/{name}/options/{code}/supersede",
        lab_list(
            "/options/sec/supersede", {"replacement": "dialysis", "reason": "x"}, at="registry"
        ),
        row(403),
    ),
    (
        "POST",
        "/lists/{name}/options/{code}/move",
        lambda w: (
            f"/lists/{LAB_LIST}/options/sec/move",
            {"project": str(w.project.pk), "reason": "Superseded"},
        ),
        # It wasn't superseded, so there's nowhere to move its records.
        editors(409),
    ),
    # Only its registrars list a registry's entries, and nobody here is one.
    ("GET", "/registries/{registry_id}/entries", registry("/entries"), row(403)),
    ("GET", "/entries/{ref}", entry(), readers_of_entries(200)),
    (
        "PATCH",
        "/entries/{ref}",
        entry(body={"values": {"accession": "L09137"}, "reason": "NCBI"}, if_match=True),
        readers_of_entries(403),
    ),
    (
        "POST",
        "/entries/{ref}/supersede",
        entry(
            "/supersede",
            body=lambda w, e: {"replacement": e.hrid, "reason": "Mistyped"},
            if_match=True,
        ),
        readers_of_entries(403),
    ),
    ("GET", "/entries/{ref}/revisions", entry("/revisions"), readers_of_entries(200)),
    (
        "GET",
        "/entries/{ref}/revisions/{number}",
        entry("/revisions/1"),
        readers_of_entries(200),
    ),
    (
        "POST",
        "/entries/{ref}/entities",
        entry("/entities", body=lambda w, e: {"project": str(w.project.pk)}),
        # The project has its record already: it's returned as it is.
        readers_of_entries(403, **dict.fromkeys(ENTITY_EDITORS, 200)),
    ),
    (
        "POST",
        "/entities/{ref}/move",
        entity("/move", {"reason": "Superseded"}, if_match=True),
        # Its entry wasn't superseded, so there's nowhere to move it.
        editors(409),
    ),
    ("GET", "/outside-apis", fixed("/outside-apis"), ORG_ADMIN_ONLY),
    (
        "GET",
        "/projects/{project_id}/outside-apis",
        project("/outside-apis"),
        visible(200),
    ),
    (
        "POST",
        "/outside-apis/{name}/approvals",
        lambda w: (f"/outside-apis/{OUTSIDE_API}/approvals", {"project": str(w.project.pk)}),
        visible(403, org_admin=201),
    ),
    (
        "DELETE",
        "/outside-apis/{name}/approvals/{project_id}",
        outside_api_approved,
        visible(403, org_admin=204),
    ),
    ("GET", "/runs/{ref}/api-calls", run("/api-calls"), readers(200)),
    # Spreadsheet imports (ADR 0178): the requester's until they're committed.
    # An Org Admin sees the project, not its data.
    (
        "POST",
        "/projects/{project_id}/spreadsheet-imports",
        workbook_import,
        {**editors(201), "org_admin": 403},
    ),
    (
        "GET",
        "/projects/{project_id}/spreadsheet-imports",
        project("/spreadsheet-imports"),
        visible(200, org_admin=403),
    ),
    ("GET", "/spreadsheet-imports/{import_id}", spreadsheet_import(), row(404, editor=200)),
    (
        "PATCH",
        "/spreadsheet-imports/{import_id}",
        spreadsheet_import(body={"header_row": 1}, if_match=True),
        row(404, editor=200),
    ),
    (
        "DELETE",
        "/spreadsheet-imports/{import_id}",
        spreadsheet_import(if_match=True),
        row(404, editor=204),
    ),
    (
        "POST",
        "/spreadsheet-imports/{import_id}/preview",
        spreadsheet_import("/preview", if_match=True),
        row(404, editor=202),
    ),
    (
        "GET",
        "/spreadsheet-imports/{import_id}/rows",
        spreadsheet_import("/rows"),
        row(404, editor=200),
    ),
    (
        "POST",
        "/spreadsheet-imports/{import_id}/commit",
        spreadsheet_import("/commit", {}, if_match=True),
        row(404, editor=409),
    ),
    (
        "POST",
        "/spreadsheet-imports/{import_id}/mappings",
        spreadsheet_import("/mappings", {"name": "Plate reader"}, if_match=True),
        row(404, editor=201),
    ),
    (
        "GET",
        "/projects/{project_id}/spreadsheet-mappings",
        project("/spreadsheet-mappings"),
        visible(200, org_admin=403),
    ),
    (
        "PUT",
        "/spreadsheet-mappings/{mapping_id}",
        replaced_mapping,
        {**editors(404), "editor": 200},
    ),
    ("DELETE", "/spreadsheet-mappings/{mapping_id}", spreadsheet_mapping, editors(204)),
    # A type's records edited as a sheet (ADR 0228): an Editor's, as each record's edit is.
    (
        "POST",
        "/projects/{project_id}/sheet-edits/check",
        project("/sheet-edits/check", {"type": "acme/dna.DNASequence", "rows": []}),
        {**editors(200), "org_admin": 403},
    ),
    ("POST", "/projects/{project_id}/sheet-edits", sheet_edit, {**editors(200), "org_admin": 403}),
    (
        "GET",
        "/entity-types/{name}/import-template.csv",
        fixed("/entity-types/acme/dna.DNASequence/import-template.csv"),
        row(200),
    ),
    # Stock, reorder lines and lot locations all require a project reader (ADR 0190).
    (
        "GET",
        "/projects/{project_id}/stock/items",
        project("/stock/items"),
        visible(200, org_admin=403),
    ),
    (
        "GET",
        "/projects/{project_id}/stock/orders",
        project("/stock/orders"),
        visible(200, org_admin=403),
    ),
    (
        "GET",
        "/projects/{project_id}/stock/items/{item_id}/lots",
        stock_lots,
        visible(200, org_admin=403),
    ),
    # Folder organization uses project roles, while record paths need record read access.
    (
        "GET",
        "/projects/{project_id}/folder-contents",
        project("/folder-contents"),
        visible(200, org_admin=403),
    ),
    (
        "GET",
        "/projects/{project_id}/folders",
        project("/folders"),
        visible(200, org_admin=403),
    ),
    (
        "POST",
        "/projects/{project_id}/folders",
        project("/folders", {"name": "Results"}),
        visible(201, viewer=403, org_admin=403),
    ),
    (
        "PATCH",
        "/projects/{project_id}/folders/{folder_id}",
        folder_change("rename"),
        visible(200, viewer=403, org_admin=403),
    ),
    (
        "POST",
        "/projects/{project_id}/folder-moves",
        folder_change("move"),
        visible(200, viewer=403, org_admin=403),
    ),
    (
        "POST",
        "/projects/{project_id}/folder-placements",
        folder_change("place"),
        visible(200, viewer=403, org_admin=403),
    ),
    (
        "DELETE",
        "/projects/{project_id}/folders/{folder_id}",
        folder_change("delete"),
        visible(204, viewer=403, org_admin=403),
    ),
    ("GET", "/entities/{ref}/folders", entity("/folders"), readers(200)),
    ("GET", "/entities/{ref}/organization-events", entity("/organization-events"), readers(200)),
    # A project's notebook: its entries, for whoever reads the project.
    (
        "GET",
        "/projects/{project_id}/notebook/entries",
        project("/notebook/entries"),
        visible(200, org_admin=403),
    ),
    # Columns for a template's result table: for those who keep the project's templates.
    (
        "GET",
        "/projects/{project_id}/notebook/result-columns",
        project("/notebook/result-columns?type=acme/protein.Sample"),
        visible(200, viewer=403, org_admin=403),
    ),
    # Project notebook drafts and edit snapshots are private to the owning project.
    ("GET", "/notebook-entries/{ref}/references", notebook("/references"), readers(200)),
    ("GET", "/notebook-references/{entity_id}/mentioned-in", notebook_mentions, readers(200)),
    ("GET", "/notebook-entries/{ref}/used-by", notebook("/used-by"), readers(200)),
    ("GET", "/notebook-entries/{ref}/amendments", notebook("/amendments"), readers(200)),
    (
        "POST",
        "/notebook-entries/{ref}/amendments",
        notebook("/amendments", {"title": "Addendum", "reason": "Correct the conclusion"}),
        editors(409),
    ),
    ("GET", "/notebook-entries/{ref}/draft", notebook("/draft"), readers(200)),
    (
        "PUT",
        "/notebook-entries/{ref}/draft",
        notebook("/draft", {"edit": 1, "body": []}),
        editors(200),
    ),
    (
        "POST",
        "/notebook-entries/{ref}/checkpoints",
        notebook("/checkpoints", checkpoint=True),
        editors(200),
    ),
    (
        "POST",
        "/notebook-entries/{ref}/working-tables/preview",
        notebook("/working-tables/preview", {"blocks": []}),
        editors(200),
    ),
    (
        "POST",
        "/notebook-entries/{ref}/file-blocks",
        notebook_file("attach"),
        editors(200),
    ),
    (
        "GET",
        "/notebook-entries/{ref}/file-blocks/{block_id}/entities",
        notebook_file("entities"),
        readers(200),
    ),
    (
        "GET",
        "/notebook-entries/{ref}/file-blocks/{block_id}/versions",
        notebook_file("versions"),
        readers(200),
    ),
    (
        "GET",
        "/entities/{ref}/notebook-file-sources",
        entity("/notebook-file-sources"),
        readers(200),
    ),
    (
        "GET",
        "/notebook-entries/{ref}/result-tables/columns",
        capture_request("columns"),
        editors(200),
    ),
    (
        "POST",
        "/notebook-entries/{ref}/result-tables/check",
        capture_request("check"),
        editors(200),
    ),
    (
        "GET",
        "/notebook-entries/{ref}/result-tables/{block_id}",
        capture_request("status"),
        readers(200),
    ),
    (
        "POST",
        "/notebook-entries/{ref}/result-tables/{block_id}/submit",
        capture_request("submit"),
        editors(200),
    ),
    ("GET", "/entities/{ref}/notebook-source", capture_request("source"), readers(200)),
    ("GET", "/notebook-entries/{ref}/edits", notebook("/edits"), readers(200)),
    ("GET", "/notebook-entries/{ref}/edits/{sequence}", notebook("/edits/1"), readers(200)),
    ("GET", "/notebook-entries/{ref}/children", notebook("/children"), readers(200)),
    (
        "GET",
        "/notebook-entries/{ref}/revisions/{number}/copy-preview",
        notebook("/revisions/1/copy-preview"),
        editors(200),
    ),
    (
        "POST",
        "/notebook-entries/{ref}/revisions/{number}/start-from",
        notebook("/revisions/1/start-from"),
        editors(201),
    ),
    (
        "GET",
        "/notebook-protocols",
        lambda w: (f"/notebook-protocols?project={w.project.pk}", None),
        visible(200, org_admin=403),
    ),
    (
        "POST",
        "/notebook-protocols",
        new_notebook_protocol,
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 201)),
    ),
    ("GET", "/notebook-protocols/{ref}", notebook_protocol(), readers(200)),
    (
        "PATCH",
        "/notebook-protocols/{ref}",
        notebook_protocol(body={"title": "New title"}),
        editors(200),
    ),
    (
        "GET",
        "/notebook-protocols/{ref}/versions",
        notebook_protocol("/versions"),
        readers(200),
    ),
    (
        "POST",
        "/notebook-protocols/{ref}/versions",
        notebook_protocol(
            "/versions", {"version": "2", "effective_from": "2026-12-02", "body": []}
        ),
        editors(201),
    ),
    (
        "GET",
        "/notebook-protocol-versions/{ref}",
        notebook_protocol(version=True),
        readers(200),
    ),
    (
        "PATCH",
        "/notebook-protocol-versions/{ref}",
        notebook_protocol(body={"version": "2"}, version=True),
        editors(200),
    ),
    (
        "POST",
        "/notebook-protocol-versions/{ref}/publication",
        notebook_protocol("/publication", {"state": "published"}, version=True),
        readers(403, admin=409),  # The publisher reaches the approval check.
    ),
    (
        "POST",
        "/notebook-protocol-versions/{ref}/start-from",
        notebook_protocol("/start-from", version=True),
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 409)),
    ),
    ("GET", "/notebook-entries/{ref}/protocol-run", notebook("/protocol-run"), readers(200)),
    ("GET", "/notebook-entries/{ref}/step-work", notebook("/step-work"), readers(200)),
    (
        "PUT",
        "/notebook-entries/{ref}/protocol-run/steps/{block_id}",
        notebook(f"/protocol-run/steps/{uuid4()}", {"status": "done"}),
        editors(404),  # Editors reach the lookup of the step on this entry.
    ),
    (
        "POST",
        "/notebook-entries/{ref}/protocol-run/finish-steps",
        notebook("/protocol-run/finish-steps", {}),
        editors(404),
    ),
    (
        "GET",
        "/projects/{project_id}/notebook/template-starters",
        project("/notebook/template-starters"),
        visible(200, org_admin=403),
    ),
    (
        "GET",
        "/notebook-templates",
        lambda w: (f"/notebook-templates?project={w.project.pk}", None),
        visible(200, org_admin=403),
    ),
    ("POST", "/notebook-templates", new_notebook_template, visible(403, editor=201)),
    ("GET", "/notebook-templates/{ref}", notebook_template(), readers(404, editor=200)),
    (
        "PATCH",
        "/notebook-templates/{ref}",
        notebook_template(body={"title": "New outline"}),
        readers(404, editor=200),
    ),
    (
        "POST",
        "/notebook-templates/{ref}/editions",
        notebook_template("/editions", {"title": "New outline"}),
        readers(403, editor=201),
    ),
    (
        "GET",
        "/notebook-templates/{ref}/editions",
        # Published, so every reader of its project lists it; a draft is its managers'
        # alone (test_notebook_templates).
        notebook_template("/editions"),
        readers(200),
    ),
    (
        "GET",
        "/notebook-templates/{ref}/revisions",
        notebook_template("/revisions"),
        readers(404, editor=200),
    ),
    (
        "GET",
        "/notebook-templates/{ref}/revisions/{number}",
        notebook_template("/revisions/1"),
        readers(404, editor=200),
    ),
    (
        "POST",
        "/notebook-templates/{ref}/start-from",
        notebook_template("/start-from"),
        visible(403, **dict.fromkeys(ENTITY_EDITORS, 201)),
    ),
]


def comment_thread(suffix: str = "", body: Any = None) -> Build:
    def build(w: World) -> tuple[str, Any, dict[str, str]]:
        from iki_server.entities.comments import open_thread
        from iki_server.entities.models import CommentAnchor

        record = _entity(w)
        thread = open_thread(
            record.revisions.get(number=record.revision),
            w.users["editor"],
            anchor=CommentAnchor.ENTITY,
            block_id=None,
            row_id=None,
            body="Review question",
        )
        message = thread.messages.get()
        path = f"/comment-threads/{thread.pk}" + suffix.replace("{message_id}", str(message.pk))
        return path, body, {"If-Match": '"1"'}

    return build


def comment_notification_reply(w: World) -> tuple[str, Any]:
    from iki_server.entities.comments import mention, open_thread
    from iki_server.entities.models import CommentAnchor
    from iki_server.notifications.kinds import COMMENT_MENTION
    from iki_server.notifications.models import Notification

    record = _entity(w)
    thread = open_thread(
        record.revisions.get(number=record.revision),
        w.users["editor"],
        anchor=CommentAnchor.ENTITY,
        block_id=None,
        row_id=None,
        body="Mention for review",
    )
    mention(thread.messages.get(), w.users["editor"], [w.users["viewer"].pk])
    note = Notification.objects.get(kind=COMMENT_MENTION.key, comment_thread=thread)
    return f"/notifications/{note.pk}/reply", {"body": "Reply from inbox"}


CASES += [
    ("GET", "/comment-messages/search", fixed("/comment-messages/search?q=cell"), row(200)),
    ("GET", "/entities/{ref}/comment-audit", entity("/comment-audit"), readers(200)),
    ("GET", "/entities/{ref}/comment-people", entity("/comment-people?q=a"), readers(200)),
    (
        "POST",
        "/notifications/{notification_id}/reply",
        comment_notification_reply,
        row(404, viewer=201),
    ),
    (
        "GET",
        "/entities/{ref}/comment-threads",
        entity("/comment-threads"),
        readers(200),
    ),
    (
        "POST",
        "/entities/{ref}/comment-threads",
        entity("/comment-threads", {"revision": 1, "body": "Please review"}),
        readers(201),
    ),
    ("GET", "/comment-threads/{thread_id}", comment_thread(), readers(200)),
    (
        "PATCH",
        "/comment-threads/{thread_id}",
        comment_thread(body={"resolved": True}),
        readers(403, editor=200, admin=200),
    ),
    ("GET", "/comment-threads/{thread_id}/messages", comment_thread("/messages"), readers(200)),
    (
        "POST",
        "/comment-threads/{thread_id}/messages",
        comment_thread("/messages", {"body": "Reply"}),
        readers(201),
    ),
    (
        "PATCH",
        "/comment-threads/{thread_id}/messages/{message_id}",
        comment_thread("/messages/{message_id}", {"body": "Edited"}),
        readers(403, editor=200),
    ),
    (
        "DELETE",
        "/comment-threads/{thread_id}/messages/{message_id}",
        comment_thread("/messages/{message_id}"),
        readers(403, editor=200),
    ),
    (
        "GET",
        "/comment-threads/{thread_id}/messages/{message_id}/history",
        comment_thread("/messages/{message_id}/history"),
        readers(200),
    ),
]


def _streams() -> dict[str, str]:
    # These async views have their own access tests in test_realtime.
    return {
        "/" + str(route.pattern).replace("<str:ref>", "{ref}"): route.callback.__name__
        for route in get_resolver().url_patterns
        if isinstance(route, URLPattern)
        and route.callback.__module__ == "iki_server.realtime.views"
    }


def test_registered_streams_are_in_the_reference() -> None:
    streams = {
        path: op["operationId"]
        for path, methods in api.get_openapi_schema()["paths"].items()
        for method, op in methods.items()
        if method == "get"
        and "text/event-stream" in op["responses"].get("200", {}).get("content", {})
    }
    assert len(streams) == 6
    assert streams == _streams()


def test_every_operation_is_in_the_matrix() -> None:
    schema = api.get_openapi_schema()
    operations = {
        (method.upper(), path.removeprefix("/api/v1"))
        for path, methods in schema["paths"].items()
        for method in methods
    }
    assert operations == {(case[0], case[1]) for case in CASES} | {
        ("GET", path.removeprefix("/api/v1")) for path in _streams()
    }


def _schemas_by_name(ninja: NinjaAPI) -> dict[str, set[type[BaseModel]]]:
    found: dict[str, set[type[BaseModel]]] = {}
    seen: set[Any] = set()

    def walk(annotation: Any) -> None:
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            if annotation in seen:
                return
            seen.add(annotation)
            # Ninja wraps bodies, params and responses in classes of its own, never named.
            if annotation.__module__.startswith("iki_"):
                found.setdefault(annotation.__name__, set()).add(annotation)
            for field in annotation.model_fields.values():
                walk(field.annotation)
        for argument in typing.get_args(annotation):
            walk(argument)

    for _, router in ninja._routers:
        for view in router.path_operations.values():
            for operation in view.operations:
                for model in [*(operation.response_models or {}).values(), *operation.models]:
                    walk(model)
    return found


@pytest.mark.parametrize("ninja", [api, worker_api], ids=["api", "worker"])
def test_no_two_schemas_share_a_name(ninja: NinjaAPI) -> None:
    """The OpenAPI document names schemas by class name and keeps one of each: two
    classes with the same name would give clients the wrong shape for one of them."""
    shared = {
        name: sorted(f"{c.__module__}.{c.__qualname__}" for c in classes)
        for name, classes in _schemas_by_name(ninja).items()
        if len(classes) > 1
    }
    assert shared == {}


def test_operation_ids_are_unique_function_names() -> None:
    expected = [
        operation.view_func.__name__
        for _, router in api._routers
        for view in router.path_operations.values()
        for operation in view.operations
        if operation.include_in_schema
    ]
    published = [
        op["operationId"]
        for methods in api.get_openapi_schema()["paths"].values()
        for op in methods.values()
    ]
    assert len(published) == len(set(published))
    assert sorted(published) == sorted([*expected, *_streams().values()])


def test_only_declared_inputs_are_accepted() -> None:
    document = api.get_openapi_schema()
    schemas = document["components"]["schemas"]
    seen = set()

    def check(schema: dict[str, Any]) -> None:
        if "$ref" in schema:
            name = schema["$ref"].rsplit("/", 1)[-1]
            if name in seen:
                return
            seen.add(name)
            schema = schemas[name]
        if "properties" in schema:
            assert schema.get("additionalProperties") is False, schema.get("title")
            for field in schema["properties"].values():
                check(field)
        for key in ("anyOf", "oneOf", "allOf"):
            for branch in schema.get(key, []):
                check(branch)
        if "items" in schema:
            check(schema["items"])

    for methods in document["paths"].values():
        for op in methods.values():
            assert all(
                p["name"] != "project_id" for p in op.get("parameters", []) if p["in"] == "query"
            ), op["operationId"]
            if "requestBody" in op:
                check(op["requestBody"]["content"]["application/json"]["schema"])


def test_every_operation_documents_its_summary() -> None:
    for methods in api.get_openapi_schema()["paths"].values():
        for operation in methods.values():
            assert operation.get("summary"), operation["operationId"]


@cache
def _location_responses() -> set[tuple[str, str, int]]:
    return {
        (method.upper(), path.removeprefix("/api/v1"), int(status))
        for path, methods in api.get_openapi_schema()["paths"].items()
        for method, op in methods.items()
        for status, answer in op["responses"].items()
        if "Location" in answer.get("headers", {})
    }


@pytest.mark.parametrize("principal", PRINCIPALS)
@pytest.mark.parametrize(
    ("method", "template", "build", "expected"),
    CASES,
    ids=[f"{i:02d} {c[0]} {c[1]}" for i, c in enumerate(CASES)],
)
def test_operation_matrix(
    principal: str,
    method: str,
    template: str,
    build: Build,
    expected: dict[str, int],
    request: pytest.FixtureRequest,
) -> None:
    if template.startswith(
        (
            "/uploads",
            "/files",
            "/registrations",
            "/bundles",
            "/imports",
            "/spreadsheet",
            "/entity-exports",
            "/inspection-exports",
            "/moves",
            "/move-imports",
        )
    ) or (
        template.endswith(("/bundles", "/imports", "/spreadsheet-imports", "/inspection-exports"))
    ):
        request.getfixturevalue("s3")
        settings = request.getfixturevalue("settings")
        settings.IKI_FILES_REGISTER_LOCATIONS = [
            {"uri": "s3://lab-data/runs/", "teams": ["structural-biology"]}
        ]
    if template.startswith(RUN_BUDGETS):
        from iki_server.runs import budgets

        request.getfixturevalue("monkeypatch").setattr(budgets, "currency", lambda: "USD")
    if template.startswith("/compute/slurm-clusters"):
        from test_slurm import with_cluster

        with_cluster(request)
    if "/calculations" in template:
        from test_calculations import _weighing

        _weighing(request.getfixturevalue("monkeypatch"))
    world = build_world()
    path, body, *headers = build(world)
    if build is stock_lots:
        request.getfixturevalue("stock_lot_fields")
    client = Api(world.browser(principal))
    response = client.call(method, path, body, headers=headers[0] if headers else None)
    assert response.status_code == expected[principal], (
        response.status_code,
        response.content[:300],
    )
    assert response.has_header("Location") == (
        (method, template, response.status_code) in _location_responses()
    )
    if response.has_header("Location") and response.status_code in {200, 201}:
        location = response["Location"]
        assert location.startswith("/api/v1/")
        linked = client.get(location.removeprefix("/api/v1"))
        assert linked.status_code == 200, location
        if template == "/compute/registration-tokens":
            assert "token" not in linked.json()
    if response.status_code >= 400:
        assert response["Content-Type"] == "application/problem+json"

    if template == RUN_BUDGETS and response.status_code == 200:
        items = response.json()["items"]
        if principal in ("runner", "editor"):
            [item] = items
            assert item["kind"] == "grant" and item["preauthorisation"]["amount"] == "10.00"
            assert item["preauthorisation"]["authorised_by"]["id"] == str(world.users[principal].pk)
        else:
            assert items == []


@pytest.mark.parametrize(
    ("principal", "list_status", "set_status", "change_status", "revoke_status"),
    [
        ("token", 403, 403, 403, 403),
        ("agent", 403, 403, 403, 403),
        ("service_account_token", 403, 403, 403, 403),
    ],
)
def test_run_budget_bearer_matrix(
    principal: str,
    list_status: int,
    set_status: int,
    change_status: int,
    revoke_status: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each bearer tries its own credential with run scope and VM launch rights."""
    from test_delegation import Bot, delegate
    from test_oauth import basic, bearer, form_post, signed_in_token

    from iki_server.org.models import ProjectMembership, ProjectRole
    from iki_server.runs import budgets
    from iki_server.runs.models import RunPreauthorisation

    monkeypatch.setattr(budgets, "currency", lambda: "USD")
    world = build_world()
    owner = "runner"
    kind = "token"
    if principal == "token":
        _, tokens = signed_in_token(world, owner, scope="read write run")
        token = tokens["access_token"]
    elif principal == "agent":
        bot = Bot(world, role="runner")
        grant = delegate(world, bot, owner, ("read", "write", "run"))
        token = bot.token(grant.grant)
        kind = "grant"
    else:
        bot = Bot(world, role="runner", acts_for_people=False)
        owner = "org_admin"
        ProjectMembership.objects.create(
            project=world.project, user=world.users[owner], role=ProjectRole.RUNNER
        )
        issued = form_post(
            "/oauth/token/",
            {"grant_type": "client_credentials", "scope": "read write run"},
            Authorization=basic(bot.client.client_id, bot.secret),
        )
        assert issued.status_code == 200
        token = issued.json()["access_token"]

    browser = Api(world.browser(owner))
    [credential] = [c for c in browser.every(RUN_BUDGETS) if c["kind"] == kind]
    path = f"{RUN_BUDGETS}/{credential['credential']}"
    terms = {"amount": "10", "kinds": ["vm"]}
    assert bearer(token, "GET", RUN_BUDGETS).status_code == list_status
    assert bearer(token, "PUT", path, terms).status_code == set_status
    assert not RunPreauthorisation.objects.exists()
    assert browser.put(path, terms).status_code == 200
    assert bearer(token, "PUT", path, {**terms, "amount": "20"}).status_code == change_status
    assert bearer(token, "DELETE", path).status_code == revoke_status
    row = RunPreauthorisation.objects.get()
    assert row.amount == 10 and row.revoked_at is None


def test_programs_can_identify_the_grant_for_each_operation() -> None:
    from iki_server.api import audience
    from iki_server.oauth.scopes import SCOPES

    schema = api.get_openapi_schema()
    schemes = schema["components"]["securitySchemes"]
    grants = {
        op["operationId"]: op["security"]
        for operations in schema["paths"].values()
        for op in operations.values()
    }
    assert set(audience._ACTIONS) <= grants.keys()
    assert sum(map(len, audience._GROUPS.values())) == len(audience._ACTIONS)
    for name, security in grants.items():
        assert security, name
        for option in security:
            assert len(option) == 1 and option.keys() <= schemes.keys(), name
            assert set(option.get("OAuth2", [])) <= SCOPES.keys(), name
    session: dict[str, list[str]] = {"SessionAuth": []}
    assert {
        name for name, options in grants.items() if options == [session]
    } == audience.SESSION_ONLY
    assert grants["usage_page"] == [{"OAuth2": ["usage:read"]}]
    assert grants["deployment_preflight"] == [{"OAuth2": ["read", "admin"]}]
    assert grants["search_entities"] == [{"OAuth2": ["read"]}, session]
    assert grants["create_registration"] == [{"OAuth2": ["admin"]}, session]
    assert grants["launch_run"] == [{"OAuth2": ["read", "run"]}, session]
    assert grants["create_project_webhook"] == [{"OAuth2": ["read", "webhooks"]}, session]
    assert grants["put_dashboard"] == [{"OAuth2": ["read", "apps"]}, session]
    assert {
        path
        for path, methods in schema["paths"].items()
        if methods.get("get", {}).get("x-iki-internal")
    } == {
        "/api/v1/entities/{ref}/page",
        "/api/v1/entities/{ref}/overview",
        "/api/v1/projects/{project_id}/page",
        "/api/v1/projects/{project_id}/overview",
        "/api/v1/projects/{project_id}/entities-page",
        "/api/v1/runs/{ref}/page",
    }
