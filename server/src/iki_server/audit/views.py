"""The audit log page, for Auditors."""

import uuid
from datetime import tzinfo

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from iki_server.accounts.models import User
from iki_server.api.schemas import agent_out
from iki_server.audit import activity, details, exports, log
from iki_server.audit.filters import FilterForm, as_uuid, described, filtered, visible_to
from iki_server.audit.models import AuditEvent
from iki_server.entities import record_exports
from iki_server.entities.models import RecordExport, RecordExportState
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


def _zone(request: HttpRequest, query: QueryDict) -> tzinfo:
    return timezones.zone_named(query.get("tz")) or timezones.viewer_zone(request)


def _page(
    request: HttpRequest,
    query: QueryDict,
    made: RecordExport | None = None,
    *,
    problem: str = "",
    status: int = 200,
) -> HttpResponse:
    """The log, with an export's state above it, or the ``problem`` that stopped one."""
    zone = _zone(request, query)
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
    files = exports.kept(_auditor(request), but=made)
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
                **_state(made, problem),
                "files": list(
                    zip(files, described([file.search or {} for file in files]), strict=True)
                ),
                "now": timezone.now(),
                "most_waiting": record_exports.MOST_WAITING,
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
            status=status,
        )


def _state(made: RecordExport | None, problem: str = "") -> dict[str, object]:
    """What ``audit/_export.html`` shows of an export."""
    query = exports.filters_of(made) if made is not None else QueryDict()
    return {
        "activity_export": made,
        "export_held": made is not None and exports.held_past_expiry(made),
        "export_again": query.urlencode(),
        "export_filtered": any(v for k, v in query.items() if k != timezones.PARAMETER),
        "problem": problem,
    }


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def export(request: HttpRequest) -> HttpResponse:
    by = _auditor(request)
    if request.method == "GET":
        # Where signing in again after a POST leads, and the address of a page that says
        # why there's no file: back to the log, with the same filters.
        return redirect(f"{reverse('audit:audit_log')}?{request.GET.urlencode()}".rstrip("?"))
    form = FilterForm(request.GET, zone=timezones.viewer_zone(request))
    if not form.is_valid():
        return _page(request, request.GET, status=400)
    if not storage.configured():
        return _page(request, request.GET, problem="storage", status=503)
    try:
        made = exports.start(by, form)
    except record_exports.TooMany:
        response = _page(request, request.GET, problem="waiting", status=429)
        response["Retry-After"] = "60"
        return response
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
    """The log as the file filters it, under the file's state; or with ``?state``, the
    state alone, which the page asks for until the file is ready (iki.js)."""
    made = _mine(request, pk)
    query = exports.filters_of(made)
    if "state" in request.GET:
        with timezone.override(_zone(request, query)):
            return render(request, "audit/_export.html", _state(made))
    return _page(request, query, made)


@login_required
@require_GET
@never_cache
def export_download(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    made = _mine(request, pk)
    try:
        return redirect(exports.download_url(made))
    except Refused:
        # A file that isn't there says so in its state. One that is holds discussion of a
        # record its requester can no longer read.
        problem = "discussion" if made.state == RecordExportState.READY else ""
        return _page(request, exports.filters_of(made), made, problem=problem, status=409)
