"""Web-session management of monthly run pre-authorisations (ADR 0050)."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from django.http import HttpRequest
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status

from iki_server.api.common import caller
from iki_server.api.pagination import PageParams, page_sorted
from iki_server.api.schemas import Page, PersonRef
from iki_server.runs import budgets, preauthorisations
from iki_server.runs.models import RunPreauthorisation

router = Router(tags=["runs"])
Kind = Literal["container", "vm", "outside_api"]


class PreauthorisationIn(Schema):
    amount: Decimal = Field(gt=0, lt=Decimal("1e12"), decimal_places=2)
    expires_at: datetime | None = Field(None, description="At most the credential’s own lifetime.")
    kinds: list[Kind] = Field(
        default=["container", "vm", "outside_api"],
        description="All applicable kinds must be included. Outside APIs include agreement "
        "to send data to approved, priced APIs.",
    )


class PreauthorisationOut(Schema):
    id: UUID
    authorised_by: PersonRef
    amount: float
    currency: str
    kinds: list[Kind]
    expires_at: datetime | None
    month: date
    spent: float
    reserved: float
    remaining: float


class RunCredentialOut(Schema):
    credential: str = Field(description="A server-issued reference. Use it in the budget URL.")
    kind: Literal["token", "grant", "trigger"]
    label: str
    client_id: str | None = Field(description="The public OAuth client ID for a token or grant.")
    issued_at: datetime = Field(description="When the token, grant or trigger enablement began.")
    grant: UUID | None
    project: UUID | None
    expires_at: datetime | None
    currency: str | None
    preauthorisation: PreauthorisationOut | None


def _out(row: RunPreauthorisation) -> dict[str, Any]:
    now = timezone.now()
    spent, reserved = preauthorisations.usage(row, now)
    return {
        "id": row.pk,
        "authorised_by": row.authorised_by,
        "amount": float(row.amount),
        "currency": row.currency,
        "kinds": row.kinds,
        "expires_at": row.expires_at,
        "month": budgets.month_of(now)[0],
        "spent": float(spent),
        "reserved": float(reserved),
        "remaining": float(max(Decimal(0), row.amount - spent - reserved)),
    }


@router.get(
    "/run-preauthorisations",
    response=Page[RunCredentialOut],
    summary="Run budgets for your tokens, grants and triggers",
)
def list_run_preauthorisations(request: HttpRequest, params: Query[PageParams]) -> dict[str, Any]:
    """In the web app, list live credentials and their monthly budgets, including reservations."""
    user = caller(request)
    found = page_sorted(
        preauthorisations.credentials(user), params, by=("credential",), key=lambda c: (c.key,)
    )
    rows = RunPreauthorisation.objects.filter(
        credential__in=[c.key for c in found["items"]], authorised_by=user, revoked_at=None
    ).select_related("authorised_by")
    current = {r.credential: _out(r) for r in rows}
    currency = budgets.currency()
    return {
        **found,
        "items": [
            {
                "credential": c.key,
                "kind": c.key.partition("-")[0],
                "label": c.label,
                "client_id": c.client_id,
                "issued_at": c.issued_at,
                "grant": c.grant,
                "project": c.trigger.project_id if c.trigger else None,
                "expires_at": c.expires_at,
                "currency": currency,
                "preauthorisation": current.get(c.key),
            }
            for c in found["items"]
        ],
    }


@router.put(
    "/run-preauthorisations/{credential}",
    response=PreauthorisationOut,
    summary="Set or change a monthly run budget",
)
def set_run_preauthorisation(
    request: HttpRequest, credential: str, payload: PreauthorisationIn
) -> dict[str, Any]:
    """In person, authorise automatic launches within this amount each UTC calendar month."""
    return _out(
        preauthorisations.set_budget(
            caller(request), credential, payload.amount, payload.kinds, payload.expires_at
        )
    )


@router.delete(
    "/run-preauthorisations/{credential}",
    response={204: None},
    summary="Revoke a run pre-authorisation",
)
def revoke_run_preauthorisation(request: HttpRequest, credential: str) -> Any:  # noqa: ANN401
    preauthorisations.revoke(caller(request), credential)
    return Status(204, None)
