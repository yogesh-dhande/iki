"""Server-side record scenarios for the plugin author CLI (ADR 0386)."""

from __future__ import annotations

import io
import json
import os
import secrets
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from iki_server.plugins.harness import HarnessError, deploy

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from iki_server.accounts.models import IdentityProvider, User
    from iki_server.audit.models import AuditEvent
    from iki_server.entities.models import Entity
    from iki_server.org.models import Project
    from iki_server.signatures.models import Signature


class ScenarioError(Exception):
    """An assertion failed or the fixture could not set up its project."""


def main(state_file: Path) -> int:
    os.environ["DJANGO_SETTINGS_MODULE"] = "iki_server.plugins.harness_settings"
    import django

    django.setup()
    from django.core.exceptions import PermissionDenied
    from django.db import transaction

    from iki_server.audit import log as audit
    from iki_server.audit.models import Via
    from iki_server.entities.values import Invalid
    from iki_server.org.services import Refused

    state = json.loads(state_file.read_text("utf-8"))
    log = io.StringIO()
    try:
        deploy(log)
    except HarnessError as error:
        state["deploy_error"] = str(error)
        state["deploy_log"] = log.getvalue()
    else:
        admin, provider = _installation()
        results: list[str | None] = []
        for body in state["tests"]:
            try:
                with transaction.atomic(), audit.using(audit.Context(via=Via.WEB)):
                    Scenario(admin, provider, body).run(body["steps"])
                    transaction.set_rollback(True)
            except (ScenarioError, Invalid, Refused, PermissionDenied) as error:
                results.append(str(error))
            else:
                results.append(None)
        state["results"] = results
    state_file.write_text(json.dumps(state), "utf-8")
    return 0


def _installation() -> tuple[User, IdentityProvider]:
    from django.utils import timezone

    from iki_server.accounts.models import IdentityProvider, User
    from iki_server.org import services as org
    from iki_server.org.models import OrgRole
    from iki_server.setup.models import Installation
    from iki_server.signatures import services as signing

    Installation.objects.update_or_create(
        pk=1, defaults={"organization_name": "Record tests", "setup_completed_at": timezone.now()}
    )
    admin = User.objects.create_user("fixture-admin@example.invalid", "Fixture admin")
    org.grant_org_role(admin, OrgRole.ORG_ADMIN, by=None)
    provider = IdentityProvider(
        display_name="Fixture sign-in",
        issuer="https://signing.example.invalid",
        client_id="record-test",
        authorization_endpoint="https://signing.example.invalid/authorize",
        signing_assurance="oidc_amr",
        is_enabled=True,
        enabled_at=timezone.now(),
    )
    provider.client_secret = secrets.token_urlsafe(24)
    provider.save()
    signing.certify(admin, timezone.localdate(), "Record test fixture")
    return admin, provider


class Scenario:
    def __init__(self, admin: User, provider: IdentityProvider, body: dict[str, Any]) -> None:
        from allauth.socialaccount.models import SocialAccount

        from iki_server.accounts.models import User
        from iki_server.org import services as org
        from iki_server.org.models import ProjectRole
        from iki_server.reviews import choices

        self.provider = provider
        team = org.create_team("Record tests", "", by=admin)
        self.project: Project = org.create_project(team, "Scenario", "", by=admin)
        self.people: dict[str, User] = {}
        self.records: dict[str, Entity] = {}
        for name, spec in body["people"].items():
            person = User.objects.create_user(f"{name}@people.example.invalid", name)
            member = org.grant_project_role(
                self.project, ProjectRole[spec["project_role"].upper()], user=person, by=admin
            )
            org.set_lab_roles(member, set(spec.get("roles", [])), by=admin)
            SocialAccount.objects.create(user=person, provider=provider.provider_id, uid=name)
            self.people[name] = person
        for type_name, choice in body.get("review", {}).items():
            choices.choose(admin, project=self.project, type_name=type_name, **choice)

    def run(self, steps: list[dict[str, Any]]) -> None:
        for number, step in enumerate(steps, start=1):
            try:
                self._step(step)
            except ScenarioError as error:
                raise ScenarioError(
                    f"Step {number} ({step['as']} · {step['do']} {step['record']}): {error}"
                ) from None

    def _step(self, step: dict[str, Any]) -> None:
        from django.core.exceptions import PermissionDenied

        from iki_server.entities import states
        from iki_server.entities.values import Invalid
        from iki_server.org.services import Refused

        expectation = step.get("expect", {})
        errors = expectation.get("error")
        actor = self._person(step["as"])
        notices = expectation.get("notifications", {})
        prior_events = set(self._notifications().values_list("pk", flat=True)) if notices else set()
        signature = None
        try:
            signature = self._apply(actor, step)
        except states.GuardRefused as error:
            _refused(errors, "guard_refused", error, guard=error.guard)
        except states.NeedsSignatures as error:
            _refused(errors, "signatures_required", error)
        except PermissionDenied as error:
            _refused(errors, "forbidden", error)
        except Invalid as error:
            _refused(errors, "invalid", error, rules=[found.rule.key for found in error.broken])
        except Refused as error:
            _refused(errors, "refused", error)
        else:
            if errors is not None:
                raise ScenarioError(f"Expected {errors['code']}, but the operation succeeded.")
        record = self.records.get(step["record"])
        if any(key in expectation for key in ("values", "revision", "author")):
            if record is None:
                raise ScenarioError(f"No record was saved as {step['record']}.")
            self._check_record(record, expectation)
        if "signature" in expectation:
            _check_signature(signature, actor, expectation["signature"])
        if notices:
            self._check_notifications(notices, prior_events)

    def _apply(self, actor: User, step: dict[str, Any]) -> Signature | None:
        from iki_server.entities import access, services, states
        from iki_server.org import permissions

        operation = step["do"]
        alias = step["record"]
        values = self._resolve(step.get("values", {}))
        kwargs = {"reason": step.get("reason", "")}
        if operation == "create":
            if alias in self.records:
                raise ScenarioError(f"There's already a record called {alias}.")
            type_name = step["type"]
            permissions.require(actor, access.edit_action(type_name), self.project)
            saved = services.create(
                actor,
                type_name,
                self.project,
                values,
                hold_reason=step.get("hold_reason", ""),
                **kwargs,
            )
            self.records[alias] = cast("Entity", saved.entity)
            return None
        record = self._record(alias)
        record.refresh_from_db()
        if operation == "edit":
            if not access.can_edit(actor, record):
                permissions.require(actor, access.edit_action(record.type), self.project)
            services.update(
                actor,
                record,
                values,
                expected_revision=record.revision,
                allow_correction=True,
                hold_reason=step.get("hold_reason", ""),
                **kwargs,
            )
        elif operation == "state":
            states.set_state(
                actor,
                record,
                step["field"],
                step["state"],
                expected_revision=record.revision,
                **kwargs,
            )
        else:
            return self._sign(actor, record, step)
        return None

    def _record(self, name: str) -> Entity:
        if name not in self.records:
            raise ScenarioError(f"No earlier step saved a record called {name}.")
        return self.records[name]

    def _person(self, name: str) -> User:
        if name not in self.people:
            raise ScenarioError(f"No fixture person is named {name}.")
        return self.people[name]

    def _resolve(self, value: Any) -> Any:  # noqa: ANN401 - a fixture value
        if isinstance(value, dict):
            if set(value) == {"$record"} and isinstance(value["$record"], str):
                return str(self._record(value["$record"]).pk)
            if set(value) == {"$person"} and isinstance(value["$person"], str):
                return str(self._person(value["$person"]).pk)
            return {key: self._resolve(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self._resolve(item) for item in value]
        return value

    def _sign(self, actor: User, record: Entity, step: dict[str, Any]) -> Signature:
        from django.utils import timezone

        from iki_server.entities import services
        from iki_server.org.services import Refused
        from iki_server.signatures import services as signing
        from iki_server.signatures.models import Status

        started = signing.begin(
            actor,
            f"fixture-{actor.pk}",
            record,
            step["field"],
            step["state"],
            index=step.get("index"),
            expected_revision=record.revision,
            expected_entry_revision=services.entry_revision(record),
            reason=step.get("reason", ""),
            return_to="/",
            acknowledge=True,
        )
        evidence = signing.Evidence(
            protocol="oidc",
            issuer=self.provider.issuer,
            subject=step["as"],
            authenticated_at=timezone.now(),
            methods=("pwd", "otp"),
        )
        signed = signing.finish(started, evidence)
        if signed.status != Status.SIGNED or signed.signature is None:
            raise Refused(signed.message or "The signing did not record a signature.")
        return signed.signature

    def _check_record(self, record: Entity, expectation: dict[str, Any]) -> None:
        from iki_server.entities import services, states
        from iki_server.entities.values import shape, to_json

        record.refresh_from_db()
        if "revision" in expectation:
            _equal("Revision", record.revision, expectation["revision"])
        if "author" in expectation:
            author = record.revisions.get(number=record.revision).user_id
            _equal("Revision author", self._alias(author), expectation["author"])
        if expected := expectation.get("values"):
            raw = services.current_values_of([record])[record.pk]
            fields = shape(record.type).fields()
            state = states.values_of(record)
            for key, wanted in expected.items():
                if key in state:
                    actual = state[key]
                elif key in fields and key in raw:
                    actual = to_json(fields[key], raw[key])
                else:
                    raise ScenarioError(f"The record has no value called {key}.")
                wanted = self._resolve(wanted)
                _equal(f"Value of {key}", actual, wanted)

    def _notifications(self) -> QuerySet[AuditEvent]:
        from iki_server.audit.models import AuditEvent

        return AuditEvent.objects.filter(project=self.project, action="notification.sent")

    def _alias(self, pk: object) -> str:
        return next(
            (name for name, person in self.people.items() if str(person.pk) == str(pk)),
            str(pk),
        )

    def _check_notifications(self, expected: dict[str, list[str]], before: set[UUID]) -> None:
        from iki_server.notifications import kinds

        events = self._notifications().exclude(pk__in=before)
        told: dict[str, set[str]] = {}
        for event in events:
            recipients = told.setdefault(event.data["kind"], set())
            recipients.update(self._alias(person["id"]) for person in event.data["told"])
        for kind, names in expected.items():
            if kind not in kinds.declared():
                raise ScenarioError(f"No installed type declares the notification {kind}.")
            for name in names:
                self._person(name)
            wanted = sorted(names)
            _equal(f"Recipients of {kind}", sorted(told.get(kind, set())), wanted)


def _refused(
    expect: dict[str, str] | None,
    code: str,
    error: Exception,
    *,
    guard: str | None = None,
    rules: list[str] | None = None,
) -> None:
    message = str(error)
    if expect is None:
        raise ScenarioError(f"{code}: {message}") from None
    if code != expect["code"]:
        raise ScenarioError(f"Expected {expect['code']}, got {code}: {message}") from None
    if "guard" in expect:
        _equal("Refusing guard", guard, expect["guard"])
    if "rule" in expect and expect["rule"] not in (rules or []):
        raise ScenarioError(f"Expected rule {expect['rule']}, got {rules or []}: {message}")
    if "message" in expect and expect["message"] not in message:
        raise ScenarioError(
            f"Expected a message containing {expect['message']!r}, got {message!r}."
        )


def _check_signature(signature: Signature | None, actor: User, meaning: str) -> None:
    from iki_server.signatures import services as signing

    if signature is None:
        raise ScenarioError("Expected a signature, but the step recorded none.")
    _equal("Signature meaning", signature.meaning, meaning)
    _equal("Signature signer", signature.signer_id, actor.pk)
    for check in signing.verify(signature):
        if not check.ok:
            raise ScenarioError(f"Signature verification failed: {check.detail}")


def _equal(what: str, actual: object, expected: object) -> None:
    from iki_server.plugins.operations import same_value

    if not same_value(actual, expected):
        raise ScenarioError(f"{what}: expected {expected!r}, got {actual!r}.")


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
