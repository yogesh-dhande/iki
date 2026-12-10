"""Human-readable IDs: ``PRT-000123``, one sequence per prefix, never reused.

The sequences are created at deploy time by ``iki-server sync_plugins``, and
never dropped, so a number is never handed out twice, even if a plugin is
removed and comes back. Numbers outgrow their padding rather than wrap.

A sequence's number is spent even when its transaction rolls back. A check that
writes records only to roll them back (a sheet's, ADR 0228) does so under
:func:`provisional`, whose records are numbered apart, so no HRID is skipped.

A bundle import keeps the HRIDs records had where they were made, when they're free here
(ADR 0096). So that nobody here is handed one of those numbers meanwhile, a number is drawn
(:func:`draw`) only in the transaction that records it, which holds the sequence's drawing
lock, shared, until it ends; and before an import decides which HRIDs it keeps, it moves
each sequence past the bundle's numbers and waits for every transaction that drew from it
before then (:func:`settle`). A number up to there that no record has is then one nobody
will record. Imports that keep numbers of the same sequence take turns (:func:`keeping`).

Every number is drawn by ``iki_hrid_draw``, which holds the sequence's counter lock, shared,
just while it draws; moving a sequence on (``iki_hrid_advance``) holds it exclusively, so
nothing draws between its draw and its set, and a sequence never goes back past a number
handed out.
"""

import itertools
import secrets
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from django.core.exceptions import ImproperlyConfigured
from django.db import DEFAULT_DB_ALIAS, connection, connections
from django.db.utils import ProgrammingError

from iki_spec.model import EntityType

#: Numbers for records a check writes and rolls back, while one is under way.
_provisional: ContextVar["itertools.count[int] | None"] = ContextVar(
    "iki_provisional_hrids", default=None
)
#: Where provisional numbers start: 18 digits, far past any a sequence hands out (a
#: million records a day would take a billion years to reach them). Each check starts at
#: a random point among them, so two checks at once don't number theirs alike.
PROVISIONAL_FROM = 900_000_000_000_000_000
PROVISIONAL_SPREAD = 90_000_000_000_000_000


@contextmanager
def provisional() -> Iterator[None]:
    """Records made meanwhile are numbered from :data:`PROVISIONAL_FROM`, by no sequence.
    Only for writes that are rolled back: a committed record must never keep one."""
    start = PROVISIONAL_FROM + secrets.randbelow(PROVISIONAL_SPREAD)
    token = _provisional.set(itertools.count(start))
    try:
        yield
    finally:
        _provisional.reset(token)


def is_provisional(hrid: str) -> bool:
    """Whether ``hrid`` is one :func:`provisional` gave."""
    _, _, number = hrid.rpartition("-")
    return number.isdigit() and int(number) >= PROVISIONAL_FROM


def provisional_hrid(prefix: str) -> str | None:
    """The next provisional HRID with ``prefix``, while :func:`provisional` is under way;
    None otherwise, when it's a sequence's."""
    counter = _provisional.get()
    return None if counter is None else f"{prefix}-{next(counter)}"


def sequence_name(prefix: str) -> str:
    return f"iki_hrid_{prefix.lower()}"


def format_hrid(prefix: str, digits: int, number: int) -> str:
    return f"{prefix}-{number:0{digits}d}"


#: The seeds of a sequence's advisory locks (``hashtextextended(name, seed)``): the one
#: each transaction that draws from it holds, shared; the one an import holds while it
#: keeps numbers of it; and its counter's, which a draw holds, shared, only while it takes a
#: number, and moving the sequence on holds exclusively. The migrations that make
#: ``iki_hrid_draw`` and ``iki_hrid_advance`` name ``COUNTER`` as a literal.
DRAWING = 7_801
KEEPING = 7_802
COUNTER = 7_803
#: How long :func:`settle` waits for the transactions that drew from a sequence to end.
SETTLE_WITHIN = 300.0


class StillDrawingError(Exception):
    """A transaction that drew from a sequence before it was settled hasn't ended."""


def drawing(name: str) -> None:
    """Holds the sequence ``name``'s drawing lock, shared, until this transaction ends: it's
    about to draw from it, so an import keeping numbers of it waits for this one to end."""
    if not connection.in_atomic_block:
        raise RuntimeError(
            f"A number of {name} is drawn in the transaction that records it, so that an "
            "import keeping numbers of it can wait for that transaction."
        )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, %s))", [name, DRAWING]
        )


def draw(name: str) -> int:
    """The sequence ``name``'s next number, for a record this transaction writes."""
    drawing(name)
    with connection.cursor() as cursor:
        cursor.execute("SELECT iki_hrid_draw(%s)", [name])
        (number,) = cursor.fetchone()
    return int(number)


def existing(names: Iterable[str], *, using: str = DEFAULT_DB_ALIAS) -> set[str]:
    """Those of ``names`` that are HRID sequences here."""
    with connections[using].cursor() as cursor:
        cursor.execute(
            "SELECT relname FROM pg_class WHERE relkind = 'S' AND relname = ANY(%s)",
            [sorted(set(names))],
        )
        return {name for (name,) in cursor.fetchall()}


def settle(name: str, number: int, *, within: float | None = None) -> None:
    """Moves the sequence ``name`` past ``number`` at once, then waits for every transaction
    that drew from it before then to end. Afterwards, a number up to ``number`` that no
    record has is one no record will be given, except by an import keeping it. Raises
    :class:`StillDrawingError` if one hasn't ended ``within`` seconds.

    It waits without taking the drawing lock itself, which would queue every later drawer
    behind it: they draw past ``number``, so they needn't wait."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT iki_hrid_advance(%s, %s)", [name, number])
        cursor.execute("SELECT hashtextextended(%s, %s)", [name, DRAWING])
        (key,) = cursor.fetchone()
        # An advisory lock is this database's; a bigint key is shown in pg_locks as its two
        # halves, with objsubid 1.
        held = (
            "SELECT DISTINCT virtualtransaction FROM pg_locks WHERE locktype = 'advisory'"
            " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            " AND classid::bigint = %s AND objid::bigint = %s AND objsubid = 1 AND granted"
            " AND pid <> pg_backend_pid()"
        )
        halves = [(key >> 32) & 0xFFFFFFFF, key & 0xFFFFFFFF]
        cursor.execute(held, halves)
        # Only those drawing now: one that draws later is given a number past it.
        waiting = {row[0] for row in cursor.fetchall()}
        deadline = time.monotonic() + (SETTLE_WITHIN if within is None else within)
        pause = 0.01
        while waiting:
            if time.monotonic() >= deadline:
                raise StillDrawingError(name)
            _pause(pause)
            pause = min(pause * 2, 0.25)
            cursor.execute(held, halves)
            waiting &= {row[0] for row in cursor.fetchall()}


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def keeping(names: Iterable[str]) -> None:
    """Holds the keeping lock of each sequence of ``names`` until this transaction ends, so
    another import keeping numbers of one waits, then finds the records this one kept. In
    the same order every time, so that two imports can't each wait for the other."""
    with connection.cursor() as cursor:
        for name in sorted(set(names)):
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, %s))", [name, KEEPING]
            )


def next_hrid(entity_type: EntityType) -> str:
    """The next HRID of the type's own sequence, or, for a lab list's option, of the one
    sequence every list's options share (ADR 0295)."""
    prefix = entity_type.numbering_prefix
    if prefix is None:
        raise ValueError(f"{entity_type.qualified_name} has no HRIDs")
    if (made := provisional_hrid(prefix)) is not None:
        return made
    name = sequence_name(prefix)
    try:
        number = draw(name)
    except ProgrammingError as error:
        raise ImproperlyConfigured(
            f"The HRID sequence {name} doesn't exist; run `iki-server sync_plugins`."
        ) from error
    return format_hrid(prefix, entity_type.hrid_digits, number)
