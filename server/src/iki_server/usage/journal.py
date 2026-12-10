"""The durable, read-only interface to deployment resource observations."""

from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import uuid4

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from iki_server.core.models import UsageJournal, UsagePage, UsageRevision
from iki_server.org.calendar import project_date

SCHEMA = "iki.usage/v1"
PAGE_SIZE = 1000
MAX_BYTES = 2**63 - 1
MAX_COUNT = 2**31 - 1
IDENTIFIER = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
CURSOR = r"^[A-Za-z0-9_.~=\-]{0,512}$"
INSTANT = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$"
Identifier = Annotated[str, Field(pattern=IDENTIFIER)]
ByteCount = Annotated[int, Field(ge=0, le=MAX_BYTES)]
Count = Annotated[int, Field(ge=0, le=MAX_COUNT)]
Instant = Annotated[str, Field(pattern=INSTANT)]


class CursorUnavailable(ValueError):  # noqa: N818
    pass


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: Identifier
    revision: Annotated[int, Field(ge=1, le=MAX_COUNT)]


class Attempt(Fact):
    kind: Literal["attempt"]
    run_id: Identifier
    retry_of: Identifier | None
    pool_id: Identifier
    pool: Literal["managed", "self_hosted"]
    cpu_millis: Count
    memory_bytes: ByteCount
    gpus: Count
    start: Instant | None
    end: Instant | None
    outcome: Literal["succeeded", "failed", "cancelled"]
    failure_reason: (
        Literal[
            "node_loss", "preemption", "platform_incident", "user_exit", "resource_limit", "unknown"
        ]
        | None
    )

    @model_validator(mode="after")
    def interval_and_outcome(self) -> "Attempt":
        if self.id.startswith("storage:") or self.retry_of == self.id:
            raise ValueError("Invalid attempt identifier or retry link.")
        if (self.outcome == "failed") != (self.failure_reason is not None):
            raise ValueError("Only a failed attempt has a failure reason.")
        if self.start is None and self.end is None and self.outcome != "succeeded":
            return self
        if self.start is None or self.end is None:
            raise ValueError("An executed attempt needs both timestamps.")
        first, last = datetime.fromisoformat(self.start), datetime.fromisoformat(self.end)
        if not 2000 <= first.year <= last.year <= 9998 or last < first:
            raise ValueError("The execution interval is outside the supported range.")
        if self.pool == "managed" and not (self.cpu_millis or self.gpus):
            raise ValueError("An executed attempt needs reserved CPU or GPU capacity.")
        return self


class Storage(Fact):
    kind: Literal["storage"]
    day: Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
    bucket_bytes: ByteCount | None
    database_bytes: ByteCount | None

    @model_validator(mode="after")
    def sample_identity(self) -> "Storage":
        if (
            self.id != f"storage:{self.day}"
            or not 2000 <= date.fromisoformat(self.day).year <= 9998
        ):
            raise ValueError("A sample ID must name its UTC day.")
        return self


class Void(Fact):
    kind: Literal["attempt", "storage"]
    void: Literal[True]


Record = Attempt | Storage | Void
record_type: TypeAdapter[Record] = TypeAdapter(Record)


def append(observations: Iterable[Mapping[str, object]]) -> int:
    """Append changed records in one page. A retry of the same observation is a no-op."""
    batch = list(observations)
    if not batch:
        return 0
    if len(batch) > PAGE_SIZE:
        raise ValueError("A page can hold at most 1,000 observations.")
    identities = [item.get("id") for item in batch]
    if any(not isinstance(source, str) for source in identities) or len(set(identities)) != len(
        identities
    ):
        raise ValueError("Expected one observation per source ID in a page.")

    with transaction.atomic():
        stream = UsageJournal.objects.select_for_update().get(pk=1)
        latest = {
            row.source_id: row.fact
            for row in UsageRevision.objects.filter(source_id__in=identities)
            .order_by("source_id", "-revision")
            .distinct("source_id")
        }
        pending = []
        for item in batch:
            prior = latest.get(str(item["id"]))
            parsed = record_type.validate_python(
                {**item, "revision": prior["revision"] + 1 if prior else 1}
            )
            if (
                isinstance(parsed, Storage)
                and date.fromisoformat(parsed.day) >= project_date("UTC").today
            ):
                raise ValueError("A daily sample is published only after its UTC day ends.")
            record = parsed.model_dump(mode="json")
            if prior and record["kind"] != prior["kind"]:
                raise ValueError("A revision must keep its record kind.")
            if "void" in record and prior is None:
                raise ValueError("A retraction needs an earlier revision.")
            if prior and record == {**prior, "revision": record["revision"]}:
                continue
            pending.append(record)
        if not pending:
            return 0

        page = UsagePage.objects.create(cursor=uuid4().hex, previous=stream.tail)
        UsageRevision.objects.bulk_create(
            UsageRevision(
                source_id=record["id"],
                revision=record["revision"],
                page=page,
                position=position,
                fact=record,
            )
            for position, record in enumerate(pending)
        )
        stream.tail = page.cursor
        stream.save(update_fields=["tail"])
        return len(pending)


def read(cursor: str = "") -> dict[str, Any]:
    """Read one committed page. A caught-up read does not reserve a boundary or write."""
    stream = UsageJournal.objects.get(pk=1)
    page = UsagePage.objects.filter(previous=cursor).first()
    if page is None and cursor and not UsagePage.objects.filter(pk=cursor).exists():
        raise CursorUnavailable
    return {
        "schema": SCHEMA,
        "deployment_id": str(stream.deployment_id),
        "cursor": cursor,
        "next_cursor": page.cursor if page else cursor,
        "records": list(page.revisions.order_by("position").values_list("fact", flat=True))
        if page
        else [],
    }
