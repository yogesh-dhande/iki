"""The audit log page, for Auditors."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, time, tzinfo
from typing import Any

from django import forms
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import AnonymousUser
from django.db.models import Case, CharField, OuterRef, Q, QuerySet, Subquery, UUIDField, When
from django.db.models.functions import Cast
from django.http import HttpRequest, HttpResponse, QueryDict, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from iki_server.accounts.models import User
from iki_server.api import csvs
from iki_server.api.schemas import agent_out
from iki_server.audit import activity, details, log
from iki_server.audit.models import AuditEvent, Via
from iki_server.core.postgresql import clock
from iki_server.entities import access
from iki_server.entities.models import Entity, Revision
from iki_server.org import permissions
from iki_server.org.models import Project, Team
from iki_server.org.permissions import Action
from iki_server.web import timezones

PAGE_SIZE = 50
ACTIONS = {**log.ACTIONS, **activity.ACTIONS}


class FilterForm(forms.Form):
    action = forms.ChoiceField(
        label="What",
        required=False,
        choices=[
            ("", "Everything"),
            ("Events", sorted(log.ACTIONS.items(), key=lambda item: item[1])),
            ("Record revisions", sorted(activity.ACTIONS.items(), key=lambda item: item[1])),
        ],
    )
    person = forms.CharField(
        label="Who",
        required=False,
        max_length=254,
        help_text="Who did it or who it was about: an email address, or part of one.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    actor = forms.CharField(label="Actor email or ID", required=False, max_length=254)
    record_type = forms.CharField(
        label="Record type",
        required=False,
        max_length=255,
        help_text="An audit target such as project, or a qualified entity type.",
    )
    target = forms.CharField(
        label="Record ID",
        required=False,
        max_length=64,
        help_text="Everything about one thing, such as a worker, by its ID.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    project = forms.ModelChoiceField(
        label="Project", required=False, queryset=Project.objects.order_by("name")
    )
    team = forms.ModelChoiceField(
        label="Team",
        required=False,
        queryset=Team.objects.order_by("name"),
        help_text="Everything about one team, such as who joined or left it.",
    )
    via = forms.ChoiceField(label="Through", required=False, choices=[("", "Any"), *Via.choices])
    agent = forms.CharField(
        label="Agent",
        required=False,
        max_length=255,
        help_text="An app’s client ID: what it did for anyone.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    grant = forms.UUIDField(
        label="Grant",
        required=False,
        help_text="One person’s grant to an app: everything it did with it.",
        widget=forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
    )
    since = forms.DateField(
        label="From", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    until = forms.DateField(
        label="Until", required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    #: The zone the dates are days in, so a link finds the same events for anyone.
    tz = forms.CharField(required=False, widget=forms.HiddenInput)

    def __init__(self, data: QueryDict | None, *, zone: tzinfo) -> None:
        name = timezones.zone_name(zone)
        if data is not None:
            # The zone the page used, whatever the address asked for.
            data = data.copy()
            data["tz"] = name
        super().__init__(data, initial={"tz": name})
        self.zone = zone
        self.fields["since"].help_text = f"From the start of that day, in {name}."
        self.fields["until"].help_text = f"To the end of that day, in {name}."


def _visible_to(user: User | AnonymousUser, events: QuerySet[AuditEvent]) -> QuerySet[AuditEvent]:
    # The Auditor role gives access to the log. Seeing discussion still requires its record.
    # Audit targets can be arbitrary strings. Cast only canonical record IDs so
    # comment visibility can look up a record's UUID index, even on a mixed page.
    target = Case(
        When(
            target_id__regex=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$",
            then=Cast("target_id", UUIDField()),
        ),
        output_field=UUIDField(),
    )
    # A scalar lookup keeps the record ID bound to the audit row. PostgreSQL can
    # otherwise turn EXISTS into a hashed list of all readable records and links.
    readable = access.visible(user).filter(pk=OuterRef("record_target")).values("pk")[:1]
    return events.alias(record_target=target, readable_target=Subquery(readable)).filter(
        ~Q(action__startswith="comment.") | Q(readable_target__isnull=False)
    )


def _filtered(form: FilterForm) -> tuple[QuerySet[AuditEvent], QuerySet[Revision]]:
    events = AuditEvent.objects.select_related("project", "team", "agent", "actor")
    changes = activity.revisions()
    if not form.is_valid():
        return events.none(), changes.none()
    data: dict[str, Any] = form.cleaned_data
    if data["action"]:
        events = events.filter(action=data["action"])
        changes = (
            changes.filter(kind=data["action"].removeprefix("revision."))
            if data["action"] in activity.ACTIONS
            else changes.none()
        )
    if actor := data["actor"]:
        actor_id = _uuid(actor)
        changes = (
            changes.filter(user_id=actor_id)
            if actor_id
            else changes.filter(
                Q(user_email__iexact=actor) | Q(user_email="", user__email__iexact=actor)
            )
        )
        events = (
            events.filter(actor_id=actor_id)
            if actor_id
            else events.filter(actor_label__iexact=actor)
        )
    if kind := data["record_type"]:
        if kind != "entity":
            changes = changes.filter(entity__type=kind)
        records = Entity.objects.filter(type=kind).values_list(Cast("pk", CharField()), flat=True)
        events = events.filter(Q(target_type=kind) | Q(target_type="entity", target_id__in=records))
    if target := data["target"].strip():
        events = events.filter(target_id=target)
        changes = changes.filter(entity_id=pk) if (pk := _uuid(target)) else changes.none()
    if data["person"]:
        changes = changes.filter(
            Q(user_email__icontains=data["person"])
            | Q(user_email="", user__email__icontains=data["person"])
        )
        events = events.filter(
            Q(actor_label__icontains=data["person"]) | Q(target_label__icontains=data["person"])
        )
    if place := data["project"]:
        changes = changes.filter(
            Q(project=place) | Q(project__isnull=True, entity__owner_project=place)
        )
        events = events.filter(
            Q(project=place)
            | Q(
                project__isnull=True,
                action__in=log.SPANNING_PROJECTS,
                data__projects__contains=[str(place.pk)],
            )
        )
    if data["team"]:
        events = events.filter(team=data["team"])
        changes = changes.filter(
            Q(project__team=data["team"])
            | Q(project__isnull=True, entity__owner_project__team=data["team"])
        )
    if data["via"]:
        events = events.filter(via=data["via"])
        changes = changes.filter(via=data["via"])
    if data["agent"]:
        events = events.filter(agent__client_id=data["agent"].strip())
        changes = changes.filter(agent__client_id=data["agent"].strip())
    if data["grant"]:
        events = events.filter(agent__grant=data["grant"])
        changes = changes.filter(agent__grant=data["grant"])
    zone = form.zone
    if data["since"]:
        events = events.filter(occurred_at__gte=datetime.combine(data["since"], time.min, zone))
        changes = changes.filter(created_at__gte=datetime.combine(data["since"], time.min, zone))
    if data["until"]:
        events = events.filter(occurred_at__lte=datetime.combine(data["until"], time.max, zone))
        changes = changes.filter(created_at__lte=datetime.combine(data["until"], time.max, zone))
    return events, changes


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


@login_required
@require_GET
def audit_log(request: HttpRequest) -> HttpResponse:
    permissions.require(request.user, Action.AUDIT_READ)
    zone = timezones.viewer_zone(request)
    form = FilterForm(request.GET or None, zone=zone)
    events, changes = (
        _filtered(form)
        if request.GET
        else (
            AuditEvent.objects.select_related("project", "team", "agent", "actor"),
            activity.revisions(),
        )
    )
    page = list(
        activity.history(
            _visible_to(request.user, events),
            changes,
            before=_uuid(request.GET.get("before")),
            limit=PAGE_SIZE + 1,
        )
    )
    more = len(page) > PAGE_SIZE
    page = page[:PAGE_SIZE]
    query = request.GET.copy()
    query.pop("before", None)
    export_query = query.urlencode()
    if more:
        query["before"] = str(page[-1].pk)
    with timezone.override(zone):
        return render(
            request,
            "audit/log.html",
            {
                "form": form,
                "zone": timezones.zone_name(zone),
                "events": [
                    (
                        event,
                        ACTIONS.get(event.action, event.action),
                        agent_out(event.agent),
                        details.describe(event.action, event.data),
                    )
                    for event in page
                ],
                "revision_actions": activity.ACTIONS,
                "export_query": export_query,
                "older_query": query.urlencode() if more else "",
                "filtered": any(
                    v for k, v in request.GET.items() if k not in {"before", timezones.PARAMETER}
                ),
            },
        )


@login_required
@require_GET
def export(request: HttpRequest) -> HttpResponse | StreamingHttpResponse:
    permissions.require(request.user, Action.AUDIT_READ)
    form = FilterForm(request.GET, zone=timezones.viewer_zone(request))
    if not form.is_valid():
        return HttpResponse("Check the audit log filters.", status=400)
    through = clock.now()
    recorded_through = through.astimezone(UTC).isoformat().replace("+00:00", "Z")
    events, changes = _filtered(form)
    events = _visible_to(request.user, events).filter(occurred_at__lte=through)
    changes = changes.filter(created_at__lte=through)
    name = f"Organization audit log recorded through {recorded_through.replace(':', '-')}.csv"
    filters = {
        key: str(value.pk if isinstance(value, Project) else value)
        for key, value in form.cleaned_data.items()
        if value
    }
    event = log.record(
        "audit.exported",
        actor=request.user,
        data={"file": name, "filters": filters, "through": recorded_through},
    )

    def rows() -> Iterator[list[object]]:
        yield [
            "Event ID",
            "Time (UTC)",
            "Action",
            "Actor ID",
            "Actor",
            "Through",
            "Target type",
            "Target ID",
            "Target",
            "Project ID",
            "Project",
            "Team ID",
            "Team",
            "Request ID",
            "Client IP",
            "OAuth client",
            "Agent ID",
            "Client ID",
            "Grant",
            "MCP session",
            "Agent software",
            "Agent model",
            "Details",
            "Actor name",
            "Current actor name",
            "Current actor email",
            "Current project",
            "Current team",
            "Recorded through (UTC)",
        ]
        for row in activity.history(events.exclude(pk=event.pk), changes):
            yield [
                row.pk,
                row.occurred_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                row.action,
                row.actor_id,
                row.actor_label,
                row.via,
                row.target_type,
                row.target_id,
                row.target_label,
                row.project_id,
                row.project_name,
                row.team_id,
                row.team_name,
                row.request_id,
                row.client_ip,
                row.oauth_client,
                row.agent_id,
                row.agent.client_id if row.agent else "",
                row.agent.grant if row.agent else None,
                row.agent.session if row.agent else "",
                row.agent.software if row.agent else "",
                row.agent.model if row.agent else "",
                json.dumps(row.data, ensure_ascii=False, sort_keys=True),
                row.actor_name,
                row.actor.name if row.actor else "",
                row.actor.email if row.actor else "",
                row.project.name if row.project else "",
                row.team.name if row.team else "",
                recorded_through,
            ]

    return csvs.streamed(request, csvs.chunks(rows()), name)
