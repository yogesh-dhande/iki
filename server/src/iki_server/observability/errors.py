"""Which exception details Iki can keep in logs and history."""

import psycopg
from django.db import DatabaseError, Error


def reportable(error: BaseException) -> BaseException:
    """Keep database diagnostics inside the operation that understands them.

    Even the first line can contain a submitted value. A wrapper can also
    repeat it, or chain the original traceback into an otherwise safe retry.
    Leave the original exception intact for rollback and retry decisions.
    """
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, Error | psycopg.Error):
            return DatabaseError("The database could not complete the operation.")
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        pending.extend(e for e in (current.__cause__, current.__context__) if e is not None)
    return error
