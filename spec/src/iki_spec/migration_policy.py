"""The schema and data migration contract shared by validation and standby replay."""

import ast
import re
from collections.abc import Iterable, Sequence
from typing import Literal

import sqlparse

Kind = Literal["schema", "data"]
KIND_HINT = "iki_migration_kind"

SCHEMA_OPERATIONS = frozenset(
    {
        "AddConstraint",
        "AddField",
        "AddIndex",
        "AddIndexConcurrently",
        "AlterConstraint",
        "AlterField",
        "AlterIndexTogether",
        "AlterModelManagers",
        "AlterModelOptions",
        "AlterModelTable",
        "AlterModelTableComment",
        "AlterOrderWithRespectTo",
        "AlterUniqueTogether",
        "AppendOnly",
        "BtreeGistExtension",
        "CreateCollation",
        "CreateExtension",
        "CreateModel",
        "DeleteModel",
        "RemoveConstraint",
        "RemoveField",
        "RemoveIndex",
        "RemoveIndexConcurrently",
        "RenameField",
        "RenameIndex",
        "RenameModel",
        "RewriteHistoryUnit",
        "TrigramExtension",
    }
)
DATA_OPERATIONS = frozenset(
    {
        "ConvertUnit",
        "MigrateValues",
        "RecomputeIdentities",
        "RecordRename",
        "RenameEntityType",
        "RenameStateField",
        "RetireStateField",
        "RunPython",
        "SyncStates",
    }
)

_SCHEMA_SQL = frozenset({"ALTER", "COMMENT", "CREATE", "DROP", "GRANT", "REVOKE"})
_DATA_SQL = frozenset({"DELETE", "INSERT", "MERGE", "SELECT", "TRUNCATE", "UPDATE"})
_REWRITE_SQL = re.compile(r"\b(?:using|default|generated)\b", re.IGNORECASE)
_SESSION_SQL = re.compile(
    r"\b(?:current_(?:catalog|date|role|schema|time|timestamp|user)|"
    r"localtime|localtimestamp|session_user|interval|at\s+time\s+zone)\b",
    re.IGNORECASE,
)
_SESSION_CAST = re.compile(
    r"(?i)::\s*(?:pg_catalog\.)?\s*(?:date|interval|time(?:stamp)?\b|timestamptz|timetz|"
    r"regclass|regcollation|regconfig|regdictionary|regnamespace|regoper(?:ator)?|"
    r"regproc(?:edure)?|regrole|regtype)\b"
)
_SQL_FUNCTION = re.compile(r"\b([a-z_][a-z0-9_]*)\s*\(", re.IGNORECASE)
_IMMUTABLE_SQL_FUNCTIONS = frozenset(
    {
        "abs",
        "coalesce",
        "decimal",
        "greatest",
        "left",
        "least",
        "length",
        "lower",
        "nullif",
        "numeric",
        "pg_catalog",
        "right",
        "round",
        "upper",
        "varchar",
    }
)
_LITERAL_CONSTRUCTORS = frozenset({"Decimal", "UUID", "date", "datetime", "timedelta"})


def operation_kind(name: str, sql_kind: object = None) -> Kind:
    if name in SCHEMA_OPERATIONS:
        return "schema"
    if name in DATA_OPERATIONS:
        return "data"
    if name == "RunSQL":
        if sql_kind == "schema":
            return "schema"
        if sql_kind == "data":
            return "data"
        raise ValueError(f'RunSQL requires hints={{"{KIND_HINT}": "schema" or "data"}}.')
    raise ValueError(f"Iki cannot determine whether {name} changes schema or data.")


def require_single_kind(kinds: Iterable[Kind]) -> None:
    if len(set(kinds)) > 1:
        raise ValueError(
            "This migration changes schema and data. Put its data changes in a separate migration."
        )


def _statement_type(statement: str) -> str:
    prefix = re.sub(r"(?s)^(?:\s|--[^\n]*(?:\n|$)|/\*.*?\*/)*", "", statement)
    first = re.match(r"\w+", prefix)
    if first and first[0].upper() in _SCHEMA_SQL | _DATA_SQL:
        return first[0].upper()
    parsed = sqlparse.parse(statement)
    if not parsed:
        return ""
    if first and first[0].upper() == "WITH":
        depth = 0
        for token in parsed[0].flatten():  # type: ignore[no-untyped-call]
            if token.value == "(":
                depth += 1
            elif token.value == ")":
                depth -= 1
            elif depth == 0 and token.normalized in _DATA_SQL:
                return str(token.normalized)
    return str(parsed[0].get_type())  # type: ignore[no-untyped-call]


def verify_sql(kind: Kind, statements: Iterable[str], *, core_schema_block: bool = False) -> None:
    """Check declared SQL and reject schema rewrites with unproven expressions."""
    for raw in statements:
        for statement in sqlparse.split(raw):
            keyword = _statement_type(statement)
            if not keyword:
                continue
            if core_schema_block and kind == "schema" and re.match(r"\s*DO\b", statement, re.I):
                continue
            allowed = _SCHEMA_SQL if kind == "schema" else _DATA_SQL
            if keyword not in allowed:
                raise ValueError(
                    f"RunSQL declares {kind}, but its {keyword} statement has another effect."
                )
            if kind == "schema":
                _verify_rewrite(statement)


def _verify_rewrite(sql: str) -> None:
    """An ALTER TABLE rewrite may use values that PostgreSQL can reproduce on both databases."""
    sql = sqlparse.format(sql, strip_comments=True).strip()
    if not re.match(r"\s*ALTER\s+TABLE\b", sql, re.IGNORECASE):
        if re.search(
            r"\bCREATE\s+TABLE\b.*?\bAS\s+(?:SELECT|WITH)\b", sql, re.IGNORECASE | re.DOTALL
        ):
            raise ValueError(
                "Create the table in a schema migration and populate it in a data migration."
            )
        return
    # Quoted literals do not call a function or read a session parameter.
    unquoted = re.sub(r"'(?:''|[^'])*'", "''", sql)
    rewrite = _REWRITE_SQL.search(unquoted)
    if not rewrite:
        return
    expression = unquoted[rewrite.end() :]
    if (
        _SESSION_SQL.search(expression)
        or _SESSION_CAST.search(expression)
        or {f.lower() for f in _SQL_FUNCTION.findall(expression)} - _IMMUTABLE_SQL_FUNCTIONS
    ):
        raise ValueError(
            "Use a deterministic schema expression. Move this value to a data migration."
        )


def verify_field_default(call: ast.Call, name: str) -> None:
    """An AddField or AlterField default may be applied to existing rows."""
    if name not in {"AddField", "AlterField"}:
        return
    field = next((kw.value for kw in call.keywords if kw.arg == "field"), None)
    if field is None and len(call.args) >= 3:
        field = call.args[2]
    if not isinstance(field, ast.Call):
        raise ValueError(f"{name} needs an explicit field so Iki can check its defaults.")
    for keyword in field.keywords:
        if keyword.arg in {"auto_now", "auto_now_add"} and not _false(keyword.value):
            raise ValueError("A schema migration cannot fill existing rows with the current time.")
        if keyword.arg in {"db_default", "default"} and not _literal_default(keyword.value):
            raise ValueError(
                "Use a deterministic schema default. Fill existing rows in a data migration."
            )


def _false(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _literal_default(node: ast.expr) -> bool:
    if isinstance(node, ast.Call):
        name = node.func
        suffix = (
            name.attr
            if isinstance(name, ast.Attribute)
            else name.id
            if isinstance(name, ast.Name)
            else ""
        )
        return suffix in _LITERAL_CONSTRUCTORS and all(
            _literal_default(value) for value in [*node.args, *(kw.value for kw in node.keywords)]
        )
    if isinstance(node, ast.Name):
        # Django calls these builtins for an empty container.
        return node.id in {"dict", "list", "tuple"}
    try:
        ast.literal_eval(node)
    except (TypeError, ValueError):
        return False
    return True


def literal_sql(expressions: Sequence[ast.expr]) -> Iterable[str]:
    """Read literal SQL and Django's noop without importing a plugin migration."""
    for expression in expressions:
        if isinstance(expression, ast.Attribute) and expression.attr == "noop":
            continue
        if isinstance(expression, ast.Constant) and isinstance(expression.value, str):
            yield expression.value
        elif isinstance(expression, ast.Constant) and expression.value is None:
            continue
        else:
            raise ValueError(
                "Write the forward and reverse SQL as literal strings so Iki can check it."
            )
