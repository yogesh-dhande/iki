"""The release's word-search expression shared by reads and physical indexes."""

from django.contrib.postgres.search import SearchVectorField
from django.db.models import Func
from psycopg import sql

from iki_spec import conditions

CONFIG = "simple"

_VECTOR = sql.SQL(
    "to_tsvector({config}::regconfig, COALESCE(\"left\"({column}, {limit}), ''::text))"
)


def expression(column: sql.Composable, limit: int) -> sql.Composed:
    return _VECTOR.format(config=sql.Literal(CONFIG), column=column, limit=sql.Literal(limit))


def vector(field: str) -> Func:
    template = expression(sql.SQL("%(expressions)s"), conditions.WORDS_SEARCHED).as_string()
    return Func(field, output_field=SearchVectorField(), template=template)
