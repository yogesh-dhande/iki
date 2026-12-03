import pytest
from django.db import connection

from iki_server.core import cutover_data
from iki_server.core.models import UsageJournal, UsagePage
from iki_server.usage import journal

pytestmark = pytest.mark.django_db


def test_same_count_change_and_sequence_state() -> None:
    UsageJournal.objects.get_or_create(pk=1)
    with connection.cursor() as cursor:
        cursor.execute("CREATE TABLE cutover_example (id serial PRIMARY KEY, value text)")
        cursor.execute("INSERT INTO cutover_example VALUES (DEFAULT, NULL)")
    with cutover_data.read_snapshot(60):
        before = cutover_data.capture()
    with connection.cursor() as cursor:
        cursor.execute("UPDATE cutover_example SET value = ''")
        cursor.execute("SELECT setval('cutover_example_id_seq', 1, false)")
        cursor.execute("ALTER SEQUENCE cutover_example_id_seq OWNED BY NONE")
    with cutover_data.read_snapshot(60):
        after = cutover_data.capture()
    first, second = before.tables["cutover_example"], after.tables["cutover_example"]
    assert first.rows == second.rows == 1
    assert first.definition == second.definition
    assert first.sha256 != second.sha256
    assert before.sequences["cutover_example_id_seq"].is_called
    assert not after.sequences["cutover_example_id_seq"].is_called
    assert (
        before.sequences["cutover_example_id_seq"].definition
        != after.sequences["cutover_example_id_seq"].definition
    )


def test_missing_committed_cursor() -> None:
    stream, _ = UsageJournal.objects.get_or_create(pk=1)
    UsageJournal.objects.filter(pk=stream.pk).update(tail="missing")
    with pytest.raises(cutover_data.CutoverError) as caught:
        cutover_data.usage()
    assert caught.value.code == "usage_cursor_unavailable"


def test_saved_journal_has_no_disconnected_pages() -> None:
    UsageJournal.objects.get_or_create(pk=1)
    journal.append(
        [
            {
                "id": "storage:2020-01-01",
                "kind": "storage",
                "day": "2020-01-01",
                "bucket_bytes": 20,
                "database_bytes": 100,
            }
        ]
    )
    assert cutover_data.usage().pages >= 1
    UsagePage.objects.create(cursor="orphan", previous="missing")
    with pytest.raises(cutover_data.CutoverError) as caught:
        cutover_data.usage()
    assert caught.value.code == "usage_cursor_unavailable"
