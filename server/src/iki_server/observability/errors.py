"""Which exception details Iki can keep in logs and history."""

import re

import psycopg
from django.db import DatabaseError, Error

_SQLSTATE = re.compile(r"[0-9A-Z]{5}")


def reportable(error: BaseException) -> BaseException:
    """Keep database diagnostics inside the operation that understands them.

    Even the first line can contain a submitted value. A wrapper can also
    repeat it, or chain the original traceback into an otherwise safe retry.
    Leave the original exception intact for rollback and retry decisions.
    What's kept is the error's SQLSTATE, a code that names the kind of error
    and never a value: PostgreSQL's server log doesn't keep the rest either
    (ADR 0395).
    """
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, Error | psycopg.Error):
            return DatabaseError(f"The database could not complete the operation{_code(current)}.")
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    return error


def _code(error: BaseException) -> str:
    """`` (SQLSTATE 23505)`` from psycopg's error, or Django's wrapper of one."""
    driver = error if isinstance(error, psycopg.Error) else error.__cause__
    code = getattr(driver, "sqlstate", None)
    return f" (SQLSTATE {code})" if isinstance(code, str) and _SQLSTATE.fullmatch(code) else ""
