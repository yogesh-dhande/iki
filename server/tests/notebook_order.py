"""Independent check of the project notebook's ordering keys."""

from iki_plugin_iki__core.models import NotebookEntry
from iki_server.entities.models import NotebookEdit, NotebookLastEdit


def assert_notebook_order(using: str = "default") -> None:
    # Replay in sequence order. Imported timestamps needn't increase with sequence.
    saved = dict(
        NotebookEdit.objects.using(using)
        .order_by("entity_id", "sequence")
        .values_list("entity_id", "created_at")
    )
    records = (
        NotebookEntry.objects.using(using)
        .filter(purged_at__isnull=True)
        .values_list("pk", "owner_project_id", "archived_at", "updated_at")
    )
    expected = {
        (pk, project, archived is not None, max(updated, saved.get(pk, updated)))
        for pk, project, archived, updated in records
    }
    assert expected
    keys = NotebookLastEdit.objects.using(using).values_list(
        "entity_id", "project_id", "archived", "edited_at"
    )
    assert set(keys) == expected
