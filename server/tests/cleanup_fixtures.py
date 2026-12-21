"""Exercise the standby drain between choosing a cleanup and writing its outcome."""

from collections.abc import Iterator
from contextlib import contextmanager
from unittest import mock

import pytest
from django.db import DatabaseError, connection, models, transaction
from psycopg import sql

from iki_server.core import standby_drain
from iki_server.files import storage


@contextmanager
def refused_cleanup(model: type[models.Model]) -> Iterator[None]:
    """Refuse the update like a drained publisher. Roll the trigger back with the refusal."""
    with pytest.raises(DatabaseError) as refused, transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            cursor.execute(
                "CREATE FUNCTION refuse_cleanup() RETURNS trigger LANGUAGE plpgsql AS $$"
                " BEGIN RAISE EXCEPTION 'Draining' USING ERRCODE = 'IK001'; END; $$"
            )
            cursor.execute(
                sql.SQL(
                    "CREATE TRIGGER refuse_cleanup BEFORE UPDATE ON {}"
                    " FOR EACH ROW EXECUTE FUNCTION refuse_cleanup()"
                )
                .format(sql.Identifier(model._meta.db_table))
                .as_string()
            )
        with mock.patch.object(storage, "client", side_effect=AssertionError("Storage touched")):
            yield
    assert standby_drain.refusal(refused.value) is not None
