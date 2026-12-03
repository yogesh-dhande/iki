"""The later notebook entries that used what an entry made (ADR 0335, 62aj).

What an entry made is the records its result tables submitted and the records imported
from the files in its file blocks. Another entry used one when its latest revision
mentions it, shows it as a record block or names it in a working table's cell; when the
entry's lineage depends on it, as an experiment that drew material from it does; or when
the same holds for a record made from it, one step down its lineage, such as an aliquot
of it or a result whose reference names it, or names its registry entry. That record's
entry also counts when it was made by the other entry's result table.

Everything is read as the caller can: entries and records they can't open are left out,
and a made record they can't read is never followed.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING
from uuid import UUID

from django.db import connection
from django.db.models import Q

from iki_plugin_iki__core.models import NotebookEntry, NotebookEntry_body
from iki_server.entities import access, notebook_files
from iki_server.entities.models import Entity, NotebookCaptureRow
from iki_server.graph.models import Edge

if TYPE_CHECKING:
    from iki_server.accounts.models import User

#: The most records an entry is followed from, and records derived from them: past these,
#: the list names what the first ones led to.
MAX_MADE = 200
MAX_DERIVED = 500


def made(user: User, entry: Entity) -> list[UUID]:
    """The records the entry made that the caller can read: its result tables' and those
    imported from its file blocks' files, in its latest revision."""
    captured = NotebookCaptureRow.objects.filter(capture__entity=entry).values("record_id")
    files = set(
        NotebookEntry_body.objects.filter(entity_id=entry.pk, kind="file")
        .filter(file_id__isnull=False)
        .values_list("file_id", flat=True)
    )
    found = access.readable(user).filter(pk__in=captured)
    if files and entry.owner_project is not None:
        imported = notebook_files.records_from(user, entry.owner_project, files)
        found = found | access.readable(user).filter(pk__in=imported.values("pk"))
    return list(found.order_by("pk").values_list("pk", flat=True)[:MAX_MADE])


def used_by(user: User, entry: Entity) -> dict[UUID, list[UUID]]:
    """Each other entry the caller can read that used what ``entry`` made, with the made
    records it used, in the order they were made."""
    own = made(user, entry)
    if not own:
        return {}
    # Each record one step down the lineage, from the made record it came from. A record of
    # a registered type is referred to by its registry entry (ADR 0115): that counts too.
    origin: dict[UUID, set[UUID]] = defaultdict(set)
    via: dict[UUID, set[UUID]] = defaultdict(set)
    for pk, entry_id in Entity.objects.filter(pk__in=own).values_list("pk", "entry_id"):
        origin[pk].add(pk)
        via[pk].add(pk)
        if entry_id is not None:
            via[entry_id].add(pk)
    derived = (
        Edge.objects.filter(on_id__in=list(via))
        .exclude(node_id__in=own)
        .filter(node_id__in=access.readable(user).values("pk"))
        .values_list("node_id", "on_id")[:MAX_DERIVED]
    )
    for node, on in derived:
        origin[node] |= via[on]
    targets = set(origin)
    text = [str(pk) for pk in targets]

    using: dict[UUID, set[UUID]] = defaultdict(set)

    def use(other: UUID, target: UUID) -> None:
        if other != entry.pk:
            using[other] |= origin.get(target, set())

    # Its lineage: what an entry depends on, such as material drawn into an experiment.
    for node, on in Edge.objects.filter(
        on_id__in=targets, node_id__in=NotebookEntry.objects.values("pk")
    ).values_list("node_id", "on_id"):
        use(node, on)
    # Its result tables made a record from one.
    for maker, result in NotebookCaptureRow.objects.filter(record_id__in=targets).values_list(
        "capture__entity_id", "record_id"
    ):
        use(maker, result)
    # Its latest revision mentions one, shows it as a block, or names it in a cell.
    mentions = Q(record_id__in=text)
    for each in text:
        mentions |= Q(kind="prose", prose__contains=[{"mention": each}])
    for writer, shown, prose in NotebookEntry_body.objects.filter(mentions).values_list(
        "entity_id", "record_id", "prose"
    ):
        if shown:
            use(writer, UUID(shown))
        for span in prose or ():
            if (named := span.get("mention")) and UUID(named) in targets:
                use(writer, UUID(named))
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT b.entity_id, c.value->>'record_id' "
            "FROM iki__core_notebookentry__body b "
            "CROSS JOIN LATERAL jsonb_array_elements(b.working_table->'rows') r "
            "CROSS JOIN LATERAL jsonb_each(r->'cells') c "
            "WHERE b.kind = 'working_table' AND jsonb_typeof(c.value) = 'object' "
            "AND c.value->>'record_id' = ANY(%s)",
            [text],
        )
        for table, cell in cursor.fetchall():
            use(table, UUID(cell))

    order = {pk: i for i, pk in enumerate(own)}
    return {
        other: sorted(records, key=order.__getitem__) for other, records in using.items() if records
    }
