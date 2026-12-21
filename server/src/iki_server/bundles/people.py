"""Who each person a bundle names is here (ADR 0382), and the email mapping an admin reviews.

A bundle's ``people.ndjson`` says how its source knew each person: their address, the
identity provider that verified it (or that a personal install's owner typed it, and
nobody did), and the IDs providers gave them. The plan matches each to someone here by the
ladder :mod:`iki_server.accounts.linking` signs people in by, strongest first:

1. ``here``: the bundle is from this deployment, signed with its own key: the account with
   their ID; or ``imported``: an earlier import from the same deployment named them: whom
   it made them;
2. ``external_id``: an ID the same provider (the same issuer) gave them is someone's here;
3. ``user_name``: their sign-in name at the same provider is an active person's SCIM
   ``userName`` here;
4. ``email``: the source's provider verified their address, and it's the address of an
   active person here whose provider verified it too (or a placeholder's that a verified
   address or an admin's mapping claims);
5. ``mapping``: the reviewed mapping confirms a matching address, or names the address whose
   verified owner takes over their placeholder when they first sign in;
6. otherwise a placeholder. Someone here with their address, whom no rule matched (the
   address wasn't verified on both sides), is suggested: the admin confirms it by naming
   them in the mapping.

A service account matches the service account with its address (``address``): those
addresses are made up where it was made, so only the same service account has one.

When two people here answer to the same rule, nobody is matched, as when signing in:
only the mapping names them then. A rule that matches names never matches someone
deactivated, whose address may since be a colleague's.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from iki_server.accounts import linking
from iki_server.accounts.models import IdentityProvider, Kind, User
from iki_server.audit import log as audit
from iki_server.bundles.models import BundleImport, ImportPerson, ImportState, MoveProject
from iki_server.org.permissions import Action, can
from iki_server.org.services import Refused

#: The most lines a mapping may have.
MAPPING_LINES = 10_000
#: The largest mapping file, in bytes.
MAPPING_BYTES = 1_000_000


# --- The mapping ------------------------------------------------------------------------------


def read_mapping(text: str) -> list[dict[str, Any]]:
    """A mapping's CSV: a header naming a ``source`` and a ``target`` column, then a line per
    person. Other columns, such as a note, are ignored. Refused, saying where, if it isn't."""
    if len(text.encode()) > MAPPING_BYTES:
        raise Refused("A mapping can be at most 1 MB.", field="csv")
    rows = csv.reader(io.StringIO(text.lstrip("﻿")))
    try:
        header = [h.strip().lower() for h in next(rows, [])]
        if "source" not in header or "target" not in header:
            raise Refused(
                "Its first line names its columns: source (an email address or a person's ID "
                "in the bundle) and target (their email address here).",
                field="csv",
            )
        source, target = header.index("source"), header.index("target")
        entries: list[dict[str, Any]] = []
        for row in rows:
            if not any(cell.strip() for cell in row):
                continue
            line = rows.line_num
            if len(entries) == MAPPING_LINES:
                raise Refused(f"A mapping can have at most {MAPPING_LINES:,} lines.", field="csv")
            cells = [*row, *[""] * max(0, max(source, target) + 1 - len(row))]
            named = cells[source].strip()
            target_address = User.objects.normalize_email(cells[target].strip())
            if not named or not target_address:
                raise Refused(f"Line {line} needs a source and a target.", field="csv")
            if not _is_id(named):
                _address(named, line, "source")
            _address(target_address, line, "target")
            entries.append({"line": line, "source": named, "target": target_address})
    except csv.Error as error:
        raise Refused(f"It isn't CSV: {error}.", field="csv") from None
    if not entries:
        raise Refused("It maps nobody: add a line per person after the header.", field="csv")
    return entries


def _address(value: str, line: int, column: str) -> None:
    try:
        validate_email(value)
    except ValidationError:
        raise Refused(
            f"Line {line}'s {column} isn't an email address"
            + (" or a person's ID" if column == "source" else "")
            + f": {value[:100]}",
            field="csv",
        ) from None


def _is_id(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def mapping_of(by: User, text: str, *, name: str = "") -> dict[str, Any]:
    """A reviewed mapping, as an import keeps it: its lines, who gave it, when, and its
    file's name. Refused, saying where, if its CSV isn't one."""
    return {
        "entries": read_mapping(text),
        "by": str(by.pk),
        "at": timezone.now().isoformat(),
        "name": name,
    }


def set_mapping(by: User, made: BundleImport, text: str | None, *, name: str = "") -> BundleImport:
    """Gives the import a reviewed mapping, or takes it away (``text`` None), and plans it
    again: the new plan has a new ``planned_at``, so a plan reviewed before can't be applied.

    A move's project's import has the move's mapping (ADR 0380), one for all its projects:
    it's changed on the move, never on one of them."""
    if not can(by, Action.PROJECT_IMPORT, made.project):
        raise Refused(
            f"Importing into {made.project.name} needs an Org Admin who is also its Admin."
        )
    row = MoveProject.objects.filter(bundle_import=made).first()
    if row is not None:
        raise Refused(
            f"It's one of move {row.move_id}'s projects, which share one mapping: change "
            f"the move's (iki move people {row.move_id} --mapping FILE)."
        )
    mapping = mapping_of(by, text, name=name) if text is not None else {}
    with transaction.atomic():
        locked = BundleImport.objects.select_for_update().get(pk=made.pk)
        if locked.state not in (ImportState.PLANNED, ImportState.FAILED):
            raise Refused(
                f"It's {locked.get_state_display().lower()}: who its people are can be changed "
                "only while its plan is waiting to be applied."
            )
        remap(by, locked, mapping)
    return locked


def remap(by: User, locked: BundleImport, mapping: dict[str, Any]) -> None:
    """Gives an import (locked, planned or failed) ``mapping``, or none (``{}``), and plans
    it again, saying who did in its project's audit log."""
    if mapping == locked.people_mapping == {}:
        return
    locked.people_mapping = mapping
    locked.state = ImportState.PLANNING
    locked.error = ""
    locked.save(update_fields=["people_mapping", "state", "error"])
    audit.record(
        "bundle.import_people_mapped",
        actor=by,
        target=locked,
        project=locked.project,
        data={
            "import": str(locked.pk),
            "name": mapping.get("name", ""),
            "entries": [
                {"source": e["source"], "target": e["target"]} for e in mapping.get("entries", [])
            ],
        },
    )
    from iki_server.bundles.imports import plan_import

    plan_import.enqueue(str(locked.pk))


# --- The plan ---------------------------------------------------------------------------------


@dataclass
class _Person:
    """A line of ``people.ndjson``, and who it is here."""

    line: dict[str, Any]
    row: ImportPerson

    @property
    def email(self) -> str:
        return str(self.line["email"])

    @property
    def verified_by(self) -> dict[str, str] | None:
        found = self.line.get("email_verified_by")
        return found if isinstance(found, dict) else None

    @property
    def identities(self) -> list[dict[str, Any]]:
        return list(self.line.get("identities") or [])


def _host(issuer: str) -> str:
    return urlsplit(issuer).hostname or issuer


class People:
    """Plans who each of a bundle's people is here, as :class:`ImportPerson` rows."""

    def __init__(
        self,
        made: BundleImport,
        lines: list[dict[str, Any]],
        kept: dict[uuid.UUID, int],
        *,
        here: bool = False,
    ) -> None:
        self.made = made
        #: Whether the bundle is from this deployment, signed with its own key: its people's
        #: IDs are this database's.
        self.here = here
        #: Where it's from, as people know it, for what the plan says.
        self.source = made.source_label
        #: Whether it's a move's project's import, whose mapping is the move's (ADR 0380).
        self.moving = MoveProject.objects.filter(bundle_import=made).exists()
        self.problems: list[str] = []
        self.people = [
            _Person(
                line=p,
                row=ImportPerson(
                    id=kept.get(uuid.UUID(p["id"])),
                    bundle_import=made,
                    source_id=p["id"],
                    kind=p["kind"],
                    name=p["name"][:200],
                    email=p["email"],
                    identity={
                        k: p[k]
                        for k in ("email_verified_by", "email_typed", "identities")
                        if k in p
                    },
                ),
            )
            for p in lines
        ]
        enabled = IdentityProvider.objects.filter(is_enabled=True).first()
        self.issuer_here = enabled.issuer if enabled else ""

    def plan(self) -> list[ImportPerson]:
        earlier = self._earlier()
        for person in self.people:
            if person.row.kind == "service":
                self._service(person, earlier)
            else:
                self._person(person, earlier)
        self._mapping()
        self._once()
        return [p.row for p in self.people]

    # The ladder ---------------------------------------------------------------------------

    def _earlier(self) -> dict[uuid.UUID, tuple[User, str]]:
        """Who each of these people is known to be here already: the account with their ID,
        when the bundle is from this deployment (``here``); or whom earlier imports from the
        same deployment made them (``imported``). The same deployment is told by its ID
        (ADR 0380): two personal installs, both named ``personal``, are never taken for each
        other, so neither's people become the other's."""
        ids = [p.row.source_id for p in self.people]
        found: dict[uuid.UUID, tuple[User, str]] = {}
        if self.here:
            for user in User.objects.filter(pk__in=ids):
                found[user.pk] = (user, "here")
        rows = (
            ImportPerson.objects.filter(
                bundle_import__source_deployment=self.made.source_deployment,
                bundle_import__state=ImportState.APPLIED,
                source_id__in=ids,
                user__isnull=False,
            )
            .exclude(bundle_import=self.made)
            .select_related("user")
            .order_by("bundle_import__applied_at", "id")
        )
        for row in rows:
            assert row.user is not None  # noqa: S101 - filtered
            found.setdefault(uuid.UUID(str(row.source_id)), (row.user, "imported"))
        return found

    def _known(self, person: _Person, earlier: dict[uuid.UUID, tuple[User, str]]) -> bool:
        known = earlier.get(uuid.UUID(str(person.row.source_id)))
        if known is None:
            return False
        user, rung = known
        if rung == "here":
            why = f"The bundle is from this deployment: they're {self._who(user)}."
        else:
            why = self._said_imported(user)
        self._matched(person, user, rung, why)
        return True

    def _service(self, person: _Person, earlier: dict[uuid.UUID, tuple[User, str]]) -> None:
        row = person.row
        if self._known(person, earlier):
            return
        user = User.objects.filter(kind=Kind.SERVICE, email=person.email).first()
        if user is not None:
            self._matched(person, user, "address", "The same service account: its address is.")
        else:
            row.why = "A service account nobody here is: a placeholder stands for it."

    def _person(self, person: _Person, earlier: dict[uuid.UUID, tuple[User, str]]) -> None:
        if self._known(person, earlier):
            return
        people = User.objects.filter(kind=Kind.PERSON)
        # 2. An ID the same provider gave them.
        by_id: dict[uuid.UUID, tuple[User, str]] = {}
        for identity in person.identities:
            for user in people.filter(linking.identified_at(identity["issuer"], identity["ids"])):
                by_id.setdefault(user.pk, (user, identity["issuer"]))
        if len(by_id) == 1:
            user, issuer = next(iter(by_id.values()))
            self._matched(
                person,
                user,
                "external_id",
                f"{_host(issuer)} gave them the same ID there as {self._who(user)} here.",
            )
            return
        if by_id:
            self._ambiguous(person, "ID at their identity provider")
            return
        # 3. Their sign-in name at the provider this deployment signs people in with.
        names = {
            i["user_name"]
            for i in person.identities
            if i.get("user_name") and i["issuer"] == self.issuer_here
        }
        if names:
            found = list(people.filter(is_active=True, scim_user_name__in=names)[:2])
            if len(found) == 1:
                self._matched(
                    person,
                    found[0],
                    "user_name",
                    f"Their sign-in name at {_host(self.issuer_here)} is "
                    f"{self._who(found[0])}'s here.",
                )
                return
            if found:
                self._ambiguous(person, "sign-in name")
                return
        # 4. An address verified where they're from, and here.
        if person.verified_by is not None:
            found = list(
                people.filter(
                    Q(
                        is_active=True,
                        imported_from="",
                        email=person.email,
                        email_verified_by__isnull=False,
                    )
                    | (
                        Q(imported_identity__claimable_by__iexact=person.email, is_active=False)
                        & ~Q(imported_from="")
                    )
                )[:2]
            )
            if len(found) == 1:
                user = found[0]
                self._matched(
                    person,
                    user,
                    "email",
                    f"{_host(person.verified_by['issuer'])} verified {person.email} there"
                    + (
                        ", and a placeholder here from an earlier import stands for it."
                        if user.is_placeholder
                        else ", and this deployment's identity provider verified it here."
                    ),
                )
                return
            if found:
                self._ambiguous(person, "email address")
                return
        self._placeholder(person)

    def _placeholder(self, person: _Person) -> None:
        """Nobody here is them: who takes over their placeholder, and who may be them."""
        row = person.row
        verified = person.verified_by is not None
        if verified:
            row.claimable_by = person.email
        nobody_vouched = (
            f"{person.email} was typed on a personal install and never verified"
            if person.line.get("email_typed")
            else f"{self.source} didn't say its identity provider verified {person.email}"
        )
        here = (
            User.objects.filter(kind=Kind.PERSON, is_active=True, imported_from="")
            .filter(email=person.email)
            .first()
        )
        if here is not None:
            row.suggested = here
            row.why = (
                f"{person.email} is {self._who(here)}'s address here, but "
                + (
                    "this deployment's identity provider hasn't verified it"
                    if verified
                    else nobody_vouched
                )
                + ". If it's them, name them in the mapping; otherwise a placeholder stands "
                "for them."
            )
            row.claimable_by = ""  # it's someone's address here already
        elif verified:
            row.why = (
                "Nobody here has their address: a placeholder stands for them, and becomes "
                "theirs when they first sign in with it verified, or with the ID their "
                "identity provider gave them there."
            )
        else:
            row.why = (
                f"Nobody here is them, and {nobody_vouched}, so it claims nothing: a "
                "placeholder stands for them. Name them in the mapping to say which address "
                "can claim it."
            )

    def _ambiguous(self, person: _Person, what: str) -> None:
        person.row.why = (
            f"More than one person here answers to their {what}, so nobody is matched, and a "
            "placeholder stands for them. The mapping can confirm a matching address, or say "
            "which address can claim the placeholder."
        )

    def _matched(self, person: _Person, user: User, matched_by: str, why: str) -> None:
        person.row.user = user
        person.row.matched_by = matched_by
        person.row.why = why
        if user.is_placeholder:
            person.row.claimable_by = str(user.imported_identity.get("claimable_by") or "")

    def _said_imported(self, user: User) -> str:
        if user.is_placeholder:
            return f"An earlier import from {self.source} named them: their placeholder here."
        return f"An earlier import from {self.source} named them: they're {self._who(user)}."

    @staticmethod
    def _who(user: User) -> str:
        return f"{user.name} ({user.email})" if user.name else user.email

    # The mapping ---------------------------------------------------------------------------

    def _mapping(self) -> None:
        entries = (self.made.people_mapping or {}).get("entries") or []
        if not entries:
            return
        by_id = {str(p.row.source_id): p for p in self.people}
        by_email: dict[str, list[_Person]] = {}
        for p in self.people:
            by_email.setdefault(p.email.lower(), []).append(p)
        targets = {
            u.email.lower(): u
            for u in User.objects.filter(email__in=[e["target"] for e in entries])
        }
        named: Counter[str] = Counter()
        for entry in entries:
            line, source, target = entry["line"], entry["source"], entry["target"]
            said = f"The mapping's line {line}"
            if _is_id(source):
                found = [by_id[str(uuid.UUID(source))]] if str(uuid.UUID(source)) in by_id else []
            else:
                found = by_email.get(source.lower(), [])
            if not found:
                # A move's mapping is for all its projects (ADR 0380): one project's bundle
                # needn't name everyone it maps.
                if not self.moving:
                    self.problems.append(f"{said} names {source}, whom the bundle doesn't name.")
                continue
            if len(found) > 1:
                self.problems.append(
                    f"{said} names {source}, which more than one of the bundle's people has: "
                    "name them by their ID in the bundle."
                )
                continue
            person = found[0]
            row = person.row
            named[str(row.source_id)] += 1
            if named[str(row.source_id)] > 1:
                if named[str(row.source_id)] == 2:
                    self.problems.append(f"The mapping names {person.email} more than once.")
                continue
            if row.kind == "service":
                self.problems.append(
                    f"{said} names {source}, a service account: service accounts can't be "
                    "mapped to people."
                )
                continue
            user = targets.get(target.lower())
            if user is not None and (why := self._unmappable(user)):
                self.problems.append(f"{said} maps {person.email} to {target}, {why}.")
                continue
            if row.user is not None and row.matched_by != "imported" and user != row.user:
                self.problems.append(
                    f"{said} maps {person.email} to {target}, but they're "
                    f"{self._who(row.user)} here: {row.why}"
                )
                continue
            if row.user is not None and row.matched_by == "imported":
                if not row.user.is_placeholder and user != row.user:
                    self.problems.append(
                        f"{said} maps {person.email} to {target}, but an earlier import made "
                        f"them {self._who(row.user)} here."
                    )
                elif (
                    row.user.is_placeholder
                    and user is not None
                    and row.claimable_by.lower() != target.lower()
                ):
                    self.problems.append(
                        f"{said} maps {person.email} to {target}, but their records from an "
                        "earlier import are under a placeholder, and Iki doesn't merge "
                        f"accounts. Take {target} out of the mapping: their placeholder "
                        "becomes theirs once they sign in with an address it names."
                    )
                elif row.user.is_placeholder:
                    row.claimable_by = target
                    row.why = (
                        f"An earlier import from {self.source} named them: their placeholder "
                        + (
                            f"here, which becomes {target}'s when they first sign in with it "
                            "verified, or are provisioned, as the mapping says."
                            if user is None
                            else f"here. {target} already has an account here, so that address "
                            "can't claim it while it belongs to that account."
                            + self._claimed_by_id(
                                row.user.imported_identity.get("identities") or []
                            )
                        )
                    )
                continue
            if row.user is not None:
                continue  # the mapping agrees with the rule that matched them
            row.suggested = None
            row.matched_by = "mapping"
            if user is not None and user.email.lower() == person.email.lower():
                row.user = user
                row.claimable_by = ""
                row.why = f"The mapping confirms their address here, {user.email}."
            elif user is not None:
                row.claimable_by = target
                row.why = (
                    f"{target} already has an account here, but the bundle gives their address "
                    f"as {person.email}. Iki doesn't merge the two: a placeholder keeps their "
                    f"records and signatures. {target} can't claim it while it belongs to "
                    "that account." + self._claimed_by_id(person.identities)
                )
            else:
                row.claimable_by = target
                row.why = (
                    f"The mapping says they're {target}, who isn't here yet: a placeholder "
                    "stands for them, and becomes theirs when they first sign in with that "
                    "address verified, or are provisioned."
                )

    def _claimed_by_id(self, identities: list[dict[str, Any]]) -> str:
        """Who else can claim a placeholder whose address someone here has: whoever has an ID
        its source knew them by, if this deployment's provider gave it."""
        if not linking.known_at(self.issuer_here, identities):
            return ""
        return (
            " Someone new here who signs in or is provisioned with the same identity provider "
            "ID can."
        )

    @staticmethod
    def _unmappable(user: User) -> str:
        if user.kind == Kind.SERVICE:
            return "a service account"
        if user.is_placeholder:
            return f"a placeholder for someone from {user.imported_from}"
        if not user.is_active:
            return "who is deactivated here"
        return ""

    def _once(self) -> None:
        """Nobody here is two of the bundle's people, nor is an address the claim of two."""
        users: dict[uuid.UUID, list[_Person]] = {}
        claims: dict[str, list[_Person]] = {}
        for p in self.people:
            if p.row.user is not None:
                users.setdefault(p.row.user.pk, []).append(p)
            elif p.row.claimable_by:
                claims.setdefault(p.row.claimable_by.lower(), []).append(p)
        for sharing in users.values():
            if len(sharing) > 1:
                assert sharing[0].row.user is not None  # noqa: S101 - grouped by it
                self.problems.append(
                    f"{_and(p.email for p in sharing)} would all be "
                    f"{self._who(sharing[0].row.user)} here: each person here can be only one "
                    "of the bundle's people. Correct the mapping."
                )
        for address, sharing in claims.items():
            if len(sharing) > 1:
                self.problems.append(
                    f"{_and(p.email for p in sharing)} would all be {address} here: each "
                    "address can claim only one placeholder. Correct the mapping."
                )


def _and(items: Iterable[str]) -> str:
    listed = list(items)
    return ", ".join(listed[:-1]) + f" and {listed[-1]}" if len(listed) > 1 else listed[0]
