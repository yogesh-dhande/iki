"""Monthly authority a person gives a credential for costly runs (ADR 0050)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_UP, Decimal
from typing import Any
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.audit import log as audit
from iki_server.oauth import access
from iki_server.oauth.models import Consent
from iki_server.oauth.services import AccessToken
from iki_server.org import permissions
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.runs import budgets, catalog, costs, outside, queue
from iki_server.runs.models import CostRecord, Job, ProjectTrigger, RunPreauthorisation
from iki_spec.model import Action

KINDS = (*costs.PRICED_TIERS, "outside_api")


class RunKindDenied(PermissionDenied):
    """The person and credential need a shared project where both may start this kind."""

    detail = "Choose only kinds of run that both you and it may start in a project."


class BudgetOwnerRequired(PermissionDenied):
    """The person who set a budget keeps control of it."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def trigger_key(row: ProjectTrigger) -> str:
    """An enablement ends even if the same Admin turns the same trigger back on."""
    return f"trigger-{row.pk}-{row.enabled_at.timestamp():.6f}"


@dataclass(frozen=True)
class Credential:
    key: str
    label: str
    principal: User
    issued_at: datetime
    client_id: str | None = None
    expires_at: datetime | None = None
    grant: UUID | None = None
    trigger: ProjectTrigger | None = None

    def allows(self, tier: str, project: Project) -> bool:
        if self.trigger and self.trigger.project_id != project.pk:
            return False
        return permissions.can(self.principal, queue.TIER_ACTIONS[tier], project)


def _token(token: Any) -> Credential | None:  # noqa: ANN401 - swappable OAuth token
    client = token.application
    if not client or not client.is_approved or token.expires <= timezone.now():
        return None
    current = access.of(client, token.user, token.scope.split())
    if current is None or "run" not in current.limits.scopes:
        return None
    permissions.limit_to(current.user, current.limits)
    end = token.expires
    if current.consent and current.consent.expires_at:
        end = min(end, current.consent.expires_at)
    return Credential(
        f"token-{token.pk}",
        client.display_name(),
        current.user,
        issued_at=token.created,
        client_id=client.client_id,
        expires_at=end,
        grant=current.consent.grant if current.consent else None,
    )


def _trigger(row: ProjectTrigger) -> Credential:
    assert row.enabled_by is not None  # noqa: S101 - only enabled triggers with an owner
    return Credential(
        trigger_key(row),
        row.trigger,
        row.run_as or row.enabled_by,
        issued_at=row.enabled_at,
        trigger=row,
    )


def credentials(user: User) -> list[Credential]:
    """Available to this person. Token keys contain only the database row ID."""
    from iki_server.runs.approvals import in_person

    if not in_person(user):
        raise PermissionDenied
    found = [
        Credential(
            f"grant-{consent.grant}",
            consent.client.display_name(),
            person,
            issued_at=consent.created_at,
            client_id=consent.client.client_id,
            expires_at=consent.expires_at,
            grant=consent.grant,
        )
        for consent in Consent.objects.filter(user=user).select_related("client")
        if "run" in consent.scope_list and (person := access.under(consent))
    ]
    own = Q(user=user)
    if permissions.can(user, permissions.Action.ORG_MANAGE):
        own |= Q(user=None, application__service_account__isnull=False)
    tokens = AccessToken.objects.filter(own, expires__gt=timezone.now()).select_related(
        "user", "application__service_account"
    )
    found.extend(item for token in tokens if (item := _token(token)))
    triggers = ProjectTrigger.objects.filter(enabled_by=user, enabled=True).select_related(
        "enabled_by", "run_as", "project"
    )
    found.extend(_trigger(row) for row in triggers)
    return found


def _terms(row: RunPreauthorisation) -> dict[str, Any]:
    return {
        "credential": row.credential,
        "amount": str(row.amount),
        "currency": row.currency,
        "kinds": row.kinds,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
    }


@transaction.atomic
def set_budget(
    user: User, key: str, amount: Decimal, kinds: Sequence[str], expires_at: datetime | None
) -> RunPreauthorisation:
    from iki_server.runs.services import launchable_projects

    item = next((c for c in credentials(user) if c.key == key), None)
    if item is None:
        raise PermissionDenied
    if expires_at and (
        timezone.is_naive(expires_at)
        or expires_at <= timezone.now()
        or (item.expires_at and expires_at > item.expires_at)
    ):
        raise Refused(
            "Choose a future time with a time zone, no later than the credential expires."
        )
    if not kinds or set(kinds) - set(KINDS) or amount <= 0:
        raise Refused("Choose a positive monthly amount and at least one kind of run.")
    projects = launchable_projects(user)
    for kind in kinds:
        tier = "backend" if kind == "outside_api" else kind
        if not any(item.allows(tier, p) for p in projects[tier]):
            raise RunKindDenied(RunKindDenied.detail)
    code = budgets.currency()
    if not code:
        raise Refused("Set prices for this deployment before setting a run budget.")
    terms = {
        "authorised_by": user,
        "amount": amount,
        "currency": code,
        "kinds": sorted(set(kinds)),
        "expires_at": expires_at or item.expires_at,
    }
    row, created = RunPreauthorisation.objects.select_for_update().get_or_create(
        credential=key, defaults=terms
    )
    before = None
    if not created:
        if row.authorised_by_id != user.pk:
            raise BudgetOwnerRequired("Only the person who set this budget can change it.")
        if row.currency != code:
            raise Refused(
                "The deployment’s currency has changed. Check the prices before continuing."
            )
        if row.revoked_at is None:
            before = _terms(row)
        for field, value in terms.items():
            setattr(row, field, value)
        row.revoked_at = None
        row.save()
    audit.record(
        "run.preauthorisation_changed" if before else "run.preauthorisation_set",
        actor=user,
        target=row,
        data={"before": before, "after": _terms(row)},
    )
    return row


@transaction.atomic
def revoke(user: User, key: str) -> None:
    from iki_server.runs.approvals import in_person

    if not in_person(user):
        raise PermissionDenied
    row = (
        RunPreauthorisation.objects.select_for_update()
        .filter(credential=key, authorised_by=user, revoked_at=None)
        .first()
    )
    if row is None:
        raise BudgetOwnerRequired("Only the person who set this budget can revoke it.")
    row.revoked_at = timezone.now()
    row.save(update_fields=["revoked_at"])
    audit.record("run.preauthorisation_revoked", actor=user, target=row, data=_terms(row))


def usage(row: RunPreauthorisation, now: datetime) -> tuple[Decimal, Decimal]:
    """This month's actual spending and the remaining reservations of unfinished runs."""
    _, start, end = budgets.month_of(now)
    # Read reservations first. A run finishing between reads must still count
    # until its final cost is visible.
    pending = list(row.runs.filter(finished_at=None).values_list("pk", "reserved_cost"))
    charged = budgets.ongoing(Job.objects.filter(run__preauthorisation=row), row.currency, now)
    records = (
        CostRecord.objects.filter(
            run__preauthorisation=row,
            currency=row.currency,
            ended_at__gte=start,
            ended_at__lt=end,
        )
        .values("run_id")
        .annotate(total=Sum("amount"))
    )
    for record in records:
        charged[record["run_id"]] += record["total"] or Decimal(0)
    reserved = Decimal(0)
    for key, estimate in pending:
        reserved += max(Decimal(0), (estimate or Decimal(0)) - charged[key])
    return sum(charged.values(), Decimal(0)), reserved


@dataclass(frozen=True)
class Balance:
    """This UTC month's spending against a pre-authorisation."""

    month: date
    spent: Decimal
    reserved: Decimal
    remaining: Decimal


def balance(row: RunPreauthorisation, now: datetime) -> Balance:
    spent, reserved = usage(row, now)
    remaining = max(Decimal(0), row.amount - spent - reserved)
    return Balance(budgets.month_of(now)[0], spent, reserved, remaining)


def estimate(action: Action, currency: str) -> Decimal | None:
    """Use the usual run estimate, or the timeout price for a new action."""
    machine = costs.estimate(action)
    if machine:
        if machine["currency"] != currency:
            return None
        typical = machine["typical"]
        amount = Decimal(str(typical or machine["timeout_cost"]))
    elif action.tier in costs.PRICED_TIERS:
        return None
    else:
        typical, _ = costs.typical_cost(action, currency)
        amount = typical or Decimal(0)
    if action.apis:
        uses = outside.used(action)
        if len(uses) != len(action.apis):
            return None
        prices = catalog.compute().prices
        calls = Decimal(0)
        for _, api in uses:
            price = prices.get(api.qualified_name)
            if not price or price.currency != currency:
                return None
            if price.per_call:
                calls += Decimal(str(price.per_call))
            elif not typical:
                return None
        # A historical total already includes the run's API calls.
        if not typical:
            amount += calls
    return amount.quantize(Decimal("1e-9"), rounding=ROUND_UP) if amount > 0 else None


@dataclass(frozen=True)
class Coverage:
    authority: RunPreauthorisation | None = None
    estimate: Decimal | None = None
    reason: str = ""
    refer_to: User | None = None


def _live(key: str, user: User) -> Credential | None:
    if key.startswith("trigger-"):
        row = (
            ProjectTrigger.objects.filter(
                pk=key.removeprefix("trigger-").rsplit("-", 1)[0], enabled=True
            )
            .select_related("enabled_by", "run_as")
            .first()
        )
        if row and row.enabled_by and key == trigger_key(row):
            return _trigger(row)
    elif key.startswith("token-"):
        token = (
            AccessToken.objects.filter(pk=key.removeprefix("token-"))
            .select_related("user", "application__service_account")
            .first()
        )
        if token and (item := _token(token)):
            agent = audit.current_agent_info()
            if agent and item.grant == agent.grant and item.principal.pk == user.pk:
                return item
    return None


def cover(user: User, project: Project, action: Action, runs: int) -> Coverage:
    """Lock until the launch commits its runs and their reservations, or rolls back."""
    key = audit.current_credential()
    if not key:
        return Coverage()
    keys = [key]
    agent = audit.current_agent_info()
    if key.startswith("token-") and agent and agent.grant:
        keys.append(f"grant-{agent.grant}")
    rows = (
        RunPreauthorisation.objects.select_for_update(of=("self",))
        .select_related("authorised_by")
        .filter(credential__in=keys)
        .order_by("credential")
    )
    by_key = {row.credential: row for row in rows}
    # An explicit token budget takes precedence over the wider grant, even when spent.
    row = next((by_key[k] for k in keys if k in by_key), None)
    if row is None:
        return Coverage()

    def wait(reason: str) -> Coverage:
        # A service account cannot decide. Ask the person who set its budget.
        return Coverage(
            reason=reason, refer_to=row.authorised_by if user.is_service_account else None
        )

    now = timezone.now()
    item = _live(key, user)
    if not item or row.revoked_at or (row.expires_at and row.expires_at <= now):
        return wait("The pre-authorisation has ended.")
    person = row.authorised_by
    if not (
        person.is_active
        and not person.is_service_account
        and item.principal.pk == user.pk
        and item.allows(action.tier, project)
        and permissions.can(person, queue.TIER_ACTIONS[action.tier], project)
    ):
        return wait("The pre-authorisation no longer covers this project.")
    required = {action.tier} if action.tier in costs.PRICED_TIERS else set()
    if action.apis:
        required.add("outside_api")
    if not required or not required.issubset(row.kinds):
        return wait("This kind of run needs a person's approval.")
    cost = estimate(action, row.currency)
    if cost is None:
        return wait("Iki can’t estimate this run in the budget’s currency.")
    used, reserved = usage(row, now)
    if used + reserved + cost * runs > row.amount:
        left = budgets.money(max(Decimal(0), row.amount - used - reserved), row.currency)
        likely = budgets.money(cost * runs, row.currency)
        return wait(
            "This launch would exceed the pre-authorised monthly budget. "
            f"After spending and reservations, {left} remains this month. "
            f"The estimated cost is {likely}."
        )
    return Coverage(row, cost)
