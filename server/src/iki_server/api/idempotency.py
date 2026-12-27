"""Commit a create or launch and its receipt together (ADR 0413)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any
from uuid import UUID

from django.db import connection, transaction
from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from ninja import Router, Status

from iki_server.api.common import caller
from iki_server.api.problems import Problem
from iki_server.core.models import IdempotencyReceipt

KEY_PATTERN = r"^[\x21-\x2b\x2d-\x7e]{1,128}$"

type References = list[tuple[str, UUID]]
type Identify = Callable[[Any], References]
type View = Callable[..., Any]


@dataclass(frozen=True)
class Replay:
    request: HttpRequest
    arguments: dict[str, Any]
    resources: References
    status: int

    @property
    def id(self) -> UUID:
        return self.resources[0][1]

    @property
    def response(self) -> HttpResponse:
        return self.arguments.get("response") or HttpResponse()


@dataclass(frozen=True)
class Creation:
    """How to identify the result and how the caller can read it again."""

    kind: str
    read: Callable[[Replay], Any]
    identify: Identify | None = None

    def references(self, value: Any) -> References:  # noqa: ANN401 - a Ninja result
        if self.identify:
            return self.identify(value)
        return [(self.kind, value["id"] if isinstance(value, dict) else value.pk)]


def _digest(request: HttpRequest) -> str:
    # The same route can launch different actions. Bind its target as well as the
    # JSON values, preserving array order and ignoring object order and spacing.
    try:
        body = json.loads(request.body or b"null")
    except (ValueError, RecursionError):
        raise Problem(400, "The request body isn’t valid JSON.", code="invalid_json") from None
    target = [request.path, dict(request.GET), body]
    canonical = json.dumps(target, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _once(view: View, creation: Creation) -> View:
    @wraps(view)
    def submit(request: HttpRequest, **kwargs: Any) -> Any:  # noqa: ANN401 - any Ninja view
        key = request.headers.get("Idempotency-Key")
        if key is None:
            return view(request, **kwargs)
        if not re.fullmatch(KEY_PATTERN, key):
            raise Problem(
                422,
                "Choose an Idempotency-Key of 1 to 128 visible ASCII characters except comma.",
                errors=[{"parameter": "Idempotency-Key", "detail": "Invalid request key."}],
            )
        user = caller(request)
        operation = view.__name__
        digest = _digest(request)
        with transaction.atomic():
            # A competing INSERT would wait for commit. The non-blocking transaction
            # lock instead answers immediately and disappears on rollback or disconnect.
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                    [f"iki.post:{user.pk}:{operation}:{key}"],
                )
                if not cursor.fetchone()[0]:
                    raise Problem(409, "This request is still running.", code="in_progress")
            receipts = IdempotencyReceipt.objects.filter(
                caller_id=user.pk, operation=operation, key=key
            )
            prior = receipts.first()
            if prior and prior.created_at > timezone.now() - IdempotencyReceipt.lifetime:
                if prior.digest != digest:
                    raise Problem(
                        422,
                        "This key names another request. Use a new key for new work.",
                        code="idempotency_key_reused",
                        errors=[{"parameter": "Idempotency-Key", "detail": "Already used."}],
                    )
                replay = Replay(
                    request, kwargs, [(k, UUID(v)) for k, v in prior.resources], prior.status
                )
                current = creation.read(replay)
                request.iki_replayed = True  # type: ignore[attr-defined]
                return Status(prior.status, current)
            if blocked := getattr(request, "iki_replay_only", None):
                raise blocked
            if prior:
                prior.delete()
            result = view(request, **kwargs)
            status, value = (
                (result.status_code, result.value) if isinstance(result, Status) else (200, result)
            )
            resources = creation.references(value)
            if not resources:
                # A preview has no lasting result to read.
                return result
            IdempotencyReceipt.objects.create(
                caller_id=user.pk,
                operation=operation,
                key=key,
                digest=digest,
                status=status,
                resources=[[kind, str(UUID(str(pk)))] for kind, pk in resources],
            )
            return result

    return submit


def install(router: Router, creations: dict[str, Creation]) -> None:
    """Wrap the handler after Ninja authenticates and validates its arguments."""
    for path in router.path_operations.values():
        for operation in path.operations:
            if "POST" in operation.methods and (
                creation := creations.get(operation.view_func.__name__)
            ):
                operation.view_func = _once(operation.view_func, creation)


def document(schema: dict[str, Any], creations: dict[str, Creation]) -> None:
    for path in schema["paths"].values():
        post = path.get("post")
        if not post or post["operationId"] not in creations:
            continue
        post.setdefault("parameters", []).append(
            {
                "in": "header",
                "name": "Idempotency-Key",
                "required": False,
                "schema": {"type": "string", "pattern": KEY_PATTERN},
                "description": "Choose one key per submission. Retry the same request for 24 hours "
                "to read the result again. Different input gives 422 idempotency_key_reused. "
                "A request still running gives 409 in_progress.",
            }
        )
        for status, answer in post["responses"].items():
            if str(status).startswith("2"):
                answer.setdefault("headers", {})["Idempotent-Replayed"] = {
                    "description": "True when Iki read the result of an earlier submission.",
                    "schema": {"type": "boolean"},
                }
