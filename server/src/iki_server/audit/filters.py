"""Shared filters for the organization activity page and its CSV."""

import uuid
from datetime import date, datetime, time, tzinfo
from typing import Any

from django import forms
from django.contrib.auth.models import AnonymousUser
from django.db.models import Case, CharField, OuterRef, Q, QuerySet, Subquery, UUIDField, When
from django.db.models.functions import Cast
from django.http import QueryDict

from iki_server.accounts.models import User
from iki_server.audit import activity, log
from iki_server.audit.models import AuditEvent, Via
from iki_server.entities import access
from iki_server.entities.models import Entity, Revision
from iki_server.org.models import Project, Team
from iki_server.web import timezones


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


def visible_to(user: User | AnonymousUser, events: QuerySet[AuditEvent]) -> QuerySet[AuditEvent]:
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


def _by_address(address: str, *, partial: bool) -> Q:
    """Use the recorded address. For history without one, match the people once
    by ID so the database can filter revisions before loading their authors."""
    lookup = "icontains" if partial else "iexact"
    people = User.objects.filter(**{f"email__{lookup}": address}).values("pk")
    return Q(**{f"user_email__{lookup}": address}) | Q(user_email="", user_id__in=people)


def filtered(form: FilterForm) -> tuple[QuerySet[AuditEvent], QuerySet[Revision]]:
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
        actor_id = as_uuid(actor)
        changes = (
            changes.filter(user_id=actor_id)
            if actor_id
            else changes.filter(_by_address(actor, partial=False))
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
        changes = changes.filter(entity_id=pk) if (pk := as_uuid(target)) else changes.none()
    if data["person"]:
        changes = changes.filter(_by_address(data["person"], partial=True))
        events = events.filter(
            Q(actor_label__icontains=data["person"]) | Q(target_label__icontains=data["person"])
        )
    if place := data["project"]:
        changes = changes.filter(project=place)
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
        changes = changes.filter(project__team=data["team"])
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


def described(searches: list[dict[str, str]]) -> list[str]:
    """Each saved search's filters in words, as the form labels them: ``Project: Kinase
    Atlas · From: 1 Dec 2026 (Europe/London)``. Empty where it filters nothing."""
    names: dict[str, dict[str, str]] = {
        "action": {**log.ACTIONS, **activity.ACTIONS},
        "via": {str(value): str(label) for value, label in Via.choices},
    }
    for key, model in (("project", Project), ("team", Team)):
        if wanted := {search[key] for search in searches if search.get(key)}:
            found = model.objects.filter(pk__in=wanted).values_list("pk", "name")
            names[key] = {str(pk): name for pk, name in found}

    def words(key: str, search: dict[str, str]) -> str:
        value = search[key]
        if key in {"since", "until"}:
            day = date.fromisoformat(value)
            return f"{day.day} {day:%b %Y} ({search.get(timezones.PARAMETER) or 'UTC'})"
        return names.get(key, {}).get(value, value)

    return [
        " · ".join(
            f"{field.label}: {words(key, search)}"
            for key, field in FilterForm.base_fields.items()
            if key != timezones.PARAMETER and search.get(key)
        )
        for search in searches
    ]


def as_uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None
