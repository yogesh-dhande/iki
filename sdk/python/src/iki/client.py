"""The client: one deployment, as one person, through the REST API (``/api/v1``)."""

from __future__ import annotations

import builtins
import csv
import io
import os
import platform
import re
import threading
import time
import warnings
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from importlib import metadata
from itertools import islice
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, Unpack, cast
from urllib.parse import quote
from uuid import uuid4

import httpx2

from iki import auth
from iki._posts import POSTS
from iki.errors import (
    IkiError,
    ImportFailed,
    NotSignedIn,
    RunFailed,
    Stale,
    TimedOut,
    Unreachable,
    from_response,
)
from iki.preconditions import if_match, if_none_match_any

# Qualified action names contain the plugin's namespace and name.
_CREATES = re.compile(
    "|".join(
        re.sub(r"\{\w+\}", "[^/]+", path.replace("{name}", "[^/]+(?:/[^/]+)?")) for path in POSTS
    )
)

if TYPE_CHECKING:
    import pandas as pd

    from iki.file_types import FileFilters, FileSort, FileWithUses
    from iki.schema import (
        ActionOut,
        AliquotsOut,
        AmountMovedOut,
        AmountOut,
        ApiCallOut,
        AssignOut,
        AttemptLogOut,
        BackupHealthOut,
        BudgetOut,
        CollectedFileOut,
        CollectionAcquisitionOut,
        CollectionFlagOut,
        CollectionLinkOut,
        CollectionLinkTarget,
        CollectionPreviewEntryOut,
        CollectionPreviewPage,
        CollectionRuleConfig,
        CollectionRuleControl,
        CollectionRuleOut,
        CollectionRuleVersionOut,
        ContentUrlOut,
        CostSummaryOut,
        CreatedOut,
        DrawPurpose,
        EligibleReviewerOut,
        EntityOut,
        EntitySearchOut,
        EntityTypeOut,
        EntryOut,
        FileCountOut,
        FileOut,
        FileRowOut,
        GraphOut,
        IkiIdConfirmationIn,
        InspectionDetailOut,
        InspectionOut,
        InspectionPickIn,
        IntakeOut,
        MakingOut,
        MeOut,
        MovementOut,
        NotebookAutosaveIn,
        NotebookCaptureCheckIn,
        NotebookCaptureOut,
        NotebookCaptureSource,
        NotebookCaptureSubmitIn,
        NotebookCheckpointIn,
        NotebookChildOut,
        NotebookCopyPreview,
        NotebookDraftOut,
        NotebookEditOut,
        NotebookEntrySummaryOut,
        NotebookMentionOut,
        NotebookProtocolCreatedOut,
        NotebookProtocolIn,
        NotebookProtocolOut,
        NotebookProtocolPatch,
        NotebookReferenceOut,
        NotebookResultColumnsOut,
        NotebookSavedEditOut,
        NotebookStartFromIn,
        NotebookStartOut,
        NotebookTemplateChanges,
        NotebookTemplateEdition,
        NotebookTemplateEditionRow,
        NotebookTemplateIn,
        NotebookTemplateOut,
        NotebookTemplatePatch,
        NotebookTemplateRevision,
        NotebookTemplateSummary,
        NotebookUsedByOut,
        NotificationOut,
        OriginOut,
        PreviewRowOut,
        ProjectOut,
        ProjectRef,
        ProtocolPublicationIn,
        ProtocolRunOut,
        ProtocolStepIn,
        ProtocolVersionIn,
        ProtocolVersionOut,
        ProtocolVersionPatch,
        ProtocolVersionSummary,
        RegistrationOut,
        RequestOut,
        ReviewAssignmentOut,
        ReviewAssignmentsOut,
        RevisionDetailOut,
        RevisionOut,
        RunArtifactOut,
        RunAttemptOut,
        RunOut,
        SavedMappingOut,
        ServiceOut,
        SettingsOut,
        SheetEditCheckOut,
        SheetEditRowOut,
        SheetEditSaveOut,
        SignatureOut,
        SignaturesOut,
        SignatureVerificationOut,
        SpreadsheetImportOut,
        TeamDetailOut,
        TeamMemberOut,
        TeamOut,
        TeamRosterPreviewOut,
        UsagePageOut,
        WalkItemOut,  # noqa: F401 - Walk's items, named in its base as a string
        WatchOut,
        WorkerFleetOut,
        WorkItemOut,
    )

__all__ = ["ApiDeprecationWarning", "Client", "Results", "Walk"]


class ApiDeprecationWarning(DeprecationWarning):
    """The server marks this operation deprecated in its OpenAPI document."""


_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
#: Runs in these states have ended.
FINISHED = frozenset({"succeeded", "failed", "cancelled", "timed_out", "rejected", "declined"})
#: Retries of a request the API asked to wait for (429, or 503 while it restarts).
_RETRIES = 4
_LONGEST_WAIT = 60.0
#: What a proxy or Iki answers while Iki, or its database, can't be reached.
_UNAVAILABLE = frozenset({502, 503, 504})


def _version() -> str:
    try:
        return metadata.version("ikisci")
    except metadata.PackageNotFoundError:
        return "0+unknown"


class _Name(str):
    """A name in a plugin, such as ``iki/protein.Protein``: :func:`_path` keeps its ``/``."""

    __slots__ = ()


def _escape(value: str | int) -> str:
    if isinstance(value, _Name):
        # ``namespace/name.Thing`` goes as it is, as the API's own links write it. Anything
        # else is escaped whole, so it can't reach another endpoint.
        segments = value.split("/")
        if len(segments) == 2 and all(s and s not in (".", "..") for s in segments):
            return "/".join(quote(s, safe="") for s in segments)
    return quote(str(value), safe="")


#: An amount: ``(12.5, "uL")``, or a mapping with its ``value`` and ``unit``. A value may be
#: a string or a ``Decimal``, to be exact.
type Quantity = tuple[Decimal | str | float, str] | Mapping[str, Any]


def _quantity(q: Quantity) -> dict[str, Any]:
    if isinstance(q, Mapping):
        return {"value": str(q["value"]), "unit": q["unit"]}
    value, unit = q
    return {"value": str(value), "unit": unit}


def _path(template: str, **parts: str | int) -> str:
    """An API path, each part escaped, so a value can't reach another endpoint. A name
    (:class:`_Name`) keeps the ``/`` between its namespace and the rest."""
    return template.format(**{k: _escape(v) for k, v in parts.items()})


class Results[T]:
    """The items a list or search finds, fetched a page at a time as you go through
    them. Iterate over it, or call ``list()`` on it; ``to_pandas()`` makes a DataFrame.
    """

    def __init__(
        self,
        fetch: Callable[[str | None], Mapping[str, Any]],
        frame: Callable[[list[T]], pd.DataFrame] | None = None,
    ) -> None:
        self._fetch = fetch
        self._frame = frame

    def __iter__(self) -> Iterator[T]:
        return self._iterate()

    def _iterate(self, before_page: Callable[[], None] | None = None) -> Iterator[T]:
        cursor: str | None = None
        while True:
            if before_page is not None:
                before_page()
            page = self._fetch(cursor)
            yield from cast("list[T]", page["items"])
            cursor = page.get("next_cursor")
            if not cursor:
                return

    def first(self) -> T | None:
        """The first item, or None: fetches one page at most."""
        return next(iter(self), None)

    def to_pandas(self, limit: int | None = None) -> pd.DataFrame:
        """Everything it finds (or the first `limit`), as a DataFrame."""
        items = list(islice(self, None if limit is None else max(0, limit)))
        from iki import frames

        return self._frame(items) if self._frame else frames.records(items)


#: Items per page, as the API's own default: every list takes ``limit`` (1-100).
DEFAULT_LIMIT = 50


def _pages[T](
    client: Client,
    path: str,
    params: Mapping[str, Any] | None = None,
    *,
    limit: int = DEFAULT_LIMIT,
    frame: Callable[[builtins.list[T]], pd.DataFrame] | None = None,
) -> Results[T]:
    """A collection the API pages (ADR 0291), read a page of ``limit`` at a time."""
    sent = {**(params or {}), "limit": limit}
    return Results(lambda c: client.request("GET", path, params={**sent, "cursor": c}), frame)


class Client:
    """Iki, as you: ``iki.Client()`` uses your sign-in (see ``iki.login``), or
    a fixed ``IKI_TOKEN`` at ``IKI_URL``. For a service account, set ``IKI_ISSUER``,
    ``IKI_CLIENT_ID`` and ``IKI_CLIENT_SECRET``, or pass ``issuer``, ``client_id`` and
    ``client_secret``. Use ``scopes`` to request a subset of the credential's scopes.

    Its parts follow the API: ``entities``, ``entries``, ``types``, ``projects``, ``actions``,
    ``runs``, ``files``, ``spreadsheets``, ``work``, ``signatures`` and ``inspections``.
    For anything else, ``request`` calls the API directly.

    An AI agent using it may say what model it is, ``agent_model="claude-opus-5-5"``
    (or ``IKI_AGENT_MODEL``): what it changes then records that, as the agent's own word.
    """

    def __init__(
        self,
        url: str | None = None,
        *,
        token: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        issuer: str | None = None,
        scopes: Sequence[str] | None = None,
        timeout: float = 30.0,
        store: auth.Store | None = None,
        transport: httpx2.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        agent_model: str | None = None,
    ) -> None:
        self._store = store or auth.Store()
        deployment = url or os.environ.get("IKI_URL")
        if token is None and client_id is None and client_secret is None:
            token = os.environ.get("IKI_TOKEN") or None
            client_id = os.environ.get("IKI_CLIENT_ID")
            client_secret = os.environ.get("IKI_CLIENT_SECRET")
            # A command's --url may select a deployment, never the recipient of a stored secret.
            if client_id is not None or client_secret is not None:
                issuer = issuer or os.environ.get("IKI_ISSUER") or os.environ.get("IKI_URL")
        elif client_id is not None or client_secret is not None:
            issuer = issuer or deployment
        self._token = token
        self._credentials: auth.Credentials | None = None
        self._basic: httpx2.BasicAuth | None = None
        self._renew_at = 0.0
        self._scope = ""
        self._auth_lock = threading.Lock()
        if any(value is not None for value in (issuer, client_id, client_secret, scopes)):
            if token or not client_id or not client_secret:
                raise NotSignedIn(
                    "Provide both IKI_CLIENT_ID and IKI_CLIENT_SECRET without a token."
                )
            if not issuer:
                raise NotSignedIn("Set IKI_ISSUER to the Iki deployment issuing the token.")
            self.url = auth.normalize_url(issuer)
            if deployment and auth.normalize_url(deployment) != self.url:
                raise NotSignedIn("Client credentials can only be used at their issuer.")
            if scopes is not None:
                if not scopes or isinstance(scopes, str) or any(not s.strip() for s in scopes):
                    raise IkiError("Give one or more client credentials scopes.")
                self._scope = " ".join(scopes)
            self._basic = httpx2.BasicAuth(client_id, client_secret)
        else:
            chosen = deployment or auth.remembered_url(self._store.directory)
            if not chosen:
                raise NotSignedIn(
                    "Which Iki? Run iki.login('https://iki.example.com'), or use iki login."
                )
            self.url = auth.normalize_url(chosen)
            if self._token is None:
                self._credentials = self._store.load(self.url)
                if self._credentials is None:
                    raise NotSignedIn(
                        f"You're not signed in to {self.url}: run iki.login() or iki login."
                    )
        self._sleep = sleep
        model = agent_model or os.environ.get("IKI_AGENT_MODEL")
        self._http = httpx2.Client(
            base_url=self.url,
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            headers={
                "User-Agent": f"ikisci/{_version()} python/{platform.python_version()}",
                "Accept": "application/json",
                **({"Iki-Agent-Model": model} if model else {}),
            },
        )
        self.entities = Entities(self)
        self.notebooks = Notebooks(self)
        self.entries = Entries(self)
        self.types = Types(self)
        self.projects = Projects(self)
        self.teams = Teams(self)
        self.actions = Actions(self)
        self.runs = Runs(self)
        self.files = Files(self)
        self.spreadsheets = Spreadsheets(self)
        self.costs = Costs(self)
        self.work = Work(self)
        self.review_assignments = ReviewAssignments(self)
        self.signatures = Signatures(self)
        self.inspections = Inspections(self)
        self.notifications = Notifications(self)

    # --- The connection -------------------------------------------------------------

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"<iki.Client {self.url}>"

    def _access_token(self, rejected: str | None = None) -> str:
        # A concurrent request may already have replaced the rejected token.
        if self._basic is None and self._token:
            return self._token
        with self._auth_lock, auth.contacting_issuer():
            if self._credentials is not None:
                if self._credentials.access_token == rejected or self._credentials.expiring():
                    self._credentials = auth.renew(self._http, self._credentials, self._store)
                return self._credentials.access_token
            if self._basic is not None and (
                self._token == rejected or time.monotonic() >= self._renew_at
            ):
                self._renew_at = 0.0
                self._token, self._renew_at = auth.client_grant(
                    self._http, self._basic, self._scope
                )
            if not self._token:
                raise NotSignedIn("No access token supplied.")
            return self._token

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,  # noqa: ANN401 - JSON
        headers: Mapping[str, str] | None = None,
    ) -> Any:  # noqa: ANN401 - JSON
        """Calls ``/api/v1`` + `path` and returns its JSON, or raises an ``ApiError``.

        A 401 allows one renewal. Up to four waits of at most one minute each are shared
        by a 429, and, on GET, HEAD or a submission with its ``Idempotency-Key``, by a 502,
        503, 504 or a connection failure; a submission also waits on ``in_progress``.
        """
        response = self._send(method, path, params=params, json=json, headers=headers)
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,  # noqa: ANN401
        headers: Mapping[str, str] | None = None,
    ) -> httpx2.Response:
        query = {k: _param(v) for k, v in (params or {}).items() if v is not None}
        key = next((v for h, v in (headers or {}).items() if h.lower() == "idempotency-key"), None)
        if key is None and method.upper() == "POST" and _CREATES.fullmatch(path):
            key = str(uuid4())
            headers = {**(headers or {}), "Idempotency-Key": key}
        # A read, and a submission under its key, come to the same however often they're
        # sent: Iki answers a key it has seen with what it made (ADR 0414, ADR 0432).
        read = method.upper() in ("GET", "HEAD")
        repeatable = read or key is not None
        # Encoded once, so every attempt sends the same bytes under the same key.
        sending = self._http.build_request(
            method, "/api/v1" + path, params=query, json=json, headers=headers
        )
        waits = 0
        renewed = False
        rejected = None
        while True:
            token = self._access_token(rejected)
            rejected = None
            request = httpx2.Request(
                method,
                sending.url,
                headers=sending.headers,
                content=sending.content,
                extensions=sending.extensions,
            )
            request.headers["Authorization"] = f"Bearer {token}"
            try:
                response = self._http.send(request)
            except httpx2.TransportError:
                if not repeatable or waits >= _RETRIES:
                    message = f"Could not reach {self.url} for {method}."
                    if key is not None:
                        message += (
                            f" Send it again with Idempotency-Key {key} to learn whether"
                            " Iki made it."
                        )
                    raise Unreachable(message, idempotency_key=key) from None
                self._sleep(2.0**waits)
                waits += 1
                continue
            if "Deprecation" in response.headers:
                message = f"{method} {request.url.path} is deprecated."
                if sunset := response.headers.get("Sunset"):
                    message += f" Support ends {sunset!r}."
                warnings.warn(
                    f"{message} See x-iki-use in /api/v1/openapi.json for the replacement.",
                    ApiDeprecationWarning,
                    stacklevel=2,
                )
            if response.status_code == 401:
                if not renewed and (self._credentials or self._basic):
                    renewed = True
                    rejected = token
                    continue
                advice = "run iki.login() or iki login again."
                if self._basic:
                    advice = "check the client credentials."
                elif self._token:
                    advice = "check IKI_TOKEN."
                raise NotSignedIn(f"{self.url} refused the sign-in: {advice}")
            if response.status_code < 400:
                return response
            try:
                body = response.json()
            except ValueError:
                body = None
            code = body.get("code") if isinstance(body, dict) else None
            delay = _delay(response)
            retry = (
                response.status_code == 429
                or (repeatable and response.status_code in _UNAVAILABLE)
                # The same submission, still running: its answer comes to the same key.
                or (key is not None and response.status_code == 409 and code == "in_progress")
            )
            if retry and waits < _RETRIES and (delay is None or delay <= _LONGEST_WAIT):
                self._sleep(_retry_after(delay, waits))
                waits += 1
                continue
            raise from_response(response.status_code, body, retry_after=delay, idempotency_key=key)

    def me(self) -> MeOut:
        """Who you are, with your organization roles."""
        return cast("MeOut", self.request("GET", "/me"))

    def usage_page(self, cursor: str = "") -> UsagePageOut:
        """Read an immutable page of deployment usage with the usage:read scope."""
        return cast("UsagePageOut", self.request("GET", "/usage", params={"cursor": cursor}))

    def backup_health(self) -> BackupHealthOut:
        """The deployment's latest backup observations and alerts, for organization admins."""
        return cast("BackupHealthOut", self.request("GET", "/backup-health"))

    def worker_fleet(self) -> WorkerFleetOut:
        """The cap and current count of approved self-hosted workers."""
        return cast("WorkerFleetOut", self.request("GET", "/compute/worker-fleet"))

    def set_worker_fleet_limit(self, max_self_hosted: int | None) -> WorkerFleetOut:
        """Set the worker cap as an Organization Admin. None lifts it."""
        return cast(
            "WorkerFleetOut",
            self.request("PUT", "/compute/worker-fleet", json={"max_self_hosted": max_self_hosted}),
        )

    # --- Refs ------------------------------------------------------------------------

    def _project_id(self, project: str | Mapping[str, Any]) -> str:
        if isinstance(project, Mapping):
            return str(project["id"])
        if _UUID.match(project):
            return project
        return str(self.projects.get(project)["id"])

    def _inputs(self, inputs: Mapping[str, Any] | None) -> dict[str, str | list[str]]:
        result: dict[str, str | list[str]] = {}
        for name, value in (inputs or {}).items():
            if isinstance(value, str | Mapping):
                result[name] = _id(value)
            else:
                result[name] = [_id(v) for v in value]
        return result


def _param(value: Any) -> Any:  # noqa: ANN401
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list | tuple):
        return [_param(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    return value


def _delay(response: httpx2.Response) -> int | None:
    text = response.headers.get("Retry-After", "").strip()
    return int(text) if text.isascii() and text.isdecimal() and len(text) <= 15 else None


def _retry_after(delay: int | None, attempt: int) -> float:
    wait = delay if delay is not None else 2.0**attempt
    return min(max(wait, 0.5), _LONGEST_WAIT)


class _Part:
    def __init__(self, client: Client) -> None:
        self._client = client


class Entities(_Part):
    """Entities: search, read, create, change, archive."""

    def search(
        self,
        type: str | None = None,
        *,
        project: str | Mapping[str, Any] | None = None,
        q: str | None = None,
        where: Mapping[str, Any] | None = None,
        sort: str | Sequence[str] | None = None,
        collection: str | None = None,
        run: str | None = None,
        archived: bool | None = False,
        exact_type: bool = False,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[EntitySearchOut]:
        """Entities you can read, a page at a time.

        `type` includes its subtypes unless `exact_type`. `where` is a condition, as
        the API takes it::

            iki.entities.search(
                "iki/protein.Protein",
                project="kinase-atlas",
                where={"field": "length", "op": "gte", "value": 300},
                sort="-created_at",
            ).to_pandas()

        Combine conditions with ``{"all": [...]}``, ``{"any": [...]}`` or
        ``{"not": ...}``. `archived` is False by default; None finds both. `run` finds
        what a run wrote: a spreadsheet import's records, say. A hit's
        ``notebook_matches`` gives the matching excerpts from its notebook.

        What plugins' rules caught (ADR 0127): ``held``, what a rule holds for review,
        and ``breaks``, what breaks a rule it was saved before, by the rule's name or by
        any rule (``is_set``). Each says why in its ``holds`` and ``breaches``, and a
        DataFrame's ``held`` and ``breaks`` columns name the rules::

            iki.entities.search(
                "iki/oligo.OligoLot",
                where={"field": "held", "op": "eq", "value": "mass_within_tolerance"},
            ).to_pandas()[["held", "measured_mass"]]
        """
        client = self._client
        body: dict[str, Any] = {
            "type": type,
            "project": client._project_id(project) if project is not None else None,
            "q": q,
            "where": dict(where) if where is not None else None,
            "sort": [sort] if isinstance(sort, str) else sort,
            "collection": collection,
            "run": run,
            "archived": archived,
            "exact_type": exact_type,
            "limit": limit,
        }
        body = {k: v for k, v in body.items() if v is not None}

        def fetch(cursor: str | None) -> Mapping[str, Any]:
            return cast(
                "Mapping[str, Any]",
                client.request("POST", "/entities/search", json={**body, "cursor": cursor}),
            )

        from iki import frames

        return Results(fetch, lambda items: frames.entities(items, client.types.get))

    def lookup(
        self,
        type: str | Sequence[str],
        field: str,
        value: str,
        *,
        project: str | Mapping[str, Any] | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[EntityOut]:
        """Find the entities of `type` (one or several, each with its subtypes) whose unique
        `field` equals `value`, with at most one match per readable project, oldest first.
        For example, find a tube by barcode::

            iki.entities.lookup(
                "iki/inventory.Tube", "barcode", "TUBE-0042", project="kinase-atlas"
            ).first()
        """
        client = self._client
        params: dict[str, Any] = {
            "type": [type] if isinstance(type, str) else list(type),
            "field": field,
            "value": value,
        }
        if project is not None:
            params["project"] = client._project_id(project)
        return _pages(client, "/entities/lookup", params, limit=limit)

    def get(self, ref: str, *, project: str | Mapping[str, Any] | None = None) -> EntityOut:
        """An entity, by its ID or HRID (``PRT-000123``). A registry ID such as
        ``CPD-000123`` names a project's record of that entry: when several of your
        projects have one, say whose with `project` (otherwise ``iki.Conflict`` lists
        them)."""
        params = {"project": self._client._project_id(project)} if project is not None else None
        return cast(
            "EntityOut",
            self._client.request("GET", _path("/entities/{ref}", ref=ref), params=params),
        )

    def create(
        self,
        type: str,
        values: Mapping[str, Any],
        *,
        project: str | Mapping[str, Any],
        reason: str = "",
        hold_reason: str = "",
        amount: Quantity | None = None,
    ) -> CreatedOut:
        """A new entity in `project` (its ID or slug). For a type with an identity, it
        registers it: a new identity gets a registry ID (``registered`` true); one
        registered already gets the project a record of that entry; one the project has
        a record of already comes back as it is (``reused`` true).

        Values that break a plugin's rule are refused with ``iki.Invalid``, each of its
        ``errors`` naming the ``rule``. A rule that holds records for review, such as a
        result's specification, refuses with the code ``hold_reason_required`` unless
        you say why in ``hold_reason``: then it's saved, and held until it's reviewed
        (see :meth:`review_hold`). For a type with an amount, ``amount`` is how much
        there is to start with: ``(250, "uL")``."""
        body: dict[str, Any] = {
            "type": type,
            "project": self._client._project_id(project),
            "values": dict(values),
            "reason": reason,
        }
        if hold_reason:
            body["hold_reason"] = hold_reason
        if amount is not None:
            body["amount"] = _quantity(amount)
        return cast("CreatedOut", self._client.request("POST", "/entities", json=body))

    def move(self, ref: str, *, revision: int, reason: str) -> EntityOut:
        """Moves a record of a superseded registry entry to the entry that replaced it,
        with its data, history and runs; the project's records that refer to the old
        entry then refer to the new one, each with the reason. To an entry of another
        type (ADR 0165) it returns the project's new record of it, with the values the
        two types' records share, and archives this one. ``revision`` is the record's you
        read: if it changed since, :class:`iki.Stale` is raised."""
        return cast(
            "EntityOut",
            self._client.request(
                "POST",
                _path("/entities/{ref}/move", ref=ref),
                json={"reason": reason},
                headers=if_match(revision),
            ),
        )

    def update(
        self,
        ref: str,
        values: Mapping[str, Any],
        *,
        revision: int,
        reason: str,
        hold_reason: str = "",
    ) -> EntityOut:
        """Changes values at the revision you read. If a state locks the record and
        ``can["correct"]`` is true, changing a value returns each locking field to its
        state's ``on_edit`` destination. Supply a reason for the return and edit revisions.
        A stale revision raises ``iki.Conflict``. None unsets a field. See :meth:`create`
        for ``hold_reason``."""
        body: dict[str, Any] = {"values": dict(values), "reason": reason}
        if hold_reason:
            body["hold_reason"] = hold_reason
        return self._patch(ref, body, revision)

    def review_hold(
        self, ref: str, hold: str, *, revision: int, review_version: str, reason: str
    ) -> EntityOut:
        """Reviews one of a record's holds (its ``holds``), saying why it may stand: the
        hold is cleared. Use the record's ``revision`` and the hold's ``review_version``
        from the same read. If either changed, it raises ``iki.Conflict``: read it again
        before reviewing. It takes a person with one of the rule's lab roles, other than
        whoever saved what held it, signed in as themselves."""
        return cast(
            "EntityOut",
            self._client.request(
                "POST",
                _path("/entities/{ref}/holds/{hold}/review", ref=ref, hold=hold),
                json={"reason": reason, "review_version": review_version},
                headers=if_match(revision),
            ),
        )

    def archive(self, ref: str, *, revision: int, reason: str) -> EntityOut:
        """Archives an entity: it's kept, with its history, and can't change."""
        return self._patch(ref, {"archived": True, "reason": reason}, revision)

    def restore(self, ref: str, *, revision: int, reason: str) -> EntityOut:
        """Restores an archived entity."""
        return self._patch(ref, {"archived": False, "reason": reason}, revision)

    def set_state(
        self, ref: str, field: str, state: str, *, revision: int, reason: str = ""
    ) -> EntityOut:
        """Sets one of a record's state fields to one of its states, such as ``"status"``
        to ``"approved"``: those its ``can["states"][field]`` lists, with whether you may
        set each and why not. A state needs one of its lab roles in the record's project,
        and may need a ``reason``. Its plugin's guards may refuse it (``iki.Conflict``
        with the code ``guard_refused``, naming the ``guard`` in its problem), as can a
        hold on the record for a state that locks it. ``revision`` is the one you read,
        as for :meth:`update`::

            sample = iki.entities.get("SAM-000012")
            iki.entities.set_state("SAM-000012", "status", "approved", revision=sample["revision"])
        """
        return cast(
            "EntityOut",
            self._client.request(
                "POST",
                _path("/entities/{ref}/states/{field}", ref=ref, field=field),
                json={"state": state, "reason": reason},
                headers=if_match(revision),
            ),
        )

    def hold(self, ref: str, *, revision: int, reason: str, role: str | None = None) -> EntityOut:
        """Puts a record on hold, for a type that can be held: its ``can["hold"]`` says
        whether you may, and as which lab roles (``set_as``). Give ``role`` when you hold
        more than one: it decides who lifts the hold. While it's held it can't be drawn
        from, transferred, split or booked, as its type's hold says. A record on hold
        already raises ``iki.Conflict`` with the code ``already_on_hold``. ``revision`` as
        for :meth:`update`::

            vial = iki.entities.get("TUB-000123")
            iki.entities.hold(
                "TUB-000123",
                revision=vial["revision"],
                reason="2–8 °C fridge alarmed at 14 °C for 3 h; held pending QA assessment.",
                role="iki/lab_roles.qa",
            )
        """
        body: dict[str, Any] = {"reason": reason}
        if role is not None:
            body["role"] = role
        return cast(
            "EntityOut",
            self._client.request(
                "POST",
                _path("/entities/{ref}/hold", ref=ref),
                json=body,
                headers=if_match(revision),
            ),
        )

    def lift_hold(self, ref: str, *, revision: int, reason: str) -> EntityOut:
        """Lifts a record's hold, with why: it needs a lab role that lifts a hold set as
        that one (its ``hold["lifted_by"]``; ``can["hold"]["lift"]`` says whether you
        may). A record that isn't on hold raises ``iki.Conflict`` with the code
        ``not_on_hold``. Lifting it changes nothing else."""
        return cast(
            "EntityOut",
            self._client.request(
                "POST",
                _path("/entities/{ref}/hold/lift", ref=ref),
                json={"reason": reason},
                headers=if_match(revision),
            ),
        )

    def take(self, ref: str, field: str, *, revision: int, reason: str = "") -> EntityOut:
        """Assigns you a record nobody is assigned, in an assignment field limited to one
        of your lab roles: those its ``can["take"]`` lists. ``revision`` as for
        :meth:`update`."""
        return cast(
            "EntityOut",
            self._client.request(
                "POST",
                _path("/entities/{ref}/take", ref=ref),
                json={"field": field, "reason": reason},
                headers=if_match(revision),
            ),
        )

    def submit(
        self,
        ref: str,
        service: str | Mapping[str, Any],
        *,
        revision: int,
        reason: str = "",
    ) -> EntityOut:
        """Sends a request to another project's service (ADR 0132), for good: one that
        :meth:`Projects.services` lists for its project. The service can then read it and
        the records its ``sends`` fields name, such as its samples. ``revision`` as for
        :meth:`update`::

            core = iki.projects.services("kinase-atlas", type="iki/requests.Request").first()
            iki.entities.submit("REQ-000003", core["project"], revision=1, reason="Lot 12")
        """
        return cast(
            "EntityOut",
            self._client.request(
                "POST",
                _path("/entities/{ref}/submit", ref=ref),
                json={"service": self._client._project_id(service), "reason": reason},
                headers=if_match(revision),
            ),
        )

    def request(self, ref: str) -> RequestOut:
        """A request's two sides (ADR 0132): who asked and who serves it, what it sent the
        service, and the results that came of it, as far as you can read them.
        Its ``result_releases`` identify the revisions you can read with :meth:`revision`."""
        return cast(
            "RequestOut", self._client.request("GET", _path("/entities/{ref}/request", ref=ref))
        )

    def assign(
        self,
        refs: Sequence[Mapping[str, Any]],
        field: str,
        person: str | None,
        *,
        op: Literal["set", "add", "remove"] = "set",
        reason: str = "",
    ) -> AssignOut:
        """Names `person` (an ID or email address; None to empty it) in assignment field
        `field` of many records at once, each as its own revision. Records that can't
        change (you can't edit them, their state locks them, the person can't be named in
        their project) are left as they are: ``skipped`` says why. Each record must include
        the ID and revision you reviewed. A stale record refuses the entire operation::

            done = iki.entities.assign(late, "analyst", "ana@example.com", reason="Away")
            done["skipped"]
        """
        body = {
            "entities": [str(record["id"]) for record in refs],
            "expected_revisions": {str(record["id"]): record["revision"] for record in refs},
            "field": field,
            "person": person,
            "op": op,
            "reason": reason,
        }
        return cast("AssignOut", self._client.request("POST", "/entities/assign", json=body))

    def _patch(self, ref: str, body: dict[str, Any], revision: int) -> EntityOut:
        return cast(
            "EntityOut",
            self._client.request(
                "PATCH",
                _path("/entities/{ref}", ref=ref),
                json=body,
                headers=if_match(revision),
            ),
        )

    def amount(self, ref: str) -> AmountOut:
        """How much there is of it, for a type with an amount, and the state field that
        holds it (``held_by``), if one does. Values are exact decimal strings."""
        return cast(
            "AmountOut", self._client.request("GET", _path("/entities/{ref}/amount", ref=ref))
        )

    def movements(self, ref: str, *, limit: int = DEFAULT_LIMIT) -> Results[MovementOut]:
        """Its amount's ledger, newest first: each draw, transfer, split and adjustment,
        who made it and why."""
        path = _path("/entities/{ref}/amount/movements", ref=ref)
        return _pages(self._client, path, limit=limit)

    def draw(
        self,
        ref: str,
        amount: Quantity,
        *,
        purpose: DrawPurpose = "routine",
        used_in: str | None = None,
        confirm: str | IkiIdConfirmationIn = "",
        reason: str = "",
    ) -> AmountMovedOut:
        """Draws material for routine use, or for testing with ``purpose="qa_sampling"``.
        QA sampling requires a role the type designates in the source record's project.
        Give the amount in its own unit or one that converts to it. A recorded
        concentration also permits a mass to be drawn by volume or vice versa.
        ``used_in`` identifies the receiving experiment or analysis by ID or HRID.
        Supply the scanned label in ``confirm``. To enter the HRID printed on the tube
        independently, pass ``{"mode": "iki_id", "code": "TUB-000001"}``."""
        body: dict[str, Any] = {"amount": _quantity(amount), "purpose": purpose, "reason": reason}
        if used_in is not None:
            body["used_in"] = used_in
        if confirm:
            body["confirm"] = confirm
        return self._move(ref, "draw", body)

    def transfer(self, ref: str, to: str, amount: Quantity, *, reason: str = "") -> AmountMovedOut:
        """Moves some of it to the record ``to`` (an ID or HRID): pooled, or topped up."""
        body = {"to": to, "amount": _quantity(amount), "reason": reason}
        return self._move(ref, "transfer", body)

    def adjust(
        self, ref: str, amount: Quantity, *, revision: int | None, reason: str
    ) -> AmountMovedOut:
        """Sets how much there is to what it was found to be, saying why. ``revision`` is
        the amount's you read (its ``amount["revision"]``), or None if it had none
        recorded: if it changed since, :class:`iki.Stale` is raised and nothing is
        recorded, so recount it."""
        headers = if_none_match_any() if revision is None else if_match(revision)
        return self._move(
            ref, "adjust", {"amount": _quantity(amount), "reason": reason}, headers=headers
        )

    def aliquot(
        self,
        ref: str,
        count: int,
        each: Quantity,
        *,
        values: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
        reason: str = "",
    ) -> AliquotsOut:
        """Splits it into ``count`` aliquots, each a new record holding ``each`` of it,
        and takes exactly that much from it. ``values``: the aliquots' own, one mapping
        for all or a list, one each::

            iki.entities.aliquot(
                "TUB-000003",
                3,
                (20, "uL"),
                values=[{"name": f"Stock portion {n}"} for n in (1, 2, 3)],
            )
        """
        body: dict[str, Any] = {"count": count, "each": _quantity(each), "reason": reason}
        if values is not None:
            body["values"] = (
                dict(values) if isinstance(values, Mapping) else [dict(v) for v in values]
            )
        return cast(
            "AliquotsOut",
            self._client.request("POST", _path("/entities/{ref}/aliquots", ref=ref), json=body),
        )

    def _move(
        self,
        ref: str,
        how: str,
        body: dict[str, Any],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> AmountMovedOut:
        return cast(
            "AmountMovedOut",
            self._client.request(
                "POST",
                _path("/entities/{ref}/amount/" + how, ref=ref),
                json=body,
                headers=headers,
            ),
        )

    def revisions(
        self,
        ref: str,
        *,
        person: str | None = None,
        field: str | None = None,
        project: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[RevisionOut]:
        """Its revisions, newest first: who changed what, when, how and why."""
        return _pages(
            self._client,
            _path("/entities/{ref}/revisions", ref=ref),
            {"person": person, "field": field, "project": project},
            limit=limit,
        )

    def revision(self, ref: str, number: int) -> RevisionDetailOut:
        """The record's values at that numbered revision, with its changes and provenance."""
        return cast(
            "RevisionDetailOut",
            self._client.request(
                "GET", _path("/entities/{ref}/revisions/{number}", ref=ref, number=number)
            ),
        )

    def provenance(self, ref: str) -> dict[str, Any]:
        """Where each of its values came from: the person, run or import that set it."""
        return cast(
            "dict[str, Any]",
            self._client.request("GET", _path("/entities/{ref}/provenance", ref=ref)),
        )

    def origins(self, ref: str, *, limit: int = DEFAULT_LIMIT) -> Results[OriginOut]:
        """Where runs imported it from, newest first: a database's record (its version,
        link and when it was fetched) or a record in a file."""
        return _pages(self._client, _path("/entities/{ref}/origins", ref=ref), limit=limit)

    def makings(self, ref: str, *, limit: int = DEFAULT_LIMIT) -> Results[MakingOut]:
        """How it was made, one tool at a time (ADR 0106), Iki's own records first:
        ``by`` is ``iki`` for a run that made it, ``source`` for what an imported record
        says."""
        return _pages(self._client, _path("/entities/{ref}/makings", ref=ref), limit=limit)

    def upstream(
        self,
        ref: str,
        *,
        depth: int = 10,
        edges: Sequence[Literal["reference", "run", "file", "aliquot", "transfer", "used"]] = (),
        type: str | Sequence[str] | None = None,
        archived: bool | None = None,
        project: str | Mapping[str, Any] | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Walk:
        """Everything it was derived from that you can read (ADR 0123), nearest first: what
        its references name, what the runs that made it read, and on, up to `depth` edges.
        Each item's ``path`` says how it was reached; ``summary()["hidden"]`` counts trails
        into entities you can't read::

            for item in iki.entities.upstream("SAM-000004"):
                print(item["depth"], item["entity"]["hrid"])
        """
        return self._walk("upstream", ref, depth, edges, type, archived, project, limit)

    def downstream(
        self,
        ref: str,
        *,
        depth: int = 10,
        edges: Sequence[Literal["reference", "run", "file", "aliquot", "transfer", "used"]] = (),
        type: str | Sequence[str] | None = None,
        archived: bool | None = None,
        project: str | Mapping[str, Any] | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Walk:
        """Everything derived from it that you can read (ADR 0123), nearest first: what
        refers to it, what runs made from it, and on: what a stock withdrawal affects::

            iki.entities.downstream("TUB-000001", type="iki/inventory.Tube").to_pandas()
        """
        return self._walk("downstream", ref, depth, edges, type, archived, project, limit)

    def upstream_csv(self, ref: str, **filters: Any) -> builtins.list[dict[str, str]]:  # noqa: ANN401
        """Everything :meth:`upstream` finds at once, as the CSV download has it."""
        return self._walk_csv("upstream", ref, filters)

    def downstream_csv(self, ref: str, **filters: Any) -> builtins.list[dict[str, str]]:  # noqa: ANN401
        """Everything :meth:`downstream` finds at once, as the CSV download has it: the
        impact list."""
        return self._walk_csv("downstream", ref, filters)

    def graph(
        self,
        ref: str,
        *,
        up: int = 3,
        down: int = 3,
        edges: Sequence[Literal["reference", "run", "file", "aliquot", "transfer", "used"]] = (),
    ) -> GraphOut:
        """A few steps each way, with the edges between: to draw."""
        return cast(
            "GraphOut",
            self._client.request(
                "GET",
                _path("/entities/{ref}/graph", ref=ref),
                params={"up": up, "down": down, "edges": builtins.list(edges)},
            ),
        )

    def _params(
        self,
        depth: int,
        edges: Sequence[str],
        type: str | Sequence[str] | None,
        archived: bool | None,
        project: str | Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"depth": depth, "edges": builtins.list(edges)}
        if type is not None:
            params["type"] = [type] if isinstance(type, str) else builtins.list(type)
        if archived is not None:
            params["archived"] = archived
        if project is not None:
            params["project"] = self._client._project_id(project)
        return params

    def _walk(
        self,
        direction: str,
        ref: str,
        depth: int,
        edges: Sequence[str],
        type: str | Sequence[str] | None,
        archived: bool | None,
        project: str | Mapping[str, Any] | None,
        limit: int,
    ) -> Walk:
        client = self._client
        path = _path(f"/entities/{{ref}}/{direction}", ref=ref)
        params = {**self._params(depth, edges, type, archived, project), "limit": limit}
        return Walk(
            lambda c: client.request("GET", path, params={**params, "cursor": c}),
        )

    def _walk_csv(
        self, direction: str, ref: str, filters: Mapping[str, Any]
    ) -> builtins.list[dict[str, str]]:
        params = self._params(
            filters.get("depth", 10),
            filters.get("edges", ()),
            filters.get("type"),
            filters.get("archived"),
            filters.get("project"),
        )
        response = self._client._send(
            "GET", _path(f"/entities/{{ref}}/{direction}.csv", ref=ref), params=params
        )
        return builtins.list(csv.DictReader(io.StringIO(response.text)))


class Notebooks(_Part):
    """Resume, save and checkpoint notebook entries. Use entities for ordinary record edits."""

    def list(
        self,
        project: str,
        *,
        entry_kind: Literal["note", "experiment"] | None = None,
        q: str = "",
        archived: bool = False,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[NotebookEntrySummaryOut]:
        """List project notebook entries and optionally filter to one kind."""
        return _pages(
            self._client,
            _path("/projects/{project}/notebook/entries", project=project),
            {"entry_kind": entry_kind, "q": q, "archived": archived},
            limit=limit,
        )

    def draft(self, ref: str) -> NotebookDraftOut:
        """Resume the entry's latest document and get its revision and draft version."""
        return cast(
            "NotebookDraftOut",
            self._client.request("GET", _path("/notebook-entries/{ref}/draft", ref=ref)),
        )

    def save(self, ref: str, payload: NotebookAutosaveIn, *, revision: int) -> NotebookDraftOut:
        """Autosave an entire ordered body using the revision and edit version you read."""
        return cast(
            "NotebookDraftOut",
            self._client.request(
                "PUT",
                _path("/notebook-entries/{ref}/draft", ref=ref),
                json=payload,
                headers=if_match(revision),
            ),
        )

    def references(
        self,
        ref: str,
        *,
        revision: int | None = None,
        draft: bool = False,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[NotebookReferenceOut]:
        """Resolve a numbered notebook revision's references or the latest saved draft's."""
        return _pages(
            self._client,
            _path("/notebook-entries/{ref}/references", ref=ref),
            {"revision": revision, "draft": draft},
            limit=limit,
        )

    def mentioned_in(
        self, entity_id: str, *, limit: int = DEFAULT_LIMIT
    ) -> Results[NotebookMentionOut]:
        """Find readable notebooks that mention or embed a readable record or file."""
        return _pages(
            self._client,
            _path("/notebook-references/{entity_id}/mentioned-in", entity_id=entity_id),
            limit=limit,
        )

    def used_by(self, ref: str, *, limit: int = DEFAULT_LIMIT) -> Results[NotebookUsedByOut]:
        """Find readable later entries that used the records this entry made, or records
        made from them, with the records each used."""
        return _pages(
            self._client,
            _path("/notebook-entries/{ref}/used-by", ref=ref),
            limit=limit,
        )

    def result_columns(self, ref: str, type: str) -> NotebookResultColumnsOut:
        """Find the fields and input units available to a result table."""
        return cast(
            "NotebookResultColumnsOut",
            self._client.request(
                "GET",
                _path("/notebook-entries/{ref}/result-tables/columns", ref=ref),
                params={"type": type},
            ),
        )

    def check_result_table(self, ref: str, payload: NotebookCaptureCheckIn) -> NotebookCaptureOut:
        """Check unsaved cells and find row and column problems without saving."""
        return cast(
            "NotebookCaptureOut",
            self._client.request(
                "POST",
                _path("/notebook-entries/{ref}/result-tables/check", ref=ref),
                json=payload,
            ),
        )

    def result_table(self, ref: str, block_id: str) -> NotebookCaptureOut:
        """Read submission status and original result revisions for a saved table."""
        return cast(
            "NotebookCaptureOut",
            self._client.request(
                "GET",
                _path(
                    "/notebook-entries/{ref}/result-tables/{block_id}", ref=ref, block_id=block_id
                ),
            ),
        )

    def submit_result_table(
        self, ref: str, block_id: str, payload: NotebookCaptureSubmitIn, *, revision: int
    ) -> NotebookCaptureOut:
        """Submit the saved table, or resume it with the same submission key."""
        return cast(
            "NotebookCaptureOut",
            self._client.request(
                "POST",
                _path(
                    "/notebook-entries/{ref}/result-tables/{block_id}/submit",
                    ref=ref,
                    block_id=block_id,
                ),
                json=payload,
                headers=if_match(revision),
            ),
        )

    def result_source(self, ref: str) -> NotebookCaptureSource:
        """Read the source notebook row for a result record."""
        return cast(
            "NotebookCaptureSource",
            self._client.request("GET", _path("/entities/{ref}/notebook-source", ref=ref)),
        )

    def checkpoint(
        self, ref: str, payload: NotebookCheckpointIn, *, revision: int
    ) -> NotebookDraftOut:
        """Save pending edits in a numbered revision."""
        return cast(
            "NotebookDraftOut",
            self._client.request(
                "POST",
                _path("/notebook-entries/{ref}/checkpoints", ref=ref),
                json=payload,
                headers=if_match(revision),
            ),
        )

    def edits(self, ref: str, *, limit: int = DEFAULT_LIMIT) -> Results[NotebookEditOut]:
        """The entry's autosaves and checkpoints, including their changed block IDs."""
        return _pages(self._client, _path("/notebook-entries/{ref}/edits", ref=ref), limit=limit)

    def edit(self, ref: str, sequence: int) -> NotebookSavedEditOut:
        """Read the preserved document after a particular edit."""
        return cast(
            "NotebookSavedEditOut",
            self._client.request(
                "GET", _path("/notebook-entries/{ref}/edits/{sequence}", ref=ref, sequence=sequence)
            ),
        )

    def children(self, ref: str, *, limit: int = DEFAULT_LIMIT) -> Results[NotebookChildOut]:
        """The current child entries and their review status."""
        return _pages(self._client, _path("/notebook-entries/{ref}/children", ref=ref), limit=limit)

    def copy_preview(
        self, ref: str, revision: int, *, project: str, section_date: str
    ) -> NotebookCopyPreview:
        """Preview reusable content and the current effective protocol, if any."""
        return cast(
            "NotebookCopyPreview",
            self._client.request(
                "GET",
                _path(
                    "/notebook-entries/{ref}/revisions/{number}/copy-preview",
                    ref=ref,
                    number=revision,
                ),
                params={"project": project, "section_date": section_date},
            ),
        )

    def start_from(self, ref: str, revision: int, payload: NotebookStartFromIn) -> NotebookStartOut:
        """Copy reusable content, starting any protocol at its current effective version."""
        return cast(
            "NotebookStartOut",
            self._client.request(
                "POST",
                _path(
                    "/notebook-entries/{ref}/revisions/{number}/start-from",
                    ref=ref,
                    number=revision,
                ),
                json=payload,
            ),
        )

    def protocols(
        self, project: str, *, limit: int = DEFAULT_LIMIT
    ) -> Results[NotebookProtocolOut]:
        """List a project's own and shared protocols."""
        return _pages(self._client, "/notebook-protocols", {"project": project}, limit=limit)

    def protocol(self, ref: str, *, project: str | None = None) -> NotebookProtocolOut:
        """Read a catalogue protocol. Supply the receiving project when shared."""
        return cast(
            "NotebookProtocolOut",
            self._client.request(
                "GET",
                _path("/notebook-protocols/{ref}", ref=ref),
                params={"project": project} if project else None,
            ),
        )

    def create_protocol(self, payload: NotebookProtocolIn) -> NotebookProtocolCreatedOut:
        """Create a protocol in its owning project with its first version's draft, together:
        if either is refused, neither is made."""
        return cast(
            "NotebookProtocolCreatedOut",
            self._client.request("POST", "/notebook-protocols", json=payload),
        )

    def edit_protocol(
        self, ref: str, payload: NotebookProtocolPatch, *, revision: int
    ) -> NotebookProtocolOut:
        """Change a protocol's title or sharing in its owning project."""
        return cast(
            "NotebookProtocolOut",
            self._client.request(
                "PATCH",
                _path("/notebook-protocols/{ref}", ref=ref),
                json=payload,
                headers=if_match(revision),
            ),
        )

    def protocol_versions(
        self, ref: str, *, project: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> Results[ProtocolVersionSummary]:
        """List the owning project's versions or the shared current publication."""
        return _pages(
            self._client,
            _path("/notebook-protocols/{ref}/versions", ref=ref),
            {"project": project} if project else None,
            limit=limit,
        )

    def protocol_version(self, ref: str, *, project: str | None = None) -> ProtocolVersionOut:
        """Read a version's document and publication."""
        return cast(
            "ProtocolVersionOut",
            self._client.request(
                "GET",
                _path("/notebook-protocol-versions/{ref}", ref=ref),
                params={"project": project} if project else None,
            ),
        )

    def draft_protocol_version(self, ref: str, payload: ProtocolVersionIn) -> CreatedOut:
        """Draft a version under the protocol owner's review procedure."""
        return cast(
            "CreatedOut",
            self._client.request(
                "POST", _path("/notebook-protocols/{ref}/versions", ref=ref), json=payload
            ),
        )

    def edit_protocol_version(
        self, ref: str, payload: ProtocolVersionPatch, *, revision: int
    ) -> ProtocolVersionOut:
        """Revise an unsigned version in its owning project."""
        return cast(
            "ProtocolVersionOut",
            self._client.request(
                "PATCH",
                _path("/notebook-protocol-versions/{ref}", ref=ref),
                json=payload,
                headers=if_match(revision),
            ),
        )

    def set_protocol_publication(
        self, ref: str, payload: ProtocolPublicationIn, *, revision: int
    ) -> ProtocolVersionOut:
        """Publish a signed version, or withdraw a publication with a reason."""
        return cast(
            "ProtocolVersionOut",
            self._client.request(
                "POST",
                _path("/notebook-protocol-versions/{ref}/publication", ref=ref),
                json=payload,
                headers=if_match(revision),
            ),
        )

    def start_from_protocol(self, ref: str, payload: NotebookStartFromIn) -> NotebookStartOut:
        """Run an available current effective protocol version."""
        return cast(
            "NotebookStartOut",
            self._client.request(
                "POST", _path("/notebook-protocol-versions/{ref}/start-from", ref=ref), json=payload
            ),
        )

    def protocol_run(self, ref: str, *, revision: int | None = None) -> ProtocolRunOut:
        """Read the immutable method, outcomes and differences at a saved entry revision."""
        return cast(
            "ProtocolRunOut",
            self._client.request(
                "GET",
                _path("/notebook-entries/{ref}/protocol-run", ref=ref),
                params={"revision": revision} if revision is not None else None,
            ),
        )

    def record_protocol_step(
        self, ref: str, step: str, payload: ProtocolStepIn, *, revision: int
    ) -> ProtocolRunOut:
        """Record a required step outcome using the published block ID."""
        return cast(
            "ProtocolRunOut",
            self._client.request(
                "PUT",
                _path(
                    "/notebook-entries/{ref}/protocol-run/steps/{block_id}", ref=ref, block_id=step
                ),
                json=payload,
                headers=if_match(revision),
            ),
        )

    def finish_protocol_steps(self, ref: str, *, revision: int, reason: str = "") -> ProtocolRunOut:
        """Mark pending required steps done together."""
        return cast(
            "ProtocolRunOut",
            self._client.request(
                "POST",
                _path("/notebook-entries/{ref}/protocol-run/finish-steps", ref=ref),
                json={"reason": reason},
                headers=if_match(revision),
            ),
        )

    def templates(
        self,
        project: str,
        *,
        q: str = "",
        show: Literal["in_use", "retired", "archived"] = "in_use",
        limit: int = DEFAULT_LIMIT,
    ) -> Results[NotebookTemplateSummary]:
        """List the templates in use, as their current editions, and drafts the caller can
        see; or with show, the retired templates or archived drafts. Use can_start to select
        one."""
        return _pages(
            self._client,
            "/notebook-templates",
            {"project": project, "q": q, "show": show},
            limit=limit,
        )

    def template(self, ref: str, *, project: str | None = None) -> NotebookTemplateOut:
        """Read a template. Pass the receiving project when shared."""
        return cast(
            "NotebookTemplateOut",
            self._client.request(
                "GET",
                _path("/notebook-templates/{ref}", ref=ref),
                params={"project": project} if project else None,
            ),
        )

    def create_template(self, payload: NotebookTemplateIn) -> NotebookTemplateOut:
        """Draft a blank form as a Template manager, for approval before use."""
        return cast(
            "NotebookTemplateOut", self._client.request("POST", "/notebook-templates", json=payload)
        )

    def edit_template(
        self, ref: str, payload: NotebookTemplatePatch, *, revision: int
    ) -> NotebookTemplateOut:
        """Save a new template revision as a Template manager."""
        return cast(
            "NotebookTemplateOut",
            self._client.request(
                "PATCH",
                _path("/notebook-templates/{ref}", ref=ref),
                json=payload,
                headers=if_match(revision),
            ),
        )

    def create_template_edition(
        self, ref: str, *, revision: int, changes: NotebookTemplateChanges | None = None
    ) -> NotebookTemplateOut:
        """Copy a published edition or legacy template into a separately reviewed draft."""
        return cast(
            "NotebookTemplateOut",
            self._client.request(
                "POST",
                _path("/notebook-templates/{ref}/editions", ref=ref),
                json=changes if changes is not None else {},
                headers=if_match(revision),
            ),
        )

    def template_editions(
        self, ref: str, *, limit: int = DEFAULT_LIMIT
    ) -> Results[NotebookTemplateEditionRow]:
        """List a template's editions you may read, newest first, with which is current."""
        return _pages(
            self._client, _path("/notebook-templates/{ref}/editions", ref=ref), limit=limit
        )

    def template_revisions(
        self, ref: str, *, limit: int = DEFAULT_LIMIT
    ) -> Results[NotebookTemplateRevision]:
        """List the owning project's saved revisions of a template edition."""
        return _pages(
            self._client, _path("/notebook-templates/{ref}/revisions", ref=ref), limit=limit
        )

    def template_revision(
        self, ref: str, revision: int, *, project: str | None = None
    ) -> NotebookTemplateEdition:
        """Read a template revision. A receiving project can read an edition it used."""
        return cast(
            "NotebookTemplateEdition",
            self._client.request(
                "GET",
                _path("/notebook-templates/{ref}/revisions/{number}", ref=ref, number=revision),
                params={"project": project} if project else None,
            ),
        )

    def start_from_template(self, ref: str, payload: NotebookStartFromIn) -> NotebookStartOut:
        """Start an entry using the current approved template edition."""
        return cast(
            "NotebookStartOut",
            self._client.request(
                "POST", _path("/notebook-templates/{ref}/start-from", ref=ref), json=payload
            ),
        )


class Walk(Results["WalkItemOut"]):
    """What :meth:`Entities.upstream` or :meth:`Entities.downstream` finds, a page at a
    time. ``summary()`` has the walk's ``root``, ``total``, ``hidden`` and ``beyond``."""

    def __init__(self, fetch: Callable[[str | None], Mapping[str, Any]]) -> None:
        self._summary: dict[str, Any] | None = None

        def fetching(cursor: str | None) -> Mapping[str, Any]:
            page = fetch(cursor)
            if self._summary is None:
                self._summary = {k: v for k, v in page.items() if k not in ("items", "next_cursor")}
            return page

        from iki import frames

        super().__init__(fetching, frames.walk)

    def summary(self) -> dict[str, Any]:
        """The walk's ``root``, ``direction``, ``depth``, ``total`` (results in every page),
        ``hidden`` (trails into entities you can't read) and ``beyond`` (more past
        ``depth``)."""
        if self._summary is None:
            self._fetch(None)
        return cast("dict[str, Any]", self._summary)


class Work(_Part):
    """What's assigned to you (ADR 0122)."""

    def mine(
        self,
        *,
        project: str | Mapping[str, Any] | Sequence[str | Mapping[str, Any]] | None = None,
        type: str | Sequence[str] | None = None,
        state: Mapping[str, str | Sequence[str]] | None = None,
        sort: Literal["due", "-updated_at"] = "due",
        limit: int = DEFAULT_LIMIT,
    ) -> Results[WorkItemOut]:
        """Everything assigned to you now, across your projects: soonest due first, or
        latest changed. Each has its ``entity``, the ``fields`` naming you and when it's
        ``due``. ``state`` keeps those whose state fields are in these states, by field::

            client = iki.client()
            in_review = {"status": "in_review"}
            for item in client.work.mine(type="iki/samples.ReviewedSample", state=in_review):
                print(item["entity"]["hrid"], item["due"])
        """
        return self._list("/me/work-items", project, type, state, sort, limit)

    def open(
        self,
        *,
        project: str | Mapping[str, Any] | Sequence[str | Mapping[str, Any]] | None = None,
        type: str | Sequence[str] | None = None,
        state: Mapping[str, str | Sequence[str]] | None = None,
        sort: Literal["due", "-updated_at"] = "due",
        limit: int = DEFAULT_LIMIT,
    ) -> Results[WorkItemOut]:
        """Records nobody is assigned that one of your lab roles could take, with
        :meth:`Entities.take`."""
        return self._list("/me/open-work-items", project, type, state, sort, limit)

    def _list(
        self,
        path: str,
        project: str | Mapping[str, Any] | Sequence[str | Mapping[str, Any]] | None,
        type: str | Sequence[str] | None,
        state: Mapping[str, str | Sequence[str]] | None,
        sort: str,
        limit: int,
    ) -> Results[WorkItemOut]:
        client = self._client
        projects = (
            []
            if project is None
            else [project]
            if isinstance(project, str | Mapping)
            else list(project)
        )
        params: dict[str, Any] = {
            "project": [client._project_id(p) for p in projects],
            "type": [type] if isinstance(type, str) else list(type or []),
            # Each state field's states, as field.state (ADR 0125).
            "state": [
                f"{name}.{s}"
                for name, states in (state or {}).items()
                for s in ([states] if isinstance(states, str) else states)
            ],
            "sort": sort,
            "limit": limit,
        }
        return Results(lambda c: client.request("GET", path, params={**params, "cursor": c}))


class Notifications(_Part):
    """Your notifications, how you're told of each kind, and the records you watch
    (ADR 0129). An agent that works for you can read what you were told, and the people
    you asked it to keep an eye on records for."""

    def list(
        self, *, unread: bool | None = None, limit: int = DEFAULT_LIMIT
    ) -> Results[NotificationOut]:
        """Newest first. Each says what it's about (``kind``), who caused it (``actor``,
        and ``agent`` if one acted for them), and the ``entities`` it tells of that you can
        read now."""
        params: dict[str, Any] = {}
        if unread is not None:
            params["unread"] = unread
        return _pages(self._client, "/notifications", params, limit=limit)

    def mark_read(
        self, notification: str | Mapping[str, Any], read: bool = True
    ) -> NotificationOut:
        found = notification["id"] if isinstance(notification, Mapping) else notification
        path = _path("/notifications/{id}", id=str(found))
        return cast("NotificationOut", self._client.request("PATCH", path, json={"read": read}))

    def settings(self) -> SettingsOut:
        """How you're told of each kind: ``email`` (in Iki and by email), ``in_app``, or
        ``off`` (a type's notification its plugin doesn't require), and where a project
        differs."""
        return cast("SettingsOut", self._client.request("GET", "/me/notification-settings"))

    def choose(
        self,
        kinds: Mapping[str, Literal["email", "in_app", "off"] | None] | None = None,
        *,
        project: str | Mapping[str, Any] | None = None,
    ) -> SettingsOut:
        """Chooses how you're told of each kind: everywhere, or in one ``project``, where
        ``None`` follows your choice everywhere again::

            client = iki.client()
            client.notifications.choose({"iki/samples.ReviewedSample.in_review": "in_app"})
            client.notifications.choose(
                {"iki/samples.ReviewedSample.in_review": "off"}, project="stability"
            )
        """
        client = self._client
        if project is None:
            if any(delivery is None for delivery in (kinds or {}).values()):
                raise ValueError("None follows your choice everywhere: it needs a project.")
            body: dict[str, Any] = {"kinds": dict(kinds or {})}
        else:
            chosen = client._project_id(project)
            body = {
                "projects": [
                    {"project": chosen, "kind": kind, "delivery": delivery}
                    for kind, delivery in (kinds or {}).items()
                ]
            }
        return cast("SettingsOut", client.request("PATCH", "/me/notification-settings", json=body))

    def watching(self, entity: str | Mapping[str, Any]) -> WatchOut:
        """Whether you watch the record (``watching``), muted it (``muted``), or neither
        (``default``)."""
        path = _path("/entities/{ref}/watch", ref=_id(entity))
        return cast("WatchOut", self._client.request("GET", path))

    def watch(
        self,
        entity: str | Mapping[str, Any],
        mode: Literal["watching", "muted", "default"] = "watching",
    ) -> WatchOut:
        """Watches the record, mutes it, or goes back to ``default``."""
        path = _path("/entities/{ref}/watch", ref=_id(entity))
        return cast("WatchOut", self._client.request("PUT", path, json={"mode": mode}))


class Entries(_Part):
    """Registry entries (ADR 0115): each identity, registered once, with its registry ID
    (``CPD-000123``), identity, derived values and facts. You read one you have a record
    of; its registry's registrars read and curate them all."""

    def get(self, ref: str) -> EntryOut:
        """An entry, by its ID or HRID, with the records of it in projects you can read."""
        return cast("EntryOut", self._client.request("GET", _path("/entries/{ref}", ref=ref)))

    def revisions(
        self,
        ref: str,
        *,
        person: str | None = None,
        field: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[RevisionOut]:
        """Its revisions, newest first. For changes through projects you can't read,
        only what was set: not who or when."""
        return _pages(
            self._client,
            _path("/entries/{ref}/revisions", ref=ref),
            {"person": person, "field": field},
            limit=limit,
        )

    def add_entity(
        self,
        ref: str,
        project: str | Mapping[str, Any],
        values: Mapping[str, Any] | None = None,
        *,
        reason: str = "",
    ) -> CreatedOut:
        """Gives `project` a record of the entry, with its own `values`, as registering
        the same identity there would."""
        body = {
            "project": self._client._project_id(project),
            "values": dict(values or {}),
            "reason": reason,
        }
        return cast(
            "CreatedOut",
            self._client.request("POST", _path("/entries/{ref}/entities", ref=ref), json=body),
        )

    def curate(
        self, ref: str, values: Mapping[str, Any], *, revision: int, reason: str
    ) -> EntryOut:
        """For its registry's registrars: changes its facts, with a reason, as one
        revision. `revision` is the one you read."""
        return cast(
            "EntryOut",
            self._client.request(
                "PATCH",
                _path("/entries/{ref}", ref=ref),
                json={"values": dict(values), "reason": reason},
                headers=if_match(revision),
            ),
        )

    def supersede(
        self,
        ref: str,
        *,
        revision: int,
        reason: str,
        replacement: str | None = None,
        type: str | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> EntryOut:
        """For its registry's registrars: replaces a mistaken entry, for good, with
        `replacement`, an entry registered already, or with a new entry of its identity as
        `type`, another type of it (ADR 0165), such as a protein complex's chains as the
        antibody they are. `values` are the new entry's: those its `can.supersede_as` names
        for the type. Its holding projects are told, to move their records. `revision` is
        the entry's you read: if it changed since, :class:`iki.Stale` is raised."""
        if (replacement is None) == (type is None):
            raise ValueError("Give the replacement's ID, or the type to register it as.")
        if values is not None and type is None:
            raise ValueError("Values are for a new entry: give its type.")
        body: dict[str, Any] = {"reason": reason}
        if type is None:
            body["replacement"] = replacement
        else:
            body.update(type=type, values=dict(values or {}))
        return cast(
            "EntryOut",
            self._client.request(
                "POST",
                _path("/entries/{ref}/supersede", ref=ref),
                json=body,
                headers=if_match(revision),
            ),
        )


class ReviewAssignments(_Part):
    """The people named to sign the stages of a record's pinned review procedure."""

    def get(self, ref: str, *, project: str | None = None) -> ReviewAssignmentsOut:
        """Read the record's review stages, assignments, and record revision."""
        return cast(
            "ReviewAssignmentsOut",
            self._client.request(
                "GET",
                _path("/entities/{ref}/review-assignments", ref=ref),
                params={"project": project} if project is not None else None,
            ),
        )

    def eligible(
        self,
        ref: str,
        stage: str,
        *,
        q: str = "",
        project: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[EligibleReviewerOut]:
        """People eligible to sign this stage, optionally matching a name or email."""
        return _pages(
            self._client,
            _path("/entities/{ref}/review-assignments/{stage}/eligible", ref=ref, stage=stage),
            {"q": q, **({"project": project} if project is not None else {})},
            limit=limit,
        )

    def assign(
        self,
        ref: str,
        stage: str,
        *,
        assignee: str,
        due_at: datetime,
        revision: int,
        version: int | None,
        reason: str = "",
        project: str | None = None,
    ) -> ReviewAssignmentOut:
        """Name a reviewer. Use the record revision and assignment version from your read,
        or version=None for the first assignment. Changing an assignment requires a reason."""
        return cast(
            "ReviewAssignmentOut",
            self._client.request(
                "PUT",
                _path("/entities/{ref}/review-assignments/{stage}", ref=ref, stage=stage),
                json={
                    "assignee": assignee,
                    "due_at": due_at.isoformat(),
                    "version": version,
                    "reason": reason,
                },
                params={"project": project} if project is not None else None,
                headers=if_match(revision),
            ),
        )

    def my(
        self, *, project: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> Results[ReviewAssignmentOut]:
        """My pending review assignments, earliest due first."""
        return _pages(
            self._client,
            "/me/review-assignments",
            {"project": project} if project is not None else None,
            limit=limit,
        )

    def managed(
        self,
        *,
        status: Sequence[str] = (),
        project: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[ReviewAssignmentOut]:
        """Assignments in the projects whose Admin you are, earliest due first. With
        status=["needs_reassignment"], those waiting for a substitute."""
        return _pages(
            self._client,
            "/review-assignments",
            {
                **({"status": list(status)} if status else {}),
                **({"project": project} if project is not None else {}),
            },
            limit=limit,
        )


class Signatures(_Part):
    """Electronic signatures under 21 CFR Part 11 (ADR 0126): read and checked here, given
    only by a person signing in again in Iki's web app. No token signs."""

    def list(self, ref: str, *, verify: bool = False) -> SignaturesOut:
        """A record's signatures, newest first: each with its manifestation (who, when,
        what it means), the revision and state it signs for, and where it stands. With
        ``verify``, each is checked again: ``["verification"]["valid"]``."""
        return cast(
            "SignaturesOut",
            self._client.request(
                "GET",
                _path("/entities/{ref}/signatures", ref=ref),
                params={"verify": "true" if verify else "false"},
            ),
        )

    def get(self, signature: str) -> SignatureOut:
        """One signature, by its ID, with the document that was signed."""
        return cast(
            "SignatureOut",
            self._client.request("GET", _path("/signatures/{id}", id=signature)),
        )

    def verify(self, signature: str) -> SignatureVerificationOut:
        """Checks a signature again, now: ``["valid"]``, and each check with what it found.
        Anything changed outside Iki since it was signed fails a check."""
        return cast(
            "SignatureVerificationOut",
            self._client.request("GET", _path("/signatures/{id}/verification", id=signature)),
        )


class Inspections(_Part):
    """Readable copies and verifiable packs of frozen record revisions."""

    def start(
        self,
        project: str,
        kind: Literal["copy", "pack"],
        entities: Sequence[InspectionPickIn],
        *,
        reason: str,
        linked: bool = False,
    ) -> InspectionDetailOut:
        """Queue an inspection export. A copy or linked pack takes one record."""
        return cast(
            "InspectionDetailOut",
            self._client.request(
                "POST",
                _path("/projects/{id}/inspection-exports", id=project),
                json={"kind": kind, "entities": list(entities), "linked": linked, "reason": reason},
            ),
        )

    def list(self, project: str, *, limit: int = DEFAULT_LIMIT) -> Results[InspectionOut]:
        """Your inspection exports in a project, newest first."""
        return _pages(
            self._client, _path("/projects/{id}/inspection-exports", id=project), limit=limit
        )

    def get(self, export_id: str) -> InspectionDetailOut:
        """Poll an inspection export you requested: once ready, with what it holds."""
        return cast(
            "InspectionDetailOut",
            self._client.request("GET", _path("/inspection-exports/{id}", id=export_id)),
        )

    def content_url(self, export_id: str) -> ContentUrlOut:
        """Get a short-lived URL and SHA-256 for a ready export. Fetch it without the Iki token."""
        return cast(
            "ContentUrlOut",
            self._client.request(
                "GET", _path("/inspection-exports/{id}/content-url", id=export_id)
            ),
        )


class Types(_Part):
    """The installed entity types."""

    def list(self, *, limit: int = DEFAULT_LIMIT) -> Results[EntityTypeOut]:
        """Every installed type, by name."""
        return _pages(self._client, "/entity-types", limit=limit)

    def get(self, name: str) -> EntityTypeOut:
        """A type, such as ``iki/protein.Protein``: its fields, units and rules."""
        return cast(
            "EntityTypeOut", self._client.request("GET", _path("/entity-types/{n}", n=_Name(name)))
        )


class Teams(_Part):
    """Teams and their rosters. Team and user arguments are IDs."""

    def list(self, *, archived: bool | None = None, limit: int = DEFAULT_LIMIT) -> Results[TeamOut]:
        return _pages(self._client, "/teams", {"archived": archived}, limit=limit)

    def get(self, team: str) -> TeamDetailOut:
        """A team, its identity provider groups and your roster permissions."""
        return cast("TeamDetailOut", self._client.request("GET", _path("/teams/{t}", t=team)))

    def members(self, team: str, *, limit: int = DEFAULT_LIMIT) -> Results[TeamMemberOut]:
        """The team's members and their team roles."""
        return _pages(self._client, _path("/teams/{t}/members", t=team), limit=limit)

    def preview(
        self,
        team: str,
        user: str,
        operation: Literal["add", "remove"],
        *,
        assignment_cursor: str | None = None,
    ) -> TeamRosterPreviewOut:
        """Preview the change to effective project access and named open work."""
        body: dict[str, str] = {"operation": operation}
        if assignment_cursor is not None:
            body["assignment_cursor"] = assignment_cursor
        return cast(
            "TeamRosterPreviewOut",
            self._client.request(
                "POST",
                _path("/teams/{t}/members/{u}/preview", t=team, u=user),
                json=body,
            ),
        )

    def add_member(self, team: str, user: str, *, plan: str | None = None) -> TeamMemberOut:
        """Add an existing person to the team. With a preview's ``plan``, only if it still
        does what that preview showed."""
        return cast(
            "TeamMemberOut",
            self._client.request(
                "PUT",
                _path("/teams/{t}/members/{u}", t=team, u=user),
                params={"plan": plan} if plan is not None else None,
            ),
        )

    def remove_member(self, team: str, user: str, *, plan: str | None = None) -> None:
        """Remove someone from the team. With a preview's ``plan``, only if it still does
        what that preview showed."""
        self._client.request(
            "DELETE",
            _path("/teams/{t}/members/{u}", t=team, u=user),
            params={"plan": plan} if plan is not None else None,
        )

    def set_role(self, team: str, user: str, role: Literal["member", "admin"]) -> TeamMemberOut:
        """Appoint or remove a Team Admin. Requires Org Admin."""
        return cast(
            "TeamMemberOut",
            self._client.request(
                "PUT", _path("/teams/{t}/members/{u}/role", t=team, u=user), json={"role": role}
            ),
        )


class Projects(_Part):
    """Projects you can see."""

    def list(
        self,
        *,
        slug: str | None = None,
        member: bool | None = None,
        archived: bool | None = False,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[ProjectOut]:
        params = {"slug": slug, "member": member, "archived": archived}
        return _pages(self._client, "/projects", params, limit=limit)

    def get(self, project: str) -> ProjectOut:
        """A project, by its ID or its slug (``kinase-atlas``)."""
        if _UUID.match(project):
            return cast(
                "ProjectOut",
                self._client.request("GET", _path("/projects/{id}", id=project)),
            )
        if project and (found := self.list(slug=project, archived=None, limit=1).first()):
            return found
        raise IkiError(f"No project {project!r} that you can see.")

    def costs(
        self,
        project: str,
        *,
        by: str = "action",
        from_: str | date | None = None,
        to: str | date | None = None,
    ) -> CostSummaryOut:
        """What the project's runs cost from `from_` through `to` (days, in UTC; this month
        unless given), by ``action`` or ``template`` (ADR 0070)."""
        found = project if _UUID.match(project) else self.get(project)["id"]
        return cast(
            "CostSummaryOut",
            self._client.request(
                "GET",
                _path("/projects/{id}/costs", id=found),
                params={"by": by, "from": from_, "to": to},
            ),
        )

    def services(
        self,
        project: str,
        *,
        type: str | Sequence[str] | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[ServiceOut]:
        """The projects that take requests from this one (ADR 0132), by name, of one of
        ``type`` if given: where its requests can go, with the request types each takes."""
        found = self._client._project_id(project)
        types = [type] if isinstance(type, str) else list(type or ())
        path = _path("/projects/{id}/services", id=found)
        return _pages(self._client, path, {"type": types}, limit=limit)

    def sent_to(self, project: str, *, limit: int = DEFAULT_LIMIT) -> Results[ProjectRef]:
        """The services a project has sent requests to (ADR 0132), by name."""
        found = self._client._project_id(project)
        return _pages(self._client, _path("/projects/{id}/sent-to", id=found), limit=limit)

    def sent_from(self, project: str, *, limit: int = DEFAULT_LIMIT) -> Results[ProjectRef]:
        """The projects that have sent requests to a service (ADR 0132), by name."""
        found = self._client._project_id(project)
        return _pages(self._client, _path("/projects/{id}/sent-from", id=found), limit=limit)

    def intake(self, project: str) -> IntakeOut:
        """What a project takes as a service (ADR 0132): request types, and who from."""
        found = self._client._project_id(project)
        return cast(
            "IntakeOut", self._client.request("GET", _path("/projects/{id}/intake", id=found))
        )

    def set_intake(
        self,
        project: str,
        *,
        types: Sequence[str],
        from_registry: bool = False,
        projects: Sequence[str | Mapping[str, Any]] = (),
    ) -> IntakeOut:
        """Chooses what a project takes as a service, as its Admin: the request types, from
        every project in its registry or from ``projects`` alone."""
        found = self._client._project_id(project)
        body = {
            "types": builtins.list(types),
            "from_registry": from_registry,
            "projects": [self._client._project_id(p) for p in projects],
        }
        return cast(
            "IntakeOut",
            self._client.request("PUT", _path("/projects/{id}/intake", id=found), json=body),
        )


class Costs(_Part):
    """What runs cost across the organization (ADR 0070), for Compute Admins, Auditors and
    Org Admins. Each run's ``cost`` and each action's ``estimate`` are for anyone who can
    read them."""

    def summary(
        self,
        *,
        by: str = "project",
        from_: str | date | None = None,
        to: str | date | None = None,
    ) -> CostSummaryOut:
        """Totals from `from_` through `to` (days, in UTC; this month unless given), by
        ``project``, ``team``, ``template``, ``action`` or ``tier``."""
        return cast(
            "CostSummaryOut",
            self._client.request(
                "GET", "/compute/costs", params={"by": by, "from": from_, "to": to}
            ),
        )

    def budgets(self, *, limit: int = DEFAULT_LIMIT) -> Results[BudgetOut]:
        """Every budget (ADR 0071), the organization's first, with what's been spent of it
        this month."""
        return _pages(self._client, "/compute/budgets", limit=limit)

    def records(
        self, *, from_: str | date | None = None, to: str | date | None = None
    ) -> builtins.list[dict[str, str]]:
        """Every cost record in the period, oldest first, as the CSV download has them."""
        response = self._client._send(
            "GET", "/compute/costs/records.csv", params={"from": from_, "to": to}
        )
        return builtins.list(csv.DictReader(io.StringIO(response.text)))


class Actions(_Part):
    """The installed actions."""

    def list(self, *, takes: Sequence[str] = (), limit: int = DEFAULT_LIMIT) -> Results[ActionOut]:
        """Every action, by name, or those that take entities of each of the types in
        `takes`."""
        return _pages(self._client, "/actions", {"takes": list(takes)}, limit=limit)

    def get(self, name: str) -> ActionOut:
        """An action, such as ``iki/protein.compute_properties``: its inputs, params,
        effects and where it runs."""
        return cast("ActionOut", self._client.request("GET", _path("/actions/{n}", n=_Name(name))))


class Runs(_Part):
    """Runs of actions: start them, follow them, wait for them."""

    def start(
        self,
        action: str,
        *,
        project: str | Mapping[str, Any],
        inputs: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        reason: str = "",
        reuse: bool = True,
        add_to_project: bool = False,
        labels: Iterable[str] = (),
    ) -> RunOut:
        """Queues a run. `inputs` name entities by ID, HRID or the entity itself:
        ``{"protein": "PRT-000123"}``, or a list for inputs that take many.

        For a deterministic action, an identical run's results are reused when you can
        read one: the run ends at once, with ``reused_from``. ``reuse=False`` runs it.

        A run reads only what's in its project. Inputs from other projects raise an
        :class:`ApiError` with code ``inputs_outside_project`` (its ``problem`` lists
        them in ``entities``), unless ``add_to_project=True`` adds them to it first: its
        members can then read them.

        For a self-hosted action, ``labels`` narrow which machines take it: only one with
        every label, besides the ones the action needs, such as ``["lab-3"]``.

        Costly launches wait for approval in Iki unless a person's monthly
        pre-authorisation covers them. Sending data to an outside API also needs
        an Org Admin's approval for the project (ADR 0130)."""
        client = self._client
        body = {
            "project": client._project_id(project),
            "inputs": client._inputs(inputs),
            "params": dict(params or {}),
            "reason": reason,
            "reuse": reuse,
            "add_to_project": add_to_project,
            "labels": list(labels),
        }
        return cast(
            "RunOut",
            client.request("POST", _path("/actions/{n}/runs", n=_Name(action)), json=body),
        )

    def start_each(
        self,
        action: str,
        entities: Iterable[str | Mapping[str, Any]],
        *,
        each: str,
        project: str | Mapping[str, Any],
        inputs: Mapping[str, Any] | None = None,
        params: Mapping[str, Any] | None = None,
        reason: str = "",
        reuse: bool = True,
        add_to_project: bool = False,
        labels: Iterable[str] = (),
    ) -> builtins.list[RunOut]:
        """Queues one run for each of `entities` as its `each` input, all or none:
        if any can't run, none is queued, and the error says which. Runs identical to
        earlier ones reuse their results, and inputs from other projects need
        `add_to_project`, as for :meth:`start`, as do `labels`."""
        client = self._client
        body = {
            "project": client._project_id(project),
            "each": each,
            "entities": [_id(e) for e in entities],
            "inputs": client._inputs(inputs),
            "params": dict(params or {}),
            "reason": reason,
            "reuse": reuse,
            "add_to_project": add_to_project,
            "labels": list(labels),
        }
        batch = client.request("POST", _path("/actions/{n}/runs/batch", n=_Name(action)), json=body)
        return cast("builtins.list[RunOut]", batch["runs"])

    def get(self, ref: str | Mapping[str, Any]) -> RunOut:
        """A run, by its ID or HRID (``RUN-000045``)."""
        return cast("RunOut", self._client.request("GET", _path("/runs/{r}", r=_ref(ref))))

    def list(
        self,
        *,
        project: str | Mapping[str, Any] | None = None,
        action: str | None = None,
        status: str | None = None,
        workflow_run: str | None = None,
        batch: str | Mapping[str, Any] | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[RunOut]:
        """Runs you can read, newest first. A batch or workflow run (by ID or HRID)
        lists its runs in launch order."""
        client = self._client
        params = {
            "project": client._project_id(project) if project is not None else None,
            "action": action,
            "status": status,
            "workflow_run": workflow_run,
            "batch": _ref(batch) if batch is not None else None,
        }
        from iki import frames

        return _pages(client, "/runs", params, limit=limit, frame=frames.runs)

    def reproduce(self, ref: str | Mapping[str, Any], *, reason: str = "") -> RunOut:
        """Queues a run that does this one again exactly: the same plugin commit, params,
        settings, seed, and inputs at the revisions it read. It writes nothing; once it
        ends, its ``reproduction`` says whether its results match. The same approval rules
        apply as for :meth:`start`."""
        return cast(
            "RunOut",
            self._client.request(
                "POST",
                _path("/runs/{r}/reproduce", r=_ref(ref)),
                json={"reason": reason},
            ),
        )

    def api_calls(
        self, ref: str | Mapping[str, Any], *, limit: int = DEFAULT_LIMIT
    ) -> Results[ApiCallOut]:
        """Its calls to outside APIs, and the polls and cancels of jobs it waited on,
        oldest first, as the egress proxy recorded them (ADR 0130): the model and version
        each answer said answered, the declared parameters and usage, SHA-256 hashes of
        what was sent and answered, and the cost."""
        return _pages(self._client, _path("/runs/{r}/api-calls", r=_ref(ref)), limit=limit)

    def cancel(self, ref: str | Mapping[str, Any], *, reason: str = "") -> RunOut:
        """Cancels a run: at once if it hasn't started, else its worker stops it."""
        return cast(
            "RunOut",
            self._client.request(
                "POST", _path("/runs/{r}/cancel", r=_ref(ref)), json={"reason": reason}
            ),
        )

    def attempts(
        self, ref: str | Mapping[str, Any], *, limit: int = DEFAULT_LIMIT
    ) -> Results[RunAttemptOut]:
        """Its attempts, oldest first: where each ran and how it ended."""
        return _pages(self._client, _path("/runs/{r}/attempts", r=_ref(ref)), limit=limit)

    def artifacts(
        self, ref: str | Mapping[str, Any], *, limit: int = DEFAULT_LIMIT
    ) -> Results[RunArtifactOut]:
        """Files its command wrote that its action keeps, each attempt's, by attempt then
        path, with when each is deleted (ADR 0068). A deleted one keeps its record."""
        return _pages(self._client, _path("/runs/{r}/artifacts", r=_ref(ref)), limit=limit)

    def download_artifact(
        self,
        ref: str | Mapping[str, Any],
        path: str,
        to: str | os.PathLike[str],
        *,
        attempt: int | None = None,
    ) -> str:
        """Saves the artifact at `path` (such as ``alignment.txt``) at `to`, and returns
        where; the latest attempt's, unless you name one. Its checksum is checked. Once its
        retention is over, it's gone: Iki answers 410."""
        run = _ref(ref)
        kept = [a for a in self.artifacts(run) if a["path"] == path]
        if attempt is not None:
            kept = [a for a in kept if a["attempt"] == attempt]
        if not kept:
            raise IkiError(f"{run} kept no artifact {path}.")
        found = max(kept, key=lambda a: a["attempt"])
        return _download(
            self._client,
            _path("/runs/{r}/artifacts/{a}/content", r=run, a=found["id"]),
            name=found["name"],
            sha256=found["sha256"],
            to=to,
            what=path,
        )

    def log(self, ref: str | Mapping[str, Any], *, attempt: int | None = None) -> str:
        """What an attempt printed (the latest, unless you name one)."""
        run = _ref(ref)
        number = attempt or max((a["attempt"] for a in self.attempts(run)), default=1)
        path = _path("/runs/{r}/attempts/{n}/log", r=run, n=number)
        text, offset = [], 0
        while True:
            page = cast(
                "AttemptLogOut", self._client.request("GET", path, params={"offset": offset})
            )
            text.append(page["text"])
            if not page["more"]:
                return "".join(text)
            offset = page["next_offset"]

    def _poll(
        self, pending: Mapping[str, str | None], check_time: Callable[[], None]
    ) -> Iterator[tuple[str, RunOut]]:
        """Read each pending run once, stopping each batch at its last wanted run."""
        groups: dict[str | None, builtins.list[str]] = {}
        for ref, batch in pending.items():
            groups.setdefault(batch, []).append(ref)
        for batch, refs in groups.items():
            if batch is None:
                for ref in refs:
                    check_time()
                    yield ref, self.get(ref)
                continue
            wanted = set(refs)
            for run in self.list(batch=batch, limit=100)._iterate(check_time):
                for ref in (run["hrid"], run["id"]):
                    if ref in wanted:
                        wanted.remove(ref)
                        yield ref, run
                if not wanted:
                    break
            if wanted:
                raise IkiError(f"Missing from batch {batch}: {', '.join(sorted(wanted))}.")

    def wait(
        self,
        runs: str | Mapping[str, Any] | Sequence[str | Mapping[str, Any]],
        *,
        timeout: float | None = None,
        check: bool = True,
        poll: float = 2.0,
    ) -> Any:  # noqa: ANN401 - a run, or a list of them, as given
        """Waits until each run has ended, and returns it (or them, in order).

        Pass runs from `start_each` to follow them by batch, one page at a time.
        A bare ID or HRID is read individually. With `check`, a run that didn't
        succeed raises ``iki.RunFailed``. With a `timeout` (in seconds), waiting
        longer raises ``iki.TimedOut``. The runs go on.
        """
        single = isinstance(runs, str | Mapping)
        items = [runs] if isinstance(runs, str | Mapping) else runs
        refs = [_ref(r) for r in items]
        pending: dict[str, str | None] = dict.fromkeys(refs)
        for item in items:
            if isinstance(item, Mapping) and item.get("batch"):
                pending[_ref(item)] = _ref(item["batch"])
        deadline = None if timeout is None else time.monotonic() + timeout
        done: dict[str, RunOut] = {}

        def check_time(delay: float = 0) -> None:
            if deadline is not None and time.monotonic() + delay >= deadline:
                raise TimedOut(f"Still going after {timeout} s: {', '.join(pending)}.")

        delay = min(poll, 1.0)
        while pending:
            for ref, run in self._poll(pending, check_time):
                if run["status"] in FINISHED:
                    done[ref] = run
                    del pending[ref]
            if pending:
                check_time(delay)
                self._client._sleep(delay)
                delay = min(delay * 1.5, poll)
        ended = [done[r] for r in refs]
        if check:
            for run in ended:
                if run["status"] != "succeeded":
                    raise RunFailed(cast("dict[str, Any]", run))
        return ended[0] if single else ended


def _ref(ref: str | Mapping[str, Any]) -> str:
    """A run's HRID (as people read it in messages), or the ID or HRID given."""
    if isinstance(ref, Mapping):
        return str(ref.get("hrid") or ref["id"])
    return ref


class Files(_Part):
    """Browse project files, follow their use in records and runs, and add or download them."""

    def _collection_rules_path(self, project: str | Mapping[str, Any]) -> str:
        return _path("/projects/{p}/collection-rules", p=self._client._project_id(project))

    def collection_rules(
        self,
        project: str | Mapping[str, Any],
        *,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[CollectionRuleOut]:
        """List the instrument rules and their heartbeat, collection time, backlog and error."""
        return _pages(self._client, self._collection_rules_path(project), limit=limit)

    def collection_rule(self, project: str | Mapping[str, Any], rule_id: str) -> CollectionRuleOut:
        """Read a rule's current edition and health."""
        path = self._collection_rules_path(project) + _path("/{r}", r=rule_id)
        return cast("CollectionRuleOut", self._client.request("GET", path))

    def create_collection_rule(
        self, project: str | Mapping[str, Any], config: CollectionRuleConfig
    ) -> CollectionRuleOut:
        """Create an instrument rule as a project Admin."""
        return cast(
            "CollectionRuleOut",
            self._client.request("POST", self._collection_rules_path(project), json=config),
        )

    def update_collection_rule(
        self,
        project: str | Mapping[str, Any],
        rule_id: str,
        version: int,
        config: CollectionRuleConfig,
    ) -> CollectionRuleOut:
        """Publish a new edition if ``version`` is current. Set enabled=False to stop the rule."""
        path = self._collection_rules_path(project) + _path("/{r}", r=rule_id)
        return cast(
            "CollectionRuleOut",
            self._client.request("PUT", path, json={"version": version, "config": config}),
        )

    def collection_rule_versions(
        self,
        project: str | Mapping[str, Any],
        rule_id: str,
        *,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[CollectionRuleVersionOut]:
        """List a rule's immutable editions and who configured them."""
        path = self._collection_rules_path(project) + _path("/{r}/versions", r=rule_id)
        return _pages(self._client, path, limit=limit)

    def collected_files(
        self,
        project: str | Mapping[str, Any],
        rule_id: str,
        *,
        unmatched: bool = False,
        acquisition: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[CollectedFileOut]:
        """List collected evidence, optionally only files that still need a link."""
        path = self._collection_rules_path(project) + _path("/{r}/files", r=rule_id)
        return _pages(
            self._client, path, {"unmatched": unmatched, "acquisition": acquisition}, limit=limit
        )

    def collection_flags(
        self,
        project: str | Mapping[str, Any],
        rule_id: str,
        *,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[CollectionFlagOut]:
        """Read a rule's source changes and disappearances with their checksums."""
        path = self._collection_rules_path(project) + _path("/{r}/flags", r=rule_id)
        return _pages(self._client, path, limit=limit)

    def file_collection(self, project: str | Mapping[str, Any], file_id: str) -> CollectedFileOut:
        """Read the worker, source, rule edition and link for a collected file."""
        path = _path(
            "/projects/{p}/files/{f}/collection", p=self._client._project_id(project), f=file_id
        )
        return cast("CollectedFileOut", self._client.request("GET", path))

    def link_collected_file(
        self,
        project: str | Mapping[str, Any],
        collection_id: str,
        target: CollectionLinkTarget,
    ) -> CollectionLinkOut:
        """Link an unmatched collection to an existing record or run in this project."""
        path = _path(
            "/projects/{p}/collected-files/{c}/link",
            p=self._client._project_id(project),
            c=collection_id,
        )
        return cast("CollectionLinkOut", self._client.request("POST", path, json=target))

    def control_collection_rule(
        self,
        project: str | Mapping[str, Any],
        rule_id: str,
        control: CollectionRuleControl,
    ) -> CollectionRuleOut:
        """Approve, preview, start or stop a collection rule edition."""
        path = self._collection_rules_path(project) + _path("/{r}/control", r=rule_id)
        return cast("CollectionRuleOut", self._client.request("POST", path, json=control))

    def collection_preview(
        self,
        project: str | Mapping[str, Any],
        rule_id: str,
        *,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[CollectionPreviewEntryOut]:
        """List an inventory's candidate files, prospective acquisitions and target links."""
        path = self._collection_rules_path(project) + _path("/{r}/preview", r=rule_id)
        return _pages(self._client, path, limit=limit)

    def collection_preview_page(
        self,
        project: str | Mapping[str, Any],
        rule_id: str,
        *,
        limit: int = DEFAULT_LIMIT,
        cursor: str | None = None,
    ) -> CollectionPreviewPage:
        """Read one dry-run page with its effective date and file counts."""
        path = self._collection_rules_path(project) + _path("/{r}/preview", r=rule_id)
        return cast(
            "CollectionPreviewPage",
            self._client.request("GET", path, params={"limit": limit, "cursor": cursor}),
        )

    def collection_acquisitions(
        self,
        project: str | Mapping[str, Any],
        rule_id: str,
        *,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[CollectionAcquisitionOut]:
        """List the instrument acquisitions the rule grouped."""
        path = self._collection_rules_path(project) + _path("/{r}/acquisitions", r=rule_id)
        return _pages(self._client, path, limit=limit)

    def _filters(
        self,
        *,
        project: str | Mapping[str, Any] | None = None,
        q: str | None = None,
        format: str | Sequence[str] | None = None,
        from_: date | str | None = None,
        to: date | str | None = None,
        sample: str | None = None,
        run: str | None = None,
        accepts: str | Sequence[str] | None = None,
        max_size: int | None = None,
        unused: bool | None = None,
    ) -> dict[str, Any]:
        return {
            "project": self._client._project_id(project) if project is not None else None,
            "q": q,
            "format": [format] if isinstance(format, str) else list(format or ()),
            "from": from_,
            "to": to,
            "sample": sample,
            "run": run,
            "accepts": [accepts] if isinstance(accepts, str) else list(accepts or ()),
            "max_size": max_size,
            "unused": unused,
        }

    def list(
        self,
        *,
        sort: FileSort = "-created_at",
        limit: int = DEFAULT_LIMIT,
        **filters: Unpack[FileFilters],
    ) -> Results[FileRowOut]:
        """Files you can read, a page at a time. ``q`` matches part of the name, or of what
        the file states (its instrument, serial number, operator, software, protocol or read
        groups), in any case.

        Filter by ``project``, ``format`` (a format ID, media type, family or sequence of these),
        inclusive days ``from_`` and ``to``, ``sample`` or ``run`` (ID or
        HRID). ``accepts`` and ``max_size`` narrow results to what a file field takes.
        Set ``unused=True`` to find discarded draft files awaiting cleanup, or
        ``unused=False`` to omit them. Sorting by acquisition places unknown dates last.
        """
        params = {**self._filters(**filters), "sort": sort}
        return _pages(self._client, "/files", params, limit=limit)

    def count(self, **filters: Unpack[FileFilters]) -> FileCountOut:
        """Count files matching the same filters as ``list``. ``total`` stops at 1,000.
        ``more_than_total`` says whether more match."""
        return cast(
            "FileCountOut",
            self._client.request("GET", "/files/count", params=self._filters(**filters)),
        )

    def get(
        self,
        file_id: str,
        *,
        samples_cursor: str | None = None,
        entities_cursor: str | None = None,
        runs_cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> FileWithUses:
        """Metadata and origin, with the samples the file belongs to and the records and
        runs that use it. ``facts`` gives what the file states of its instrument, serial
        number, operator, software and protocol, and ``read_groups`` a SAM or BAM file's
        read groups.

        ``samples``, ``entities`` and ``runs`` each contain ``items`` and a ``next_cursor``.
        Pass a cursor back to continue that list. Each sample gives the run it came through,
        or none when it holds the file itself. Each record gives the revision spans and
        fields that held the file. Each run gives its roles, such as input or output
        (``made``).
        """
        path = _path("/files/{f}", f=file_id)
        detail = self._client.request("GET", path)
        return cast(
            "FileWithUses",
            {
                **detail,
                "samples": self._client.request(
                    "GET", path + "/samples", params={"cursor": samples_cursor, "limit": limit}
                ),
                "entities": self._client.request(
                    "GET", path + "/entities", params={"cursor": entities_cursor, "limit": limit}
                ),
                "runs": self._client.request(
                    "GET", path + "/runs", params={"cursor": runs_cursor, "limit": limit}
                ),
            },
        )

    def set_draft_discard(self, file_id: str, *, discarded: bool = True) -> None:
        """Mark a removed draft upload as unused, or keep it again during its grace period.
        The file is kept if a saved revision, run or current notebook draft holds it."""
        self._client.request(
            "PUT", _path("/files/{f}/draft-discard", f=file_id), json={"discarded": discarded}
        )

    def register(
        self,
        uri: str,
        *,
        project: str | Mapping[str, Any],
        version: str | None = None,
        name: str | None = None,
        media_type: str | None = None,
        acquired: date | str | None = None,
        poll: float = 2.0,
        timeout: float | None = None,
    ) -> FileOut:
        """Register an object in an approved location and return its verified file record.

        Iki pins ``version``, or the object's current version if omitted, and reads that
        version to compute its SHA-256. The location must keep immutable object versions.
        The name defaults to the object's own. Iki checks its media type against the
        installed format declarations. ``acquired`` supplies a date when the format lacks
        one. The returned record includes the scan decision for the pinned version.
        Check ``file["scan"]["usable"]`` before using the file.
        ``timeout`` limits the wait for verification and scanning, in seconds.
        """
        from iki._uploads import wait_for_file

        if poll < 0 or (timeout is not None and timeout < 0):
            raise ValueError("poll and timeout must be nonnegative.")
        registration = cast(
            "RegistrationOut",
            self._client.request(
                "POST",
                "/registrations",
                json={
                    "uri": uri,
                    "project": self._client._project_id(project),
                    "version": version or "",
                    "name": name or "",
                    "media_type": media_type or "",
                    "acquired_at": acquired.isoformat()
                    if isinstance(acquired, date)
                    else acquired or "",
                },
            ),
        )
        return wait_for_file(
            self._client,
            _path("/registrations/{id}", id=registration["id"]),
            registration,
            registration["name"],
            "registration",
            timeout,
            poll,
        )

    def upload(
        self,
        source: str | os.PathLike[str] | BinaryIO,
        *,
        project: str | Mapping[str, Any],
        name: str | None = None,
        media_type: str | None = None,
        acquired: date | str | None = None,
        timeout: float | None = None,
        poll: float = 2.0,
        draft: bool = False,
    ) -> FileOut:
        """Upload a path or open binary stream and return the verified file record.

        A stream is read from its current position, which is restored if it can seek.
        Give an unnamed stream a ``name``.
        By default Iki recognizes the format from the bytes and filename using the
        deployment's registered formats. Pass a media type to declare it explicitly.
        ``acquired`` is when its data was acquired, a date or datetime, or ISO 8601 text such
        as ``"2026-03-14"`` or ``"2026-03-14T09:21"``, for a file whose format doesn't record
        it: where it does, the file's own wins (ADR 0177). Without either, it's unknown.
        Use ``draft=True`` for a draft attachment that can be discarded with
        ``set_draft_discard`` if it is removed before any revision uses it.
        Iki waits for a scan decision before returning the file. Check ``file["scan"]["usable"]``
        before using it. A quarantined file keeps its metadata and finding.
        ``timeout`` limits the wait for verification and scanning, in seconds.
        """
        from iki._uploads import upload

        given = acquired.isoformat() if isinstance(acquired, date) else (acquired or "")
        return upload(
            self._client,
            source,
            self._client._project_id(project),
            name,
            media_type,
            timeout,
            poll,
            given,
            draft=draft,
        )

    def wait(
        self,
        pending: Mapping[str, str],
        *,
        timeout: float | None = None,
        poll: float = 2.0,
    ) -> FileOut:
        """Wait again for an upload or registration whose ``upload`` or ``register`` timed
        out, given the ``pending`` of its ``iki.TimedOut``: ``{"upload": id}`` or
        ``{"registration": id}``. Returns its file once Iki has checked and scanned it, as
        they do. The file is never sent again, so a script that's run again later doesn't
        add it twice."""
        from iki._uploads import wait_for_file

        if poll < 0 or (timeout is not None and timeout < 0):
            raise ValueError("poll and timeout must be nonnegative.")
        (operation, found), *more = pending.items() if pending else [("", "")]
        if more or operation not in ("upload", "registration") or not found:
            raise ValueError('Give the pending upload or registration: {"upload": id}.')
        kind: Literal["upload", "registration"] = (
            "upload" if operation == "upload" else "registration"
        )
        path = _path(f"/{kind}s/{{id}}", id=found)
        status = self._client.request("GET", path)
        return wait_for_file(
            self._client, path, status, str(status.get("name") or found), kind, timeout, poll
        )

    def download(self, file_id: str, to: str | os.PathLike[str]) -> str:
        """Saves a file's content at `to` and returns where. Its checksum is checked
        against the one Iki recorded, so a damaged download is never kept."""
        info = self._client.request("GET", _path("/files/{f}", f=file_id))
        return _download(
            self._client,
            _path("/files/{f}/content", f=file_id),
            name=str(info.get("name") or ""),
            sha256=str(info.get("sha256") or ""),
            to=to,
            what=file_id,
        )


#: An import's states once it's done with: its run's outcome, or why it stopped.
_IMPORT_ENDED = frozenset({"imported", "failed", "cancelled", "discarded"})


def _saved_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """A row to save: as a check returned it, or as given."""
    out: dict[str, Any] = {"key": str(row["key"]), "values": dict(row.get("values") or {})}
    if row.get("entity"):
        out["entity"] = str(row["entity"])
        out["revision"] = row.get("revision")
    place = row.get("location")
    if place:
        out["location"] = {"container": str(place["container"]), "position": place.get("position")}
    if row.get("amount"):
        out["amount"] = dict(row["amount"])
    return out


class Spreadsheets(_Part):
    """Spreadsheets imported into records (ADR 0178): an XLSX workbook or a CSV file,
    its columns mapped to a type's fields, every row checked, then written by one run,
    all of them or none.

    ``import_sheet`` does it all at once. Or step by step: ``start``, ``change`` (the
    sheet, its rows, how its columns map, how its numbers and dates are written),
    ``preview``, ``rows``, then ``commit``.

    Each step after ``start`` is made from the import as you read it: give the import each
    step returned, or its ``revision``. If it changed since (in another session, say),
    the step raises ``iki.Conflict`` and changes nothing: ``get`` it, then choose again.

    A type's records already in a project are changed many at once, as a sheet's cells
    (ADR 0228): ``check_edits`` reads each row's cells as an import reads them and says
    what saving them would do, and ``save_edits`` saves what was checked, with a reason,
    all of it or none. ``template`` is a type's import template, as CSV.
    """

    #: The most rows the API checks at once: ``check_edits`` sends more in parts.
    CHECK_ROWS = 200

    def check_edits(
        self,
        project: str | Mapping[str, Any],
        *,
        type: str,
        rows: Sequence[Mapping[str, Any]],
        locale: Mapping[str, Any] | None = None,
    ) -> builtins.list[SheetEditRowOut]:
        """What saving ``rows`` would do, row by row, changing nothing. Each row is a
        record's (``entity``, and the ``revision`` its values were read at) or a new one's,
        with the ``cells`` that change as text (``{"purity": "98,5"}``), and for a new
        record its ``location`` (``"BOX-000002 A1"``) and starting ``amount`` (``"500"``).
        Each returned row says what it would do (``kind``), its ``values`` as read, to
        save, and its ``problems``, each at its cell. ``locale`` says how the cells write
        numbers and dates, as for :meth:`import_sheet`."""
        client = self._client
        path = _path("/projects/{p}/sheet-edits/check", p=client._project_id(project))
        out: builtins.list[SheetEditRowOut] = []
        given = [dict(r) for r in rows]
        for start in range(0, len(given), self.CHECK_ROWS):
            body: dict[str, Any] = {"type": type, "rows": given[start : start + self.CHECK_ROWS]}
            if locale is not None:
                body["locale"] = dict(locale)
            out.extend(cast("SheetEditCheckOut", client.request("POST", path, json=body))["rows"])
        return out

    def save_edits(
        self,
        project: str | Mapping[str, Any],
        *,
        type: str,
        rows: Sequence[Mapping[str, Any]],
        reason: str,
        hold_reason: str | None = None,
        locale: Mapping[str, Any] | None = None,
    ) -> SheetEditSaveOut:
        """Saves rows as :meth:`check_edits` returned them (or as ``{"entity",
        "revision", "values"}`` and, for a new record, ``location`` and ``amount``), each
        change a revision with ``reason``, all of them or none. A new record's
        ``location`` names its container and the exact ``position`` its check found (None
        only for a container without positions). A record changed since its revision, or
        a position another placement took since the check, raises ``iki.Conflict``, and
        any row's problem ``iki.ApiError`` with each problem, and nothing is saved."""
        client = self._client
        body: dict[str, Any] = {
            "type": type,
            "reason": reason,
            "rows": [_saved_row(r) for r in rows],
        }
        if hold_reason is not None:
            body["hold_reason"] = hold_reason
        if locale is not None:
            body["locale"] = dict(locale)
        return cast(
            "SheetEditSaveOut",
            client.request(
                "POST", _path("/projects/{p}/sheet-edits", p=client._project_id(project)), json=body
            ),
        )

    def template(self, type: str) -> str:
        """``type``'s import template: a CSV file's text, a heading for each field an
        import sets, with its unit, for a collaborator or vendor to fill in."""
        response = self._client._send(
            "GET", _path("/entity-types/{t}/import-template.csv", t=_Name(type))
        )
        return response.content.decode("utf-8-sig")

    def import_sheet(
        self,
        source: str | os.PathLike[str] | BinaryIO,
        *,
        type: str,
        project: str | Mapping[str, Any],
        sheet: str | None = None,
        columns: Sequence[Mapping[str, Any]] | None = None,
        locale: Mapping[str, Any] | None = None,
        mapping: str | None = None,
        skip_problems: bool = False,
        reason: str = "",
        timeout: float | None = None,
    ) -> SpreadsheetImportOut:
        """Uploads the workbook, maps it (as Iki suggests, unless ``columns`` or a saved
        ``mapping`` say otherwise), previews it, and imports it. Rows with problems raise
        ``iki.ImportFailed`` listing them, unless ``skip_problems`` leaves them out.

        ``locale`` says how the sheet's text writes numbers and dates:
        ``{"decimal": "comma", "dates": "day_first"}``, say. Until it's said, a cell that
        reads two ways (``1,234``, ``03/04/2026``) is a problem, never a guess.
        """
        started = self.start(source, type=type, project=project, timeout=timeout)
        choices: dict[str, Any] = {}
        if sheet is not None:
            choices["sheet"] = sheet
        if columns is not None:
            choices["columns"] = [dict(c) for c in columns]
        if locale is not None:
            choices["locale"] = dict(locale)
        if mapping is not None:
            choices["mapping"] = mapping
        if choices:
            started = self.change(started, **choices)
        checked = self.preview(started, timeout=timeout)
        preview = checked.get("preview")
        counts: Mapping[str, int] = preview["counts"] if preview else {}
        if counts.get("problem") and not skip_problems:
            problems = [
                dict(p) for row in self.rows(checked, outcome=["problem"]) for p in row["problems"]
            ]
            raise ImportFailed(cast("dict[str, Any]", checked), problems)
        return self.commit(checked, skip_problems=skip_problems, reason=reason, timeout=timeout)

    def start(
        self,
        source: str | os.PathLike[str] | BinaryIO | None = None,
        *,
        type: str,
        project: str | Mapping[str, Any],
        file: str | None = None,
        timeout: float | None = None,
    ) -> SpreadsheetImportOut:
        """Starts importing a workbook into ``type``'s records: one to upload, or a
        ``file`` the project has, by ID. Returns it once Iki has read it, with its sheets
        and the mapping Iki suggests."""
        client = self._client
        project_id = client._project_id(project)
        if file is None:
            if source is None:
                raise IkiError("Give a workbook to upload, or the ID of a file the project has.")
            file = str(client.files.upload(source, project=project_id, timeout=timeout)["id"])
        made = client.request(
            "POST",
            _path("/projects/{p}/spreadsheet-imports", p=project_id),
            json={"file": file, "type": type},
        )
        return self._until(made, lambda i: i["state"] != "reading", timeout)

    def get(self, imported: str | Mapping[str, Any]) -> SpreadsheetImportOut:
        return cast(
            "SpreadsheetImportOut",
            self._client.request("GET", _path("/spreadsheet-imports/{i}", i=_id(imported))),
        )

    def change(
        self,
        imported: str | Mapping[str, Any],
        *,
        revision: int | None = None,
        **choices: Any,  # noqa: ANN401
    ) -> SpreadsheetImportOut:
        """Chooses what it imports: ``sheet``, ``header_row``, ``first_row``,
        ``last_row``, ``skip`` (ranges of rows), ``columns`` (each ``{"index", "field"}``
        and how its cells read), ``locale`` or a saved ``mapping``, all checked together:
        a ``sheet`` with a ``header_row`` on it is one change. Another sheet takes its rows
        afresh, but for those given with it. ``revision`` is the one you read: the
        import's own, if you give it whole."""
        return cast(
            "SpreadsheetImportOut",
            self._client.request(
                "PATCH",
                _path("/spreadsheet-imports/{i}", i=_id(imported)),
                json=choices,
                headers=_if_match(imported, revision),
            ),
        )

    def preview(
        self,
        imported: str | Mapping[str, Any],
        *,
        revision: int | None = None,
        timeout: float | None = None,
    ) -> SpreadsheetImportOut:
        """Checks every row as importing would write it, and returns it once it's checked:
        its ``preview`` counts what importing does; ``rows`` lists what each row would.
        What's checked is what it imports at ``revision``, as for :meth:`change`."""
        made = self._client.request(
            "POST",
            _path("/spreadsheet-imports/{i}/preview", i=_id(imported)),
            headers=_if_match(imported, revision),
        )
        return self._until(
            made, lambda i: i["state"] != "previewing", timeout, preview_revision=made["revision"]
        )

    def rows(
        self,
        imported: str | Mapping[str, Any],
        *,
        outcome: Sequence[str] = (),
        revision: int | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[PreviewRowOut]:
        """What its preview found, row by row: ``outcome`` narrows them (``problem``,
        ``register``, ``add``, ``reuse``, ``same`` or ``create``). Pass the reviewed import or its
        revision to read that preview on every page."""
        client = self._client
        path = _path("/spreadsheet-imports/{i}/rows", i=_id(imported))
        headers = (
            _if_match(imported, revision)
            if isinstance(imported, Mapping) or revision is not None
            else None
        )
        return Results(
            lambda c: client.request(
                "GET",
                path,
                params={"outcome": list(outcome) or None, "limit": limit, "cursor": c},
                headers=headers,
            )
        )

    def commit(
        self,
        imported: str | Mapping[str, Any],
        *,
        revision: int | None = None,
        skip_problems: bool = False,
        reason: str = "",
        wait: bool = True,
        timeout: float | None = None,
    ) -> SpreadsheetImportOut:
        """Imports what the preview of ``revision`` checked (as for :meth:`change`), as one
        run, and (with ``wait``) returns it once its run has ended. A run that didn't write
        it raises ``iki.ImportFailed``, with why at each row and column."""
        made = self._client.request(
            "POST",
            _path("/spreadsheet-imports/{i}/commit", i=_id(imported)),
            json={"skip_problems": skip_problems, "reason": reason},
            headers=_if_match(imported, revision),
        )
        if not wait:
            return cast("SpreadsheetImportOut", made)
        ended = self._until(made, lambda i: i["state"] in _IMPORT_ENDED, timeout)
        if ended["state"] != "imported":
            raise ImportFailed(
                cast("dict[str, Any]", ended), cast("list[Any]", ended.get("run_problems") or [])
            )
        return ended

    def discard(self, imported: str | Mapping[str, Any], *, revision: int | None = None) -> None:
        """Discards it before it's committed, at ``revision`` (as for :meth:`change`)."""
        self._client.request(
            "DELETE",
            _path("/spreadsheet-imports/{i}", i=_id(imported)),
            headers=_if_match(imported, revision),
        )

    def mappings(
        self,
        project: str | Mapping[str, Any],
        *,
        type: str | Sequence[str] | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Results[SavedMappingOut]:
        """The project's saved mappings, by type and name: into ``type`` (one or several)
        if given."""
        client = self._client
        types = [type] if isinstance(type, str) else list(type or ())
        path = _path("/projects/{p}/spreadsheet-mappings", p=client._project_id(project))
        return _pages(client, path, {"type": types}, limit=limit)

    def save_mapping(
        self,
        imported: str | Mapping[str, Any],
        name: str,
        *,
        revision: int | None = None,
    ) -> SavedMappingOut:
        """Keeps its mapping at ``revision`` (as for :meth:`change`) in its project, by its
        headers, for the next sheet like it. To replace a saved mapping, use
        :meth:`replace_mapping`. Read the import again after linking a different template
        before approving it."""
        return cast(
            "SavedMappingOut",
            self._client.request(
                "POST",
                _path("/spreadsheet-imports/{i}/mappings", i=_id(imported)),
                json={"name": name},
                headers=_if_match(imported, revision),
            ),
        )

    def replace_mapping(
        self,
        mapping: str | Mapping[str, Any],
        imported: str | Mapping[str, Any],
        *,
        name: str | None = None,
        revision: int | None = None,
        import_revision: int | None = None,
    ) -> SavedMappingOut:
        """Replaces a saved mapping with an import's mapping. ``revision`` is the saved
        mapping's you agreed to replace, and ``import_revision`` the import's whose
        mapping you reviewed: give each, or each as you read it. If either changed since,
        :class:`iki.Stale` is raised and nothing changes. ``name`` keeps its own unless
        given."""
        if name is None:
            if not isinstance(mapping, Mapping):
                raise IkiError("Give the saved mapping as you read it, or its new name.")
            name = str(mapping["name"])
        reviewed = _revision_of(imported, import_revision)
        return cast(
            "SavedMappingOut",
            self._client.request(
                "PUT",
                _path("/spreadsheet-mappings/{m}", m=_id(mapping)),
                json={"name": name, "import": _id(imported), "import_revision": reviewed},
                headers=_if_match(mapping, revision),
            ),
        )

    def delete_mapping(
        self, mapping: str | Mapping[str, Any], *, revision: int | None = None
    ) -> None:
        """Deletes a saved mapping, at ``revision``, or as you read it."""
        self._client.request(
            "DELETE",
            _path("/spreadsheet-mappings/{m}", m=_id(mapping)),
            headers=_if_match(mapping, revision),
        )

    def _until(
        self,
        imported: Mapping[str, Any],
        done: Callable[[Mapping[str, Any]], bool],
        timeout: float | None,
        poll: float = 2.0,
        *,
        preview_revision: int | None = None,
    ) -> SpreadsheetImportOut:
        deadline = None if timeout is None else time.monotonic() + timeout
        delay = min(poll, 1.0)
        found: Mapping[str, Any] = imported
        while not done(found):
            if deadline is not None and time.monotonic() + delay > deadline:
                raise TimedOut(
                    f"The import is still {found['state']} after {timeout} s; it goes on."
                )
            self._client._sleep(delay)
            delay = min(delay * 1.5, poll)
            found = self.get(str(found["id"]))
            if preview_revision is not None and found["revision"] != preview_revision:
                raise Stale(
                    412,
                    f"Preview revision {preview_revision} was superseded by revision "
                    f"{found['revision']}. Review the current preview before importing it.",
                    code="stale",
                )
        return cast("SpreadsheetImportOut", found)


def _id(ref: str | Mapping[str, Any]) -> str:
    return str(ref["id"]) if isinstance(ref, Mapping) else ref


def _revision_of(read: str | Mapping[str, Any], revision: int | None) -> int:
    """The revision a change of an import or a saved mapping is made from: the one given,
    or its own as it was read."""
    if revision is None and isinstance(read, Mapping):
        revision = int(read["revision"])
    if revision is None:
        raise IkiError(
            "Give it as you read it, or its revision: a change is made from what you saw."
        )
    return revision


def _if_match(read: str | Mapping[str, Any], revision: int | None) -> dict[str, str]:
    """If-Match for a change of an import or a saved mapping (see :func:`_revision_of`)."""
    return if_match(_revision_of(read, revision))


def _download(
    client: Client,
    content: str,
    *,
    name: str,
    sha256: str,
    to: str | os.PathLike[str],
    what: str,
) -> str:
    """Saves what `content` redirects to at `to` (in it, under `name`, if it's a directory),
    and returns where, once its SHA-256 is checked."""
    import hashlib
    from pathlib import Path, PurePosixPath

    target = Path(to)
    if target.is_dir():
        # Only the name's last part, so a name can't put the file somewhere else.
        base = PurePosixPath(name.replace("\\", "/")).name
        target = target / (base if base not in ("", ".", "..") else what)
    partial = target.with_name(target.name + ".part")
    # A signed storage URL needs no Iki credentials, including cookies set by the API.
    signed = client._send("GET", content)
    location = signed.headers.get("Location")
    if signed.status_code not in (301, 302, 303, 307) or not location:
        raise IkiError(f"{client.url} didn't say where to download {what} from.")
    url = signed.request.url.join(location)
    if url.scheme not in ("https", "http") or url.userinfo:
        raise IkiError("Iki returned an invalid download address.")
    if signed.request.url.scheme == "https" and url.scheme == "http":
        raise IkiError("Iki returned a download address that downgrades HTTPS to HTTP.")
    for attempt in range(_RETRIES + 1):
        digest = hashlib.sha256()
        try:
            response = client._http.send(httpx2.Request("GET", url), stream=True)
            with closing(response):
                if response.status_code != 200:
                    raise IkiError(
                        f"The file store refused the download of {what} ({response.status_code}): "
                        "try again."
                    )
                with partial.open("wb") as out:
                    for chunk in response.iter_bytes():
                        digest.update(chunk)
                        out.write(chunk)
            break
        except httpx2.TransportError:
            partial.unlink(missing_ok=True)
            if attempt == _RETRIES:
                raise Unreachable("Could not reach the file store to download the file.") from None
            client._sleep(2.0**attempt)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
    if sha256 and digest.hexdigest() != sha256:
        partial.unlink(missing_ok=True)
        raise IkiError(f"The download of {what} was damaged: try again.")
    partial.replace(target)
    return str(target)
