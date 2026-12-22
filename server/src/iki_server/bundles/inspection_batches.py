"""Pin the evidence in the revision snapshot without moving IDs through the requester."""

from uuid import UUID

from django.db import connection
from django.db.models import Func, QuerySet, UUIDField

from iki_server.accounts.models import User
from iki_server.audit import records
from iki_server.bundles.models import EVIDENCE_BATCH, BundleExport, InspectionBatch
from iki_server.entities.models import Entity
from iki_server.entities.values import shape


def freeze(user: User, made: BundleExport, revisions: dict[str, set[int]]) -> int:
    """One set per record, through its last selected revision, shared by all its copies."""
    # The snapshot defines what existed here. An imported signature or withdrawal
    # keeps its source clock, which can be ahead of the clock on this deployment.
    targets = Entity.objects.filter(pk__in=revisions).values_list("pk", "type")
    kinds = {str(pk): shape(type_).model._meta.model_name for pk, type_ in targets}
    events, params = (
        records.visible(user)
        .order_by()
        .values("id", "target_type", "target_id", "data")
        .query.sql_with_params()
    )
    with connection.cursor() as cursor:
        cursor.execute(
            f"""  -- Only the ORM's parameterized visibility query is interpolated.
            WITH selected AS (
                SELECT * FROM unnest(%s::uuid[], %s::integer[], %s::text[])
                    AS pick(record_id, revision, target_type)
            ), signed AS (
                SELECT p.record_id, s.id
                FROM selected p JOIN iki_signature s ON s.entity_id = p.record_id
                WHERE s.revision <= p.revision
            ), evidence AS (
                SELECT p.record_id, 'event' AS kind, e.id
                FROM selected p JOIN ({events}) e ON e.target_id = p.record_id::text
                    AND e.target_type IN ('entity', p.target_type)
                WHERE jsonb_typeof(e.data->'revision') IS DISTINCT FROM 'number'
                    OR e.data->'revision' <= to_jsonb(p.revision)
                UNION ALL
                SELECT record_id, 'signature', id FROM signed
                UNION ALL
                SELECT s.record_id, 'withdrawal', s.id
                FROM signed s JOIN iki_signature_withdrawal w ON w.signature_id = s.id
            ), numbered AS (
                SELECT *, (row_number() OVER (PARTITION BY record_id, kind) - 1) / %s AS batch
                FROM evidence
            ), saved AS (
                INSERT INTO iki_inspection_batch (id, export_id, record_id, kind, ids)
                SELECT public.iki_uuidv7(), %s, record_id, kind, array_agg(id)
                FROM numbered GROUP BY record_id, kind, batch
                RETURNING cardinality(ids) AS n
            )
            SELECT coalesce(sum(n), 0) FROM saved
            """,  # noqa: S608 - ORM query with bound parameters
            [
                list(revisions),
                [max(numbers) for numbers in revisions.values()],
                [kinds[record] for record in revisions],
                *params,
                EVIDENCE_BATCH,
                made.pk,
            ],
        )
        count: int = cursor.fetchone()[0]
    return count


def ids(made: BundleExport, entity: Entity, kind: str) -> QuerySet[InspectionBatch, UUID]:
    """A subquery intersected with the worker's current access."""
    return (
        InspectionBatch.objects.filter(export=made, record_id=entity.pk, kind=kind)
        .annotate(item=Func("ids", function="unnest", output_field=UUIDField()))
        .values_list("item", flat=True)
    )


def release(made: BundleExport) -> None:
    InspectionBatch.objects.filter(export=made).delete()
