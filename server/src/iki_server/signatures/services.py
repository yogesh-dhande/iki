"""Signing for a change to a record's state (ADR 0126), as the person signs in again
(ADR 0124).

A plugin's type may say that setting one of its states needs ``signatures``: the state is
set only once each is given, on the same revision of the record. Each signer starts a
:class:`Signing` in the web app (:func:`begin`), signs in again at the identity provider,
or verifies their personal passkey. The answer finishes it (:func:`finish`), which
signs what they read. The last one sets
the state. A signature counts while the record stays at the revision it signed; once the
record changes, it has lapsed, and the change needs it again. What a change needs comes
from ``changes``; whether one person may give two of its signatures, or in what order,
is the plugin's to say.

Each signature is Ed25519 over a canonical document (``proof``), by this deployment's
key (``signing_keys``), naming the SHA-256 of the record's content at that revision as
its history keeps it. :func:`verify` checks each part again, from the database.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from allauth.socialaccount.models import SocialAccount
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import F, Max
from django.db.models.expressions import RawSQL
from django.utils import timezone

from iki_server.accounts import passkeys
from iki_server.accounts import signing as assurance
from iki_server.accounts.models import IdentityProvider, SigningAssurance, User
from iki_server.audit import log
from iki_server.audit.models import AuditEvent
from iki_server.core.ids import uuid7, uuid_array
from iki_server.core.postgresql import clock
from iki_server.entities import access, registry, requests, states
from iki_server.entities.consistency import type_not_installed
from iki_server.entities.history import FieldNames
from iki_server.entities.history import history_changes as history_changes
from iki_server.entities.models import Entity, ProjectLink, Revision, RevisionKind
from iki_server.entities.values import Invalid, exact_reference_ids, shape
from iki_server.org import lab_roles, permissions
from iki_server.org.calendar import Evaluation
from iki_server.org.models import Project
from iki_server.org.permissions import Action
from iki_server.org.services import Refused
from iki_server.plugins.models import HistoryChange
from iki_server.reviews import assignments, pins, readiness
from iki_server.reviews.models import Assignment
from iki_server.setup.models import PersonalPasskey
from iki_server.signatures import changes, signing_keys
from iki_server.signatures.changes import Change, roles_for
from iki_server.signatures.entries import Reversal
from iki_server.signatures.models import (
    Acknowledgment,
    Certification,
    Signature,
    Signing,
    Status,
    Withdrawal,
)
from iki_spec.bundles import keys, proof
from iki_spec.bundles.proof import manifestation as manifestation
from iki_spec.model import SIGNATURE_MEANINGS, path_field, quantity_units
from iki_spec.model import Signature as Wanted

#: What each person agrees to before their first signature (21 CFR 11.100).
ACKNOWLEDGMENT = (
    "My electronic signature in Iki is the legally binding equivalent of my handwritten "
    "signature. It's mine alone: I won't let anyone else use it, and I'll sign only what I "
    "mean to."
)
#: How long someone has to sign in again once they start signing.
SIGNING_TIME = dt.timedelta(minutes=10)
#: The longest reason a signature keeps.
MAX_REASON = 2000
#: Failed re-authentications that lock someone's signing, within :data:`FAILURE_WINDOW`
#: (21 CFR 11.300(d)).
MAX_FAILURES = 3
FAILURE_WINDOW = dt.timedelta(minutes=15)


class Stale(Exception):  # noqa: N818 - reads as "the revision was stale"
    def __init__(self, current: int, *, entry_revision: int | None = None) -> None:
        self.current = current
        if entry_revision is not None:
            super().__init__(f"Its registry entry is at revision {entry_revision} now.")
        else:
            super().__init__(f"It’s at revision {current} now.")


VERIFIED_SECOND_FACTOR = tuple(
    mode for mode in SigningAssurance if mode != SigningAssurance.RE_SIGN_IN
)


# --- Who may sign -------------------------------------------------------------------------------


def certified() -> Certification | None:
    """The organization's certification in force (21 CFR 11.100(c)), if one's recorded."""
    return Certification.objects.select_related("recorded_by").order_by("-recorded_at").first()


def acknowledged(user: User) -> bool:
    return Acknowledgment.objects.filter(user=user).exists()


def _lock_events(user: User) -> AuditEvent | None:
    return (
        AuditEvent.objects.filter(
            action__in=("signature.locked", "signature.unlocked"),
            target_type="user",
            target_id=str(user.pk),
        )
        .order_by("-occurred_at")
        .first()
    )


def locked_out(user: User) -> bool:
    """Whether failed attempts locked this person's signing, until an Org Admin unlocks it."""
    last = _lock_events(user)
    return last is not None and last.action == "signature.locked"


def identity(user: User) -> tuple[IdentityProvider, SocialAccount] | None:
    """The enabled identity provider, and who the person is there, if they've signed in
    through it."""
    provider = assurance.active_provider()
    if provider is None:
        return None
    account = SocialAccount.objects.filter(user=user, provider=provider.provider_id).first()
    return (provider, account) if account is not None else None


def why_cant_sign(user: User) -> str | None:
    """Why this person can't sign anything now, whatever the record; None if they can."""
    if permissions.token_limits(user) is not None or log.current_agent_info() is not None:
        return (
            "Signatures are given by people in Iki’s web app, signing in again: no token, app "
            "or AI agent can sign."
        )
    if user.is_service_account:
        return "Service accounts can’t sign: a signature is one person’s."
    if not user.is_active:
        return "Your account is deactivated."
    if not user.name.strip():
        return (
            "Your identity provider doesn’t give Iki your name, which a signature shows: ask "
            "your IT team to send it."
        )
    if locked_out(user):
        return (
            "Your signing is locked after failed attempts to sign in again: an Org Admin can "
            "unlock it."
        )
    if certified() is None:
        return (
            "Nobody signs in Iki until an Org Admin records the organization’s certification "
            "to the FDA that its electronic signatures bind as handwritten ones do "
            "(21 CFR 11.100(c))."
        )
    if passkeys.for_owner(user) is not None:
        return None
    signed_in = identity(user)
    if signed_in is None:
        return "You haven’t signed in through this organization’s identity provider."
    return assurance.unavailable_reason(signed_in[0])


@dataclass(frozen=True)
class Slot:
    """One of the signatures a change needs, on a record now: who gave it, if anyone, and
    why this person may not give it now."""

    index: int
    wanted: Wanted
    roles: tuple[str, ...]
    #: The signature that counts for it, on the record's current revision.
    signature: Signature | None
    #: Why the person may not give it now; None if they may.
    why_not: str | None
    #: A signature given for it that no longer counts, and why.
    lapsed: str | None = None


def _terms(change: Change, index: int) -> dict[str, Any]:
    wanted = change.signatures[index]
    return {
        "index": index,
        "of": len(change.signatures),
        "meaning": wanted.meaning,
        "meaning_label": SIGNATURE_MEANINGS[wanted.meaning].label,
        "label": wanted.label,
        "statement": wanted.statement,
        "roles": list(roles_for(change, wanted)),
    }


def _terms_digest(
    change: Change,
    index: int,
    on: Mapping[str, Any] | None = None,
    assignment: Assignment | None = None,
) -> str:
    """What a signing is started for: the change, its signature's terms, and the records
    it's given on (``on``, :func:`_signed_on`), which must be the same when it's signed."""
    terms: list[Any] = [
        change.current,
        change.to,
        change.reason,
        change.reversal,
        _terms(change, index),
    ]
    if on:
        terms.append(on)
    if assignment is not None:
        terms.append({"assignment": str(assignment.pk), "version": assignment.version})
    return proof.sha256(proof.canonical(terms))


def _signed_on(
    user: User, entity: Entity, change: Change, *, evaluation: Evaluation | None = None
) -> dict[str, Any]:
    """The records the change's state is set on (ADR 0333), as a signature names them."""
    from iki_server.entities import evidence

    state = change.how.states.get(change.to) if change.how is not None else None
    if state is None:
        return {}
    return evidence.pinned(evidence.find(user, entity, state, evaluation=evaluation))


def pending_targets(records: Sequence[Entity]) -> set[UUID]:
    """IDs of records and shared entries whose next revision would lapse a signature.
    A signature carried by a transition is already on an earlier revision. A holder's
    signature covers its entry too, even when another project fills that entry.
    """
    if not records:
        return set()
    entries = {e.entry_id for e in records if e.entry_id is not None}
    entries.update(e.pk for e in records if e.registry_id is not None)
    ids = {e.pk for e in records} | entries
    # Compile both key lookups into this statement. Each reads only the
    # revisions required by the preceding set, in the same snapshot.
    records_by_id = (
        Entity.objects.filter(access.by_ids(RawSQL("SELECT entity_id FROM candidates", ())))
        .order_by()
        .values("id", "entry_id", "revision")
    )
    entries_by_id = (
        Entity.objects.filter(
            access.by_ids(RawSQL("SELECT entry_id FROM records WHERE entry_id IS NOT NULL", ()))
        )
        .order_by()
        .values("id", "revision")
    )
    record_sql, record_params = records_by_id.query.sql_with_params()
    entry_sql, entry_params = entries_by_id.query.sql_with_params()
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH candidates AS MATERIALIZED (
                SELECT s.entity_id, s.revision, s.entry_revision
                FROM iki_signature s JOIN iki_user u ON u.id = s.signer_id
                WHERE u.is_active AND s.entity_id = ANY(ARRAY(
                    SELECT unnest(%s::uuid[])
                    UNION ALL SELECT id FROM iki_entity WHERE entry_id = ANY(%s::uuid[])
                ))
                AND NOT EXISTS (SELECT FROM iki_signature_withdrawal w WHERE w.signature_id = s.id)
            ), records AS MATERIALIZED (
                {record_sql} AND EXISTS (SELECT FROM candidates)
            ), entries AS MATERIALIZED (
                {entry_sql} AND EXISTS (SELECT FROM records WHERE entry_id IS NOT NULL)
            )
            SELECT s.entity_id, r.entry_id FROM candidates s
            JOIN records r ON r.id = s.entity_id AND r.revision = s.revision
            LEFT JOIN entries e ON e.id = r.entry_id
            WHERE s.entry_revision = e.revision OR (s.entry_revision IS NULL AND r.entry_id IS NULL)
            """,  # noqa: S608 - compiled queries and bound values
            [uuid_array(ids), uuid_array(entries), *record_params, *entry_params],
        )
        return ids.intersection(key for pair in cursor.fetchall() for key in pair)


def pending(entities: Sequence[Entity]) -> dict[Any, list[Signature]]:
    """The signatures given on each record's current revision, not withdrawn: one query.
    A record of a registry entry needs them on the entry's current revision too."""
    if not entities:
        return {}
    current = {e.pk: e.revision for e in entities}
    entry_revisions = _entry_revisions(entities)
    out: dict[Any, list[Signature]] = defaultdict(list)
    # Each record's own revision is checked below: the query reads the records' signatures
    # on any of their revisions, which is quicker to ask than each pair in turn.
    for s in (
        Signature.objects.filter(
            entity_id__in=current.keys(),
            revision__in=set(current.values()),
            withdrawal__isnull=True,
        )
        .select_related("signer")
        .order_by("signed_at")
    ):
        if current.get(s.entity_id) == s.revision and s.entry_revision == entry_revisions.get(
            s.entity_id
        ):
            out[s.entity_id].append(s)
    return out


def _entry_revisions(entities: Iterable[Entity]) -> dict[Any, int | None]:
    entries = {e.entry_id for e in entities if e.entry_id is not None}
    found = dict(Entity.objects.filter(pk__in=entries).values_list("pk", "revision"))
    return {e.pk: found.get(e.entry_id) if e.entry_id else None for e in entities}


def _locked_entry_revision(entity: Entity) -> int | None:
    """Keep the entry's shared facts fixed through the signing transaction."""
    if entity.entry_id is None:
        return None
    revision: int = (
        Entity.objects.select_for_update(no_key=True)
        .values_list("revision", flat=True)
        .get(pk=entity.entry_id)
    )
    return revision


def _qualifies(user: User, owner: Project, roles: tuple[str, ...]) -> bool:
    return user.is_active and bool(permissions.lab_roles(user, owner) & set(roles))


def slots(
    user: User,
    entity: Entity,
    change: Change,
    *,
    given: Sequence[Signature] = (),
    cant: str | None = None,
    values: Mapping[str, Any] | None = None,
    evaluation: Evaluation | None = None,
) -> list[Slot]:
    """The signatures ``change`` needs on the record now, each with whether ``user`` may
    give it. ``given``: the record's :func:`pending` signatures; ``cant``:
    :func:`why_cant_sign`; ``values``: the record's, as stored, for its guards, if read.

    Core asks only that each is its signer's own act, by someone holding its role, on
    this revision: whether one person may give two, or in what order they're given, is
    the plugin's to say, as a rule on the change."""
    return slots_of(user, [Signable(entity, change, given, values, evaluation)], cant=cant)[0]


@dataclass(frozen=True)
class Signable:
    """A signed change :func:`slots_of` says the signatures of: the record, the change,
    the record's :func:`pending` signatures, and its values as stored, if read."""

    entity: Entity
    change: Change
    given: Sequence[Signature] = ()
    values: Mapping[str, Any] | None = None
    evaluation: Evaluation | None = None


def slots_of(
    user: User,
    signings: Sequence[Signable],
    *,
    cant: str | None,
    pinned: Mapping[Any, pins.Pin | None] | None = None,
    services: Mapping[Any, Project] | None = None,
) -> list[list[Slot]]:
    """:func:`slots` for each of ``signings``, a page of records' changes at once: the
    changes' guards and holds are checked together, for every signature at once."""
    out: list[list[Slot]] = []
    # The slots whose guards and holds decide, with what they read: checked together.
    pending: list[tuple[int, int, Signable, Mapping[int, Signature]]] = []
    # One of each signer, so what they hold in a project is read once for the page.
    signers: dict[Any, User] = {}
    records = {item.entity.pk: item.entity for item in signings}
    if pinned is None:
        pinned = pins.pins_of(records.values())
    review_assignments = assignments.for_decisions(
        item.entity for item in signings if assignments.decision_stage(item.change) is not None
    )
    regulated = {
        pk
        for pk in records
        if (pin := pinned[pk]) is not None
        and readiness.needs_second_factor(pins.installed(pin.procedure), pin.flow)
    }
    signing_problem = (
        assurance.SECOND_FACTOR_REQUIRED
        if regulated and not assurance.requires_second_factor(assurance.active_provider())
        else None
    )
    for at, signing in enumerate(signings):
        entity, change = signing.entity, signing.change
        owner = requests.field_project(entity, change.field, services)
        # Each signature's assignment: a parallel stage's are one each (ADR 0370).
        assignment_refusals = [
            assignments.refusal_of(
                [
                    held
                    for seat in assignments.decision_seats(change, index)
                    if (held := review_assignments.get((entity.pk, seat))) is not None
                ],
                user,
            )
            for index in range(len(change.signatures))
        ]
        counted: dict[int, Signature] = {}
        lapsed: dict[int, str] = {}
        for s in signing.given:
            if (s.field, s.state) != (change.field, change.to):
                continue
            if s.index >= len(change.signatures) or s.index in counted:
                continue
            wanted = change.signatures[s.index]
            signer = signers.setdefault(s.signer_id, s.signer)
            document = parsed(s)
            if (
                document.get("signature") != _terms(change, s.index)
                or bool(document.get("change", {}).get("reversal")) != change.reversal
                or (change.reason == "required" and not document.get("reason"))
            ):
                continue  # the plugin changed what it means since
            auth = document.get("authentication") or {}
            if entity.pk in regulated and auth.get("assurance") not in VERIFIED_SECOND_FACTOR:
                lapsed[s.index] = (
                    "This review procedure needs signatures with a second factor, and this one "
                    "wasn’t checked for one. It needs to be given again."
                )
                continue
            if (
                owner is not None
                and _qualifies(signer, owner, roles_for(change, wanted))
                and (not change.reversal or _qualifies(signer, owner, change.roles))
            ):
                counted[s.index] = s
            else:
                who = s.signer.name or s.signer.email
                lapsed_roles = (
                    change.roles
                    if change.reversal and owner and not _qualifies(signer, owner, change.roles)
                    else roles_for(change, wanted)
                )
                lapsed[s.index] = (
                    f"{who}’s signature no longer counts: they no longer hold the "
                    + _either([lab_roles.label(r) for r in lapsed_roles])
                    + f" role in {owner.name if owner else 'the project'}, or their account "
                    "was deactivated."
                )
        found: list[Slot] = []
        for index, wanted in enumerate(change.signatures):
            roles = roles_for(change, wanted)
            signature = counted.get(index)
            why: str | None
            if signature is not None:
                why = f"{signature.signer.name or signature.signer.email} gave it."
            elif isinstance(wanted, Reversal) and not roles:
                why = (
                    "The original entry signature is unavailable. Its signer roles cannot be "
                    "verified."
                )
            elif cant is not None and cant.startswith("Signatures are given by people"):
                why = cant
            elif (
                base := states.refusal(user, entity, roles, change.to_label, field=change.field)
            ) is not None:
                why = base[0]
            elif (
                change.reversal
                and (
                    destination := states.refusal(
                        user, entity, change.roles, change.to_label, field=change.field
                    )
                )
                is not None
            ):
                why = destination[0]
            elif (assignment_refusal := assignment_refusals[index]) is not None:
                why = assignment_refusal
            elif cant is not None:
                why = cant
            elif entity.pk in regulated and signing_problem is not None:
                why = signing_problem
            else:
                # The change's guards and holds (ADRs 0127, 0128), with this signer acting:
                # at each signature, so nobody signs a change they'd refuse, and again at
                # the last, which makes it.
                why = None
                pending.append((at, index, signing, dict(counted)))
            found.append(Slot(index, wanted, roles, signature, why, lapsed.get(index)))
        out.append(found)
    for (at, index, _, _), why in zip(pending, _conditions(user, pending), strict=True):
        out[at][index] = replace(out[at][index], why_not=why)
    return out


def _conditions(
    user: User, pending: Sequence[tuple[int, int, Signable, Mapping[int, Signature]]]
) -> list[str | None]:
    """Why its guards or holds refuse each change, with ``user`` signing for it and the
    signatures that count for it so far, which its guards read as ``signatures``."""
    if not pending:
        return []
    from iki_server.entities import guards
    from iki_server.entities import services as entity_services

    asks = []
    for _, _, signing, counted in pending:
        change = signing.change
        assert change.how is not None  # noqa: S101 - changes.find made it
        given = [
            {
                "index": s.index,
                "meaning": s.meaning,
                "by": str(s.signer_id),
                "at": s.signed_at.isoformat().replace("+00:00", "Z"),
            }
            for _, s in sorted(counted.items())
        ]
        state = replace(change.how.states[change.to], signatures=change.signatures)
        values = (
            signing.values
            if signing.values is not None
            else entity_services.current_values(entity_services.specific(signing.entity))
        )
        candidates = [state]
        if (next_state := change.correction) is not None:
            candidates.append(next_state)
        asks.append(
            guards.Ask(signing.entity, change.field, candidates, values, given, signing.evaluation)
        )
    out: list[str | None] = []
    for (_, _, signing, _), found in zip(pending, states.conditions_of(user, asks), strict=True):
        why = next(iter(found.values()), (None, None))[0]
        out.append(why if why is not None else _review_condition(signing.entity, signing.change))
    return out


def _review_condition(entity: Entity, change: Change) -> str | None:
    """Why a result's release can't be signed yet though its guards hold: it needs a
    signed review of this revision, and isn't delivered already."""
    if not _requires_review(entity, change):
        return None
    if ProjectLink.objects.filter(
        entity=entity, project_id=F("via_request__owner_project_id")
    ).exists():
        return "This result was already delivered. Release a new result to send a new review."
    if _review_reference(entity, entity.revision, change.field, change.current) is None:
        return _NEEDS_REVIEW
    return None


_NEEDS_REVIEW = (
    "Release needs a signed review of this revision. Submit the result for review again."
)


def _requires_review(entity: Entity, change: Change) -> bool:
    spec = requests.result_spec(entity.type)
    return (
        spec is not None and change.how is not None and spec.requires_review(change.how, change.to)
    )


def _review_reference(
    entity: Entity, number: int, field: str, state: str, *, trusted: dict[str, str] | None = None
) -> dict[str, Any] | None:
    """The review that made exactly this revision. Passing trusted keys checks the proofs
    too (when signing or verifying), beyond locating the review for the offered actions."""
    carried = (
        Revision.objects.filter(
            entity=entity,
            number=number,
            kind=RevisionKind.STATE_CHANGED,
            state_field=field,
            state_to=state,
            changed_fields=[field],
        )
        .values_list("signatures", flat=True)
        .first()
    )
    if not carried:
        return None
    rows = Signature.objects.filter(
        entity=entity, revision=number - 1, field=field, state=state
    ).in_bulk(carried)
    if any(sid not in rows for sid in carried):
        return None
    if trusted is not None:
        if any(not check.ok for row in rows.values() for check in verify(row, trusted)):
            return None
        if not _carries_content(rows[carried[0]], entity):
            return None
    return proof.review_reference(
        str(entity.pk), number, field, state, [parsed(rows[sid]) for sid in carried]
    )


def _carries_content(signature: Signature, entity: Entity) -> bool:
    """Compare the complete resulting snapshot with what was signed, read in the same
    schema and units. Only the revision number and this one state value may differ."""
    try:
        migrations = since(signature, entity)
        expected = proof.migrated(json.loads(signature.content), migrations)
        field = proof.named_now(signature.field, migrations)
        expected["revision"] = number = signature.revision + 1
        expected["values"][field] = signature.state
        actual = content_of(entity, number, signature.entry_revision)
        return proof.canonical(expected) == proof.canonical(actual)
    except (KeyError, TypeError, ValueError):
        return False


def _either(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " or " + words[-1]


# --- Starting -----------------------------------------------------------------------------------


def _safe_path(path: str) -> bool:
    return (
        path.startswith("/")
        and not path.startswith("//")
        and "\\" not in path
        and all(ord(c) > 31 for c in path)
    )


def _session_hash(session_key: str) -> str:
    return hashlib.sha256(session_key.encode()).hexdigest()


def begin(
    user: User,
    session_key: str,
    entity: Entity,
    field: str,
    state: str,
    *,
    index: int | None,
    expected_revision: int,
    expected_entry_revision: int | None,
    reason: str,
    return_to: str,
    acknowledge: bool,
) -> Signing:
    """Starts giving one of the signatures setting state field ``field`` to ``state``
    needs, on the record, for the person in this browser session: they sign in again
    next. Raises :class:`PermissionDenied` when they may not give it, :class:`Refused`
    when the record can't take it now, :class:`Invalid` for missing signing input,
    and :class:`Stale` when a reviewed revision is no longer current."""
    if not session_key:
        raise PermissionDenied(why_cant_sign(user) or "Signing needs a browser session.")
    cant = why_cant_sign(user)
    if cant is not None and cant.startswith("Signatures are given by people"):
        raise PermissionDenied(cant)
    with transaction.atomic():
        locked = (
            Entity.objects.select_for_update(of=("self",), no_key=True)
            .select_related("owner_project")
            .get(pk=entity.pk)
        )
        if locked.revision != expected_revision:
            raise Stale(locked.revision)
        entry_revision = _locked_entry_revision(locked)
        if entry_revision != expected_entry_revision:
            if entry_revision is None:
                raise Invalid({"entry_revision": ["This record has no registry entry."]})
            if expected_entry_revision is None:
                raise Invalid(
                    {"entry_revision": ["Send the registry entry revision you reviewed."]}
                )
            raise Stale(locked.revision, entry_revision=entry_revision)
        change = changes.find(locked, field, state)
        given = pending([locked]).get(locked.pk, [])
        found = slots(user, locked, change, given=given, cant=cant)
        if index is None:
            slot = next((s for s in found if s.why_not is None), None) or next(
                (s for s in found if s.signature is None), found[0]
            )
        elif 0 <= index < len(found):
            slot = found[index]
        else:
            raise Refused(f"Setting it to {change.to_label} has no signature {index}.")
        if slot.why_not is not None:
            owner = requests.field_project(locked, change.field)
            if (
                owner is not None
                and _qualifies(user, owner, slot.roles)
                and (not change.reversal or _qualifies(user, owner, change.roles))
            ):
                raise Refused(slot.why_not)
            raise PermissionDenied(slot.why_not)
        reason = reason.strip()
        problems: dict[str, list[str]] = {}
        if change.reason == "required" and not reason:
            problems["reason"] = [f"Setting it to {change.to_label} needs a reason: say why."]
        if len(reason) > MAX_REASON:
            problems["reason"] = [f"Say why in at most {MAX_REASON} characters."]
        first = not acknowledged(user)
        if first and not acknowledge:
            problems["acknowledge"] = [
                "Before your first signature, agree that it binds you as your handwritten "
                "signature would."
            ]
        if not _safe_path(return_to):
            problems["return_to"] = ["Give a path on this site to come back to."]
        if problems:
            raise Invalid(problems)
        passkey = passkeys.for_owner(user)
        provider = None
        if passkey is not None:
            policy_digest = _passkey_digest(passkey)
        else:
            found_identity = identity(user)
            if found_identity is None:
                raise Refused(
                    "You haven’t signed in through the identity provider in use. Sign in again."
                )
            provider = found_identity[0]
            try:
                policy_digest = _policy_digest(assurance.SigningPolicy.read(provider))
            except ValueError:
                raise Refused(
                    "Ask an Org Admin to check the identity provider’s signing settings."
                ) from None
        signing = Signing.objects.create(
            user=user,
            session=_session_hash(session_key),
            entity=locked,
            revision=locked.revision,
            entry_revision=entry_revision,
            entry_revision_reviewed=entry_revision is not None,
            field=change.field,
            state=change.to,
            index=slot.index,
            terms_digest=_terms_digest(
                change,
                slot.index,
                _signed_on(user, locked, change),
                assignments.for_decision(locked, change, slot.index, user=user),
            ),
            reason=reason,
            return_to=return_to[:2000],
            acknowledged=ACKNOWLEDGMENT if first else "",
            provider=provider,
            policy_digest=policy_digest,
            expires_at=timezone.now() + SIGNING_TIME,
        )
        log.record(
            "signature.requested",
            actor=user,
            target=locked,
            project=locked.owner_project,
            data={
                "signing": str(signing.pk),
                "field": change.field,
                "from": change.current,
                "to": change.to,
                "index": slot.index,
                "meaning": slot.wanted.meaning,
                "revision": locked.revision,
                "entry_revision": entry_revision,
            },
        )
    return signing


def started(signing_id: Any, user: User, session_key: str) -> Signing | None:  # noqa: ANN401 - a UUID
    """The person's signing that's waiting for them to sign in again in this session."""
    signing = (
        Signing.objects.filter(pk=signing_id, user=user, status=Status.STARTED)
        .select_related("provider", "entity")
        .first()
    )
    if signing is None or signing.session != _session_hash(session_key):
        return None
    return signing


# --- Finishing ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Evidence:
    """Verified evidence that the person signed in again."""

    protocol: str
    issuer: str
    subject: str
    authenticated_at: dt.datetime
    #: How they signed in, as the provider says: OIDC's ``amr``.
    methods: tuple[str, ...] = ()
    #: OIDC's ``acr``, or SAML's AuthnContextClassRef.
    context: str = ""
    #: Microsoft Entra's ID token ``acrs`` claim.
    entra_contexts: tuple[str, ...] = ()


class Failure(Exception):  # noqa: N818 - reads as "a failure"
    """Signing in again didn't sign: why, for the person, and whether it counts toward
    locking their signing (an attempt someone else might be making)."""

    def __init__(self, code: str, message: str, *, counts: bool = False) -> None:
        self.code = code
        self.message = message
        self.counts = counts
        super().__init__(message)


def _policy_digest(policy: assurance.SigningPolicy) -> str:
    return proof.sha256(proof.canonical([policy.mode, list(policy.contexts)]))


def _passkey_digest(passkey: PersonalPasskey) -> str:
    return proof.sha256(
        proof.canonical(
            ["webauthn", passkey.installation.passkey_origin, bytes(passkey.credential).hex()]
        )
    )


def signing_policy(signing: Signing, provider: IdentityProvider) -> assurance.SigningPolicy:
    if not provider.is_enabled:
        raise Failure("provider", "That identity provider is no longer in use. Start again.")
    unavailable = assurance.unavailable_reason(provider)
    if unavailable:
        raise Failure("provider", unavailable)
    try:
        policy = assurance.SigningPolicy.read(provider)
    except ValueError:
        raise Failure(
            "provider",
            "Iki couldn’t check this sign-in. Ask an Org Admin to check the signing settings "
            "for the identity provider.",
        ) from None
    if signing.policy_digest != _policy_digest(policy):
        raise Failure("provider", "Signing settings changed. Start signing again.")
    return policy


def weak_signing() -> Failure:
    return Failure(
        "weak",
        "Your sign-in didn’t show a second factor, so it didn’t sign. Try again, and use your "
        "second factor when your identity provider asks for it. If it doesn’t ask, contact an "
        "Org Admin.",
    )


def finish(signing: Signing, evidence: Evidence) -> Signing:
    """Use verified reauthentication to sign the revision the person read.

    Returns the signing, signed or failed, after checking the current revision.
    """
    try:
        with transaction.atomic():
            s = (
                Signing.objects.select_for_update(of=("self",))
                .select_related("user")
                .get(pk=signing.pk)
            )
            if s.status != Status.STARTED:
                raise Failure("finished", "This signing is already finished.", counts=True)
            if s.expires_at <= timezone.now():
                raise Failure("expired", "It took too long: start signing again.")
            if s.provider_id is None:
                _check_passkey_evidence(s, evidence)
                _sign(s, evidence, SigningAssurance.RE_SIGN_IN)
                return s
            provider = IdentityProvider.objects.select_for_update(no_key=True).get(pk=s.provider_id)
            policy = signing_policy(s, provider)
            _check_evidence(s, provider, evidence)
            context = policy.verified_context(
                evidence.context, evidence.methods, evidence.entra_contexts
            )
            if context is None:
                raise weak_signing()
            _sign(s, replace(evidence, context=context), policy.mode)
            return s
    except Failure as failure:
        return fail(signing, failure)


def fail(signing: Signing, failure: Failure) -> Signing:
    """Records why signing in again didn't sign, and locks the person's signing after too
    many attempts that might be someone else's (21 CFR 11.300(d))."""
    from iki_server.signatures import alerts

    with transaction.atomic():
        s = (
            Signing.objects.select_for_update(of=("self",))
            .select_related("user", "entity")
            .get(pk=signing.pk)
        )
        if s.status == Status.STARTED:
            s.status = Status.CANCELLED if failure.code == "cancelled" else Status.FAILED
            s.message = failure.message
            s.finished_at = timezone.now()
            s.save(update_fields=["status", "message", "finished_at"])
        entity = s.entity
        log.record(
            "signature.failed",
            actor=s.user,
            target=entity,
            project=entity.owner_project,
            data={
                "signing": str(s.pk),
                "field": s.field,
                "state": s.state,
                "index": s.index,
                "revision": s.revision,
                "code": failure.code,
                "reason": failure.message,
                "counts": failure.counts,
            },
        )
        if failure.counts:
            alerts.attempt(s.user, entity, failure.message)
            since = timezone.now() - FAILURE_WINDOW
            last = _lock_events(s.user)
            if last is not None and last.occurred_at > since:
                since = last.occurred_at
            failures = AuditEvent.objects.filter(
                action="signature.failed",
                actor=s.user,
                occurred_at__gte=since,
                data__counts=True,
            ).count()
            if failures >= MAX_FAILURES and not locked_out(s.user):
                alerts.lock(s.user, failures)
    return s


def _check_passkey_evidence(s: Signing, evidence: Evidence) -> None:
    passkey = passkeys.for_owner(s.user)
    if passkey is None or s.policy_digest != _passkey_digest(passkey):
        raise Failure("provider", "Your passkey setup changed. Start signing again.")
    if (
        evidence.protocol != "webauthn"
        or evidence.issuer != passkey.installation.passkey_origin
        or evidence.subject != str(s.user_id)
        or evidence.methods != ("user_verification",)
        or evidence.context != "user_verified"
        or not s.created_at <= evidence.authenticated_at <= timezone.now()
    ):
        raise Failure("invalid", "Iki couldn’t verify your passkey for this signature.")


def _check_evidence(s: Signing, provider: IdentityProvider, evidence: Evidence) -> None:
    """That the person who signed in again is the one signing, and signed in just now."""
    if evidence.protocol != provider.protocol or evidence.issuer != provider.issuer:
        raise Failure("invalid", "The answer came from another identity provider.", counts=True)
    account = SocialAccount.objects.filter(user=s.user, provider=provider.provider_id).first()
    if account is None or account.uid != evidence.subject:
        raise Failure(
            "someone_else",
            "Someone else signed in at the identity provider, so it didn’t sign: a signature "
            "is only its signer’s. Sign in there as yourself.",
            counts=True,
        )
    # The provider's clock may be a little ahead of or behind Iki's.
    skew = dt.timedelta(seconds=60)
    if evidence.authenticated_at < s.created_at - skew:
        raise Failure(
            "not_again",
            "The identity provider didn’t make you sign in again: it used an earlier sign-in. "
            "An Org Admin should check that it honours a request to sign in again "
            "(prompt=login, ForceAuthn).",
        )
    if evidence.authenticated_at > timezone.now() + skew:
        raise Failure(
            "clock",
            "The identity provider says you signed in later than now: its clock or Iki’s is wrong.",
        )


def _sign(s: Signing, evidence: Evidence, assurance_mode: SigningAssurance) -> Signature:
    """Checks it all again and signs, under the record's lock; the last of the signatures
    a change needs makes it."""
    if s.entry_revision is not None and not s.entry_revision_reviewed:
        raise Failure(
            "changed",
            "Read the record again and start a new signing to confirm the registry entry revision.",
        )
    user = s.user
    seen = history_seen()
    locked = (
        Entity.objects.select_for_update(of=("self",), no_key=True)
        .select_related("owner_project")
        .get(pk=s.entity_id)
    )
    if locked.revision != s.revision or _locked_entry_revision(locked) != s.entry_revision:
        raise Failure(
            "changed",
            f"{locked.hrid} changed while you were signing in, so it didn’t sign what you "
            "read. Read it again, then sign.",
        )
    try:
        change = changes.find(locked, s.field, s.state)
    except Refused as refused:
        raise Failure("refused", str(refused)) from None
    assignment = assignments.for_decision(locked, change, s.index, lock=True, user=user)
    evaluation = Evaluation()
    on = _signed_on(user, locked, change, evaluation=evaluation)
    if (
        s.index >= len(change.signatures)
        or _terms_digest(change, s.index, on, assignment) != s.terms_digest
    ):
        raise Failure(
            "changed",
            (
                "What it's signed for, or the records it's signed on, changed while you were "
                if assignment is None
                else "The decision, its records, or its review assignment changed while you were "
            )
            + "signing in. Review them and sign again.",
        )
    given = pending([locked]).get(locked.pk, [])
    slot = slots(
        user, locked, change, given=given, cant=why_cant_sign(user), evaluation=evaluation
    )[s.index]
    if slot.why_not is not None:
        raise Failure("refused", slot.why_not)
    if s.acknowledged and not acknowledged(user):
        Acknowledgment.objects.create(user=user, statement=s.acknowledged)
        log.record(
            "signature.acknowledged", actor=user, target=user, data={"statement": s.acknowledged}
        )
    content_text = canonical_content(locked, s.revision, s.entry_revision)
    if history_seen() != seen:
        # A deploy's migration renamed or converted what history holds while this read it:
        # what was read can't be said to be before it, or after (ADR 0148).
        raise Failure(
            "changed",
            "Iki was updated while you were signing in, so it didn’t sign. Sign again.",
        )
    key, private = signing_keys.current()
    signed_at = clock.now()
    signature_id = uuid7()
    document: dict[str, Any] = {
        "format": proof.DOCUMENT_FORMAT,
        "id": str(signature_id),
        "deployment": deployment(),
        "record": {
            "id": str(locked.pk),
            "type": locked.type,
            "hrid": locked.hrid,
            "revision": s.revision,
            "entry": (
                {"id": str(locked.entry_id), "revision": s.entry_revision}
                if locked.entry_id is not None
                else None
            ),
            "content_sha256": proof.sha256(content_text),
        },
        "change": {
            **({"reversal": True} if change.reversal else {}),
            "field": change.field,
            "field_label": change.field_label,
            "from": change.current,
            "from_label": change.current_label,
            "to": change.to,
            "to_label": change.to_label,
        },
        "signature": _terms(change, slot.index),
        "signer": {"id": str(user.pk), "name": user.name, "email": user.email},
        "reason": s.reason,
        "signed_at": _instant(signed_at),
        "authentication": {
            "protocol": evidence.protocol,
            "issuer": evidence.issuer,
            "subject": evidence.subject,
            "authenticated_at": _instant(evidence.authenticated_at),
            "methods": list(evidence.methods),
            "context": evidence.context,
            "assurance": assurance_mode,
        },
        "key": key.public,
    }
    if evaluation.date_rules:
        document["date_rules"] = evaluation.date_rules
    if on:
        # The records it's given on (ADR 0333), each at its revision, with its content's
        # SHA-256: what the signer saw on the signing page.
        document["evidence"] = on
    if _requires_review(locked, change):
        reference = _review_reference(
            locked, s.revision, change.field, change.current, trusted=signing_keys.trusted()
        )
        if reference is None:
            raise Failure("review", _NEEDS_REVIEW)
        document["reviewed"] = reference
    text = proof.canonical(document)
    signature = Signature.objects.create(
        id=signature_id,
        entity=locked,
        revision=s.revision,
        entry_revision=s.entry_revision,
        field=change.field,
        state=change.to,
        index=slot.index,
        meaning=slot.wanted.meaning,
        signer=user,
        signer_ref=str(user.pk),
        signed_at=signed_at,
        document=text,
        signature=private.sign(text.encode()),
        key=key.public,
        content=content_text,
        deployment=deployment(),
        history_seen=seen,
    )
    s.status = Status.SIGNED
    s.signature = signature
    s.finished_at = signed_at
    s.save(update_fields=["status", "signature", "finished_at"])
    log.record(
        "signature.signed",
        actor=user,
        target=locked,
        project=locked.owner_project,
        data={
            "signature": str(signature.pk),
            "field": change.field,
            "from": change.current,
            "to": change.to,
            "index": slot.index,
            "meaning": slot.wanted.meaning,
            "revision": s.revision,
            "content_sha256": document["record"]["content_sha256"],
            "authenticated_at": document["authentication"]["authenticated_at"],
            "protocol": evidence.protocol,
            "assurance": assurance_mode,
            "reason": s.reason,
            **({"date_rules": evaluation.date_rules} if evaluation.date_rules else {}),
        },
    )
    after = slots(user, locked, change, given=[*given, signature])
    if all(x.signature is not None for x in after):
        carried = tuple(x.signature.pk for x in after if x.signature is not None)
        try:
            revision = changes.make(
                locked, change, user, _joined(after, s), carried, evaluation=evaluation
            )
        except Refused as refused:
            raise Failure("refused", str(refused)) from None
        if change.correction is not None:
            _notify_correction(locked, revision, change, user)
        if "reviewed" in document and not _carries_content(signature, locked):
            raise Failure(
                "review", "The released values differ from the review. Nothing was released."
            )
    return signature


def _notify_correction(entity: Entity, revision: Revision, change: Change, actor: User) -> None:
    """Tell the creator and the person who signed authorship in this review cycle."""
    from iki_server.entities import access
    from iki_server.notifications import kinds
    from iki_server.notifications import services as notifications

    changes = Revision.objects.filter(
        entity=entity, state_field=change.field, number__lt=revision.number
    )
    opened = (
        changes.filter(state_to=change.to)
        .order_by("-number")
        .values_list("number", flat=True)
        .first()
        or 1
    )
    carried = {
        ref
        for refs in changes.filter(number__gt=opened).values_list("signatures", flat=True)
        for ref in refs
    }
    author = (
        Signature.objects.filter(pk__in=carried, meaning="authorship")
        .order_by("-revision", "-signed_at")
        .values_list("signer_id", flat=True)
        .first()
    )
    recipients = {pk for pk in (entity.created_by_id, author) if pk is not None}
    people = list(User.objects.filter(pk__in=recipients))
    readable = access.readers(entity, people)
    notifications.notify(
        (person for person in people if person.pk in readable),
        kinds.RETURNED_FOR_CORRECTION,
        title=f"{entity.hrid} was returned for correction",
        body=f"Returned to {change.to_label}. Reason: {revision.reason}",
        path=f"/entities/{entity.pk}",
        project=entity.owner_project,
        actor=actor,
        about=[entity],
    )


def _joined(after: list[Slot], s: Signing) -> str:
    """The change's reason: each signer's, in its signatures' order."""
    reasons = {x.index: x.signature.pk for x in after if x.signature is not None}
    said: dict[Any, str] = dict(
        Signing.objects.filter(signature_id__in=reasons.values()).values_list(
            "signature_id", "reason"
        )
    )
    said[s.signature_id] = s.reason
    return "\n".join(r for i in sorted(reasons) if (r := said.get(reasons[i], "").strip()))


def _instant(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def deployment() -> str:
    """This deployment's name, as its signatures and bundles give it."""
    from django.conf import settings

    return str(settings.IKI_ENVIRONMENT)


# --- Content ------------------------------------------------------------------------------------


def content_of(
    entity: Entity, revision: int, entry_revision: int | None, *, own: bool = False
) -> dict[str, Any]:
    """The record's content at a revision (``proof.content``), from its history tables:
    every field it has had, as history keeps it, with each quantity's unit by its path (a
    row's cells' too, ADR 0137), and for a record
    of a registry entry, the entry's at ``entry_revision``, unless ``own``: the record's own
    fields only. The entry is the one the record named at that revision: it may have moved
    to another since, when its entry was superseded (ADR 0115)."""
    from iki_server.bundles.export import _json
    from iki_server.entities.services import entry_at
    from iki_server.files.models import File

    form = shape(entity.type)
    entry = entry_at(entity, revision, entry_revision) if entity.entry_id is not None else None
    values: dict[str, Any] = {}
    units: dict[str, str] = {}
    file_ids: set[str] = set()
    entry_fields: set[str] = set()
    for part in form.parts:
        if part.entry:
            if own or entry is None or entry_revision is None:
                continue
            key, at = entry
            entry_fields.update(part.fields)
        else:
            key, at = entity.pk, revision
        row = (
            part.history._default_manager.filter(entity_id=key, revision__lte=at)
            .order_by("-revision")
            .values()
            .first()
        )
        if row is None:
            continue
        units.update(quantity_units(part.fields))
        for name, f in part.fields.items():
            value = _json(row.get(name))
            values[name] = value
            is_file = f.type == "file" or (f.items is not None and f.items.type == "file")
            if is_file and value:
                file_ids.update(value if isinstance(value, list) else [value])
            elif f.is_rows and value and f.items is not None:
                # A list of rows' files (ADR 0137), kept in its history as their IDs.
                cells = [n for n, c in f.items.fields.items() if c.type == "file"]
                file_ids.update(r[n] for r in value for n in cells if r.get(n))
    files = dict(
        File.objects.filter(pk__in=file_ids).values_list("pk", "blob__sha256").order_by("pk")
    )
    return proof.content(
        record=str(entity.pk),
        type_name=entity.type,
        revision=revision,
        entry=(
            {"id": str(entry[0]), "revision": entry_revision}
            if entry is not None and entity.entry_id is not None
            else None
        ),
        values=values,
        units=units,
        files={str(k): v for k, v in files.items()},
        entry_fields=entry_fields,
    )


def signed_entry(signature: Signature, document: Mapping[str, Any]) -> UUID | None:
    """The local identity of the registry entry named by an exact signature document."""
    entry = (document.get("record") or {}).get("entry")
    if not entry:
        return None
    if signature.bundle_import_id is None:
        return UUID(entry["id"])
    # The signed entry ID is a source-deployment alias. The local record at the
    # signed revision identifies the entry it corresponds to.
    from iki_server.entities.services import entry_at

    here = entry_at(signature.entity, signature.revision, signature.entry_revision)
    if here is None:
        raise proof.Unexplained("The signed entry needs verified reference history.")
    return UUID(str(here[0]))


def signed_references(signature: Signature) -> set[UUID]:
    """Local identities named by a proof, following its signed field and ID mappings."""
    entity = signature.entity
    try:
        content = proof.migrated(json.loads(signature.content), since(signature, entity))
        refs = exact_reference_ids(shape(entity.type).fields(removed=True), content["values"])
        if entry := signed_entry(signature, parsed(signature)):
            refs.add(entry)
        return refs
    except (ValueError, TypeError, KeyError) as error:
        raise proof.Unexplained("The proof needs verified reference history.") from error


def canonical_content(entity: Entity, revision: int, entry_revision: int | None) -> str:
    return proof.canonical(content_of(entity, revision, entry_revision))


def history_seen() -> int:
    """How far plugins' migrations' changes to kept history have got (ADR 0148)."""
    return int(HistoryChange.objects.aggregate(last=Max("pk"))["last"] or 0)


def since(signature: Signature, entity: Entity) -> list[dict[str, Any]]:
    """What has been done to the record's kept history since ``signature`` was signed, in
    order: plugins' migrations here renamed its fields, converted its quantities to other
    units, renamed its type (ADR 0148). For an imported one, first what it was read through
    when it came (``read_through``): what was done where it came from, and how the import
    named here the people and registry entries it names (ADR 0096), which this deployment
    vouched for then with its signing key. Only migrations' changes to the tables the
    record's fields are in count, as those tables were named then. Raises
    :class:`proof.Unexplained` for anything this deployment's signing key didn't sign."""
    kept = history_changes(entity, signature.history_seen)
    own = signing_keys.mine() if kept or signature.read_through else set()
    for row in kept:
        if row.key not in own or not keys.verify(row.key, bytes(row.signature), row.signed()):
            raise proof.Unexplained(
                f"a change to its history recorded since ({row.kind} of `{row.name}`) "
                "isn’t signed by this deployment’s key, as a migration’s is."
            )
    try:
        before = proof.vouched(
            signature.read_through or None,
            {"id": signature.pk, "record": signature.entity_id, "revision": signature.revision},
            dict.fromkeys(own, deployment()),
        )
    except proof.Unexplained:
        raise proof.Unexplained(
            "what was done to its history before it came here isn’t signed by this "
            "deployment’s key, as an import’s is."
        ) from None
    return [*before, *(r.change() for r in kept)]


def last_changed(signature: Signature, entity: Entity) -> dt.datetime | None:
    """When the newest of what :func:`since` reads was done here, or vouched for when the
    record was imported: an instant that stays the same until something more is done, so a
    signed report vouching for them reads the same each time it's written (ADR 0171). None
    if nothing was."""
    times = [row.made_at for row in history_changes(entity, signature.history_seen)]
    if signature.read_through:
        made = json.loads(signature.read_through["document"]).get("made_at")
        if isinstance(made, str):
            times.append(dt.datetime.fromisoformat(made))
    return max(times, default=None)


def read_through(
    signature: Mapping[str, Any], changes: list[dict[str, Any]], *, at: dt.datetime | None = None
) -> dict[str, str]:
    """``changes``, what was done to a signature's record's history since it was signed,
    vouched for by this deployment's signing key (:func:`proof.read_through`) at ``at``,
    now unless given: for a bundle or a signed report to carry, or an import to keep.
    ``signature``: its ``id``, ``record`` and ``revision``. Empty if nothing was done."""
    if not changes:
        return {}
    key, private = signing_keys.current()
    document = proof.canonical(
        proof.read_through(
            signature=signature,
            changes=changes,
            deployment=deployment(),
            key=key.public,
            made_at=_instant(at or timezone.now()),
        )
    )
    return {
        "document": document,
        "key": key.public,
        "signature": proof.b64(private.sign(document.encode())),
    }


# --- Withdrawing --------------------------------------------------------------------------------


def withdraw(user: User, signature: Signature, reason: str) -> Withdrawal:
    """The signer takes back their signature, while the change waits for others."""
    reason = reason.strip()
    with transaction.atomic():
        locked = Entity.objects.select_for_update(of=("self",), no_key=True).get(
            pk=signature.entity_id
        )
        if signature.signer_id != user.pk:
            raise PermissionDenied("Only its signer withdraws a signature.")
        if permissions.token_limits(user) is not None:
            raise PermissionDenied("A signature is withdrawn by its signer, in Iki’s web app.")
        if Withdrawal.objects.filter(signature=signature).exists():
            raise Refused("You withdrew it already.")
        if Revision.objects.filter(signatures__contains=[signature.pk]).exists():
            raise Refused(
                "The state it signed for was set with it, so it stays: setting another state "
                "reverses it."
            )
        if locked.revision != signature.revision or (
            _locked_entry_revision(locked) != signature.entry_revision
        ):
            raise Refused(f"It lapsed when {locked.hrid} changed: it counts for nothing now.")
        if not reason:
            raise Invalid({"reason": ["Withdrawing a signature needs a reason."]})
        if len(reason) > MAX_REASON:
            raise Invalid({"reason": [f"Say why in at most {MAX_REASON} characters."]})
        withdrawal = Withdrawal.objects.create(signature=signature, by=user, reason=reason)
        log.record(
            "signature.withdrawn",
            actor=user,
            target=locked,
            project=locked.owner_project,
            data={
                "signature": str(signature.pk),
                "field": signature.field,
                "state": signature.state,
                "index": signature.index,
                "reason": reason,
            },
        )
    return withdrawal


# --- What a signature is now --------------------------------------------------------------------


@dataclass(frozen=True)
class State:
    """Where a signature stands: ``carried`` by the revision that set the state it signed
    for (``revision``), ``pending`` while that waits for others, ``withdrawn`` by its
    signer, or ``lapsed`` because the record changed after it."""

    status: str
    detail: str
    revision: int | None = None


def standing(signatures: Sequence[Signature]) -> dict[Any, State]:
    """Each signature's :class:`State`: a few queries for them all."""
    if not signatures:
        return {}
    ids = [s.pk for s in signatures]
    carried: dict[Any, int] = {}
    for number, listed in Revision.objects.filter(
        entity_id__in={s.entity_id for s in signatures},
        kind=RevisionKind.STATE_CHANGED,
        signatures__overlap=ids,
    ).values_list("number", "signatures"):
        for i in listed:
            carried[i] = number
    withdrawn = {
        w.signature_id: w
        for w in Withdrawal.objects.filter(signature_id__in=ids).select_related("by")
    }
    entities = {
        e.pk: e
        for e in Entity.objects.filter(pk__in={s.entity_id for s in signatures}).only(
            "pk", "hrid", "revision", "entry_id"
        )
    }
    entry_revisions = _entry_revisions(entities.values())
    inactive = set(
        User.objects.filter(pk__in={s.signer_id for s in signatures}, is_active=False).values_list(
            "pk", flat=True
        )
    )
    out: dict[Any, State] = {}
    for s in signatures:
        entity = entities[s.entity_id]
        if s.pk in carried:
            out[s.pk] = State(
                "carried", f"It set the state, at revision {carried[s.pk]}.", carried[s.pk]
            )
        elif s.pk in withdrawn:
            w = withdrawn[s.pk]
            out[s.pk] = State(
                "withdrawn",
                f"Its signer withdrew it on {_shown(w.withdrawn_at)}"
                + (f": {w.reason}" if w.reason else "."),
            )
        elif entity.revision != s.revision or entry_revisions[entity.pk] != s.entry_revision:
            out[s.pk] = State(
                "lapsed",
                f"{entity.hrid} changed after it was signed, so it counts for nothing now.",
            )
        elif s.signer_id in inactive:
            out[s.pk] = State("lapsed", "Its signer's account was deactivated.")
        else:
            out[s.pk] = State("pending", "Setting the state waits for its other signatures.")
    return out


@dataclass(frozen=True)
class Attested:
    """When a revision's content was first signed for, or locked unsigned (ADR 0322)."""

    at: dt.datetime
    #: ``signed`` when a signature was first, ``locked`` for an unsigned lock.
    by: str
    #: The signature's ID, or the locking revision's: both UUIDv7, ordered as they were
    #: made, so what changed before it is found by ID whatever a transaction's clock says.
    marker: UUID


def attested(entity: Entity, number: int) -> Attested | None:
    """When revision ``number`` of ``entity`` was first signed for, or locked, in its
    content as it is then: the earliest signature or lock since a value other than a state
    last changed. None unless the revision stands signed or locked: its state was set by
    signing, a signature waits on it, or it's in a state that locks. A reversal or a
    correction that unlocks it leaves nothing attested until it's signed or locked again."""
    fields = shape(entity.type).fields(removed=True)
    states_of = {n for n, f in fields.items() if f.type == "state"}
    rows = list(
        Revision.objects.filter(entity=entity, number__lte=number)
        .order_by("number")
        .values("number", "kind", "changed_fields")
    )
    if not rows:
        return None
    # The content shown was set by the last revision that changed anything but a state:
    # archiving and restoring change nothing it holds.
    start = max(
        (
            r["number"]
            for r in rows
            if r["kind"] in (RevisionKind.CREATED, RevisionKind.MOVED)
            or set(r["changed_fields"]) - states_of
        ),
        default=1,
    )
    review = pins.field_of(entity)
    held = {
        (n, s): st
        for n, f in fields.items()
        if f.type == "state"
        for s, st in (review if review is not None and review.name == n else f).states.items()
    }
    locking = {k for k, st in held.items() if st.locks}
    # Set by signing for it: a reversal's signatures set a state that needs none.
    signed_for = {k for k, st in held.items() if st.signatures}
    changes = list(
        Revision.objects.filter(
            entity=entity, number__gt=start, number__lte=number, kind=RevisionKind.STATE_CHANGED
        )
        .order_by("number")
        .values("pk", "state_field", "state_to", "signatures", "created_at")
    )
    # Each state field's last change in that content, and whether it stands signed or locked.
    last = {r["state_field"]: r for r in changes}
    carried = {pk for r in changes for pk in r["signatures"]}
    signatures = list(
        Signature.objects.filter(entity=entity, revision__gte=start, revision__lte=number)
        .exclude(pk__in=Withdrawal.objects.values("signature_id"))
        .values("pk", "revision", "signed_at")
    )
    stands = any((f, r["state_to"]) in locking | signed_for for f, r in last.items()) or any(
        # Signed at this revision, waiting for the others the state needs.
        s["revision"] == number and s["pk"] not in carried and entity.revision == number
        for s in signatures
    )
    if not stands:
        return None
    moments = [Attested(s["signed_at"], "signed", s["pk"]) for s in signatures]
    moments += [
        Attested(r["created_at"], "locked", r["pk"])
        for r in changes
        if not r["signatures"] and (r["state_field"], r["state_to"]) in locking
    ]
    return min(moments, key=lambda m: m.marker) if moments else None


def _shown(moment: dt.datetime) -> str:
    return moment.astimezone(dt.UTC).strftime("%Y-%m-%d at %H:%M:%S UTC")


def parsed(signature: Signature) -> dict[str, Any]:
    try:
        found = json.loads(signature.document)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


# --- Verifying ----------------------------------------------------------------------------------


def verify(signature: Signature, trusted: dict[str, str] | None = None) -> list[proof.Check]:
    """Checks a signature again, from the database: its key is one this deployment trusts,
    the key signed its document, its columns say what the document says, the content kept
    with it is what was signed, and the record's history still holds that content."""
    trusted = trusted if trusted is not None else signing_keys.trusted()
    raw = bytes(signature.signature)
    checks = proof.check_document(signature.document, raw, trusted)
    document = parsed(signature)
    if not document:
        return checks
    record = document.get("record") or {}
    sig = document.get("signature") or {}
    entity = Entity.objects.filter(pk=signature.entity_id).first()
    expected = {
        "id": (document.get("id"), str(signature.pk)),
        "record": (record.get("id"), str(signature.entity_id)),
        "revision": (record.get("revision"), signature.revision),
        "entry revision": (
            (record.get("entry") or {}).get("revision"),
            signature.entry_revision,
        ),
        "field": ((document.get("change") or {}).get("field"), signature.field),
        "state": ((document.get("change") or {}).get("to"), signature.state),
        "signature": (sig.get("index"), signature.index),
        "meaning": (sig.get("meaning"), signature.meaning),
        "signer": ((document.get("signer") or {}).get("id"), signature.signer_ref),
        "time": (document.get("signed_at"), _instant(signature.signed_at)),
        "key": (document.get("key"), signature.key),
    }
    wrong = [name for name, (a, b) in expected.items() if a != b]
    checks.append(
        proof.Check(
            "row",
            not wrong,
            "Its record, revision, change, meaning, signer and time are what was signed."
            if not wrong
            else f"Its {_and(wrong)} aren’t what was signed: it was changed, or moved from "
            "another record.",
        )
    )
    checks.append(proof.check_content(document, signature.content))
    if document.get("evidence"):
        checks.append(_signed_on_check(signature, document["evidence"]))
    if entity is not None:
        if entity.type not in registry.types():
            checks.append(proof.Check("entity", False, type_not_installed(entity.type)))
            return checks
        checks.append(_record_check(signature, entity))
        if "reviewed" in document:
            reference = _review_reference(
                entity,
                signature.revision,
                signature.field,
                (document.get("change") or {}).get("from", ""),
                trusted=trusted,
            )
            checks.append(proof.review_check(document["reviewed"], reference))
    revision = Revision.objects.filter(
        entity_id=signature.entity_id, signatures__contains=[signature.pk]
    ).first()
    if revision is not None:
        moved = document.get("change") or {}
        field, state_from, state_to = changes.carried(revision)
        # Both read as the record's type names its fields now (ADR 0148): the revision as it
        # was written, and the signature through what was done to its record since.
        then: list[dict[str, Any]] = []
        if entity is not None:
            field = FieldNames.for_type(entity.type).current(field, revision.history_seen)
            with contextlib.suppress(proof.Unexplained):
                then = since(signature, entity)
        ok = (revision.number, field, state_from, state_to) == (
            signature.revision + 1,
            proof.named_now(str(moved.get("field")), then),
            moved.get("from"),
            moved.get("to"),
        )
        if "reviewed" in document and entity is not None:
            ok = ok and _carries_content(signature, entity)
        checks.append(
            proof.Check(
                "change",
                ok,
                f"Revision {revision.number} set it to {moved.get('to_label')} with it, as it "
                "signed."
                if ok
                else f"Revision {revision.number} carries it, but isn’t the change it signed.",
            )
        )
    return checks


def _signed_on_check(signature: Signature, evidence: Mapping[str, Any]) -> proof.Check:
    """Whether each record it was signed on (ADR 0333) still holds, at the revision it
    names, the content whose SHA-256 it names."""
    named = [r for each in evidence.values() for r in each.get("records") or ()]
    found = Entity.objects.in_bulk([r["id"] for r in named]) if named else {}
    gone: list[str] = []
    changed: list[str] = []
    migrated: list[str] = []
    for record in named:
        entity = found.get(UUID(record["id"]))
        if entity is None:
            gone.append(record["hrid"])
            continue
        try:
            text = canonical_content(entity, record["revision"], record.get("entry_revision"))
        except LookupError:
            text = ""
        if proof.sha256(text) == record["content_sha256"]:
            continue
        changed.append(f"{record['hrid']}’s revision {record['revision']}")
        if history_changes(entity, signature.history_seen):
            migrated.append(record["hrid"])
    if not gone and not changed:
        shown = [f"{r['hrid']}’s revision {r['revision']}" for r in named]
        return proof.Check(
            "evidence",
            True,
            f"{_and(shown)} still hold{'s' if len(shown) == 1 else ''} what it was signed on."
            if shown
            else "It was signed on no record its signer could open.",
        )
    said = []
    if gone:
        said.append(
            f"{_and(gone)}, which it was signed on, {'isn’t' if len(gone) == 1 else 'aren’t'} here"
        )
    if changed:
        holds = "holds" if len(changed) == 1 else "hold"
        text = f"{_and(changed)} no longer {holds} what it was signed on"
        if migrated:
            text += (
                f" (a plugin's migration has changed how {_and(migrated)} "
                f"{'is' if len(migrated) == 1 else 'are'} kept since, which this doesn't read "
                "through)"
            )
        said.append(text)
    return proof.Check("evidence", False, "; ".join(said) + ".")


def _record_check(signature: Signature, entity: Entity) -> proof.Check:
    if signature.bundle_import_id is not None:
        return _imported_check(signature, entity)
    try:
        now: dict[str, Any] | None = content_of(
            entity, signature.revision, signature.entry_revision
        )
    except LookupError:
        now = None
    try:
        changes = since(signature, entity)
        then = proof.migrated(json.loads(signature.content), changes)
    except proof.Unexplained as unexplained:
        return _changed(signature, entity, [], str(unexplained))
    except (ValueError, TypeError, KeyError):
        return _changed(signature, entity, [])
    if now is not None and proof.canonical(then) == proof.canonical(now):
        return proof.Check("entity", True, _holds(signature, entity, changes))
    return _changed(signature, entity, proof.differences(then, now or {}))


def _holds(signature: Signature, entity: Entity, changes: list[dict[str, Any]]) -> str:
    said = f"{entity.hrid}’s revision {signature.revision} still holds what was signed"
    if not changes:
        return said + "."
    return f"{said}, read through what was done to it since: {proof.described(changes)}."


def _imported_check(signature: Signature, entity: Entity) -> proof.Check:
    """For a signature an import brought: the record's fields here are what was signed,
    read through what was done since, naming people and registry entries as they are here.
    Its entry's fields signed are too when the import registered the entry with its history
    (ADR 0378), whose revisions here are those it had where it was signed. Otherwise, for an
    entry here already or one that came without its history, they're bound by the signature
    and its content's SHA-256 alone: this registry keeps its own history of the entry, with
    its own revisions."""
    try:
        changes = since(signature, entity)
        signed = proof.migrated(json.loads(signature.content), changes)
        exact = _entry_came_with_history(signature, entity, signed)
        now = content_of(entity, signature.revision, signature.entry_revision, own=not exact)
    except proof.Unexplained as unexplained:
        return _changed(signature, entity, [], str(unexplained))
    except (ValueError, TypeError, KeyError, LookupError):
        return _changed(signature, entity, [])
    entry_fields = set() if exact else set(signed.get("entry_fields") or ())
    values = {k: v for k, v in signed.get("values", {}).items() if k not in entry_fields}
    units = {k: u for k, u in signed.get("units", {}).items() if path_field(k) in values}
    named = _strings(values)
    files = {k: v for k, v in signed.get("files", {}).items() if k in named}
    if (
        proof.canonical(values) == proof.canonical(now["values"])
        and units == now["units"]
        and files == now["files"]
    ):
        said = _holds(signature, entity, changes)
        if exact:
            said = (
                said[:-1] + f"; its entry’s values signed are its revision "
                f"{signature.entry_revision}’s, as its history came with the import."
            )
        elif entry_fields and entity.entry_id:
            said = (
                said[:-1] + "; its entry’s values signed are bound by the signature alone, "
                "since this registry keeps its own history of the entry."
            )
        return proof.Check("entity", True, said)
    return _changed(signature, entity, proof.differences({"values": values, "units": units}, now))


def _entry_came_with_history(
    signature: Signature, entity: Entity, signed: Mapping[str, Any]
) -> bool:
    """Whether the import that brought ``signature`` registered the entry it pins with the
    entry's history (ADR 0378), through the revision it pins: then that revision here is
    the one signed where it came from, numbered alike."""
    from iki_server.bundles.models import BundleImport, ImportEntity
    from iki_server.entities.services import entry_at

    source = (signed.get("entry") or {}).get("id")
    if signature.bundle_import_id is None or signature.entry_revision is None or not source:
        return False
    # The plan records each entry it registers by its ID where it came from, and how many
    # revisions of its history came with it.
    carried = f"plan__members__entries__{UUID(str(source))}__history__gte"
    if not BundleImport.objects.filter(
        pk=signature.bundle_import_id, **{carried: signature.entry_revision}
    ).exists():
        return False
    registered = (
        ImportEntity.objects.filter(
            bundle_import_id=signature.bundle_import_id, entity_id=entity.pk, registers=True
        )
        .values_list("entry_id", flat=True)
        .first()
    )
    here = entry_at(entity, signature.revision, signature.entry_revision)
    return registered is not None and here is not None and here[0] == registered


def _strings(value: Any) -> set[str]:  # noqa: ANN401 - JSON
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        return {s for v in value.values() for s in _strings(v)}
    if isinstance(value, list):
        return {s for v in value for s in _strings(v)}
    return set()


def _changed(
    signature: Signature, entity: Entity, changed: list[str], why: str = ""
) -> proof.Check:
    return proof.Check(
        "entity",
        False,
        f"{entity.hrid}’s revision {signature.revision} no longer holds what was signed"
        + (f": {why}" if why else "")
        + (f": {_and([f'`{c}`' for c in changed])} changed." if changed and not why else "")
        + ("" if why or changed else ".")
        + " Its history was changed outside Iki.",
    )


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def missing(entity: Entity) -> list[str]:
    """The revisions that set a state with signatures that aren't there: gone from the
    database, or another record's or revision's. Empty, unless something outside Iki
    changed them."""
    changes = (
        Revision.objects.filter(entity=entity, kind=RevisionKind.STATE_CHANGED)
        .order_by("number")
        .values_list("number", "signatures")
    )
    listed = [(number, i) for number, ids in changes for i in ids or ()]
    present = {
        pk: (entity_id, revision)
        for pk, entity_id, revision in Signature.objects.filter(
            pk__in=[i for _, i in listed]
        ).values_list("pk", "entity_id", "revision")
    }
    out = []
    for number, i in listed:
        if i not in present:
            out.append(f"Revision {number} was made with signature {i}, which is gone.")
        elif present[i] != (entity.pk, number - 1):
            out.append(
                f"Revision {number} was made with signature {i}, which signed another "
                "record or revision."
            )
    return out


# --- The organization ---------------------------------------------------------------------------


def _by_a_person(by: User, what: str) -> None:
    """Refuses a token, an app or an AI agent: as only a person signs, only a person, in
    Iki's web app, does ``what``."""
    if (
        by.is_service_account
        or not by.is_active
        or permissions.token_limits(by) is not None
        or log.current_agent_info() is not None
    ):
        raise PermissionDenied(
            f"{what} is done by a person in Iki’s web app: no token, app or AI agent can."
        )


def certify(by: User, submitted_on: dt.date, reference: str) -> Certification:
    """An Org Admin records the organization's certification to the FDA (21 CFR 11.100(c))."""
    _by_a_person(by, "Recording the organization’s certification")
    if not permissions.can(by, Action.ORG_MANAGE):
        raise PermissionDenied("Recording the organization’s certification needs an Org Admin.")
    reference = reference.strip()
    if not reference:
        raise Invalid({"reference": ["Say where the letter is kept, or how it was sent."]})
    if submitted_on > timezone.localdate():
        raise Invalid({"submitted_on": ["It was sent on or before today."]})
    with transaction.atomic():
        found = Certification.objects.create(
            submitted_on=submitted_on, reference=reference[:500], recorded_by=by
        )
        log.record(
            "signature.certified",
            actor=by,
            data={"submitted_on": submitted_on.isoformat(), "reference": found.reference},
        )
    return found


def unlock(by: User, user: User, reason: str) -> None:
    """An Org Admin unlocks someone else's signing after failed attempts locked it
    (21 CFR 11.300(d)), in person, saying why: once they know who made the attempts. Nobody
    unlocks their own, since someone may have been trying to sign as them."""
    _by_a_person(by, "Unlocking someone’s signing")
    if not permissions.can(by, Action.ORG_MANAGE):
        raise PermissionDenied("Unlocking someone’s signing needs an Org Admin.")
    if by.pk == user.pk:
        raise PermissionDenied(
            "Another Org Admin unlocks your signing: someone may have been trying to sign as "
            "you, and they find out who first."
        )
    if not locked_out(user):
        raise Refused(f"{user.name or user.email}’s signing isn’t locked.")
    reason = reason.strip()
    if not reason:
        raise Invalid({"reason": ["Say why it’s safe to unlock: who made the failed attempts."]})
    log.record("signature.unlocked", actor=by, target=user, data={"reason": reason[:2000]})
