"""The audit log page, for Auditors."""

import uuid

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from iki_server.accounts.models import User
from iki_server.api.schemas import agent_out
from iki_server.audit import activity, details, exports, log
from iki_server.audit.filters import FilterForm, as_uuid, filtered, visible_to
from iki_server.audit.models import AuditEvent
from iki_server.entities import record_exports
from iki_server.entities.models import RecordExport
from iki_server.files import storage
from iki_server.org import permissions
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.web import timezones

PAGE_SIZE = 50
ACTIONS = {**log.ACTIONS, **activity.ACTIONS}


def _auditor(request: HttpRequest) -> User:
    by = request.user
    if not isinstance(by, User):
        raise PermissionDenied
    permissions.require(by, Action.AUDIT_READ)
    return by


@login_required
@require_GET
def audit_log(request: HttpRequest) -> HttpResponse:
    _auditor(request)
    return _page(request, request.GET)


def _page(request: HttpRequest, query: QueryDict, made: RecordExport | None = None) -> HttpResponse:
    zone = timezones.zone_named(query.get("tz")) or timezones.viewer_zone(request)
    form = FilterForm(query or None, zone=zone)
    events, changes = (
        filtered(form)
        if query
        else (
            AuditEvent.objects.select_related("project", "team", "agent", "actor"),
            activity.revisions(),
        )
    )
    page = list(
        activity.history(
            visible_to(request.user, events),
            changes,
            before=as_uuid(query.get("before")),
            limit=PAGE_SIZE + 1,
        )
    )
    more = len(page) > PAGE_SIZE
    page = page[:PAGE_SIZE]
    query = query.copy()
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
                "activity_export": made,
                "export_held": made is not None and exports.held_past_expiry(made),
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
                    v for k, v in query.items() if k not in {"before", timezones.PARAMETER}
                ),
            },
        )


@login_required
@require_POST
@never_cache
def export(request: HttpRequest) -> HttpResponse:
    by = _auditor(request)
    form = FilterForm(request.GET, zone=timezones.viewer_zone(request))
    if not form.is_valid():
        return HttpResponse("Check the audit log filters.", status=400)
    if not storage.configured():
        return HttpResponse(str(storage.NotConfigured()), status=503)
    try:
        made = exports.start(by, form)
    except record_exports.TooMany as error:
        return HttpResponse(str(error), status=429, headers={"Retry-After": "60"})
    return redirect("audit:export_status", pk=made.pk)


def _mine(request: HttpRequest, pk: uuid.UUID) -> RecordExport:
    by = _auditor(request)
    return get_object_or_404(
        RecordExport.objects.defer("references"),
        pk=pk,
        requested_by=by,
        format=record_exports.ACTIVITY,
    )


@login_required
@require_GET
@never_cache
def export_status(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    made = _mine(request, pk)
    return _page(request, exports.filters_of(made), made)


@login_required
@require_GET
@never_cache
def export_download(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    made = _mine(request, pk)
    try:
        return redirect(exports.download_url(made))
    except Refused as error:
        return HttpResponse(str(error), status=409)
