"""Webhooks: a project's, the organization's, and their deliveries (ADR 0031).

Managing webhooks needs the ``webhooks`` scope: they send Iki's data to
other systems, so a token doesn't get that power with ``write``.
"""

from datetime import date, datetime
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from django.db.models import OuterRef, QuerySet, Subquery
from django.http import HttpRequest
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from pydantic.json_schema import models_json_schema

from iki_server.api import descriptions
from iki_server.api.common import caller, project, require, require_scope
from iki_server.api.inputs import RequestBody
from iki_server.api.pagination import PageParams, page, page_sorted
from iki_server.api.problems import Problem
from iki_server.api.schemas import Page, PersonRef, ProjectRef
from iki_server.org.permissions import Action
from iki_server.webhooks import events, services
from iki_server.webhooks.models import Delivery, Webhook

router = Router(tags=["webhooks"])

Scope = Literal["project", "org"]


def document(schema: dict[str, Any]) -> None:
    """Use the models that build the signed data to describe each webhook (OpenAPI 3.1)."""
    _, definitions = models_json_schema(
        [(e.data, "serialization") for v in events.VERSIONS.values() for e in v.events.values()],
        ref_template="#/components/schemas/{model}",
    )
    components = schema["components"]["schemas"]
    for name, model in definitions["$defs"].items():
        if name in components:
            raise ValueError(f"Duplicate API schema {name}")
        components[name] = model
    webhooks = schema["webhooks"] = {}
    variants: dict[str, list[dict[str, Any]]] = {}
    event_descriptions: dict[str, str] = {}
    for version, contract in sorted(events.VERSIONS.items()):
        for event in contract.events.values():
            event_descriptions[event.key] = event.description
            properties = {
                "type": {"type": "string", "const": event.key},
                "payload_version": {"type": "integer", "const": version},
                "timestamp": {"type": "string", "format": "date-time"},
                "data": {"$ref": event.schema_ref},
            }
            variants.setdefault(event.key, []).append(
                {"type": "object", "properties": properties, "required": list(properties)}
            )
    for key, bodies in variants.items():
        body = bodies[0] if len(bodies) == 1 else {"oneOf": bodies}
        webhooks[key] = {
            "post": {
                "description": event_descriptions[key],
                "parameters": [
                    {
                        "name": h,
                        "in": "header",
                        "description": descriptions.INPUTS[f"header.{h}"],
                        "required": True,
                        "schema": {"type": "string"},
                    }
                    for h in ("webhook-id", "webhook-timestamp", "webhook-signature")
                ],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": body}},
                },
                "responses": {"2XX": {"description": "Accepted by the receiver."}},
            }
        }


class EventTypeOut(Schema):
    type: str
    description: str
    payload_version: int
    schema_ref: str = Field(
        description="JSON Pointer to this version's data schema in the API OpenAPI document."
    )


class LastDelivery(Schema):
    status: str
    event: str
    created_at: datetime


class WebhookOut(Schema):
    id: UUID
    payload_version: int = Field(description="Version the subscription receives.")
    latest_payload_version: int = Field(
        description="Newest selectable version. PATCH payload_version to opt in."
    )

    @staticmethod
    def resolve_latest_payload_version(_webhook: Webhook) -> int:
        return events.latest()

    scope: Scope
    project: ProjectRef | None
    url: str
    description: str
    events: list[str]
    active: bool
    disabled_reason: str = Field(
        description="Why it's off: failing (Iki turned it off), org_admin, app (the app "
        "that added it no longer has access to it, ADR 0152), or empty."
    )
    failing_since: datetime | None = Field(
        description="When deliveries started failing with no success since."
    )
    rotation_ends_at: datetime | None = Field(
        description="During a secret rotation: when the previous secret stops signing."
    )
    created_by: PersonRef | None
    created_at: datetime
    last_delivery: LastDelivery | None

    @staticmethod
    def resolve_rotation_ends_at(webhook: Webhook) -> datetime | None:
        expires = webhook.previous_secret_expires_at
        return expires if webhook.previous_secret and expires and expires > timezone.now() else None

    @staticmethod
    def resolve_last_delivery(webhook: Webhook) -> dict[str, Any] | None:
        status = getattr(webhook, "last_status", None)
        if status is None:
            return None
        return {
            "status": status,
            "event": webhook.last_event,  # type: ignore[attr-defined]
            "created_at": webhook.last_at,  # type: ignore[attr-defined]
        }


class WebhookCreated(WebhookOut):
    secret: str | None = Field(
        description=(
            "The signing secret (Standard Webhooks, whsec_…). Store it in your receiver. "
            "Iki shows it once and returns null on replay."
        )
    )

    @staticmethod
    def resolve_secret(webhook: Webhook) -> str | None:
        return getattr(webhook, "new_secret", None)


class WebhookIn(RequestBody):
    payload_version: int = Field(
        default_factory=events.latest,
        strict=True,
        description="Defaults to the current version at creation.",
    )
    url: str = Field(max_length=2000, description="An https:// address.")
    description: str = Field("", max_length=300)
    events: list[str] = Field(min_length=1, description="Event types to send; see /webhook-events.")


class WebhookPatch(RequestBody):
    payload_version: int | None = Field(
        None,
        strict=True,
        description="Choose any supported newer version. Omit to keep this version.",
    )
    url: str | None = Field(None, max_length=2000)
    description: str | None = Field(None, max_length=300)
    events: list[str] | None = None
    active: bool | None = Field(
        None, description="false turns it off. Org Admins may turn off any project's webhook."
    )


class SecretOut(Schema):
    secret: str
    previous_secret_expires_at: datetime = Field(
        description="Until then, messages are signed with both secrets."
    )


class InventoryOut(Schema):
    """A project webhook as Org Admins see it: where it sends, not what."""

    id: UUID
    project: ProjectRef
    host: str
    events: list[str]
    active: bool
    disabled_reason: str
    created_by: PersonRef | None
    created_at: datetime

    @staticmethod
    def resolve_host(webhook: Webhook) -> str:
        return urlsplit(webhook.url).netloc


class AttemptOut(Schema):
    at: datetime
    status_code: int | None
    error: str
    duration_ms: int


class DeliverySummary(Schema):
    payload_version: int = Field(
        description="Version of the original signed message, including on retries."
    )

    @staticmethod
    def resolve_payload_version(delivery: Delivery) -> int:
        return int(delivery.payload.get("payload_version", 1))

    id: UUID
    message_id: str = Field(description="The webhook-id header: the same when sent again.")
    event: str
    status: Literal["pending", "succeeded", "failed"]
    attempts: list[AttemptOut]
    redelivered_by: PersonRef | None
    created_at: datetime
    finished_at: datetime | None


class DeliveryOut(DeliverySummary):
    payload: dict[str, Any] = Field(description="The body sent, exactly.")

    @staticmethod
    def resolve_payload(delivery: Delivery) -> dict[str, Any]:
        return services.message_payload(delivery.event, delivery.payload)


class DeliveryFilters(PageParams):
    status: Literal["pending", "succeeded", "failed"] | None = None


class PolicyOut(Schema):
    project_webhooks: bool = Field(description="Project Admins may add webhooks to their projects.")


class PolicyIn(RequestBody):
    project_webhooks: bool


# --- Lookups -----------------------------------------------------------------------


def _with_last(webhooks: QuerySet[Webhook]) -> QuerySet[Webhook]:
    latest = Delivery.objects.filter(webhook=OuterRef("pk")).order_by("-id")
    return webhooks.select_related("project", "created_by").annotate(
        last_status=Subquery(latest.values("status")[:1]),
        last_event=Subquery(latest.values("event")[:1]),
        last_at=Subquery(latest.values("created_at")[:1]),
    )


def _webhook(request: HttpRequest, webhook_id: UUID, *, governing: bool = False) -> Webhook:
    """The webhook, if the caller manages it (or, with ``governing``, may turn it off)."""
    me = caller(request)
    # Before looking: a token without the scope learns nothing about which ids exist.
    require_scope(me, "webhooks")
    found = _with_last(Webhook.objects.filter(pk=webhook_id)).first()
    allowed = found is not None and (
        services.can_manage(me, found) or (governing and services.can_govern(me))
    )
    if found is None or not allowed:
        raise Problem(404, "No such webhook, or you can’t manage it.")
    return found


def _delivery(webhook: Webhook, delivery_id: UUID) -> Delivery:
    found = (
        Delivery.objects.select_related("redelivered_by").filter(pk=delivery_id, webhook=webhook)
    ).first()
    if found is None:
        raise Problem(404, "No such delivery.")
    return found


# --- Events and policy -------------------------------------------------------------


class PayloadVersionOut(Schema):
    payload_version: int
    introduced_in: str = Field(description="First Iki release with this version.")
    summary: str
    changes: list[str] = Field(
        description="Changes from the preceding version, empty for the first."
    )
    docs_url: str | None
    deprecated_on: date | None
    sunset_on: date | None


@router.get(
    "/webhook-payload-versions",
    response=Page[PayloadVersionOut],
    summary="Supported webhook payload versions",
)
def webhook_payload_versions(request: HttpRequest, filters: Query[PageParams]) -> dict[str, Any]:
    """Oldest first. A subscription can move to any newer version in this list."""
    caller(request)
    return page_sorted(
        events.VERSIONS.values(),
        filters,
        by=("payload_version",),
        key=lambda v: (v.payload_version,),
    )


class EventFilters(PageParams):
    scope: Scope = Field("project", description="A project's webhooks', or the organization's.")
    payload_version: int | None = Field(
        None, description="Which supported version's schemas to list. Defaults to the latest."
    )


@router.get(
    "/webhook-events", response=Page[EventTypeOut], summary="The events webhooks can receive"
)
def webhook_events(request: HttpRequest, filters: Query[EventFilters]) -> dict[str, Any]:
    """By type."""
    caller(request)
    version = events.latest() if filters.payload_version is None else filters.payload_version
    if version not in events.VERSIONS:
        raise Problem(
            422,
            "Some fields are invalid.",
            errors=[
                {
                    "parameter": "payload_version",
                    "detail": f"Unsupported payload version {version}. Choose a listed version.",
                }
            ],
        )
    return page_sorted(
        (
            {
                "type": e.key,
                "description": e.description,
                "payload_version": version,
                "schema_ref": e.schema_ref,
            }
            for e in events.VERSIONS[version].for_scope(filters.scope)
            if e.key != events.PING
        ),
        filters,
        by=("type",),
        key=lambda e: (str(e["type"]),),
    )


@router.get("/webhook-policy", response=PolicyOut, summary="Who may add webhooks")
def webhook_policy(request: HttpRequest) -> dict[str, bool]:
    caller(request)
    return {"project_webhooks": services.project_webhooks_allowed()}


@router.patch("/webhook-policy", response=PolicyOut, summary="Choose who may add webhooks")
def change_webhook_policy(request: HttpRequest, payload: PolicyIn) -> dict[str, bool]:
    """Off: only Org Admins add webhooks, and project webhooks stop sending."""
    me = caller(request)
    require(me, Action.ORG_WEBHOOKS_MANAGE)
    services.set_project_webhooks_allowed(payload.project_webhooks, by=me)
    return {"project_webhooks": services.project_webhooks_allowed()}


# --- Listing and creating ----------------------------------------------------------


@router.get(
    "/projects/{project_id}/webhooks", response=Page[WebhookOut], summary="A project's webhooks"
)
def project_webhooks(
    request: HttpRequest, project_id: UUID, params: Query[PageParams]
) -> dict[str, Any]:
    found = project(caller(request), project_id, Action.PROJECT_WEBHOOKS_MANAGE)
    return page(_with_last(Webhook.objects.filter(project=found)), params)


@router.post(
    "/projects/{project_id}/webhooks",
    response={201: WebhookCreated},
    summary="Add a webhook to a project",
)
def create_project_webhook(
    request: HttpRequest, project_id: UUID, payload: WebhookIn
) -> Status[Webhook]:
    """Iki sends it a ``ping`` at once. The response holds the secret, shown only now."""
    me = caller(request)
    found = project(me, project_id, Action.PROJECT_WEBHOOKS_MANAGE)
    return _created(me, found, payload)


@router.get("/webhooks", response=Page[WebhookOut], summary="The organization's webhooks")
def org_webhooks(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    require(caller(request), Action.ORG_WEBHOOKS_MANAGE)
    return page(_with_last(Webhook.objects.filter(project__isnull=True)), params)


@router.post("/webhooks", response={201: WebhookCreated}, summary="Add an organization webhook")
def create_org_webhook(request: HttpRequest, payload: WebhookIn) -> Status[Webhook]:
    me = caller(request)
    require(me, Action.ORG_WEBHOOKS_MANAGE)
    return _created(me, None, payload)


def _created(me: Any, found: Any, payload: WebhookIn) -> Status[Webhook]:  # noqa: ANN401
    webhook, secret = services.create(
        project=found,
        url=payload.url.strip(),
        description=payload.description,
        chosen=payload.events,
        payload_version=payload.payload_version,
        by=me,
    )
    shown = _with_last(Webhook.objects.filter(pk=webhook.pk)).get()
    shown.new_secret = secret  # type: ignore[attr-defined]
    return Status(201, shown)


@router.get(
    "/project-webhooks",
    response=Page[InventoryOut],
    summary="Every project's webhooks, for Org Admins",
)
def inventory(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    """Where each project's webhooks send (the host), so Org Admins can see where
    data goes and turn any webhook off. Not their addresses or deliveries."""
    require(caller(request), Action.ORG_WEBHOOKS_MANAGE)
    found = Webhook.objects.filter(project__isnull=False).select_related("project", "created_by")
    return page(found, params)


# --- One webhook -----------------------------------------------------------------


@router.get("/webhooks/{webhook_id}", response=WebhookOut, summary="A webhook")
def get_webhook(request: HttpRequest, webhook_id: UUID) -> Webhook:
    return _webhook(request, webhook_id)


@router.patch("/webhooks/{webhook_id}", response=WebhookOut, summary="Change or turn off a webhook")
def patch_webhook(request: HttpRequest, webhook_id: UUID, payload: WebhookPatch) -> Webhook:
    found = _webhook(request, webhook_id, governing=payload.active is not None)
    services.update(
        found,
        by=caller(request),
        url=payload.url.strip() if payload.url is not None else None,
        description=payload.description,
        chosen=payload.events,
        active=payload.active,
        payload_version=payload.payload_version,
    )
    shown = _with_last(Webhook.objects.filter(pk=found.pk)).get()
    if not services.can_manage(caller(request), shown):
        # An Org Admin governing a project's webhook sees only where it sends, as in the
        # inventory: the path and query may carry the receiver's token.
        shown.url = services.display_url(shown.url)
    return shown


@router.delete("/webhooks/{webhook_id}", response={204: None}, summary="Delete a webhook")
def delete_webhook(request: HttpRequest, webhook_id: UUID) -> Status[None]:
    """Its delivery log goes with it."""
    services.delete(_webhook(request, webhook_id), by=caller(request))
    return Status(204, None)


@router.post(
    "/webhooks/{webhook_id}/rotate-secret", response=SecretOut, summary="Rotate the secret"
)
def rotate_secret(request: HttpRequest, webhook_id: UUID) -> dict[str, Any]:
    """A new secret, shown only now. For a day, messages carry signatures from both, so
    you can update your receiver without missing any."""
    secret, expires = services.rotate_secret(_webhook(request, webhook_id), by=caller(request))
    return {"secret": secret, "previous_secret_expires_at": expires}


@router.post(
    "/webhooks/{webhook_id}/ping", response={202: DeliveryOut}, summary="Send a test message"
)
def ping(request: HttpRequest, webhook_id: UUID) -> Status[Delivery]:
    found = _webhook(request, webhook_id)
    if not found.active:
        raise Problem(409, "Turn the webhook on first.", code="refused")
    return Status(202, services.ping(found, by=caller(request)))


# --- Deliveries ----------------------------------------------------------------------


@router.get(
    "/webhooks/{webhook_id}/deliveries",
    response=Page[DeliverySummary],
    summary="What was sent, newest first",
)
def deliveries(
    request: HttpRequest, webhook_id: UUID, filters: Query[DeliveryFilters]
) -> dict[str, Any]:
    """Kept 30 days."""
    found = _webhook(request, webhook_id)
    sent = Delivery.objects.filter(webhook=found).select_related("redelivered_by")
    if filters.status:
        sent = sent.filter(status=filters.status)
    return page(sent, filters, newest_first=True)


@router.get(
    "/webhooks/{webhook_id}/deliveries/{delivery_id}",
    response=DeliveryOut,
    summary="One delivery, with the body sent",
)
def get_delivery(request: HttpRequest, webhook_id: UUID, delivery_id: UUID) -> Delivery:
    return _delivery(_webhook(request, webhook_id), delivery_id)


@router.post(
    "/webhooks/{webhook_id}/deliveries/{delivery_id}/redeliver",
    response={202: DeliveryOut},
    summary="Send a delivery again",
)
def redeliver(request: HttpRequest, webhook_id: UUID, delivery_id: UUID) -> Status[Delivery]:
    """The same message (same webhook-id and body), signed afresh."""
    found = _webhook(request, webhook_id)
    return Status(202, services.redeliver(_delivery(found, delivery_id), by=caller(request)))
