"""Validate a bundle's exact notebook amendment links without a database (ADR 0361).

Each amendment's link to its source is a field of its history, so the signatures on its
revisions bind it. Every chain the bundle states is derived again from that history and
must match it exactly: a reader can't be told that a draft is the released conclusion,
or be shown a record without the amendment that superseded it. A chain's review ends in
the state and on the field where its first release did, so a signature carried at an
earlier stage of an addendum's review doesn't count as its release.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from iki_server.bundles import spool
from iki_server.bundles.reading import BundleError

NOTEBOOK = "iki/core.NotebookEntry"
LINKS = ("amends", "amended_by", "pending", "current")


@dataclass(frozen=True)
class Source:
    id: str
    revision: int
    reason: str

    def version(self) -> dict[str, str | int]:
        return {"id": self.id, "revision": self.revision}


@dataclass(frozen=True)
class _Notebook:
    """What the checks need of a notebook: its type, source, stated chain, latest revision,
    and each revision that set a state (its number, field, state and whether it carries
    signatures). Its history's values aren't kept."""

    type: str
    latest: int
    states: tuple[tuple[int, Any, Any, bool], ...]
    source: Source | None
    chain: dict[str, Any] | None

    @classmethod
    def of(cls, record: Mapping[str, Any], source: Source | None) -> _Notebook:
        return cls(
            record["type"],
            max((int(r["number"]) for r in record["revisions"]), default=0),
            tuple(
                (
                    int(r["number"]),
                    (r.get("state") or {}).get("field"),
                    (r.get("state") or {}).get("to"),
                    bool(r.get("signatures")),
                )
                for r in record["revisions"]
                if r.get("state")
            ),
            source,
            record.get("amendment_chain"),
        )

    def stored(self) -> list[Any]:
        source = self.source
        return [
            self.type,
            self.latest,
            [list(s) for s in self.states],
            [source.id, source.revision, source.reason] if source is not None else None,
            self.chain,
        ]

    @classmethod
    def read(cls, row: list[Any]) -> _Notebook:
        kind, latest, states, source, chain = row
        return cls(
            kind,
            latest,
            tuple((n, f, to, signed) for n, f, to, signed in states),
            Source(*source) if source is not None else None,
            chain,
        )

    def state_at(self, revision: int) -> tuple[Any, Any, bool] | None:
        """The state ``revision`` set, and whether it carries signatures, if it set one."""
        for number, field, to, signed in self.states:
            if number == revision:
                return field, to, signed
        return None

    def release(self, final: tuple[str, str]) -> int | None:
        """The revision whose signed state change released it, if still in force."""
        field, state = final
        changes = [s for s in self.states if s[1] == field]
        if not changes:
            return None
        number, _, to, signed = max(changes, key=lambda change: change[0])
        return number if to == state and signed else None


class Notebooks:
    """The notebooks of a bundle's records, as they're read, one record at a time: each
    one's links are checked as it comes, and what the checks of every chain need is kept on
    disk (ADR 0400), then :meth:`check` checks the chains."""

    def __init__(self, store: spool.Spool, *, partial: bool = False) -> None:
        self.partial = partial
        self._records = store.map("notebooks")
        self._successors = store.map("notebook successors")
        self._roots = store.map("notebook roots")
        self._finals = store.map("notebook finals")

    def add(self, record: Mapping[str, Any]) -> None:
        stored = [row["values"] for row in record["history"] if row["table"] == NOTEBOOK]
        if not stored:
            return
        key = record["id"]
        link = stored[0].get("amendment") or []
        if any((row.get("amendment") or []) != link for row in stored):
            raise BundleError(f"The amendment link of {key} changes in its history.")
        if self.partial and "amendment_chain" in record:
            raise BundleError(f"An inspection pack states the amendment chain of {key} on a copy.")
        notebook = _Notebook.of(record, _source(key, link) if link else None)
        self._records.put(key, notebook.stored())

    def _get(self, key: str) -> _Notebook | None:
        row = self._records.get(key)
        return None if row is None else _Notebook.read(row)

    def _each(self) -> Iterator[tuple[str, _Notebook]]:
        for key, row in self._records.items():
            yield key, _Notebook.read(row)

    def check(self, copies: Iterable[dict[str, Any]] = ()) -> None:
        """Checks every chain the notebooks read state, and ``copies``' frozen chains."""
        for key, notebook in self._each():
            if (source := notebook.source) is None:
                continue
            if not self._successors.put(source.id, key):
                raise BundleError(f"Notebook version {source.id} has two amendments.")
            parent = self._get(source.id)
            if parent is None and self.partial:
                continue
            if parent is None or parent.type != notebook.type:
                raise BundleError(
                    f"The amendment {key} needs its source notebook of the same type."
                )

        for key, _ in self._each():
            path: list[str] = []
            cursor = key
            while cursor not in self._roots:
                if cursor in path:
                    raise BundleError(f"The amendment links at {key} form a cycle.")
                path.append(cursor)
                found = self._get(cursor)
                source = found.source if found is not None else None
                if source is None or source.id not in self._records:
                    self._roots.put(cursor, cursor)
                    break
                cursor = source.id
            root = self._roots.get(cursor)
            for visited in path:
                self._roots.put(visited, root)

        for key, notebook in self._each():
            source = notebook.source
            if source is None or source.id not in self._records:
                continue
            parent = self._get(source.id)
            assert parent is not None  # noqa: S101 - it's among the records
            field, to, signed = parent.state_at(source.revision) or (None, None, False)
            if not signed or not isinstance(field, str) or not isinstance(to, str):
                raise BundleError(
                    f"The amendment {key} needs its source's signed release revision."
                )
            root = self._roots.get(key)
            self._finals.put(root, [field, to])
            if self._finals.get(root) != [field, to]:
                raise BundleError(f"The amendment {key} isn't released where its source was.")
            if parent.release((field, to)) != source.revision:
                raise BundleError(
                    f"The amendment {key} needs its source's signed release revision."
                )

        if not self.partial:
            for key, notebook in self._each():
                final = self._finals.get(self._roots.get(key))
                stated = notebook.chain
                derived = self._chain(key, notebook, tuple(final)) if final is not None else None
                if stated != derived:
                    raise BundleError(
                        f"The amendment chain of {key} disagrees with its signed history."
                    )

        for copy in copies:
            _check_copy(copy, self._get, self._records)

    def _chain(self, key: str, notebook: _Notebook, final: tuple[str, str]) -> dict[str, Any]:
        """The chain the deployment states for a reader of every link (``chain`` there)."""
        source = notebook.source
        amends = source.version() if source is not None else None
        own = notebook.release(final)
        current = {"id": key, "revision": own} if own is not None else amends
        first: dict[str, Any] | None = None
        pending: dict[str, Any] | None = None
        cursor = key
        while (child := self._successors.get(cursor)) is not None:
            found = self._get(child)
            assert found is not None  # noqa: S101 - a successor is a record
            signed = found.release(final)
            if signed is None:
                if cursor == key:
                    pending = {"id": child, "revision": found.latest}
                break
            current = {"id": child, "revision": signed}
            if cursor == key:
                first = current
            cursor = child
        return {
            "amends": amends,
            "amended_by": first,
            "pending": pending,
            "current": current,
            "reason": source.reason if source is not None else None,
        }


def validate(
    lines: Iterable[Mapping[str, Any]],
    *,
    partial: bool = False,
    copies: Iterable[dict[str, Any]] = (),
) -> None:
    """Check the immutable links in history and every chain derived from them.

    ``partial``: an inspection pack, which may omit a linked record it couldn't include
    and states its frozen chains on ``copies`` instead of on its records.
    """
    with spool.Spool() as store:
        notebooks = Notebooks(store, partial=partial)
        for record in lines:
            notebooks.add(record)
        notebooks.check(copies)


def _check_copy(
    copy: dict[str, Any],
    notebook_of: Any,  # noqa: ANN401 - Notebooks._get
    records: spool.Map,
) -> None:
    """A pack's frozen chain may withhold a link, but each link it shows is the history's."""
    chain = copy.get("amendment_chain")
    if chain is None:
        return
    key = copy["record"]
    notebook = notebook_of(key)
    if notebook is None:
        raise BundleError(f"The inspection copy of {key} names an amendment chain without it.")
    source = notebook.source
    amends = chain["amends"]
    if amends is not None and (source is None or amends != source.version()):
        raise BundleError(f"The amendment chain of {key}'s copy disagrees with its history.")
    if chain["reason"] != (source.reason if amends is not None and source else None):
        raise BundleError(f"The amendment reason of {key}'s copy disagrees with its history.")
    if chain["amended_by"] is not None and chain["pending"] is not None:
        raise BundleError(f"The amendment chain of {key}'s copy has two successors.")
    for link in ("amended_by", "pending"):
        found = (chain[link] or {}).get("id", "")
        child = notebook_of(found) if found in records else None
        if child is not None and (child.source is None or child.source.id != key):
            raise BundleError(f"The amendment chain of {key}'s copy has the wrong successor.")


def _source(key: str, link: Any) -> Source:  # noqa: ANN401 - unvalidated history JSON
    if isinstance(link, list) and len(link) == 1 and isinstance(link[0], dict):
        row = link[0]
        record, revision, reason = (
            row.get("record_id"),
            row.get("record_revision"),
            row.get("reason"),
        )
        if (
            isinstance(record, str)
            and type(revision) is int
            and revision > 0
            and isinstance(reason, str)
            and 0 < len(reason.strip()) <= 2000
            and "\x00" not in reason
        ):
            return Source(record, revision, reason)
    raise BundleError(f"The amendment {key} has an invalid source revision or reason.")
