"""Values reach PostgreSQL as bind parameters, never inside a statement's text (ADR 0395).

The text PostgreSQL holds for a running statement is what pg_stat_activity shows, and what
Cloud SQL Query Insights and RDS Performance Insights sample and keep. ``current_query()``
returns that same text, so each statement here reads back what PostgreSQL was given.
"""

from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models.expressions import RawSQL

from iki_server.tasks.runner import listen_connection

#: A value that can only be in the text if it was written into it.
MARKER = "iki-bind-marker-7d2f"


def test_django_binds_on_the_server() -> None:
    assert getattr(connection.features, "uses_server_side_binding", False)


def test_an_orm_query_sends_its_values_apart_from_its_text(db: None) -> None:
    sent = (
        ContentType.objects.exclude(app_label=MARKER)
        .annotate(sent=RawSQL("current_query()", ()))
        .values_list("sent", flat=True)[:1]
        .get()
    )
    assert MARKER not in sent
    assert "$1" in sent


def test_a_raw_cursor_sends_its_values_apart_from_its_text(db: None) -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_query(), %s::text", [MARKER])
        sent, value = cursor.fetchone()
    assert value == MARKER
    assert MARKER not in sent
    assert "$1" in sent


def test_a_connection_of_its_own_sends_its_values_apart_from_its_text(db: None) -> None:
    with listen_connection() as conn:
        row = conn.execute("SELECT current_query(), %s::text", [MARKER]).fetchone()
    assert row is not None
    sent, value = row
    assert value == MARKER
    assert MARKER not in sent
    assert "$1" in sent


def test_a_list_of_any_length_goes_as_one_array(db: None) -> None:
    """PostgreSQL takes at most 65,535 parameters: a list is one, however long."""
    kept = ContentType.objects.order_by("pk").first()
    assert kept is not None
    many = [*range(-70_000, 0), kept.pk]
    numbers = ContentType.objects.filter(pk__in=many).annotate(sent=RawSQL("current_query()", ()))
    found = numbers.values_list("pk", "sent").get()
    assert found[0] == kept.pk
    assert "= ANY($1::bigint[])" in found[1] and "$2" not in found[1]

    names = [f"{MARKER}-{n}" for n in range(70_000)] + [kept.app_label]
    labelled = ContentType.objects.filter(app_label__in=names, model=kept.model)
    sent = labelled.annotate(sent=RawSQL("current_query()", ())).values_list("sent", flat=True)
    assert MARKER not in sent.get()

    related = Permission.objects.filter(content_type__in=[*range(-70_000, 0), kept.pk])
    assert set(related.values_list("content_type", flat=True)) <= {kept.pk}


def test_an_empty_list_matches_nothing(db: None) -> None:
    assert not ContentType.objects.filter(pk__in=[]).exists()
    assert ContentType.objects.exclude(pk__in=[None]).exists()
