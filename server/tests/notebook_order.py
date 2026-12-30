"""Independent check of the project notebook's ordering keys."""

from iki_plugin_iki__core.models import NotebookEntry
from iki_server.entities.models import NotebookEdit, NotebookLastEdit


def assert_notebook_order() -> None:
    # Replay in sequence order. Imported timestamps needn't increase with sequence.
    saved = dict(
        NotebookEdit.objects.order_by("entity_id", "sequence").values_list(
            "entity_id", "created_at"
        )
    )
    expected = {
        (
            entry.pk,
            entry.owner_project_id,
            entry.archived_at is not None,
            max(entry.updated_at, saved.get(entry.pk, entry.updated_at)),
        )
        for entry in NotebookEntry.objects.filter(purged_at__isnull=True)
    }
    assert expected
    assert (
        set(
            NotebookLastEdit.objects.values_list("entity_id", "project_id", "archived", "edited_at")
        )
        == expected
    )
