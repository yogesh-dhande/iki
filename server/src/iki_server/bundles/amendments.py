"""Validate a bundle's exact notebook amendment links without a database (ADR 0361).

Each amendment's link to its source is a field of its history, so the signatures on its
revisions bind it. Every chain the bundle states is derived again from that history and
must match it exactly: a reader can't be told that a draft is the released conclusion,
or be shown a record without the amendment that superseded it. A chain's review ends in
the state and on the field where its first release did, so a signature carried at an
earlier stage of an addendum's review doesn't count as its release.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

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
    type: str
    revisions: dict[int, dict[str, Any]]
    source: Source | None
    chain: dict[str, Any] | None

    @property
    def latest(self) -> int:
        return max(self.revisions, default=0)

    def release(self, final: tuple[str, str]) -> int | None:
        """The revision whose signed state change released it, if still in force."""
        field, state = final
        changes = [
            revision
            for revision in self.revisions.values()
            if (revision.get("state") or {}).get("field") == field
        ]
        if not changes:
            return None
        last = max(changes, key=lambda revision: revision["number"])
        signed = last["state"]["to"] == state and last.get("signatures")
        return last["number"] if signed else None


def validate(
    lines: Iterable[dict[str, Any]],
    *,
    partial: bool = False,
    copies: Iterable[dict[str, Any]] = (),
) -> None:
    """Check the immutable links in history and every chain derived from them.

    ``partial``: an inspection pack, which may omit a linked record it couldn't include
    and states its frozen chains on ``copies`` instead of on its records.
    """
    records: dict[str, _Notebook] = {}
    for record in lines:
        stored = [row["values"] for row in record["history"] if row["table"] == NOTEBOOK]
        if not stored:
            continue
        key = record["id"]
        link = stored[0].get("amendment") or []
        if any((row.get("amendment") or []) != link for row in stored):
            raise BundleError(f"The amendment link of {key} changes in its history.")
        if partial and "amendment_chain" in record:
            raise BundleError(f"An inspection pack states the amendment chain of {key} on a copy.")
        records[key] = _Notebook(
            record["type"],
            {revision["number"]: revision for revision in record["revisions"]},
            _source(key, link) if link else None,
            record.get("amendment_chain"),
        )

    successors: dict[str, str] = {}
    for key, notebook in records.items():
        if (source := notebook.source) is None:
            continue
        if source.id in successors:
            raise BundleError(f"Notebook version {source.id} has two amendments.")
        successors[source.id] = key
        parent = records.get(source.id)
        if parent is None and partial:
            continue
        if parent is None or parent.type != notebook.type:
            raise BundleError(f"The amendment {key} needs its source notebook of the same type.")

    roots: dict[str, str] = {}
    for key in records:
        path: list[str] = []
        cursor = key
        while cursor not in roots:
            if cursor in path:
                raise BundleError(f"The amendment links at {key} form a cycle.")
            path.append(cursor)
            source = records[cursor].source
            if source is None or source.id not in records:
                roots[cursor] = cursor
                break
            cursor = source.id
        for visited in path:
            roots[visited] = roots[cursor]

    finals: dict[str, tuple[str, str]] = {}
    for key, notebook in records.items():
        source = notebook.source
        if source is None or source.id not in records:
            continue
        parent = records[source.id]
        signed = parent.revisions.get(source.revision) or {}
        state = signed.get("state") or {}
        field, to = state.get("field"), state.get("to")
        if not signed.get("signatures") or not isinstance(field, str) or not isinstance(to, str):
            raise BundleError(f"The amendment {key} needs its source's signed release revision.")
        if finals.setdefault(roots[key], (field, to)) != (field, to):
            raise BundleError(f"The amendment {key} isn't released where its source was.")
        if parent.release((field, to)) != source.revision:
            raise BundleError(f"The amendment {key} needs its source's signed release revision.")

    if not partial:
        for key, notebook in records.items():
            final = finals.get(roots[key])
            stated = notebook.chain
            derived = _chain(key, records, successors, final) if final is not None else None
            if stated != derived:
                raise BundleError(
                    f"The amendment chain of {key} disagrees with its signed history."
                )

    for copy in copies:
        _check_copy(copy, records)


def _chain(
    key: str,
    records: dict[str, _Notebook],
    successors: dict[str, str],
    final: tuple[str, str],
) -> dict[str, Any]:
    """The chain the deployment states for a reader of every link (``chain`` there)."""
    source = records[key].source
    amends = source.version() if source is not None else None
    own = records[key].release(final)
    current = {"id": key, "revision": own} if own is not None else amends
    first: dict[str, Any] | None = None
    pending: dict[str, Any] | None = None
    cursor = key
    while (child := successors.get(cursor)) is not None:
        signed = records[child].release(final)
        if signed is None:
            if cursor == key:
                pending = {"id": child, "revision": records[child].latest}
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


def _check_copy(copy: dict[str, Any], records: dict[str, _Notebook]) -> None:
    """A pack's frozen chain may withhold a link, but each link it shows is the history's."""
    chain = copy.get("amendment_chain")
    if chain is None:
        return
    key = copy["record"]
    notebook = records.get(key)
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
        child = records.get((chain[link] or {}).get("id", ""))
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
