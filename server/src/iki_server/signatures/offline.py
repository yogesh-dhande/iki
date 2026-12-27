"""Verifying a bundle's electronic signatures offline, with no deployment (ADR 0126).

``iki bundle verify`` reads the bundle as an import would (``bundles.reading``: every
member's SHA-256, and ``bundle.json``'s signature by a key the reader trusts), then checks
each of ``signatures.ndjson``'s lines against the bundle itself:

- its document is canonical, of its format, and signed by a key the reader trusts: one
  ``bundle.json`` lists (as trusted as the bundle) or one given on the command line;
- the content kept with it is the one its document names, by SHA-256, for its record
  and revision;
- the bundle's own history of the record, at that revision, holds that content: each of
  the record's own fields signed (a value it doesn't hold there differs from it), and
  the SHA-256 of each file they name, once what was done to that history since it was
  signed is done to the content (``since``: fields renamed, quantities converted, ADR
  0148, and people and registry entries named as an import named them, ADR 0096). That
  list is vouched for by the signing key of the deployment that exported it, which must
  be one the reader trusts, as the signature's is: nothing else explains a difference.
  A record of a registry entry's entry fields, which its content names, are checked
  against the entry's own history at the entry revision signed, when the bundle carries
  that history (ADR 0378), as an import checks them; otherwise they're bound by the
  signature alone, the bundle having the entry only as it is now;
- if a revision of the record carries it, that revision is the one after it and sets
  the state it signed for.

Before those, each notebook amendment chain the bundle states must be the one its
history derives (``bundles.amendments``, ADR 0361), and each registry entry's history it
carries must be whole and agree with the entry's values (``bundles.entry_history``, ADR
0378), as an import checks them, or the bundle doesn't check out.

It holds one record's history at a time however large the bundle (ADR 0401): what the
checks of later lines need is kept on disk (``bundles.spool``), and so are the results.

No Django: this module, ``proof``, ``bundles.reading`` and ``bundles.spool`` run anywhere
``iki`` does.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, overload

from iki_server.bundles import amendments, entry_history, reading, spool
from iki_server.signatures import proof


@dataclass
class Verified:
    """One signature, and each check made of it."""

    id: str
    record: str
    hrid: str
    manifestation: str
    status: str
    checks: list[proof.Check] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return all(c.ok for c in self.checks)

    def stored(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "record": self.record,
            "hrid": self.hrid,
            "manifestation": self.manifestation,
            "status": self.status,
            "checks": [[c.name, c.ok, c.detail] for c in self.checks],
        }

    @classmethod
    def read(cls, row: Mapping[str, Any]) -> Verified:
        return cls(
            id=row["id"],
            record=row["record"],
            hrid=row["hrid"],
            manifestation=row["manifestation"],
            status=row["status"],
            checks=[proof.Check(name, ok, detail) for name, ok, detail in row["checks"]],
        )


class Verification(Sequence[Verified]):
    """Each of a bundle's signatures, checked, in the order ``signatures.ndjson`` lists
    them. They're kept on disk (ADR 0401), and read back one at a time: close it, or let go
    of it, and they're deleted."""

    def __init__(self, store: spool.Spool, verdicts: spool.Map) -> None:
        self._store = store
        self._verdicts = verdicts

    def __len__(self) -> int:
        return len(self._verdicts)

    @overload
    def __getitem__(self, index: int) -> Verified: ...
    @overload
    def __getitem__(self, index: slice) -> Sequence[Verified]: ...
    def __getitem__(self, index: int | slice) -> Verified | Sequence[Verified]:
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if index < 0:
            raise IndexError(index)
        return Verified.read(self._verdicts.at(index)[1])

    def __iter__(self) -> Iterator[Verified]:
        for row in self._verdicts.values():
            yield Verified.read(row)

    def close(self) -> None:
        self._store.close()


def verify(bundle: reading.Bundle, keys: Mapping[str, str] | None = None) -> Verification:
    """Each of the bundle's signatures, checked. ``keys``: more keys to trust, public key
    to the deployment it's trusted as. The keys ``bundle.json`` lists are trusted only if
    the bundle is (``bundle.trusted_as``).

    It holds a fixed amount however large the bundle (ADR 0401): one record's history at a
    time. The signatures, and what their checks need of the files and registry entries
    before them, are kept on disk; each record's signatures are checked as it's read."""
    trusted: dict[str, str] = dict(keys or {})
    if bundle.trusted_as is not None:
        for item in bundle.manifest.get("signing_keys", []):
            trusted.setdefault(item["key"], item["deployment"])
    store = spool.Spool()
    try:
        return _verified(bundle, trusted, store)
    except BaseException:
        store.close()
        raise


def _verified(bundle: reading.Bundle, trusted: dict[str, str], store: spool.Spool) -> Verification:
    lines = store.map("signatures")
    for line in bundle.lines("signatures.ndjson"):
        if not lines.put(line["id"], line, group=line["record"]):
            raise reading.BundleError(f"Signature {line['id']} appears twice in the bundle.")
    files = store.map("files")
    for line in bundle.lines("files.ndjson"):
        files.put(line["id"], line["sha256"])
    entries = store.map("entries")
    for line in bundle.records("entries.ndjson"):
        if entry_history.check(line):
            entries.put(str(line["id"]), line)
    inspection = "inspection" in bundle.manifest
    notebooks = amendments.Notebooks(store, partial=inspection)
    verdicts = store.map("verdicts")
    for record in bundle.records("entities.ndjson"):
        notebooks.add(record)
        if signed := lines.group(record["id"]):
            for verified in _of_record(signed, record, trusted, files, entries):
                verdicts.put(verified.id, verified.stored())
    notebooks.check(bundle.lines("inspection.ndjson") if inspection else ())
    # In the order signatures.ndjson lists them, with those whose record isn't in it.
    ordered = store.map("ordered")
    for sid, line in lines.items():
        row = verdicts.get(sid)
        if row is None:
            (verified,) = _of_record([line], None, trusted, files, entries)
            row = verified.stored()
        ordered.put(sid, row)
    return Verification(store, ordered)


def _of_record(
    lines: list[dict[str, Any]],
    record: Mapping[str, Any] | None,
    trusted: Mapping[str, str],
    files: Mapping[str, str] | spool.Map,
    entries: Mapping[str, Mapping[str, Any]] | spool.Map,
) -> Iterable[Verified]:
    """A record's signatures, each checked against its history (None: the bundle hasn't
    it). A QA signature also vouches for an earlier review of the same record."""
    verified = {line["id"]: _one(line, trusted, record, files, entries) for line in lines}
    by_id = {line["id"]: line for line in lines}
    # Check earlier revisions first so every referenced signature has already had all of
    # its own checks.
    for line in sorted(lines, key=lambda item: item["revision"]):
        _review(line, record or {}, verified, by_id, trusted)
    return verified.values()


def _review(
    line: Mapping[str, Any],
    record: Mapping[str, Any],
    verified: Mapping[str, Verified],
    lines: Mapping[str, Mapping[str, Any]],
    trusted: Mapping[str, str],
) -> None:
    document = _parsed(line["document"])
    if "reviewed" not in document:
        return
    number = line["revision"]
    revisions = {r["number"]: r for r in record.get("revisions", [])}
    review = revisions.get(number, {})
    state = review.get("state") or {}
    carried = review.get("signatures") or []
    change = document.get("change") or {}
    # ADR 0148. The state column in the bundle's history can have a new name, and so can
    # what the revisions say they set: each is compared as its type names it now.
    try:
        history_field = proof.named_now(
            line["field"], proof.vouched(line.get("since"), line, trusted)
        )
    except (KeyError, proof.Unexplained):
        return  # Its record check already refused the unexplained history.
    reference = None
    if (
        review.get("kind") == "state_changed"
        and change.get("field") == line["field"]
        and _now(review, state.get("field")) == history_field
        and state.get("to") == change.get("from")
        and [_now(review, f) for f in review.get("changed_fields") or ()] == [history_field]
        and all(sid in verified and verified[sid].valid for sid in carried)
        and _only_state_changed(record, number, history_field, state)
    ):
        reference = proof.review_reference(
            line["record"],
            line["revision"],
            line["field"],
            state["to"],
            [_parsed(lines[sid]["document"]) for sid in carried],
        )
    if verified[line["id"]].status == "carried":
        delivered = revisions.get(number + 1, {})
        if (
            delivered.get("kind") != "state_changed"
            or [_now(delivered, f) for f in delivered.get("changed_fields") or ()]
            != [history_field]
            or not _only_state_changed(record, number + 1, history_field, change)
        ):
            reference = None
    verified[line["id"]].checks.append(proof.review_check(document["reviewed"], reference))


def _one(
    line: Mapping[str, Any],
    trusted: Mapping[str, str],
    record: Mapping[str, Any] | None,
    files: Mapping[str, str] | spool.Map,
    entries: Mapping[str, Mapping[str, Any]] | spool.Map | None = None,
) -> Verified:
    document = _parsed(line["document"])
    checks = proof.check_document(line["document"], proof.unb64(line["signature"]), trusted)
    signed_record = document.get("record") or {}
    wrong = [
        name
        for name, (a, b) in {
            "id": (document.get("id"), line["id"]),
            "record": (signed_record.get("id"), line["record"]),
            "revision": (signed_record.get("revision"), line["revision"]),
            "field": ((document.get("change") or {}).get("field"), line["field"]),
            "state": ((document.get("change") or {}).get("to"), line["state"]),
            "key": (document.get("key"), line["key"]),
        }.items()
        if a != b
    ]
    checks.append(
        proof.Check(
            "row",
            not wrong,
            "Its record, revision and change are what was signed."
            if not wrong
            else f"Its {', '.join(wrong)} aren't what was signed.",
        )
    )
    checks.append(proof.check_content(document, line["content"]))
    status = "pending"
    if record is None:
        checks.append(proof.Check("record", False, "The bundle doesn't hold its record."))
    else:
        checks.append(_history_check(line, record, files, trusted, entries or {}))
        carried = _carried(line, record, document, trusted)
        if carried is not None:
            checks.append(carried)
            status = "carried"
    if line.get("withdrawn") is not None and status != "carried":
        status = "withdrawn"
    hrid = str(signed_record.get("hrid", ""))
    return Verified(
        id=line["id"],
        record=line["record"],
        hrid=record.get("hrid", hrid) if record else hrid,
        manifestation=proof.manifestation(document),
        status=status,
        checks=checks,
    )


def _values_at(record: Mapping[str, Any], revision: int) -> dict[str, Any]:
    latest: dict[str, tuple[int, dict[str, Any]]] = {}
    for h in record.get("history", []):
        number = int(h["revision"])
        if number <= revision and number >= latest.get(h["table"], (0, {}))[0]:
            latest[h["table"]] = (number, h["values"])
    own: dict[str, Any] = {}
    for _, values in latest.values():
        own.update(values)
    return own


def _only_state_changed(
    record: Mapping[str, Any], number: int, field: str, change: Mapping[str, Any]
) -> bool:
    before, after = _values_at(record, number - 1), _values_at(record, number)
    if before.get(field) != change.get("from"):
        return False
    before[field] = change.get("to")
    return proof.canonical(before) == proof.canonical(after)


def _history_check(
    line: Mapping[str, Any],
    record: Mapping[str, Any],
    files: Mapping[str, str] | spool.Map,
    trusted: Mapping[str, str],
    entries: Mapping[str, Mapping[str, Any]] | spool.Map,
) -> proof.Check:
    revision = int(line["revision"])
    own = _values_at(record, revision)
    try:
        since = proof.vouched(line.get("since"), line, trusted)
        signed = proof.migrated(_parsed(line["content"]), since)
    except proof.Unexplained as unexplained:
        return proof.Check(
            "record",
            False,
            f"The bundle's history of revision {revision} can't be said to be what was "
            f"signed: {unexplained}",
        )
    except (ValueError, TypeError, KeyError):
        signed = {}
    entry_fields = set(signed.get("entry_fields") or ())
    entry = _entry_signed(line, record, signed, entries)
    if entry is not None:
        # Its entry came with its history: the entry revision signed is in the bundle, so
        # its values signed are checked as the record's are.
        at = entry_history.values_at(entry, int(line["entry_revision"]))
        own = {**own, **{k: v for k, v in at.items() if k in entry_fields}}
        entry_fields = set()
    held = {k: v for k, v in own.items() if v is not None and v != [] and k not in entry_fields}
    mine = {k: v for k, v in (signed.get("values") or {}).items() if k not in entry_fields}
    changed = sorted(
        k
        for k in held.keys() | mine.keys()
        if proof.canonical(held.get(k)) != proof.canonical(mine.get(k))
    )
    named = _strings(mine.values())
    signed_files = signed.get("files") or {}
    wrong_files = sorted(k for k, sha in signed_files.items() if k in named and files.get(k) != sha)
    if changed or wrong_files:
        return proof.Check(
            "record",
            False,
            f"The bundle's history of revision {revision} isn't what was signed: "
            + ", ".join([f"`{c}`" for c in changed] + [f"file {f}" for f in wrong_files])
            + " changed.",
        )
    said = f"The bundle's history of revision {revision} holds what was signed" + (
        f", read through what was done to it since: {proof.described(since)}." if since else "."
    )
    if entry is not None:
        said = (
            said[:-1] + f"; its entry's values signed are its revision {line['entry_revision']}'s, "
            "as its history came with the bundle."
        )
    return proof.Check("record", True, said)


def _entry_signed(
    line: Mapping[str, Any],
    record: Mapping[str, Any],
    signed: Mapping[str, Any],
    entries: Mapping[str, Mapping[str, Any]] | spool.Map,
) -> Mapping[str, Any] | None:
    """The registry entry the signature pins a revision of, when the bundle carries its
    history through that revision (ADR 0378): the record's entry, as the signature names it."""
    pinned = line.get("entry_revision")
    named = (signed.get("entry") or {}).get("id")
    if pinned is None or not named or str(named) != str(record.get("entry") or ""):
        return None
    entry = entries.get(str(named))
    if entry is None or int(pinned) > len(entry.get("revisions") or ()):
        return None
    return entry


def _carried(
    line: Mapping[str, Any],
    record: Mapping[str, Any],
    document: Mapping[str, Any],
    trusted: Mapping[str, str],
) -> proof.Check | None:
    for r in record.get("revisions", []):
        if line["id"] not in (r.get("signatures") or ()):
            continue
        moved = document.get("change") or {}
        made = r.get("state") or {}
        # Both as the record's type names its fields now (ADR 0148): the revision's through
        # what it says was renamed since it was written, the signature's through its since.
        ok = (
            int(r["number"]),
            _now(r, made.get("field")),
            made.get("from") or "",
            made.get("to"),
        ) == (
            int(line["revision"]) + 1,
            proof.named_now(str(moved.get("field")), _since(line, trusted)),
            moved.get("from") or "",
            moved.get("to"),
        )
        return proof.Check(
            "change",
            ok,
            f"Revision {r['number']} set it to {moved.get('to_label')} with it, as it signed."
            if ok
            else f"Revision {r['number']} carries it, but isn't the change it signed.",
        )
    return None


def _now(revision: Mapping[str, Any], name: Any) -> Any:  # noqa: ANN401 - a line's JSON
    """A field a revision's line names as it was written, as its record's type names it now
    (``renamed``)."""
    return (revision.get("renamed") or {}).get(name, name) if isinstance(name, str) else name


def _since(line: Mapping[str, Any], trusted: Mapping[str, str]) -> list[dict[str, Any]]:
    """What was done to a signature's record since, vouched for by a trusted key; nothing if
    no trusted key vouches for it, when its record check fails."""
    try:
        return proof.vouched(line.get("since"), line, trusted)
    except (KeyError, proof.Unexplained):
        return []


def _parsed(text: str) -> dict[str, Any]:
    try:
        found = json.loads(text)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _strings(values: Iterable[Any]) -> set[str]:
    """Every string among ``values``, in lists and rows (ADR 0137) too."""
    out: set[str] = set()
    for v in values:
        if isinstance(v, str):
            out.add(v)
        elif isinstance(v, list):
            out |= _strings(v)
        elif isinstance(v, dict):
            out |= _strings(v.values())
    return out
