"""Create-only records of recovery administration, separate from the mutable authority."""

import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from functools import wraps
from typing import Any, Literal
from urllib.parse import quote
from uuid import UUID, uuid4

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from iki_server.audit import log as audit
from iki_server.core import recovery_authority as journal

Phase = Literal["started", "succeeded", "failed"]


def _keys(config: Mapping[str, Any], prefix: str) -> Iterator[str]:
    bucket = config["bucket"]
    if config["provider"] == "aws":
        pages = journal._s3(config).get_paginator("list_objects_v2")
        for page in pages.paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                yield item["Key"]
    else:
        url = f"https://storage.googleapis.com/storage/v1/b/{quote(bucket, safe='')}/o"
        params = {"prefix": prefix, "fields": "items(name),nextPageToken"}
        with journal._google_session() as session:
            while True:
                response = session.get(url, params=params, timeout=(3, 5), allow_redirects=False)
                response.raise_for_status()
                body = response.json()
                for item in body.get("items", []):
                    yield item["name"]
                token = body.get("nextPageToken")
                if not token:
                    return
                params["pageToken"] = token


def _create(config: Mapping[str, Any], key: str, data: bytes) -> None:
    bucket = config["bucket"]
    if config["provider"] == "aws":
        journal._s3(config).put_object(
            Bucket=bucket, Key=key, Body=data, ContentType="application/json", IfNoneMatch="*"
        )
    else:
        with journal._google_session(write=True) as session:
            response = session.post(
                f"https://storage.googleapis.com/upload/storage/v1/b/{quote(bucket, safe='')}/o",
                params={"uploadType": "media", "name": key, "ifGenerationMatch": "0"},
                data=data,
                headers={"Content-Type": "application/json"},
                timeout=(3, 5),
                allow_redirects=False,
            )
            response.raise_for_status()


def warn_unfinished(config: Mapping[str, Any], warn: Callable[[str], object]) -> None:
    prefix = f"{config['key']}.operations/"
    keys = set(_keys(config, prefix))
    for key in sorted(keys):
        stem, _, suffix = key.removeprefix(prefix).partition("/")
        if suffix == "intent.json" and f"{prefix}{stem}/outcome.json" not in keys:
            warn(
                f"Recovery operation {UUID(stem)} started, outcome unknown. "
                "Check it before retrying."
            )


@contextmanager
def operation(
    config: Mapping[str, Any], step: str, operator: str, warn: Callable[[str], object]
) -> Iterator[None]:
    """Bracket the SQL, including all transactions in a quiet window. Never log arguments."""
    if not 1 <= len(operator.strip()) <= 254:
        raise CommandError(
            "Supply --operator with the responsible person or service (1 to 254 characters)."
        )
    if (
        config.get("provider") not in ("aws", "gcp")
        or not config.get("bucket")
        or not config.get("key")
    ):
        raise CommandError("Configure the recovery authority bucket and key before this operation.")
    prefix = f"{config['key']}.operations/"
    identity = uuid4()

    def record(phase: Phase) -> None:
        name = "intent" if phase == "started" else "outcome"
        data = json.dumps(
            {
                "operation_id": str(identity),
                "operator": operator.strip(),
                "step": step,
                "at": timezone.now().isoformat(),
                "outcome": phase,
            }
        ).encode()
        _create(config, f"{prefix}{identity}/{name}.json", data)

    try:
        warn_unfinished(config, warn)
        record("started")
    except Exception:
        raise CommandError("Could not record recovery intent. No SQL was run.") from None
    # On process termination an unmatched intent is more accurate than a claimed failure.
    try:
        yield
    except Exception:
        try:
            record("failed")
        except Exception:
            warn(
                f"Recovery operation {identity} started, outcome unknown. Check it before retrying."
            )
        raise
    try:
        record("succeeded")
    except Exception:
        raise CommandError(
            f"Recovery operation {identity} completed but its outcome could not be recorded. "
            "Verify the result before retrying."
        ) from None


# Record only closed-vocabulary operations. Never serialize a parsed option,
# connection string, SQL text, exception, approval document or secret name.
_ACTIONS = {
    "standby_subscription": (
        "create-seed",
        "issue-publisher",
        "rotate-publisher",
        "start-seed",
        "detach",
    ),
    "standby_drain": ("begin", "abort", "promote", "end"),
    "recovery_sequence_watermark": ("publish", "restore"),
    "read_only_mode": ("enable", "disable"),
    "recovery_mode": ("enable", "disable"),
}


def recorded[**P, R](handle: Callable[P, R]) -> Callable[P, R]:
    """Use only the command name and its fixed parser choices as step names."""
    name = handle.__module__.rsplit(".", 1)[-1]

    @wraps(handle)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        command = args[0]
        if not isinstance(command, BaseCommand):
            raise TypeError("Record only a management command.")
        health = settings.IKI_BACKUP_HEALTH
        location = health.get("authority")
        if name in {"read_only_mode", "recovery_mode"} and (
            not location or kwargs.get("mode") not in ("enable", "disable")
        ):
            return handle(*args, **kwargs)
        step = name
        if name in _ACTIONS:
            action = kwargs.get("action") or kwargs.get("mode")
            if action not in _ACTIONS[name]:
                raise CommandError("Unknown standby control action.")
            step = f"{name} {action}"
        config = {"provider": health.get("provider"), **(location or {})}
        if name in {"apply_standby_release", "verify_recovery_standby"} and kwargs.get("bucket"):
            config = {k: kwargs.get(k) for k in ("provider", "bucket", "key", "region")}
        operator = str(
            (kwargs["operator"] or "") if "operator" in kwargs else audit.current_actor_label()
        )
        with operation(config, step, operator, command.stderr.write):
            return handle(*args, **kwargs)

    return run
