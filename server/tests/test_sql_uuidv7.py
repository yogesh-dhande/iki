import uuid

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db


def test_set_based_writes_can_generate_uuidv7() -> None:
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.iki_uuidv7() FROM generate_series(1, 64)")
        identifiers = [value for (value,) in cursor.fetchall()]
    assert len(set(identifiers)) == 64
    assert all(value.version == 7 and value.variant == uuid.RFC_4122 for value in identifiers)
    assert [value.time for value in identifiers] == sorted(value.time for value in identifiers)
