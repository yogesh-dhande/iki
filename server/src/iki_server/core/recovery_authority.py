"""Observe recovery authority outside the request and dispatch admission paths."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Literal
from urllib.parse import quote

import boto3
import google.auth
import structlog
from botocore.config import Config
from botocore.exceptions import ClientError
from django.db import connection, transaction
from django.utils import timezone
from google.auth.transport.requests import AuthorizedSession
from pydantic import BaseModel, Field

from iki_server.core import read_only, standby_drain
from iki_server.core.models import DeploymentMode
from iki_server.google_http import credential_request, restrict_google_session

POLL_SECONDS = 30
STALE_AFTER = timedelta(seconds=POLL_SECONDS * 3)
RELEASE_FENCE_LIMIT = timedelta(minutes=5)
PROMOTION_FENCE_LIMIT = timedelta(hours=4)
MAX_BYTES = 64 * 1024
logger = structlog.get_logger("iki.recovery.authority")


class RecoveryPoint(BaseModel):
    generation: str
    marker: str
    cutoff_at: datetime
    build: str
    backup: str = ""


StandbyFailure = Literal[
    "standby_slot_lost",
    "standby_apply_stalled",
    "standby_relation_missing",
    "standby_schema_mismatch",
]


class StandbyReading(BaseModel):
    observed_at: datetime
    applied_at: datetime | None = None
    retained_bytes: int | None = Field(default=None, ge=0)
    reserve_bytes: int | None = Field(default=None, gt=0)
    slot: Literal["streaming", "disconnected", "lost", "unknown"] = "unknown"
    falling_behind: bool = False
    source_heartbeat_missing: bool = False
    subscriber_unreadable: bool = False
    subscription_enabled: bool | None = None
    relation_missing: bool = False
    apply_stalled: bool = False
    apply_errors: int = Field(default=0, ge=0)
    apply_retry_pending: bool = False
    publisher_auth_ok: bool | None = None
    locked_at: datetime | None = None
    locked_window_days: int | None = Field(default=None, ge=1)
    lock_target_days: int | None = Field(default=None, ge=1)

    def reserve_alert(self) -> str | None:
        if self.retained_bytes is None or self.reserve_bytes is None:
            return None
        if self.retained_bytes * 4 >= self.reserve_bytes * 3:
            return "standby_wal_critical"
        if self.retained_bytes * 2 >= self.reserve_bytes:
            return "standby_wal_warning"
        return None


class Promotion(BaseModel):
    """The operator decision made with the journal's generation and version checks."""

    promoted_by: str = Field(min_length=1, max_length=254)
    promoted_at: datetime
    previous_database: Literal["drained", "unreachable"]
    previous_generation: str
    new_generation: str
    data_until: datetime
    cutoff_marker: str


class Authority(BaseModel):
    promotion: Promotion | None = None
    generation: str
    deposed: set[str]
    selected: RecoveryPoint | None = None
    pending: RecoveryPoint | None = None
    incoming: str | None = None
    state: Literal["current", "migrating", "verifying", "degraded", "promoting"] = "current"
    detail: str = Field(default="", max_length=1024)
    fence_started_at: datetime | None = None
    failure: StandbyFailure | None = None
    reading: StandbyReading | None = None


class JournalConflictError(ValueError):
    """The recovery journal changed while an administrator was preparing a transition."""


def _s3(config: Mapping[str, Any]) -> Any:  # noqa: ANN401 - runtime boto client
    return boto3.client(
        "s3",
        region_name=config["region"],
        config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 1}),
    )


@contextmanager
def _google_session(*, write: bool = False) -> Iterator[AuthorizedSession]:
    credentials, _ = google.auth.default(
        scopes=[
            "https://www.googleapis.com/auth/devstorage." + ("read_write" if write else "read_only")
        ],
        request=credential_request(),
    )
    with AuthorizedSession(  # type: ignore[no-untyped-call]
        credentials, auth_request=credential_request(), refresh_timeout=5
    ) as session:
        restrict_google_session(session)
        yield session


def read_version(config: Mapping[str, Any]) -> tuple[Authority, str]:
    if config["provider"] == "aws":
        object_response = _s3(config).get_object(Bucket=config["bucket"], Key=config["key"])
        with object_response["Body"] as stream:
            data = stream.read(MAX_BYTES + 1)
        version = object_response["ETag"]
    elif config["provider"] == "gcp":
        bucket, key = (quote(str(config[name]), safe="") for name in ("bucket", "key"))
        url = f"https://storage.googleapis.com/storage/v1/b/{bucket}/o/{key}"
        with _google_session() as session:
            metadata = session.get(
                url,
                params={"fields": "generation"},
                timeout=(3, 5),
                allow_redirects=False,
            )
            metadata.raise_for_status()
            version = str(metadata.json()["generation"])
            with session.get(
                url,
                params={"alt": "media", "ifGenerationMatch": version},
                timeout=(3, 5),
                allow_redirects=False,
                stream=True,
            ) as response:
                response.raise_for_status()
                data = response.raw.read(MAX_BYTES + 1, decode_content=True)
    else:
        raise ValueError("The recovery authority has an unsupported provider.")
    if len(data) > MAX_BYTES:
        raise ValueError("The recovery authority record is too large.")
    return Authority.model_validate_json(data), version


def _read(config: Mapping[str, Any]) -> Authority:
    return read_version(config)[0]


def store(config: Mapping[str, Any], authority: Authority, *, expected: str | None) -> None:
    """Only the recovery identity can create or conditionally replace the journal."""
    data = authority.model_dump_json().encode()
    if len(data) > MAX_BYTES:
        raise ValueError("The recovery authority record is too large.")
    if config["provider"] == "aws":
        condition = {"IfNoneMatch": "*"} if expected is None else {"IfMatch": expected}
        try:
            _s3(config).put_object(
                Bucket=config["bucket"],
                Key=config["key"],
                Body=data,
                ContentType="application/json",
                **condition,
            )
        except ClientError as error:
            if error.response.get("ResponseMetadata", {}).get("HTTPStatusCode") in (409, 412):
                raise JournalConflictError(
                    "The recovery authority changed. Read it before retrying."
                ) from error
            raise
    elif config["provider"] == "gcp":
        bucket = quote(str(config["bucket"]), safe="")
        with _google_session(write=True) as session:
            response = session.post(
                f"https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o",
                params={
                    "uploadType": "media",
                    "name": config["key"],
                    "ifGenerationMatch": expected if expected is not None else "0",
                },
                data=data,
                headers={"Content-Type": "application/json"},
                timeout=(3, 5),
                allow_redirects=False,
            )
            if response.status_code in (409, 412):
                raise JournalConflictError(
                    "The recovery authority changed. Read it before retrying."
                )
            response.raise_for_status()
    else:
        raise ValueError("The recovery authority has an unsupported provider.")


def begin_promotion(
    authority: Authority,
    *,
    expected_generation: str,
    incoming: str,
    disposition: str,
    operator: str,
) -> Authority:
    """Depose a drained or unreachable writer before giving recovery write authority."""
    operator = operator.strip()
    if not 1 <= len(operator) <= 254:
        raise ValueError(
            "Supply --operator with the responsible person or service (1 to 254 characters)."
        )
    if disposition != "drained" and disposition != "unreachable":
        raise ValueError("Confirm that the source is drained or unreachable.")
    if authority.generation != expected_generation:
        raise JournalConflictError("The source generation changed.")
    selected = authority.pending if authority.state == "verifying" else authority.selected
    if authority.state == "promoting" or selected is None:
        raise ValueError("Select a verified recovery point and finish any active promotion first.")
    if incoming in authority.deposed or incoming == authority.generation or not incoming:
        raise ValueError("Supply a new writer generation.")
    promotion = Promotion(
        promoted_by=operator,
        promoted_at=timezone.now(),
        previous_database="drained" if disposition == "drained" else "unreachable",
        previous_generation=expected_generation,
        new_generation=incoming,
        data_until=selected.cutoff_at,
        cutoff_marker=selected.marker,
    )
    return authority.model_copy(
        update={
            "promotion": promotion,
            "deposed": authority.deposed | {authority.generation},
            "incoming": incoming,
            "selected": selected,
            "state": "promoting",
            "fence_started_at": promotion.promoted_at,
            "detail": f"Source confirmed {disposition}.",
        }
    )


def finish_verification(
    config: Mapping[str, Any],
    *,
    generation: str,
    point: RecoveryPoint,
    differences: tuple[str, ...],
    failure: StandbyFailure | None = None,
) -> None:
    """Select a checked point, or return the standby to the common reseed workflow."""
    for _ in range(3):
        current, version = read_version(config)
        if (
            current.generation != generation
            or current.state != "verifying"
            or current.pending != point
        ):
            raise JournalConflictError("The standby generation changed during verification.")
        update = (
            {
                "state": "degraded",
                "pending": None,
                "detail": "The standby checksum did not match.",
                "failure": failure,
            }
            if differences
            else {
                "state": "current",
                "selected": point,
                "pending": None,
                "detail": "",
                "failure": None,
            }
        )
        try:
            store(config, current.model_copy(update=update), expected=version)
        except JournalConflictError:
            continue
        return
    raise JournalConflictError("The recovery journal changed repeatedly during verification.")


def poll(config: Mapping[str, Any]) -> None:
    """Remember a deposed generation even if a later poll cannot reach recovery."""
    generation = str(config["generation"])
    started = timezone.now()
    try:
        authority = _read(config)
    except Exception as error:  # The journal can be unreachable for provider-specific reasons.
        logger.warning("recovery_authority_unreadable", error_type=type(error).__name__)
        authority = None
    deposed = authority is not None and generation in authority.deposed
    readable = authority is not None and (deposed or generation == authority.generation)

    with transaction.atomic():
        if deposed:
            # Drain admitted writers before latching the local read-only state.
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [read_only.LOCK])
            standby_drain.lock_control()
        mode, _ = DeploymentMode.objects.select_for_update().get_or_create(pk=1)
        if deposed and mode.deposed_generation != generation:
            mode.deposed_generation = generation
            mode.save(update_fields=["deposed_generation"])
        if deposed:
            standby_drain.synchronize(standby_drain.Refusal(read_only.DEPOSED_REASON))
        if mode.authority_checked_at is None or started >= mode.authority_checked_at:
            mode.authority_generation = generation
            mode.authority_checked_at = started
            mode.authority_readable = readable
            if readable and authority is not None:
                standby = authority.model_dump(
                    mode="json", include={"state", "reading", "failure", "fence_started_at"}
                )
                if authority.state in ("migrating", "promoting"):
                    if authority.selected:
                        standby["cutoff_at"] = authority.selected.cutoff_at.isoformat()
                    if standby["fence_started_at"] is None:
                        previous = mode.authority_standby
                        prior = (
                            previous.get("fence_started_at")
                            if previous.get("state") == authority.state
                            else None
                        )
                        standby["fence_started_at"] = prior or started.isoformat()
                mode.authority_standby = standby
            mode.save(
                update_fields=[
                    "authority_generation",
                    "authority_checked_at",
                    "authority_readable",
                    "authority_standby",
                ]
            )


def reading(generation: str, now: datetime) -> tuple[bool, bool, datetime | None]:
    mode = DeploymentMode.objects.filter(pk=1, authority_generation=generation).first()
    if mode is None:
        return False, False, None
    at = mode.authority_checked_at
    readable = mode.authority_readable and at is not None and now - at <= STALE_AFTER
    return readable, mode.deposed_generation == generation, at
