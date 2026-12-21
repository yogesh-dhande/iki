"""Pages for OAuth apps: the Org Admin's app list and approvals, and each person's
authorized apps."""

from datetime import timedelta
from typing import Any
from uuid import UUID

from django.contrib import messages
from django.db.models import Count, QuerySet
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from iki_server.accounts.models import User
from iki_server.oauth import services
from iki_server.oauth.forms import DelegationForm
from iki_server.oauth.models import Approval, Client, Consent
from iki_server.oauth.scopes import SCOPES, ordered
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.org.views import _user, page, refusals
from iki_server.runs.preauthorisation_pages import RunBudgets
from iki_server.web import timezones


def _people_apps() -> QuerySet[Client]:
    """Apps people sign in to: everything except service-account credentials."""
    return Client.objects.filter(service_account__isnull=True).annotate(
        people=Count("consents", distinct=True)
    )


@page("GET", "POST")
@refusals
def org_apps(request: HttpRequest) -> HttpResponse:
    permissions.require(request.user, Action.ORG_MANAGE)
    me = _user(request)
    if request.method == "POST":
        if request.POST.get("action") == "policy":
            required = request.POST.get("require_approval") == "on"
            services.set_requires_approval(required, by=me)
            messages.success(
                request,
                "New apps now wait for an Org Admin’s approval."
                if required
                else "New apps can now be used without approval.",
            )
        return redirect(request.path)
    apps = _people_apps().order_by("-requested_at", "-created")
    return render(
        request,
        "oauth/org_apps.html",
        {
            "pending": apps.filter(approval=Approval.PENDING),
            "approved": apps.filter(approval=Approval.APPROVED),
            "blocked": apps.filter(approval=Approval.BLOCKED),
            "requires_approval": services.requires_approval(),
            "requested_count": apps.filter(
                approval=Approval.PENDING, requested_by__isnull=False
            ).count(),
        },
    )


@page("GET", "POST")
@refusals
def org_app(request: HttpRequest, client_id: int) -> HttpResponse:
    permissions.require(request.user, Action.ORG_MANAGE)
    me = _user(request)
    client = get_object_or_404(_people_apps(), pk=client_id)
    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("approve", "block"):
            services.set_approval(
                client, Approval.APPROVED if action == "approve" else Approval.BLOCKED, by=me
            )
            verb = "Approved" if action == "approve" else "Blocked"
            messages.success(request, f"{verb} {client.display_name()}.")
        return redirect(request.path)
    consents = (
        Consent.objects.filter(client=client)
        .select_related("user")
        .prefetch_related("projects")
        .order_by("user__name", "user__email")
    )
    return render(
        request,
        "oauth/org_app.html",
        {
            "client": client,
            "consents": consents,
            "redirect_uris": client.redirect_uris.split(),
            "scope_descriptions": SCOPES,
        },
    )


@page("GET", "POST")
@refusals
def my_apps(request: HttpRequest) -> HttpResponse:
    me = _user(request)
    consents = (
        Consent.objects.filter(user=me)
        .select_related("client__service_account")
        .prefetch_related("projects")
        .order_by("client__name")
    )
    if request.method == "POST" and request.POST.get("action") == "revoke":
        consent = get_object_or_404(consents, pk=request.POST.get("consent"))
        services.revoke_consent(consent, by=me)
        if consent.is_delegation:
            messages.success(request, f"{consent.client.display_name()} can no longer act for you.")
        else:
            messages.success(
                request, f"Revoked {consent.client.display_name()}’s access. It’s signed out."
            )
        return redirect(request.path)
    everything = list(consents)
    # Each app that may start runs: its grant's monthly run budget, in brief (ADR 0050).
    grants = [c for c in RunBudgets.of(me) if c.key.startswith("grant-")]
    by_grant = {b.credential.grant: b for b in RunBudgets(request, me, grants).shown()}
    for consent in everything:
        consent.run_budget = by_grant.get(consent.grant)  # type: ignore[attr-defined]
    return render(
        request,
        "oauth/my_apps.html",
        {
            "consents": [c for c in everything if not c.is_delegation],
            "delegations": [c for c in everything if c.is_delegation],
            "can_delegate": not me.is_service_account and services.delegable().exists(),
            "scope_descriptions": SCOPES,
        },
    )


def _delegable_for(me: User) -> QuerySet[Client]:
    if me.is_service_account:
        raise Http404
    return services.delegable().order_by("service_account__name", "name")


@page("GET")
def delegable(request: HttpRequest) -> HttpResponse:
    """The agents a person may let act for them: credentials Org Admins allowed to."""
    me = _user(request)
    credentials = _delegable_for(me)
    current = set(Consent.objects.filter(user=me).values_list("client_id", flat=True))
    return render(
        request,
        "oauth/delegable.html",
        {"credentials": [(c, c.pk in current) for c in credentials]},
    )


@page("GET", "POST")
def delegate(request: HttpRequest, client_id: int) -> HttpResponse:
    """Lets a service account's credential act for the person (ADR 0073)."""
    from iki_server.oauth.views import my_projects

    me = _user(request)
    client = get_object_or_404(_delegable_for(me), pk=client_id)
    account = client.service_account
    assert account is not None  # noqa: S101 - delegable credentials have one
    offered = ordered(client.allowed_scopes.split())
    current = services.consent_for(me, client)
    latest = services.latest_delegation_day()
    initial: dict[str, Any] = {
        "granted": current.scope_list if current else [s for s in offered if s == "read"],
        "access": "all" if current and current.all_projects else "chosen",
        "projects": list(current.projects.all()) if current else [],
        "until": min(latest, timezone.localdate() + timedelta(days=DEFAULT_DELEGATION_DAYS)),
    }
    form = DelegationForm(request.POST or None, initial=initial, latest=latest)
    # Projects both can see: elsewhere it could do nothing for them.
    both = my_projects(me).filter(pk__in=permissions.visible_projects(account).values("pk"))
    form.setup_choices(offered, both)
    if request.method == "POST" and form.is_valid():
        try:
            consent = services.delegate(
                me,
                client,
                services.Grant(
                    scopes=list(form.cleaned_data["granted"]),
                    all_projects=form.cleaned_data["access"] == "all",
                    projects=list(form.cleaned_data["projects"]),
                ),
                expires_at=services.end_of(form.cleaned_data["until"]),
            )
        except Refused as refusal:
            form.add_error(refusal.field if refusal.field in form.fields else None, str(refusal))
        else:
            messages.success(
                request,
                f"{client.display_name()} can act for you until "
                f"{form.cleaned_data['until']:%-d %b %Y}. Give its operator the grant ID below.",
            )
            return redirect(f"{reverse('oauth:my_apps')}#grant-{consent.grant}")
    return render(
        request,
        "oauth/delegate.html",
        {
            "client": client,
            "account": account,
            "form": form,
            "current": current,
            "has_projects": both.exists(),
            "scope_descriptions": SCOPES,
        },
    )


#: How long a new delegation lasts unless the person chooses otherwise.
DEFAULT_DELEGATION_DAYS = 30

#: Events a page of a grant's activity shows.
GRANT_PAGE = 50


@page("GET", "POST")
@refusals
def my_grant(request: HttpRequest, grant: UUID) -> HttpResponse:
    """What an app did for the person with one of their grants (ADR 0072), revoked or
    not: their own events only. While it may start runs, its monthly run budget, and each
    of its current tokens' (ADR 0050)."""
    from iki_server.audit import activity
    from iki_server.audit.log import ACTIONS
    from iki_server.audit.models import Agent, AuditEvent

    me = _user(request)
    events = AuditEvent.objects.filter(actor=me, agent__grant=grant).select_related(
        "project", "agent"
    )
    current = Consent.objects.filter(user=me, grant=grant).select_related("client").first()
    changes = activity.revisions().filter(user=me, agent__grant=grant)
    if current is None and not events.exists() and not changes.exists():
        raise Http404  # not theirs, or it never did anything
    runs = current is not None and "run" in current.scope_list
    budgets = RunBudgets(request, me, [c for c in RunBudgets.of(me) if runs and c.grant == grant])
    if request.method == "POST":
        answer = budgets.post()
        if answer is not None or not budgets.refused:
            return answer or redirect(request.path)
    listed = budgets.shown()
    if current is not None:
        app = current.client.display_name()
    else:
        first = Agent.objects.filter(grant=grant).order_by("first_seen_at").first()
        app = first.client_name if first is not None else ""
    try:
        before = UUID(request.GET["before"]) if request.GET.get("before") else None
    except ValueError:
        before = None
    shown = list(activity.history(events, changes, before=before, limit=GRANT_PAGE + 1))
    older = str(shown[GRANT_PAGE - 1].pk) if len(shown) > GRANT_PAGE else ""
    shown = shown[:GRANT_PAGE]
    with timezone.override(timezones.viewer_zone(request)):
        return render(
            request,
            "oauth/my_grant.html",
            {
                "app": app,
                "grant": grant,
                "current": current is not None,
                "runs": runs,
                "grant_budget": next((b for b in listed if b.kind == "grant"), None),
                "token_budgets": [b for b in listed if b.kind == "token"],
                "currency": budgets.currency,
                "events": [
                    (e, ACTIONS.get(e.action, activity.ACTIONS.get(e.action, e.action)))
                    for e in shown
                ],
                "revision_actions": activity.ACTIONS,
                "older": older,
            },
        )
