"""Small acknowledgements kept outside the restorable database (ADR 0347, ADR 0418).

Each receipt says its layout's ``version``. A later release may add fields to it without
changing the version, and every release reads the fields it knows of any receipt of a
version it reads: so a database restored to an earlier release reads the receipts its newer
writer kept. A release that changes what a field means gives the layout a new version. A
receipt that can't be read (a version this release doesn't read, a malformed document, or
one whose content doesn't match its key) is :class:`Unreadable`, never absent.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from typing import Literal
from uuid import UUID

import structlog
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from iki_server.core.models import RecoveryKind
from iki_server.files import storage
from iki_server.tasks import task

logger = structlog.get_logger("iki.recovery")
MAX_RECEIPT = 4096
REPORT_SECONDS = 3.0
ReceiptResult = Literal["started", "done"]


class Receipt(BaseModel):
    # A newer release's receipt may carry fields this one doesn't know: it reads the rest.
    model_config = ConfigDict(extra="ignore", frozen=True)

    #: The layout's version, which a change of what a field means moves.
    version: Literal[1] = 1
    kind: RecoveryKind
    object_id: UUID
    result: ReceiptResult
    observed_at: datetime
    reference: str = Field(max_length=254)
    job_id: UUID | None = None


def remember(
    kind: RecoveryKind,
    object_id: UUID,
    *,
    reference: str,
    result: ReceiptResult = "done",
    job_id: UUID | None = None,
) -> None:
    if not storage.configured():
        return
    receipt = Receipt(
        kind=kind,
        object_id=object_id,
        result=result,
        reference=reference[:254],
        job_id=job_id,
        observed_at=timezone.now(),
    )
    try:
        storage.put_recovery_receipt(
            storage.recovery_receipt_key(kind, object_id, result, job_id),
            receipt.model_dump_json().encode(),
        )
    except Exception as error:
        # The acknowledgement is separate from the work. A storage failure must not
        # cause an otherwise completed send to be tried again in the live deployment.
        logger.warning(
            "recovery_receipt_unavailable",
            kind=kind,
            object_id=str(object_id),
            error_type=type(error).__name__,
        )


def remember_report(job_id: UUID, members: Sequence[UUID], *, failure: str | None = None) -> None:
    """Keep independent evidence for the leader first, then its pack, under one deadline."""
    if not storage.configured():
        return
    deadline = monotonic() + REPORT_SECONDS
    attempts = (job_id, *members)
    for index, attempt in enumerate(attempts):
        if monotonic() >= deadline:
            logger.warning(
                "recovery_receipt_unavailable",
                kind=RecoveryKind.JOB,
                object_id=str(attempt),
                job_id=str(job_id),
                error_type="DeadlineExceeded",
                skipped=len(attempts) - index,
            )
            break
        reference = "worker completion"
        if failure is not None:
            reference = f"worker report: {failure}"
            if index:
                reference = f"packed {reference}"
        remember(RecoveryKind.JOB, attempt, reference=reference)


def handoff(
    kind: RecoveryKind,
    object_id: UUID,
    *,
    reference: str,
    result: ReceiptResult = "done",
    job_id: UUID | None = None,
) -> None:
    """The gateway has a database identity. The task runner owns receipt storage."""
    if storage.configured():
        receipt = Receipt(
            kind=kind,
            object_id=object_id,
            result=result,
            reference=reference[:254],
            job_id=job_id,
            observed_at=timezone.now(),
        )
        publish.enqueue(receipt.model_dump_json())


@task(max_attempts=6)
def publish(document: str) -> str:
    receipt = Receipt.model_validate_json(document)
    storage.put_recovery_receipt(
        storage.recovery_receipt_key(
            receipt.kind, receipt.object_id, receipt.result, receipt.job_id
        ),
        document.encode(),
    )
    return "kept recovery acknowledgement"


@dataclass(frozen=True)
class Unreadable:
    """A receipt this release can't read, by its key in the receipt store."""

    key: str


def read(key: str) -> Receipt | None:
    try:
        with storage.open_object(storage.uri(key)) as obj:
            return Receipt.model_validate_json(obj.read(MAX_RECEIPT + 1))
    except (ValidationError, ValueError) as error:
        logger.warning("recovery_receipt_invalid", error_type=type(error).__name__)
        return None


def since(point: datetime, involved: set[UUID]) -> Iterator[Receipt | Unreadable]:
    """Find effects outside the restore, including earlier receipts for pending work, and
    each such receipt that can't be read."""
    if not storage.configured():
        return
    ids = {str(pk) for pk in involved}
    prefix = storage.recovery_receipt_prefix()
    for key, modified in storage.recovery_receipts():
        # A reply can precede the restore point while its database commit follows it.
        # Keep older receipts for work the restored database still has pending.
        relevant = bool(ids.intersection(key.removeprefix(prefix).split("/")))
        if not (relevant or modified >= point.replace(microsecond=0)):
            continue
        receipt = read(key)
        if receipt is None or key != storage.recovery_receipt_key(
            receipt.kind, receipt.object_id, receipt.result, receipt.job_id
        ):
            # Its time can't be trusted either: one written since the point may matter.
            yield Unreadable(key)
        elif relevant or receipt.observed_at >= point:
            yield receipt
