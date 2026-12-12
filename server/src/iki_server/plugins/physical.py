"""Release-owned physical recipes, reconciled after the plugins' logical migrations."""

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.db import DatabaseError, connection
from django.db.backends.utils import CursorWrapper
from django.db.migrations.state import ProjectState
from django.db.models import F, Index, TextField, Value
from django.db.models.functions import Left
from psycopg import sql
from pydantic import BaseModel, ConfigDict

from iki_server.entities import words
from iki_spec import conditions, naming

OWNER = "iki:word-index"
LOCK_TIMEOUT_MS = 5_000
STATEMENT_TIMEOUT_MS = 60_000
Action = Literal["create", "adopt", "replace", "drop", "conflict"]


class PhysicalError(Exception):
    """The catalog or its lock state prevents a physical change."""


@dataclass(frozen=True, order=True)
class WordIndex:
    table: str
    column: str

    @property
    def name(self) -> str:
        return naming.index_name(self.table, self.column, "fts")


class PhysicalStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Action
    table: str
    column: str
    name: str
    current: str | None
    target: str | None
    word_limit: int | None
    lock: Literal["blocks_writes", "blocks_reads_and_writes", "no_data_lock"]
    lock_timeout_ms: int
    statement_timeout_ms: int

    def describe(self) -> str:
        lock = {
            "blocks_writes": "blocks writes",
            "blocks_reads_and_writes": "blocks reads and writes",
            "no_data_lock": "no lock that blocks reads or writes",
        }[self.lock]
        return f"{self.action} word index {self.name} on {self.table}.{self.column} ({lock})"


class AppliedStep(BaseModel):
    step: PhysicalStep
    elapsed_ms: float


def is_legacy_index(table: str, text_fields: Collection[str], index: Index) -> bool:
    """Recognize only the shapes the generator historically made."""
    if not table or type(index) is not GinIndex or len(index.expressions) != 1:
        return False
    if index.deconstruct()[2] != {"name": index.name}:
        return False
    vector = index.expressions[0]
    if type(vector) is not SearchVector or vector.deconstruct()[2] != {"config": "simple"}:
        return False
    sources = vector.get_source_expressions()
    if len(sources) != 1:
        return False
    source = sources[0]
    if type(source) is Left:
        source, length = source.get_source_expressions()
        if type(length) is not Value or type(length.value) is not int or length.value != 100_000:
            return False
    if type(source) is not F:
        return False
    (column,) = source.deconstruct()[1]
    return column in text_fields and index.name == naming.index_name(table, column, "fts")


def logical_state(state: ProjectState) -> ProjectState:
    """Project the historical graph for autodetection, leaving Django's applied state intact."""
    state = state.clone()
    for (app, _), model in state.models.items():
        if naming.plugin_of_label(app):
            indexes = model.options.get("indexes", ())
            if indexes:
                text_fields = {
                    name for name, field in model.fields.items() if isinstance(field, TextField)
                }
                table = model.options.get("db_table", "")
                model.options["indexes"] = [
                    index for index in indexes if not is_legacy_index(table, text_fields, index)
                ]
    return state


@dataclass(frozen=True)
class _Index:
    name: str
    expression: str | None
    definition: str
    table: str
    column: str
    quoted_column: str
    owned: bool
    ready: bool
    layout_matches: bool


def _legacy_expression(column: str, limit: int | None) -> str:
    """PostgreSQL's deparsed form for the two historical expressions."""
    source = f'"left"({column}, {limit})' if limit is not None else column
    return f"to_tsvector('simple'::regconfig, COALESCE({source}, ''::text))"


def _catalog(cursor: CursorWrapper) -> dict[str, _Index]:
    # PostgreSQL keeps an index's column dependencies across a table or column rename.
    # An unmarked legacy index must also match the old expression and reserved name.
    cursor.execute(
        """
        SELECT idx.relname, pg_get_expr(i.indexprs, i.indrelid), pg_get_indexdef(idx.oid),
               tab.relname, col.attname, quote_ident(col.attname), description.description,
               i.indisvalid AND i.indisready,
               am.amname = 'gin' AND op.opcname = 'tsvector_ops'
                   AND op.opcnamespace = 'pg_catalog'::regnamespace
                   AND i.indnatts = 1 AND i.indexprs IS NOT NULL AND i.indpred IS NULL
                   AND idx.reloptions IS NULL AND idx.reltablespace = 0 AND NOT i.indisunique
        FROM pg_index i
        JOIN pg_class idx ON idx.oid = i.indexrelid
        JOIN pg_class tab ON tab.oid = i.indrelid
        JOIN pg_namespace ns ON ns.oid = idx.relnamespace
        JOIN pg_am am ON am.oid = idx.relam
        JOIN pg_opclass op ON op.oid = i.indclass[0]
        JOIN pg_depend dep ON dep.classid = 'pg_class'::regclass AND dep.objid = idx.oid
            AND dep.refclassid = 'pg_class'::regclass AND dep.refobjid = tab.oid
        JOIN pg_attribute col ON col.attrelid = tab.oid AND col.attnum = dep.refobjsubid
            AND col.attnum > 0 AND NOT col.attisdropped AND col.atttypid = 'text'::regtype
        LEFT JOIN pg_description description ON description.objoid = idx.oid
            AND description.classoid = 'pg_class'::regclass AND description.objsubid = 0
        WHERE ns.nspname = current_schema() AND strpos(tab.relname, '__') > 0
            AND (strpos(idx.relname, '_fts_') > 0 OR description.description = %s)
        """,
        [OWNER],
    )
    found: dict[str, _Index] = {}
    for name, expression, definition, table, column, quoted, comment, ready, layout in cursor:
        legacy = (
            comment is None
            and layout
            and name == WordIndex(table, column).name
            and expression
            in (_legacy_expression(quoted, None), _legacy_expression(quoted, 100_000))
        )
        if legacy or comment == OWNER:
            found[name] = _Index(
                name, expression, definition, table, column, quoted, comment == OWNER, ready, layout
            )
    return found


def snapshot() -> list[dict[str, Any]]:
    """Stable evidence for backup and restore, including the old recipes a release takes over."""
    with connection.cursor() as cursor:
        found = _catalog(cursor)
    return [
        {
            "table": index.table,
            "column": index.column,
            "name": index.name,
            "definition": index.definition,
            "owned": index.owned,
            "ready": index.ready,
        }
        for index in sorted(found.values(), key=lambda index: index.name)
    ]


def _step(action: Action, index: WordIndex, name: str, current: _Index | None) -> PhysicalStep:
    lock: Literal["blocks_writes", "blocks_reads_and_writes", "no_data_lock"] = "no_data_lock"
    if action == "create":
        lock = "blocks_writes"
    elif action in ("replace", "drop"):
        lock = "blocks_reads_and_writes"
    limit = conditions.WORDS_SEARCHED if action != "drop" else None
    return PhysicalStep(
        action=action,
        table=index.table,
        column=index.column,
        name=name,
        current=current.definition if current else None,
        target=words.expression(sql.Identifier(index.column), limit).as_string()
        if limit is not None
        else None,
        word_limit=limit,
        lock=lock,
        lock_timeout_ms=LOCK_TIMEOUT_MS,
        statement_timeout_ms=STATEMENT_TIMEOUT_MS,
    )


def legacy_adoptions() -> list[PhysicalStep]:
    """Mark legacy indexes before logical changes can rename their columns or tables."""
    with connection.cursor() as cursor:
        found = _catalog(cursor)
    return [
        _step("adopt", WordIndex(index.table, index.column), name, index)
        for name, index in sorted(found.items())
        if not index.owned
    ]


def plan(wanted: Iterable[WordIndex]) -> list[PhysicalStep]:
    """Inspect the current database. Target tables may still need their logical migrations."""
    expected = {index.name: index for index in wanted}
    with connection.cursor() as cursor:
        found = _catalog(cursor)
        cursor.execute(
            """
            SELECT relname FROM pg_class
            JOIN pg_namespace ns ON ns.oid = relnamespace
            WHERE ns.nspname = current_schema() AND relname = ANY(%s)
            """,
            [list(expected)],
        )
        taken = {name for (name,) in cursor.fetchall()}
    steps: list[PhysicalStep] = []
    for name, existing in sorted(found.items()):
        if name not in expected:
            steps.append(_step("drop", WordIndex(existing.table, existing.column), name, existing))
    for name, index in sorted(expected.items()):
        current = found.get(name)
        action: Action
        if name not in taken:
            action = "create"
        elif current is None or (current.table, current.column) != (index.table, index.column):
            action = "conflict"
        elif (
            not current.ready
            or not current.layout_matches
            or current.expression
            != words.expression(
                sql.SQL(current.quoted_column), conditions.WORDS_SEARCHED
            ).as_string()
        ):
            action = "replace"
        elif not current.owned:
            action = "adopt"
        else:
            continue
        steps.append(_step(action, index, name, current))
    return steps


def apply(steps: Sequence[PhysicalStep]) -> list[AppliedStep]:
    """Use bounded transactional DDL as the migrator. A lock or statement timeout rolls back."""
    for step in steps:
        if step.action == "conflict":
            raise PhysicalError(
                f"Cannot manage word index {step.name} on {step.table}.{step.column}: "
                "its name is already used by an object Iki does not own."
            )
    if not steps:
        return []
    if not connection.in_atomic_block:
        raise PhysicalError("Apply word indexes in the deployment transaction.")
    applied = []
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT name, setting::integer, current_setting(name) FROM pg_settings "
            "WHERE name IN ('lock_timeout', 'statement_timeout')"
        )
        settings = cursor.fetchall()
        budgets = {"lock_timeout": LOCK_TIMEOUT_MS, "statement_timeout": STATEMENT_TIMEOUT_MS}
        for name, value, _ in settings:
            if value == 0 or value > budgets[name]:
                cursor.execute("SELECT set_config(%s, %s, true)", [name, str(budgets[name])])
        cursor.execute("SELECT current_schema()")
        schema = cursor.fetchone()[0]
        for step in steps:
            started = monotonic()
            try:
                _apply(cursor, schema, step)
            except DatabaseError as error:
                raise PhysicalError(
                    f"Could not {step.describe()} within the {step.lock_timeout_ms} ms lock "
                    f"and {step.statement_timeout_ms} ms statement budgets: {error}"
                ) from error
            applied.append(
                AppliedStep(step=step, elapsed_ms=round((monotonic() - started) * 1000, 3))
            )
        for name, _, setting in settings:
            cursor.execute("SELECT set_config(%s, %s, true)", [name, setting])
    return applied


def _apply(cursor: CursorWrapper, schema: str, step: PhysicalStep) -> None:
    index = sql.Identifier(schema, step.name)
    if step.action in ("drop", "replace"):
        cursor.execute(sql.SQL("DROP INDEX {}").format(index))
    if step.action in ("create", "replace"):
        assert step.word_limit is not None  # noqa: S101 - every create/replace has a recipe
        cursor.execute(
            sql.SQL("CREATE INDEX {} ON {} USING gin ({})").format(
                sql.Identifier(step.name),
                sql.Identifier(schema, step.table),
                words.expression(sql.Identifier(step.column), step.word_limit),
            )
        )
    if step.action != "drop":
        cursor.execute(sql.SQL("COMMENT ON INDEX {} IS {}").format(index, sql.Literal(OWNER)))
