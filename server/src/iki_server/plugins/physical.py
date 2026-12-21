"""Release-owned physical recipes, reconciled after the plugins' logical migrations."""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal

from django.contrib.postgres.indexes import GinIndex
from django.contrib.postgres.search import SearchVector
from django.db import DEFAULT_DB_ALIAS, DatabaseError, connection, connections
from django.db.backends.utils import CursorWrapper
from django.db.migrations.state import ProjectState
from django.db.models import F, Index, TextField, Value
from django.db.models.functions import Left
from psycopg import sql
from pydantic import BaseModel, ConfigDict

from iki_server.entities import words
from iki_spec import conditions, naming

SCHEMA = "public"
OWNER = "iki:word-index"
SIDE_OWNER = "iki:word-index-side"
LOCK_TIMEOUT_MS = 5_000
STATEMENT_TIMEOUT_MS = 60_000
Action = Literal["create", "adopt", "replace", "drop", "conflict"]
_ColumnIdentity = tuple[int, int]


class PhysicalError(Exception):
    """The catalog or its lock state prevents a physical change."""


@dataclass(frozen=True, order=True)
class WordIndex:
    table: str
    column: str

    @property
    def name(self) -> str:
        return naming.index_name(self.table, self.column, "fts")

    @property
    def side(self) -> str:
        return f"{self.name}_side"

    @property
    def swap(self) -> str:
        return f"{self.name}_swap"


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

    @property
    def concurrent(self) -> bool:
        return self.action in ("create", "replace") and self.lock == "no_data_lock"

    def describe(self) -> str:
        lock = {
            "blocks_writes": "blocks writes",
            "blocks_reads_and_writes": "blocks reads and writes",
            "no_data_lock": "no lock that blocks reads or writes",
        }[self.lock]
        method = " by concurrent build and rename" if self.concurrent else ""
        return (
            f"{self.action} word index {self.name} on {self.table}.{self.column}{method} ({lock})"
        )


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
    side: bool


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
        WHERE ns.nspname = %s AND strpos(tab.relname, '__') > 0
            AND (strpos(idx.relname, '_fts_') > 0 OR description.description IN (%s, %s))
        """,
        [SCHEMA, OWNER, SIDE_OWNER],
    )
    found: dict[str, _Index] = {}
    for name, expression, definition, table, column, quoted, comment, ready, layout in cursor:
        identity = WordIndex(table, column)
        legacy = (
            comment is None
            and layout
            and name == identity.name
            and expression
            in (_legacy_expression(quoted, None), _legacy_expression(quoted, 100_000))
        )
        # PostgreSQL can leave an unmarked index if an interrupted concurrent build made
        # it into the catalog. Only recognize the exact reserved name, recipe and layout.
        side = comment == SIDE_OWNER or (
            comment is None
            and name == identity.side
            and layout
            and expression
            == words.expression(sql.SQL(quoted), conditions.WORDS_SEARCHED).as_string()
        )
        if legacy or comment == OWNER or side:
            found[name] = _Index(
                name,
                expression,
                definition,
                table,
                column,
                quoted,
                comment == OWNER,
                ready,
                layout,
                side,
            )
    return found


def snapshot() -> list[dict[str, Any]]:
    """Evidence for active indexes, including the legacy recipes a release takes over.

    Side indexes can be resumed or rebuilt and never replace the active index before commit.
    """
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
        if not index.side
    ]


def _step(
    action: Action, index: WordIndex, name: str, current: _Index | None, *, online: bool = False
) -> PhysicalStep:
    lock: Literal["blocks_writes", "blocks_reads_and_writes", "no_data_lock"] = "no_data_lock"
    if not online and action == "create":
        lock = "blocks_writes"
    elif (not online and action == "replace") or action == "drop":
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


def legacy_adoptions(*, using: str = DEFAULT_DB_ALIAS) -> list[PhysicalStep]:
    """Mark legacy indexes before logical changes can rename their columns or tables."""
    with connections[using].cursor() as cursor:
        found = _catalog(cursor)
    return [
        _step("adopt", WordIndex(index.table, index.column), name, index)
        for name, index in sorted(found.items())
        if not index.owned and not index.side
    ]


def _taken(cursor: CursorWrapper, names: Iterable[str]) -> set[str]:
    cursor.execute(
        """
        SELECT relname FROM pg_class
        JOIN pg_namespace ns ON ns.oid = relnamespace
        WHERE ns.nspname = %s AND relname = ANY(%s)
        """,
        [SCHEMA, list(names)],
    )
    return {name for (name,) in cursor.fetchall()}


def _live_columns(
    cursor: CursorWrapper, wanted: Iterable[WordIndex]
) -> dict[WordIndex, _ColumnIdentity]:
    cursor.execute(
        """
        SELECT tab.relname, col.attname, tab.oid, col.attnum
        FROM pg_class tab
        JOIN pg_namespace ns ON ns.oid = tab.relnamespace
        JOIN pg_attribute col ON col.attrelid = tab.oid
        WHERE ns.nspname = %s AND tab.relname = ANY(%s) AND tab.relkind = 'r'
            AND col.attnum > 0 AND NOT col.attisdropped AND col.atttypid = 'text'::regtype
        """,
        [SCHEMA, sorted({index.table for index in wanted})],
    )
    return {WordIndex(table, column): (oid, number) for table, column, oid, number in cursor}


def _matches(index: _Index, limit: int) -> bool:
    return (
        index.ready
        and index.layout_matches
        and index.expression == words.expression(sql.SQL(index.quoted_column), limit).as_string()
    )


def plan(
    wanted: Iterable[WordIndex], *, online: bool = True, using: str = DEFAULT_DB_ALIAS
) -> list[PhysicalStep]:
    """Inspect the current database. Target tables may still need their logical migrations."""
    expected = {index.name: index for index in wanted}
    sides = {index.side for index in expected.values()}
    with connections[using].cursor() as cursor:
        found = _catalog(cursor)
        taken = _taken(
            cursor, expected.keys() | sides | {index.swap for index in expected.values()}
        )
        live = _live_columns(cursor, expected.values()) if online else {}
    steps: list[PhysicalStep] = []
    for name, existing in sorted(found.items()):
        if name not in expected and name not in sides:
            steps.append(_step("drop", WordIndex(existing.table, existing.column), name, existing))
    for name, index in sorted(expected.items()):
        current = found.get(name)
        action: Action
        if name not in taken:
            action = "create"
        elif (
            current is None
            or current.side
            or (current.table, current.column) != (index.table, index.column)
        ):
            action = "conflict"
        elif not _matches(current, conditions.WORDS_SEARCHED):
            action = "replace"
        elif not current.owned:
            action = "adopt"
        else:
            continue
        build_online = index in live and action in ("create", "replace")
        if build_online and index.side in taken:
            side = found.get(index.side)
            if (
                side is None
                or not side.side
                or (side.table, side.column) != (index.table, index.column)
            ):
                steps.append(_step("conflict", index, index.side, side))
                continue
        if build_online and action == "replace" and index.swap in taken:
            steps.append(_step("conflict", index, index.swap, found.get(index.swap)))
            continue
        steps.append(_step(action, index, name, current, online=build_online))
    return steps


@dataclass(frozen=True)
class Prepared:
    column: _ColumnIdentity
    elapsed_ms: float


def _check_conflicts(steps: Sequence[PhysicalStep]) -> None:
    for step in steps:
        if step.action == "conflict":
            raise PhysicalError(
                f"Cannot manage word index {step.name} on {step.table}.{step.column}: "
                "its name is already used by an object Iki does not own."
            )


def _settings(cursor: CursorWrapper, *, local: bool) -> list[tuple[str, int, str]]:
    cursor.execute(
        "SELECT name, setting::integer, current_setting(name) FROM pg_settings "
        "WHERE name IN ('lock_timeout', 'statement_timeout')"
    )
    settings: list[tuple[str, int, str]] = cursor.fetchall()
    budgets = {"lock_timeout": LOCK_TIMEOUT_MS, "statement_timeout": STATEMENT_TIMEOUT_MS}
    for name, value, _ in settings:
        if value == 0 or value > budgets[name]:
            cursor.execute("SELECT set_config(%s, %s, %s)", [name, str(budgets[name]), local])
    return settings


def _restore_settings(
    cursor: CursorWrapper, settings: list[tuple[str, int, str]], *, local: bool
) -> None:
    for name, _, setting in settings:
        cursor.execute("SELECT set_config(%s, %s, %s)", [name, setting, local])


def _failed(step: PhysicalStep, error: DatabaseError) -> PhysicalError:
    kept = " The current word index is still in place." if step.action == "replace" else ""
    return PhysicalError(
        f"Could not {step.describe()} within the {step.lock_timeout_ms} ms lock "
        f"and {step.statement_timeout_ms} ms statement budgets: {error}.{kept}"
    )


def prepare(steps: Sequence[PhysicalStep]) -> dict[str, Prepared]:
    """Build on committed columns while the active index and plugin schema stay in place."""
    _check_conflicts(steps)
    builds = [step for step in steps if step.concurrent]
    if not builds:
        return {}
    if not connection.get_autocommit():
        raise PhysicalError("Prepare concurrent word indexes before the deployment transaction.")
    prepared = {}
    with connection.cursor() as cursor:
        live = _live_columns(cursor, (WordIndex(step.table, step.column) for step in builds))
        found = _catalog(cursor)
        settings = _settings(cursor, local=False)
        try:
            for step in builds:
                index = WordIndex(step.table, step.column)
                if index not in live:
                    raise PhysicalError(f"The table or column for word index {step.name} changed.")
                started = monotonic()
                try:
                    _prepare_side(cursor, step, index, found.get(index.side))
                except DatabaseError as error:
                    raise _failed(step, error) from error
                prepared[step.name] = Prepared(live[index], (monotonic() - started) * 1000)
        finally:
            _restore_settings(cursor, settings, local=False)
    return prepared


def _prepare_side(
    cursor: CursorWrapper, step: PhysicalStep, index: WordIndex, side: _Index | None
) -> None:
    assert step.word_limit is not None  # noqa: S101 - only create/replace is prepared
    if side is not None and side.side and (side.table, side.column) == (index.table, index.column):
        if _matches(side, step.word_limit):
            return
        cursor.execute(
            sql.SQL("DROP INDEX CONCURRENTLY {}").format(sql.Identifier(SCHEMA, index.side))
        )
    _create(cursor, step, index.side, concurrently=True)
    _mark(cursor, index.side, SIDE_OWNER)


def apply(
    steps: Sequence[PhysicalStep],
    prepared: Mapping[str, Prepared] | None = None,
    *,
    using: str = DEFAULT_DB_ALIAS,
) -> list[AppliedStep]:
    """Activate prepared indexes in the guarded transaction. Build new columns there."""
    _check_conflicts(steps)
    if not steps:
        return []
    database = connections[using]
    if not database.in_atomic_block:
        raise PhysicalError("Apply word indexes in the deployment transaction.")
    applied = []
    with database.cursor() as cursor:
        live = (
            _live_columns(cursor, (WordIndex(step.table, step.column) for step in steps))
            if prepared
            else {}
        )
        settings = _settings(cursor, local=True)
        found = _catalog(cursor) if prepared else {}
        for step in steps:
            started = monotonic()
            index = WordIndex(step.table, step.column)
            build = prepared.get(step.name) if prepared else None
            elapsed = 0.0
            try:
                if (
                    build is not None
                    and live.get(index) == build.column
                    and step.action in ("create", "replace")
                ):
                    step = step.model_copy(update={"lock": "no_data_lock"})
                    _activate(cursor, step, index, found.get(index.side))
                    elapsed = build.elapsed_ms
                elif step.concurrent:
                    raise PhysicalError(
                        f"Word index {step.name} needs a prepared concurrent build."
                    )
                else:
                    _apply(cursor, step)
            except DatabaseError as error:
                raise _failed(step, error) from error
            applied.append(
                AppliedStep(
                    step=step, elapsed_ms=round(elapsed + (monotonic() - started) * 1000, 3)
                )
            )
        _restore_settings(cursor, settings, local=True)
    return applied


def _activate(
    cursor: CursorWrapper, step: PhysicalStep, index: WordIndex, side: _Index | None
) -> None:
    assert step.word_limit is not None  # noqa: S101 - only create/replace is prepared
    if (
        side is None
        or not side.side
        or (side.table, side.column) != (index.table, index.column)
        or not _matches(side, step.word_limit)
    ):
        raise PhysicalError(
            f"The prepared word index for {step.table}.{step.column} is missing or invalid."
        )
    if step.action == "replace":
        # Keep the previous recipe available to the old pods and for the reverse hop.
        # RENAME takes ShareUpdateExclusive on the index, compatible with reads and writes.
        _rename(cursor, index.name, index.swap)
        _rename(cursor, index.side, index.name)
        _rename(cursor, index.swap, index.side)
        _mark(cursor, index.side, SIDE_OWNER)
    else:
        _rename(cursor, index.side, index.name)
    _mark(cursor, index.name, OWNER)


def _rename(cursor: CursorWrapper, before: str, after: str) -> None:
    cursor.execute(
        sql.SQL("ALTER INDEX {} RENAME TO {}").format(
            sql.Identifier(SCHEMA, before), sql.Identifier(after)
        )
    )


def _mark(cursor: CursorWrapper, name: str, label: str) -> None:
    cursor.execute(
        sql.SQL("COMMENT ON INDEX {} IS {}").format(
            sql.Identifier(SCHEMA, name), sql.Literal(label)
        )
    )


def _create(cursor: CursorWrapper, step: PhysicalStep, name: str, *, concurrently: bool) -> None:
    assert step.word_limit is not None  # noqa: S101 - every create/replace has a recipe
    cursor.execute(
        sql.SQL("CREATE INDEX {}{} ON {} USING gin ({})").format(
            sql.SQL("CONCURRENTLY " if concurrently else ""),
            sql.Identifier(name),
            sql.Identifier(SCHEMA, step.table),
            words.expression(sql.Identifier(step.column), step.word_limit),
        )
    )


def _apply(cursor: CursorWrapper, step: PhysicalStep) -> None:
    index = sql.Identifier(SCHEMA, step.name)
    if step.action in ("drop", "replace"):
        cursor.execute(sql.SQL("DROP INDEX {}").format(index))
    if step.action in ("create", "replace"):
        _create(cursor, step, step.name, concurrently=False)
    if step.action != "drop":
        _mark(cursor, step.name, OWNER)
