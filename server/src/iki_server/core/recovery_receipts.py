"""Small acknowledgements kept outside the restorable database."""

from collections.abc import Iterator
from datetime import datetime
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
ReceiptResult = Literal["started", "done"]


class Receipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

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


def read(key: str) -> Receipt | None:
    try:
        with storage.open_object(storage.uri(key)) as obj:
            return Receipt.model_validate_json(obj.read(MAX_RECEIPT + 1))
    except (ValidationError, ValueError) as error:
        logger.warning("recovery_receipt_invalid", error_type=type(error).__name__)
        return None


def since(point: datetime, involved: set[UUID]) -> Iterator[Receipt]:
    """Find effects outside the restore, including earlier receipts for pending work."""
    if not storage.configured():
        return
    ids = {str(pk) for pk in involved}
    prefix = storage.recovery_receipt_prefix()
    for key, modified in storage.recovery_receipts():
        # A reply can precede the restore point while its database commit follows it.
        # Keep older receipts for work the restored database still has pending.
        relevant = bool(ids.intersection(key.removeprefix(prefix).split("/")))
        if (
            (relevant or modified >= point.replace(microsecond=0))
            and (receipt := read(key))
            and (relevant or receipt.observed_at >= point)
            and key
            == storage.recovery_receipt_key(
                receipt.kind, receipt.object_id, receipt.result, receipt.job_id
            )
        ):
            yield receipt
