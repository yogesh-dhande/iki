"""Validate a bundle's exact notebook amendment links without a database."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from iki_server.bundles.reading import BundleError

NOTEBOOK = "iki/core.NotebookEntry"


@dataclass(frozen=True)
class Source:
    id: str
    revision: int
    reason: str

    def version(self) -> dict[str, str | int]:
        return {"id": self.id, "revision": self.revision}


def validate(lines: Iterable[dict[str, Any]], *, partial: bool = False) -> None:
    """Check the immutable links in history, including the signed transition they pin."""
    sources: dict[str, Source] = {}
    notebook_types: dict[str, str] = {}
    released: dict[str, set[int]] = {}
    versions: dict[str, set[int]] = {}
    chains: dict[str, dict[str, Any]] = {}
    for record in lines:
        stored = [row["values"] for row in record["history"] if row["table"] == NOTEBOOK]
        if not stored:
            continue
        key = record["id"]
        notebook_types[key] = record["type"]
        revisions = record["revisions"]
        versions[key] = {revision["number"] for revision in revisions}
        released[key] = {
            revision["number"]
            for revision in revisions
            if revision["kind"] == "state_changed" and revision.get("signatures")
        }
        link = stored[0].get("amendment") or []
        if any((row.get("amendment") or []) != link for row in stored):
            raise BundleError(f"The amendment link of {key} changes in its history.")
        if link:
            sources[key] = _source(key, link)
        if "amendment_chain" in record:
            chains[key] = record["amendment_chain"]

    successors: dict[str, str] = {}
    for key, source in sources.items():
        if source.id in successors:
            raise BundleError(f"Notebook version {source.id} has two amendments.")
        successors[source.id] = key
        if partial and source.id not in notebook_types:
            continue
        if notebook_types.get(source.id) != notebook_types[key]:
            raise BundleError(f"The amendment {key} needs its source notebook of the same type.")
        if source.revision not in released[source.id]:
            raise BundleError(f"The amendment {key} needs its source's signed release revision.")

    visited: set[str] = set()
    for key in sources:
        path: set[str] = set()
        cursor = key
        while cursor in sources and cursor not in visited:
            if cursor in path:
                raise BundleError(f"The amendment links at {key} form a cycle.")
            path.add(cursor)
            cursor = sources[cursor].id
        visited.update(path)

    for key, chain in chains.items():
        parent = sources.get(key)
        if chain["amends"] != (parent.version() if parent is not None else None) or chain[
            "reason"
        ] != (parent.reason if parent is not None else None):
            raise BundleError(f"The amendment chain of {key} disagrees with its signed history.")
        child = chain["amended_by"] or chain["pending"]
        if (child["id"] if child else None) != successors.get(key) or (
            chain["amended_by"] and chain["pending"]
        ):
            raise BundleError(f"The amendment chain of {key} has the wrong successor.")
        for link, index in (("amended_by", released), ("pending", versions), ("current", released)):
            pin = chain[link]
            if pin is not None and pin["revision"] not in index.get(pin["id"], ()):
                raise BundleError(f"The amendment chain of {key} needs the revision it names.")
        current = chain["current"]
        # For a draft addendum, its signed predecessor is still current. A released
        # record's current version is itself or a descendant of that record.
        if current is not None:
            cursor = current["id"]
            while cursor != key and cursor in sources:
                cursor = sources[cursor].id
            if cursor != key and (parent is None or current != parent.version()):
                raise BundleError(f"The current conclusion of {key} is outside its chain.")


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
