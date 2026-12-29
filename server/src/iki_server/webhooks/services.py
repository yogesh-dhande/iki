"""Managing webhooks, sending them events, and recording what happened.

Who may do what:

- **Project webhooks** are managed by the project's Admins, while the
  organization lets project Admins add webhooks (on by default, as GitHub
  does). With that off, project webhooks stop sending, and project Admins
  can only turn theirs off or delete them.
- **Org webhooks** are managed by Org Admins. They receive organization
  events: people, teams, org roles, and projects' names and members, which
  Org Admins already see.
- **Org Admins govern every webhook.** They see where each project's
  webhook sends (its host, not its address or deliveries, which carry
  project data) and can turn any of them off. A webhook an Org Admin turned
  off stays off until an Org Admin turns it on.
- **An app's webhooks last as long as its access** (ADR 0152). A webhook
  added with a token sends only while the app could still add it: its
  person's consent and roles as they stand. When they no longer allow it,
  Iki turns it off and tells its managers. Whoever turns it back on answers
  for it from then on.
"""

import copy
import json
import uuid
from datetime import timedelta
from typing import Any, cast
from urllib.parse import urlsplit

import structlog
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.core import crypto
from iki_server.notifications import kinds as notification_kinds
from iki_server.notifications.services import notify, org_admins
from iki_server.org import permissions
from iki_server.org.models import Project, ProjectMembership, ProjectRole
from iki_server.org.permissions import Action
from iki_server.org.services import Refused as OrgRefused
from iki_server.setup.models import Installation
from iki_server.webhooks import events, sender, signing
from iki_server.webhooks.models import Delivery, DeliveryStatus, DisabledReason, Webhook

logger = structlog.get_logger("iki.webhooks")

#: A webhook whose deliveries all fail for this long is turned off.
DISABLE_AFTER = timedelta(days=5)
#: After a rotation, messages are also signed with the previous secret this long.
ROTATION_OVERLAP = timedelta(hours=24)
#: Webhooks per project, and for the organization.
MAX_WEBHOOKS = 20
#: Attempts kept on a delivery's record.
MAX_ATTEMPTS_RECORDED = 20


class Refused(OrgRefused):
    """The change isn't allowed; the message says why, next to ``field`` if given."""


def display_url(url: str) -> str:
    """The address without its path and query, which may carry a token."""
    parts = urlsplit(url)
    rest = "/…" if (parts.path not in ("", "/") or parts.query) else "/"
    return f"{parts.scheme}://{parts.netloc}{rest}"


def project_webhooks_allowed() -> bool:
    return Installation.get().project_webhooks


# --- Permissions ---------------------------------------------------------------------


def can_manage(user: User, webhook: Webhook) -> bool:
    """Change, delete, rotate, test, read deliveries."""
    if webhook.project is None:
        return permissions.can(user, Action.ORG_WEBHOOKS_MANAGE)
    return permissions.can(user, Action.PROJECT_WEBHOOKS_MANAGE, webhook.project)


def can_govern(user: User) -> bool:
    """See every webhook's destination, and turn any of them off."""
    return permissions.can(user, Action.ORG_WEBHOOKS_MANAGE)


# --- Changes -------------------------------------------------------------------------


def _check_url(url: str) -> None:
    try:
        sender.check_url(url)
    except sender.Refused as error:
        raise Refused(str(error), field="url") from error


def _check_events(chosen: list[str], scope: str, version: int) -> list[str]:
    allowed = {e.key for e in events.VERSIONS[version].for_scope(scope)} - {events.PING}
    unknown = sorted(set(chosen) - allowed)
    if unknown:
        raise Refused(
            f"These events aren’t sent to {scope} webhooks: {', '.join(unknown)}.",
            field="events",
        )
    if not chosen:
        raise Refused("Choose at least one event.", field="events")
    return sorted(set(chosen))


def _require_policy(project: Project | None) -> None:
    if project is not None and not project_webhooks_allowed():
        raise Refused("Your organization only lets Org Admins add webhooks.")


def _version(value: int, *, current: int | None = None) -> int:
    if value not in events.VERSIONS:
        raise Refused(
            f"Webhook payload version {value} is unsupported. Choose a version listed in "
            "GET /webhook-payload-versions.",
            field="payload_version",
        )
    if current is not None and value < current:
        raise Refused(
            f"This webhook uses payload version {current}. Choose a newer version to move it.",
            field="payload_version",
        )
    return value


def create(
    *,
    project: Project | None,
    url: str,
    description: str,
    chosen: list[str],
    by: User,
    payload_version: int | None = None,
) -> tuple[Webhook, str]:
    """Adds a webhook and sends it a ping. Returns it and its secret, shown only now."""
    _require_policy(project)
    scope = "project" if project else "org"
    version = events.latest() if payload_version is None else _version(payload_version)
    _check_url(url)
    chosen = _check_events(chosen, scope, version)
    secret = signing.new_secret()
    with transaction.atomic():
        existing = Webhook.objects.select_for_update().filter(project=project)
        if len(existing) >= MAX_WEBHOOKS:
            raise Refused(f"There are already {MAX_WEBHOOKS} webhooks here. Remove one first.")
        webhook = Webhook.objects.create(
            project=project,
            url=url,
            description=description.strip(),
            events=chosen,
            payload_version=version,
            secret=crypto.encrypt(secret),
            created_by=by,
            grant=_grant_now(),
        )
        audit.record(
            "webhook.created",
            actor=by,
            target=webhook,
            project=project,
            data={
                "host": urlsplit(url).netloc,
                "events": chosen,
                "payload_version": webhook.payload_version,
            },
        )
        ping(webhook, by=by)
    return webhook, secret


def update(
    webhook: Webhook,
    *,
    by: User,
    url: str | None = None,
    description: str | None = None,
    chosen: list[str] | None = None,
    payload_version: int | None = None,
    active: bool | None = None,
) -> Webhook:
    managing = can_manage(by, webhook)
    only_switching = (
        url is None and chosen is None and description is None and payload_version is None
    )
    if not managing and not (can_govern(by) and only_switching and active is not None):
        raise Refused("Org Admins can turn a project’s webhook off, but not change it.")
    changes: dict[str, Any] = {}
    with transaction.atomic():
        webhook = Webhook.objects.select_for_update().get(pk=webhook.pk)
        wants_change = (
            url is not None or chosen is not None or active is True or payload_version is not None
        )
        if wants_change:
            _require_policy(webhook.project)
        if payload_version is not None:
            _version(payload_version, current=webhook.payload_version)
            if payload_version != webhook.payload_version:
                changes["payload_version"] = [webhook.payload_version, payload_version]
                webhook.payload_version = payload_version
        if url is not None or chosen is not None:
            new_url = url if url is not None else webhook.url
            _check_url(new_url)
            if new_url != webhook.url:
                changes["host"] = [urlsplit(webhook.url).netloc, urlsplit(new_url).netloc]
                webhook.url = new_url
        if chosen is not None or url is not None or "payload_version" in changes:
            new_events = _check_events(
                chosen if chosen is not None else webhook.events,
                webhook.scope,
                webhook.payload_version,
            )
            if new_events != webhook.events:
                changes["events"] = [webhook.events, new_events]
                webhook.events = new_events
        if description is not None and description.strip() != webhook.description:
            changes["description"] = [webhook.description, description.strip()]
            webhook.description = description.strip()
        if active is not None and active != webhook.active:
            if active:
                if webhook.disabled_reason == DisabledReason.ORG_ADMIN and not can_govern(by):
                    raise Refused("An Org Admin turned this webhook off; only they can turn it on.")
                if not managing and webhook.disabled_reason != DisabledReason.ORG_ADMIN:
                    raise Refused("Org Admins can only turn on webhooks an Org Admin turned off.")
                webhook.disabled_reason = DisabledReason.NONE
                webhook.failing_since = None
                # Whoever turns it on answers for it: an app, as long as its access lasts.
                webhook.grant = _grant_now()
            else:
                governing = webhook.project is not None and not managing
                webhook.disabled_reason = (
                    DisabledReason.ORG_ADMIN if governing else DisabledReason.NONE
                )
            changes["active"] = [webhook.active, active]
            webhook.active = active
        if changes:
            webhook.save()
            audit.record(
                "webhook.updated", actor=by, target=webhook, project=webhook.project, data=changes
            )
    return webhook


def delete(webhook: Webhook, *, by: User) -> None:
    with transaction.atomic():
        audit.record(
            "webhook.deleted",
            actor=by,
            target=webhook,
            project=webhook.project,
            data={"host": urlsplit(webhook.url).netloc},
        )
        webhook.delete()


def rotate_secret(webhook: Webhook, *, by: User) -> tuple[str, Any]:
    """A new secret, shown only now. The previous one signs too, for a day."""
    secret = signing.new_secret()
    with transaction.atomic():
        webhook = Webhook.objects.select_for_update().get(pk=webhook.pk)
        webhook.previous_secret = webhook.secret
        webhook.previous_secret_expires_at = timezone.now() + ROTATION_OVERLAP
        webhook.secret = crypto.encrypt(secret)
        webhook.save(update_fields=["secret", "previous_secret", "previous_secret_expires_at"])
        audit.record("webhook.secret_rotated", actor=by, target=webhook, project=webhook.project)
    return secret, webhook.previous_secret_expires_at


def set_project_webhooks_allowed(allowed: bool, *, by: User) -> None:
    with transaction.atomic():
        installation = Installation.objects.select_for_update().get(pk=1)
        if installation.project_webhooks == allowed:
            return
        installation.project_webhooks = allowed
        installation.save(update_fields=["project_webhooks", "updated_at"])
        audit.record(
            "webhooks.project_policy_changed", actor=by, data={"project_webhooks": allowed}
        )


# --- Sending -------------------------------------------------------------------------


def _payload(event: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"type": event, "timestamp": timezone.now().isoformat(), "data": data}


def _message(event: str, payload: dict[str, Any], version: int) -> dict[str, Any]:
    builder = events.VERSIONS[version].events[event].data
    return {**payload, "payload_version": version, "data": builder.build(payload["data"])}


def _notification(value: object) -> object:
    """Cover deliveries queued by an earlier writer, including nested attribution."""
    if isinstance(value, dict):
        fields: dict[str, object] = {}
        for key, item in value.items():
            if key in {"reason", "description", "email"} or key.endswith("_reason"):
                continue
            if key == "changes" and isinstance(item, dict):
                fields["changed_fields"] = sorted(item)
            elif (
                key == "name"
                and isinstance(item, str)
                and item.casefold() == str(value.get("email", "")).casefold()
            ):
                fields[key] = ""
            else:
                fields[key] = _notification(item)
        return fields
    if isinstance(value, list):
        return [_notification(item) for item in value]
    return value


def message_payload(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Delivery details and retries use the same notification as the sender."""
    result = cast("dict[str, Any]", _notification(payload))
    if event == "bundle.imported":
        result.get("data", {}).pop("source", None)
    result.setdefault("payload_version", 1)
    return result


@transaction.atomic
def _queue(
    webhook: Webhook,
    event: str,
    payload: dict[str, Any],
    *,
    message_id: str | None = None,
    redelivered_by: User | None = None,
) -> Delivery:
    from iki_server.webhooks.tasks import deliver

    # Redelivery keeps both the message ID and the originally selected version.
    if message_id is None:
        payload = _message(event, payload, webhook.payload_version)
    else:
        payload = message_payload(event, payload)
    delivery = Delivery(
        message_id=message_id or f"msg_{uuid.uuid4().hex}",
        webhook=webhook,
        event=event,
        payload=payload,
        redelivered_by=redelivered_by,
    )
    delivery.last_activity_at = timezone.now()
    task = deliver.using(run_after=delivery.last_activity_at).enqueue(str(delivery.pk))
    delivery.task_id = uuid.UUID(task.id)
    delivery.save(force_insert=True)
    if webhook.project_id is None and event in {"storage.moved", "entity.amount_moved"}:
        # The database stores only the organization notification, even during a rolling
        # deploy. Return the same body the receiver and the delivery log will see.
        delivery.refresh_from_db(fields=["payload"])
    return delivery


def emit(event: str, data: dict[str, Any], *, project: Project | None) -> list[Delivery]:
    """Sends the event to every active webhook that wants it. Call it in the change's
    transaction: messages exist exactly when the change does."""
    kind = events.EVENTS[event]
    wanted = Q()
    if kind.project and project is not None and project_webhooks_allowed():
        wanted |= Q(project=project)
    if kind.org:
        wanted |= Q(project__isnull=True)
    if not wanted:
        return []
    targets = _sending(Webhook.objects.filter(wanted, active=True, events__contains=[event]))
    payload = _payload(event, data)
    project_payload = payload
    if project is not None and any(w.project_id for w in targets):
        if event == "storage.moved":
            project_payload = {**payload, "data": events.project_movement(data, project)}
        elif event == "entity.amount_moved":
            project_payload = {**payload, "data": events.project_amount_movement(data, project)}
    return [
        _queue(webhook, event, project_payload if webhook.project_id else payload)
        for webhook in targets
    ]


def emit_to(event: str, data: dict[str, Any], *, projects: list[Project]) -> list[Delivery]:
    """Sends the event to the webhooks of each of ``projects``, and to the organization's
    once: a change to what several projects hold, such as a registry entry (ADR 0115)."""
    kind = events.EVENTS[event]
    wanted = Q()
    if kind.project and projects and project_webhooks_allowed():
        wanted |= Q(project__in=projects)
    if kind.org:
        wanted |= Q(project__isnull=True)
    if not wanted:
        return []
    targets = _sending(Webhook.objects.filter(wanted, active=True, events__contains=[event]))
    payload = _payload(event, data)
    return [_queue(webhook, event, payload) for webhook in targets]


def ping(webhook: Webhook, *, by: User) -> Delivery:
    data = {
        "webhook": {"id": str(webhook.pk), "events": webhook.events},
        "actor": events.actor_data(by),
        "agent": audit.agent_data(audit.current_agent()),
    }
    if webhook.project is not None:
        data["project"] = events.project_data(webhook.project)
    return _queue(webhook, events.PING, _payload(events.PING, data))


def redeliver(delivery: Delivery, *, by: User) -> Delivery:
    """Sends the same message again (same ``webhook-id``, so receivers can deduplicate)."""
    webhook = delivery.webhook
    if not webhook.active:
        raise Refused("Turn the webhook on first.")
    _require_policy(webhook.project)
    with transaction.atomic():
        again = _queue(
            webhook,
            delivery.event,
            delivery.payload,
            message_id=delivery.message_id,
            redelivered_by=by,
        )
        audit.record(
            "webhook.redelivered",
            actor=by,
            target=webhook,
            project=webhook.project,
            data={"message_id": delivery.message_id, "event": delivery.event},
        )
    return again


def secrets_for(webhook: Webhook) -> list[str]:
    """The secrets messages are signed with now: the current one, then the previous."""
    found = [crypto.decrypt(webhook.secret)]
    expires = webhook.previous_secret_expires_at
    if webhook.previous_secret and expires and expires > timezone.now():
        found.append(crypto.decrypt(webhook.previous_secret))
    return found


def body(delivery: Delivery) -> bytes:
    payload = message_payload(delivery.event, delivery.payload)
    # JSONB may reorder keys. Sign identical bytes on either side of a database round trip.
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, sort_keys=True).encode()


def record_attempt(delivery_id: str, result: sender.Result, *, final: bool) -> Delivery:
    """Records one attempt, and turns off a webhook that's been failing too long."""
    with transaction.atomic():
        delivery = (
            Delivery.objects.select_for_update(of=("self",))
            .select_related("webhook__project")
            .get(pk=delivery_id)
        )
        now = timezone.now()
        attempt = {
            "at": now.isoformat(),
            "status_code": result.status_code,
            "error": result.error,
            "duration_ms": result.duration_ms,
        }
        delivery.attempts = [*delivery.attempts, attempt][-MAX_ATTEMPTS_RECORDED:]
        if delivery.status != DeliveryStatus.PENDING:
            # The first terminal result settles the delivery and the receiver's health.
            delivery.save(update_fields=["attempts"])
            return delivery
        delivery.last_activity_at = now
        if result.ok:
            delivery.status = DeliveryStatus.SUCCEEDED
        elif final:
            delivery.status = DeliveryStatus.FAILED
        if delivery.status != DeliveryStatus.PENDING:
            delivery.finished_at = now
        delivery.save(update_fields=["attempts", "last_activity_at", "status", "finished_at"])

        webhook = Webhook.objects.select_for_update().get(pk=delivery.webhook_id)
        if result.ok:
            if webhook.failing_since is not None:
                webhook.failing_since = None
                webhook.save(update_fields=["failing_since", "updated_at"])
        elif webhook.failing_since is None:
            webhook.failing_since = now
            webhook.save(update_fields=["failing_since", "updated_at"])
        elif webhook.active and now - webhook.failing_since >= DISABLE_AFTER:
            _disable_failing(webhook)
    return delivery


def _managers(webhook: Webhook) -> QuerySet[User]:
    if webhook.project is None:
        return org_admins()
    admins = ProjectMembership.objects.filter(
        project=webhook.project, role=ProjectRole.ADMIN, user__isnull=False
    ).values("user")
    return User.objects.filter(pk__in=admins, is_active=True)


def _disable(webhook: Webhook, reason: DisabledReason, why: str, data: dict[str, Any]) -> None:
    """Iki turns the webhook off, and tells whoever manages it why."""
    webhook.active = False
    webhook.disabled_reason = reason
    webhook.save(update_fields=["active", "disabled_reason", "updated_at"])
    audit.record(
        "webhook.disabled",
        target=webhook,
        project=webhook.project,
        data={"host": urlsplit(webhook.url).netloc, **data},
        # Iki's doing, whatever change it was found in.
        agent=None,
    )
    where = webhook.project.name if webhook.project else "your organization"
    path = (
        f"/projects/{webhook.project.slug}/automation/webhooks/{webhook.pk}/"
        if webhook.project
        else f"/admin/webhooks/{webhook.pk}/"
    )
    notify(
        _managers(webhook),
        notification_kinds.WEBHOOK_DISABLED,
        title=f"Iki turned off a webhook in {where}: {why}",
        path=path,
        project=webhook.project,
    )
    logger.warning("webhook_disabled", webhook=str(webhook.pk), reason=str(reason))


def _disable_failing(webhook: Webhook) -> None:
    _disable(
        webhook,
        DisabledReason.FAILING,
        f"deliveries to {urlsplit(webhook.url).netloc} failed for {DISABLE_AFTER.days} days",
        {"failing_since": str(webhook.failing_since)},
    )


# --- Webhooks apps added (ADR 0152) ------------------------------------------------------


def _grant_now() -> uuid.UUID | None:
    """The app grant the current change is made through: its token's person's consent."""
    agent = audit.current_agent_info()
    return agent.grant if agent is not None else None


def held(webhook: Webhook) -> bool:
    """Whether the webhook may still send: one an app added, only while the app could still
    add it, as its person's consent and roles stand now. One a person added in the browser
    is theirs, and always may."""
    if webhook.grant is None:
        return True
    from iki_server.oauth import access
    from iki_server.oauth.models import Consent

    consent = Consent.objects.select_related("client").filter(grant=webhook.grant).first()
    acting = access.under(consent) if consent is not None else None
    if acting is None:
        return False
    if webhook.project is None:
        return permissions.can(acting, Action.ORG_WEBHOOKS_MANAGE)
    # Archived or not: archiving a project leaves its webhooks as they were.
    project = copy.copy(webhook.project)
    project.archived_at = None
    return permissions.can(acting, Action.PROJECT_WEBHOOKS_MANAGE, project)


def _disable_lapsed(webhook: Webhook) -> None:
    _disable(
        webhook,
        DisabledReason.APP,
        "the app that added it no longer has access to it",
        {"reason": DisabledReason.APP.value},
    )


def _sending(targets: QuerySet[Webhook]) -> list[Webhook]:
    """The webhooks among `targets` that may still send. Those an app added that it no
    longer may are turned off, in the change's transaction, and get nothing."""
    found = []
    for webhook in targets.select_related("project"):
        if held(webhook):
            found.append(webhook)
        else:
            _disable_lapsed(webhook)
    return found


def may_send(webhook: Webhook) -> bool:
    """Whether a queued message may go to the webhook now, at each attempt: it's on, the
    organization lets project webhooks send, and an app's still has its access. One whose
    app lost it since the message was queued is turned off here, as the next event would."""
    if not webhook.active or (webhook.project is not None and not project_webhooks_allowed()):
        return False
    if held(webhook):
        return True
    lapse(Webhook.objects.filter(pk=webhook.pk))
    return False


def lapse(webhooks: QuerySet[Webhook] | None = None) -> int:
    """Turns off each of `webhooks` (all by default) an app added that it may no longer:
    when a consent changes, and from ``iki-server maintain`` for delegations that ran out.
    Returns how many."""
    found = (Webhook.objects.all() if webhooks is None else webhooks).filter(
        active=True, grant__isnull=False
    )
    turned_off = 0
    for webhook in found.select_related("project"):
        if held(webhook):
            continue
        with transaction.atomic():
            locked = Webhook.objects.select_for_update(of=("self",)).select_related("project")
            webhook = locked.get(pk=webhook.pk)
            if webhook.active:
                _disable_lapsed(webhook)
                turned_off += 1
    return turned_off


def of_grants(grants: Any) -> QuerySet[Webhook]:  # noqa: ANN401 - grant UUIDs, or a query of them
    """The webhooks added through these app grants."""
    return Webhook.objects.filter(grant__in=grants)
