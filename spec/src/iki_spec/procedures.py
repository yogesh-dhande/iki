"""Review procedures (ADR 0301): reading and checking them, what a reviewed type needs of
one, and compiling a flow into the state field its records move through.

A procedure is declared once, by core or any plugin: its role slots, its states and the
flows through them a project can choose. A reviewed type says what it needs of one, and
any procedure that fits can be pinned on its records (ADR 0302). Who may sign, and whom a
signer must not be, are declared structure (``maker`` and ``independent_of``), compiled
here into the guards ADR 0128 evaluates, so the server enforces exactly what the starter
preview and the flow diagram describe.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from typing import Any

from iki_spec.model import (
    EXCLUSIONS,
    GUARD_GROUPS,
    SIGNATURE_MEANINGS,
    CorrectionReturn,
    Exclusion,
    Field,
    Guard,
    Maker,
    ReviewFlow,
    ReviewProcedure,
    ReviewReturn,
    ReviewSpec,
    ReviewState,
    Signature,
    Slot,
    StageSignature,
    State,
    TypeGuard,
)

__all__ = [
    "COMPILED_GUARDS",
    "ProcedureProblem",
    "Staffing",
    "can_staff",
    "check_procedure",
    "compile_flow",
    "default_binding",
    "exclusion_guard",
    "exclusion_words",
    "maker_guard",
    "maker_words",
    "misfits",
    "parse_reference",
    "read_procedure",
    "regulated",
    "review_field",
    "seat",
    "seats",
    "staffing",
]

#: The shared lab roles a slot is bound to by default (ADR 0304).
SHARED_ROLES = "iki/lab_roles"
#: The guards a compiled state's own conditions are named, which a type's can't take.
COMPILED_GUARDS = ("route", "maker", "independent", "distinct")
#: A role no one holds, for a parallel stage's signature whose slot isn't bound: no one
#: gives it, rather than whoever plays the stage's other slots.
UNBOUND = "unbound:"


def parse_reference(reference: str) -> tuple[str, int] | None:
    """``iki/core.result_review@1`` → (``iki/core.result_review``, 1), or None."""
    name, at, version = reference.rpartition("@")
    if not at or "." not in name or not version.isdigit():
        return None
    return name, int(version)


# --- Reading ---------------------------------------------------------------------------------


def read_procedure(plugin: str, data: Mapping[str, Any], file: str | None) -> ReviewProcedure:
    """A schema-valid ``kind: ReviewProcedure`` manifest as Iki understands it."""
    slots: dict[str, Any] = data["slots"] if isinstance(data.get("slots"), dict) else {}
    states: dict[str, Any] = data["states"] if isinstance(data.get("states"), dict) else {}
    flows: dict[str, Any] = data["flows"] if isinstance(data.get("flows"), dict) else {}
    return ReviewProcedure(
        plugin=plugin,
        name=str(data["name"]),
        version=int(data["version"]),
        label=str(data.get("label") or data["name"]),
        description=data.get("description") if isinstance(data.get("description"), str) else None,
        slots={
            n: Slot(name=n, label=str(s.get("label") or n), description=s.get("description"))
            for n, s in slots.items()
            if isinstance(s, dict)
        },
        states={n: _state(n, s) for n, s in states.items() if isinstance(s, dict)},
        flows={
            n: ReviewFlow(
                name=n,
                label=str(f.get("label") or n),
                summary=str(f.get("summary") or ""),
                route=tuple(f.get("route") or ()),
                moves={k: tuple(v) for k, v in (f.get("moves") or {}).items()},
                guards=tuple(
                    TypeGuard(
                        replace(Guard.from_manifest(g["name"], g), reads=tuple(g["reads"])),
                        tuple(g["on"]),
                    )
                    for g in f.get("guards", ())
                ),
            )
            for n, f in flows.items()
            if isinstance(f, dict)
        },
        file=file,
        annotations=dict(data.get("annotations") or {}),
    )


def _state(name: str, data: Mapping[str, Any]) -> ReviewState:
    by = data.get("set_by")
    sig = data.get("signature")
    returns = data.get("returns")
    signature = None
    if isinstance(sig, dict):
        meaning = str(sig.get("meaning") or "")
        known = SIGNATURE_MEANINGS.get(meaning)
        signature = Signature(
            meaning=meaning,
            label=str(sig.get("label") or (known.label if known else meaning)),
            statement=str(sig.get("statement") or (known.statement if known else "")),
        )
    together: list[StageSignature] = []
    for item in data.get("signatures") or ():
        if not isinstance(item, dict):
            continue
        meaning = str(item.get("meaning") or "")
        known = SIGNATURE_MEANINGS.get(meaning)
        together.append(
            StageSignature(
                meaning=meaning,
                by=str(item.get("role") or item.get("by") or ""),
                label=str(item.get("label") or (known.label if known else meaning)),
                statement=str(item.get("statement") or (known.statement if known else "")),
            )
        )
    return ReviewState(
        name=name,
        label=str(data.get("label") or name.replace("_", " ").capitalize()),
        description=data.get("description") if isinstance(data.get("description"), str) else None,
        set_by=(by,) if isinstance(by, str) else tuple(by) if isinstance(by, list) else (),
        locks=data.get("locks") is True,
        reason=data.get("reason") if isinstance(data.get("reason"), str) else None,
        on_edit=data.get("on_edit") if isinstance(data.get("on_edit"), str) else None,
        signature=signature,
        returns=ReviewReturn(**returns) if isinstance(returns, dict) else None,
        maker=Maker.read(data.get("maker")),
        independent_of=Exclusion.read_all(data.get("independent_of")),
        signatures=tuple(together),
    )


# --- Checking a procedure --------------------------------------------------------------------


@dataclass(frozen=True)
class ProcedureProblem:
    code: str
    message: str
    #: Where in the manifest, as keys from its root.
    path: tuple[str | int, ...]
    hint: str | None = None
    warning: bool = False


def check_procedure(procedure: ReviewProcedure) -> list[ProcedureProblem]:
    """What's wrong with a procedure on its own, before any type is paired with it."""
    out: list[ProcedureProblem] = []

    def add(code: str, message: str, *path: str | int, hint: str | None = None) -> None:
        out.append(ProcedureProblem(code, message, path, hint))

    used_slots: set[str] = set()
    for name, st in procedure.states.items():
        at = ("states", name)
        _check_parallel(procedure, name, st, add)
        used_slots.update(sig.by for sig in st.signatures)
        for slot in st.set_by:
            used_slots.add(slot)
            if slot not in procedure.slots:
                add(
                    "unknown-slot",
                    f"`{slot}` isn't one of this procedure's slots.",
                    *at,
                    "set_by",
                    hint="Declare it under `slots`, or name one that is: "
                    + ", ".join(f"`{s}`" for s in procedure.slots)
                    + ".",
                )
        if st.signed:
            if st.maker is None and not st.independent_of:
                add(
                    "signer-undeclared",
                    f"`{name}` is signed, so it says who may sign: the work's maker "
                    "(`maker`) or someone independent of it (`independent_of`).",
                    *at,
                    hint="A signature attesting to someone else's work declares whom its "
                    "signer must not be, such as `independent_of: [creator, editors]`.",
                )
            elif st.maker is not None and st.independent_of:
                add(
                    "signer-both",
                    f"`{name}` says both that its signer is the maker and whom they must not "
                    "be. Keep one.",
                    *at,
                )
            if st.signature is not None and st.signature.meaning == "authorship" and not st.maker:
                add(
                    "authorship-not-maker",
                    f"`{name}`'s authorship signature says “I made this record”, so "
                    "its signer is the work's maker.",
                    *at,
                    "signature",
                    hint="Add `maker: true`, or give the signature another meaning.",
                )
            if not st.set_by:
                add(
                    "signed-by-no-one",
                    f"No slot sets `{name}`, so no one could sign it.",
                    *at,
                    hint="Name the slots whose holders sign it under `set_by`.",
                )
        if st.on_edit is not None:
            if st.on_edit not in procedure.states:
                add("unknown-state", f"`{st.on_edit}` isn't one of its states.", *at, "on_edit")
            if st.signed or not st.locks:
                add(
                    "invalid-on-edit",
                    f"Only an unsigned state that locks returns on an edit, and `{name}` "
                    + ("is signed." if st.signed else "doesn't lock."),
                    *at,
                    "on_edit",
                )
        if st.returns is not None:
            destination = procedure.states.get(st.returns.to)
            if destination is None or destination.signed:
                add(
                    "return-destination",
                    "A return must name an unsigned state.",
                    *at,
                    "returns",
                    "to",
                )
            if st.returns.by not in procedure.slots:
                add(
                    "unknown-slot",
                    f"`{st.returns.by}` isn't one of its slots.",
                    *at,
                    "returns",
                    "by",
                )
            if name in {"approved", "released"} or "approval" in st.meanings:
                add(
                    "return-after-approval",
                    "An approved or released state cannot return for correction.",
                    *at,
                    "returns",
                )
        for index, ex in enumerate(st.independent_of):
            where = (*at, "independent_of", index)
            if ex.kind == "people":
                add(
                    "people-in-procedure",
                    "A procedure doesn't know a type's fields: the type adds the people its "
                    "fields name, in its `review: independent_of`.",
                    *where,
                )
            if ex.window:
                add(
                    "window-in-procedure",
                    "A procedure's editors are those since the record last entered its "
                    "flow's first state, so it names no window.",
                    *where,
                )
            if ex.when is not None:
                add(
                    "when-in-procedure",
                    "A procedure applies to any type that fits it, so its exclusions don't "
                    "read the record. A type adds conditional exclusions of its own.",
                    *where,
                )
            for s in ex.states:
                if s not in procedure.states:
                    add("unknown-state", f"`{s}` isn't one of its states.", *where, "signers")
                elif not procedure.states[s].signed:
                    add(
                        "unsigned-signers",
                        f"`{s}` isn't signed, so it has no signer to exclude.",
                        *where,
                        "signers",
                    )
        if st.maker is not None and st.maker.person is not None:
            add(
                "people-in-procedure",
                "A procedure doesn't know a type's fields, so its maker is the record's creator "
                "or current editor (`maker: true`).",
                *at,
                "maker",
            )
    out.extend(
        ProcedureProblem(
            "unused-slot",
            f"No state is set by `{slot}`.",
            ("slots", slot),
            "Remove it, or name it in a state's `by`.",
            warning=True,
        )
        for slot in procedure.slots
        if slot not in used_slots
    )
    in_a_flow: set[str] = set()
    for name, flow in procedure.flows.items():
        at = ("flows", name)
        for index, s in enumerate(flow.route):
            if s not in procedure.states:
                add("unknown-state", f"`{s}` isn't one of its states.", *at, "route", index)
        if not flow.route or flow.route[0] not in procedure.states:
            continue
        first = procedure.states[flow.route[0]]
        if first.locks:
            add(
                "open-state-locks",
                f"`{first.name}` is where `{name}`'s records are recorded and edited, so it "
                "can't lock them.",
                *at,
                "route",
                0,
            )
        for target, sources in flow.moves.items():
            if target not in procedure.states:
                add("unknown-state", f"`{target}` isn't one of its states.", *at, "moves", target)
            for s in sources:
                if s not in procedure.states:
                    add("unknown-state", f"`{s}` isn't one of its states.", *at, "moves", target)
                elif s not in flow.states:
                    add(
                        "move-from-elsewhere",
                        f"`{s}` isn't in `{name}`, so no record of it moves from there.",
                        *at,
                        "moves",
                        target,
                    )
        names: set[str] = set()
        for i, extra in enumerate(flow.guards):
            guard = extra.guard.name
            where = (*at, "guards", i)
            if guard in COMPILED_GUARDS or guard in names:
                add(
                    "flow-guard-name", f"`{guard}` is already a guard of this flow.", *where, "name"
                )
            names.add(guard)
            for target in extra.on:
                if target not in flow.states:
                    add("unknown-state", f"`{target}` isn't in `{name}`.", *where, "on")
        for s in flow.states:
            in_a_flow.add(s)
            found = procedure.states.get(s)
            if (
                found is not None
                and found.returns is not None
                and (problem := _return_problem(procedure, flow, found.name, found.returns))
            ):
                add("invalid-return", problem, "states", s, "returns")
            if found is not None and s != flow.open and not found.set_by:
                add(
                    "unreachable-state",
                    f"No slot sets `{s}`, so `{name}`'s records never reach it.",
                    *at,
                    hint=f"Name who sets it under `states: {s}: by`.",
                )
            if found is not None and found.on_edit is not None and found.on_edit not in flow.states:
                add(
                    "unknown-state",
                    f"`{s}` returns to `{found.on_edit}` on an edit, which isn't in `{name}`.",
                    *at,
                )
    for name in procedure.flows:
        if (problem := _regulated_problem(procedure, name)) is not None:
            add("regulated-release", problem, "flows", name, "route")
    out.extend(
        ProcedureProblem(
            "unused-state",
            f"No flow goes through `{s}`.",
            ("states", s),
            "Remove it, or add it to a flow's `route` or `moves`.",
            warning=True,
        )
        for s in procedure.states
        if s not in in_a_flow
    )
    return out


def _check_parallel(
    procedure: ReviewProcedure,
    name: str,
    st: ReviewState,
    add: Callable[..., None],
) -> None:
    """A parallel stage's own rules (ADR 0370): its signatures replace ``signature``, each
    is given by one of the state's slots, and they review someone else's work."""
    if not st.signatures:
        return
    at = ("states", name)
    if st.signature is not None:
        add(
            "signature-and-signatures",
            f"`{name}` declares both `signature` and `signatures`. A stage signed by one "
            "person has `signature`; one signed by several people in parallel has `signatures`.",
            *at,
        )
    for index, sig in enumerate(st.signatures):
        where = (*at, "signatures", index)
        if sig.by not in procedure.slots:
            add(
                "unknown-slot",
                f"`{sig.by}` isn't one of this procedure's slots.",
                *where,
                "by",
            )
        elif sig.by not in st.set_by:
            add(
                "parallel-slot-not-set-by",
                f"`{sig.by}` signs `{name}`, so it's one of the slots that set it.",
                *where,
                "by",
                hint=f"Add `{sig.by}` to `{name}`'s `set_by`.",
            )
        if sig.meaning == "authorship":
            add(
                "parallel-authorship",
                f"`{name}` is signed by several people in parallel, and an authorship "
                "signature (“I made this record”) is its maker's alone. Give the "
                "submission a step of its own.",
                *where,
                "meaning",
            )
    if st.maker is not None:
        add(
            "parallel-maker",
            f"`{name}` is signed by several people in parallel, so they review someone "
            "else's work: say whom they must not be with `independent_of`, not `maker`.",
            *at,
            "maker",
        )


def regulated(procedure: ReviewProcedure, flow: str) -> bool:
    """Whether ``flow`` is regulated: Regulated QC, or a signed flow of a procedure
    designated for GxP. Its signatures need a second factor, and it ends in an independent
    approval (ADRs 0301, 0370)."""
    if flow == "regulated_qc":
        return True
    found = procedure.flows.get(flow)
    return (
        found is not None
        and procedure.annotations.get("signing_assurance") == "second_factor"
        and any(procedure.states[s].signed for s in found.states if s in procedure.states)
    )


def _regulated_problem(procedure: ReviewProcedure, flow_name: str) -> str | None:
    """Why a regulated flow doesn't end in the independent approval it needs: an
    approval signature whose signer is someone other than the record's creator, its
    editors and everyone who signed it earlier on the route."""
    if not regulated(procedure, flow_name):
        return None
    flow = procedure.flows[flow_name]
    if len(flow.route) < 2 or any(s not in procedure.states for s in flow.route):
        return None
    final = procedure.states[flow.route[-1]]
    message = (
        f"`{flow_name}` is regulated, so it ends in an approval whose signer is someone "
        "other than whoever created or edited the record and everyone who signed it earlier."
    )
    if "approval" not in final.meanings:
        return message
    kinds = {ex.kind for ex in final.independent_of if ex.when is None}
    excluded = {
        s
        for ex in final.independent_of
        if ex.kind == "signers" and ex.when is None
        for s in ex.states
    }
    earlier = {s for s in flow.route[:-1] if procedure.states[s].signed}
    if not {"creator", "editors"} <= kinds or not earlier <= excluded:
        return message
    return None


def _return_problem(
    procedure: ReviewProcedure, flow: ReviewFlow, source: str, returns: ReviewReturn
) -> str | None:
    earlier = flow.route[: flow.route.index(source)] if source in flow.route else ()
    if returns.to not in earlier:
        return f"A return must go to an earlier state on the `{flow.name}` route."
    at = len(earlier)
    if at + 1 == len(flow.route):
        return f"`{source}` is final in `{flow.name}`, so no decision is waiting."
    step = procedure.states.get(flow.route[at + 1])
    if step is None or not step.signed or returns.by not in step.set_by:
        return (
            f"`{returns.by}` must sign the next state in `{flow.name}` to return it for correction."
        )
    authorships = {
        name
        for name in flow.route[: at + 1]
        if (state := procedure.states.get(name)) is not None and "authorship" in state.meanings
    }
    excluded = {name for ex in step.independent_of if ex.kind == "signers" for name in ex.states}
    if not authorships <= excluded:
        return f"`{step.name}` must exclude the authors who signed the submission in `{flow.name}`."
    return None


# --- What a type needs ----------------------------------------------------------------------


def misfits(
    review: ReviewSpec,
    type_label: str,
    procedure: ReviewProcedure,
    flows: Iterable[str],
    *,
    fields: Mapping[str, Field] | None = None,
) -> list[str]:
    """Why ``procedure``'s ``flows`` can't review the type, one sentence each; empty if
    they fit what it needs (ADR 0301)."""
    out: list[str] = []
    needs = review.needs
    name = procedure.qualified_name

    def no(message: str) -> None:
        out.append(f"{name} can't review {type_label}: {message}")

    for s in needs.states:
        if s not in procedure.states:
            no(f"it has no `{s}` state, which {type_label} names.")
    for slot in needs.slots:
        if slot not in procedure.slots:
            no(f"it has no `{slot}` slot, which {type_label} names.")
    for guard in review.guards.values():
        for s in guard.on:
            if s not in GUARD_GROUPS and s not in procedure.states:
                no(f"it has no `{s}` state, which {type_label}'s `{guard.guard.name}` is on.")
    for flow_name in flows:
        flow = procedure.flows.get(flow_name)
        if flow is None:
            no(f"it has no `{flow_name}` flow.")
            continue
        route = _route(flow, review)
        if review.opens:
            continue
        for extra in flow.guards:
            if extra.guard.name in review.guards:
                no(f"its flow `{flow_name}` already declares the guard `{extra.guard.name}`.")
            if fields is not None and (problem := _guard_misfit(extra.guard, type_label, fields)):
                no(f"its flow `{flow_name}` has a guard that {problem}")
        if route[0] != needs.open:
            no(
                f"its flow `{flow_name}` starts in `{route[0]}`, and {type_label}'s actions "
                f"write in `{needs.open}`."
            )
        if needs.final and route[-1] not in needs.final:
            taken = _or([f"`{s}`" for s in needs.final])
            no(
                f"its flow `{flow_name}` ends in `{route[-1]}`, and {type_label}'s readers take "
                f"only {taken} as complete."
            )
        states = [procedure.states[s] for s in _flow_states(flow, review) if s in procedure.states]
        if needs.locks == "signed":
            for st in states:
                if st.signed and not st.locks:
                    no(
                        f"`{st.name}` in its flow `{flow_name}` is signed and doesn't lock, and "
                        f"{type_label}'s signed records must not change."
                    )
        if needs.locks == "final":
            final = procedure.states.get(route[-1])
            if final is None or not final.locks or len(route) == 1:
                no(
                    f"its flow `{flow_name}` doesn't end in a state that locks, and "
                    f"{type_label}'s completed records must not change."
                )
        if review.derived or needs.signed_final:
            final = procedure.states.get(route[-1])
            if len(route) == 1 or final is None or not final.signed:
                ending = f"its flow `{flow_name}` doesn't end in a signed state"
                if review.derived:
                    no(f"{ending}, and {type_label} re-issues a signed record.")
                else:
                    no(f"{ending}.")
    return out


def _guard_misfit(guard: Guard, label: str, fields: Mapping[str, Field]) -> str | None:
    from iki_spec import rules, wasm

    named = {n: fields[n] for n in guard.reads if n in fields and not fields[n].removed}
    if missing := sorted(set(guard.reads) - named.keys()):
        return f"needs the record fields {', '.join(f'`{name}`' for name in missing)}."
    variables = rules.rule_variables(rules.record_schema(label, named, None))
    try:
        checks = rules.type_check(
            variables, [(guard.check, rules.CONDITION), (guard.message, rules.MESSAGE)]
        )
    except wasm.UnavailableError:
        return "can't be checked without iki-wasm."
    for checked in checks:
        if checked.error:
            return f"can't read `{guard.name}`: {checked.error}"
    return None


def route(flow: ReviewFlow, review: ReviewSpec | None) -> tuple[str, ...]:
    """The states a type's records pass through in ``flow``, in order: for a derived
    record, the flow's first and final states (ADR 0301)."""
    return _route(flow, review)


def _route(flow: ReviewFlow, review: ReviewSpec | None) -> tuple[str, ...]:
    if review is not None and review.derived and len(flow.route) > 1:
        return (flow.route[0], flow.route[-1])
    return flow.route


def _flow_states(flow: ReviewFlow, review: ReviewSpec | None) -> tuple[str, ...]:
    if review is not None and review.derived:
        return _route(flow, review)
    return flow.states


def _sources(
    procedure: ReviewProcedure, flow: ReviewFlow, review: ReviewSpec | None, state: str
) -> tuple[str, ...]:
    if review is not None and review.derived:
        route = _route(flow, review)
        return (route[0],) if len(route) > 1 and state == route[-1] else ()
    returns = (
        name
        for name in flow.route
        if (declared := procedure.states[name].returns) is not None and declared.to == state
    )
    return tuple(dict.fromkeys((*flow.sources(state), *returns)))


# --- Compiling a flow ------------------------------------------------------------------------


#: Whether a person path names one person (False) or a list of them (True); None if it
#: doesn't name people.
PeopleKind = Callable[[str], bool | None]


def default_binding(procedure: ReviewProcedure, roles: Collection[str]) -> dict[str, str]:
    """Each slot's default lab role: the shared ``iki/lab_roles`` role of its name, where
    one is declared (ADR 0304)."""
    return {
        slot: f"{SHARED_ROLES}.{slot}"
        for slot in procedure.slots
        if f"{SHARED_ROLES}.{slot}" in roles
    }


def _signature(signature: Signature, review: ReviewSpec | None, state: str) -> Signature:
    """A state's signature, attesting to what the type says its signers do, if it says."""
    own = review.statements.get(state) if review is not None else None
    return replace(signature, statement=own) if own else signature


def _signatures(
    st: ReviewState, review: ReviewSpec | None, name: str, binding: Mapping[str, str]
) -> tuple[Signature, ...]:
    """The signatures setting a state takes: its one, or a parallel stage's, each given by
    whoever plays its slot (a role no one holds where none does)."""
    if st.signature is not None:
        return (_signature(st.signature, review, name),)
    own = review.statements.get(name) if review is not None else None
    return tuple(
        Signature(
            meaning=sig.meaning,
            role=binding.get(sig.by) or f"{UNBOUND}{sig.by}",
            label=sig.label,
            statement=own or sig.statement,
        )
        for sig in st.signatures
    )


def distinct_guard(label: str) -> Guard:
    """The ``distinct`` guard: each of a parallel stage's signatures is given by a different
    person (ADR 0370)."""
    return Guard(
        name="distinct",
        check="signatures.all(s, s.by != actor.person)",
        message=f"Each of {label}'s signatures is given by a different person.",
    )


def compile_flow(
    procedure: ReviewProcedure,
    flow_name: str,
    *,
    field: str,
    binding: Mapping[str, str],
    review: ReviewSpec | None = None,
    people: PeopleKind | None = None,
) -> dict[str, State]:
    """The states a record pinned to ``flow_name`` moves through, in the procedure's order,
    as the state field ``field`` of its type: who sets each (``binding`` from slot to lab
    role), its lock, reason and signature, and its guards: the route, ``maker`` and
    ``independent_of`` compiled, then the type's and the flow's own (ADR 0301)."""
    flow = procedure.flows[flow_name]
    names = _flow_states(flow, review)
    labels = {s: procedure.states[s].label for s in names}
    final = _route(flow, review)[-1]
    out: dict[str, State] = {}
    for name in procedure.states:
        if name not in names:
            continue
        st = procedure.states[name]
        signed = st.signed
        if review is not None and review.derived:
            independence: tuple[Exclusion, ...] = ()
            maker = None
        else:
            independence = st.independent_of
            if independence and review is not None:
                independence = (*independence, *review.independent_of)
            maker = st.maker
        guards: dict[str, Guard] = {}
        sources = _sources(procedure, flow, review, name)
        # A flow's first state is set again only by its moves, such as a return for
        # correction; where it has none, records only start in it.
        reentered = name != flow.open or bool(sources)
        if reentered:
            guards["route"] = _route_guard(name, sources, labels)
        if maker is not None:
            guards["maker"] = maker_guard(field, maker, flow.open, labels)
        if independence:
            compiled = exclusion_guard(
                field,
                independence,
                open=flow.open,
                labels=labels,
                people=people,
                parallel={s for s in names if len(procedure.states[s].signatures) > 1},
            )
            if review is not None and review.independent_of:
                compiled = replace(compiled, reads=review.reads)
            guards["independent"] = compiled
        if len(st.signatures) > 1:
            guards["distinct"] = distinct_guard(st.label)
        if review is not None:
            for gname, extra in review.guards.items():
                on = set(extra.on)
                if (
                    name in on
                    or ("signed" in on and signed)
                    or ("final" in on and name == final and name != flow.open)
                ):
                    guards[gname] = extra.guard
        guards.update({extra.guard.name: extra.guard for extra in flow.guards if name in extra.on})
        out[name] = State(
            name=name,
            label=st.label,
            description=st.description,
            set_by=tuple(binding[s] for s in st.set_by if s in binding) if reentered else (),
            locks=st.locks,
            reason=st.reason if reentered else None,
            on_edit=st.on_edit if st.on_edit in names else None,
            signatures=_signatures(st, review, name, binding),
            guards=guards,
            maker=maker,
            independent_of=independence,
            returns=CorrectionReturn(
                st.returns.to, binding.get(st.returns.by), flow.route[flow.route.index(name) + 1]
            )
            if st.returns is not None and (review is None or not review.derived)
            else None,
        )
    return out


def review_field(
    review: ReviewSpec,
    procedure: ReviewProcedure,
    flow_name: str,
    *,
    binding: Mapping[str, str],
    people: PeopleKind | None = None,
) -> Field:
    """A reviewed type's review field as a record pinned to ``flow_name`` has it."""
    flow = procedure.flows[flow_name]
    return Field(
        name=review.field,
        type="state",
        label=review.label,
        states=compile_flow(
            procedure,
            flow_name,
            field=review.field,
            binding=binding,
            review=review,
            people=people,
        ),
        initial=flow.open,
        procedure=True,
    )


def _route_guard(name: str, sources: Sequence[str], labels: Mapping[str, str]) -> Guard:
    if not sources:
        check = "false"
        message = f"A record doesn't return to {labels[name]} in this flow."
    elif len(sources) == 1:
        check = f"state.from == {json.dumps(sources[0])}"
        message = f"A record moves to {labels[name]} only from {labels[sources[0]]}."
    else:
        check = f"state.from in {json.dumps(list(sources))}"
        message = f"A record moves to {labels[name]} only from {_or([labels[s] for s in sources])}."
    return Guard(name="route", check=check, message=message)


def maker_guard(field: str, maker: Maker, window: str, labels: Mapping[str, str]) -> Guard:
    """The ``maker`` guard: the signer made the work (ADR 0301)."""
    if maker.person is not None:
        check = f"record.{maker.person} == actor.person"
    else:
        check = (
            f"history.{field}[0].by == actor.person || "
            f"edits.{field}.{window}.exists(e, e.by == actor.person)"
        )
    return Guard(name="maker", check=check, message=maker_words(maker, window, labels))


def maker_words(maker: Maker, window: str, labels: Mapping[str, str]) -> str:
    if maker.person is not None:
        return f"Only the person its {maker.person.replace('_', ' ')} names can sign it."
    return (
        "Only whoever created this record, or edited it since it was "
        f"{labels.get(window, window)}, can sign it."
    )


def exclusion_guard(
    field: str,
    exclusions: Sequence[Exclusion],
    *,
    open: str | None,
    labels: Mapping[str, str],
    people: PeopleKind | None = None,
    parallel: Collection[str] = (),
) -> Guard:
    """The ``independent`` guard: the signer is none of ``exclusions`` (ADR 0301). On a
    procedure's flow, editors are those since the record last entered ``open``;
    ``parallel``: the states several people sign, each of whom ``signers`` excludes."""
    parts = [_exclusion_check(field, ex, open, labels, people, parallel) for ex in exclusions]
    return Guard(
        name="independent",
        check=" && ".join(p for p in parts if p),
        message=exclusion_words(exclusions, open=open, labels=labels),
    )


def _exclusion_check(
    field: str,
    ex: Exclusion,
    open: str | None,
    labels: Mapping[str, str],
    people: PeopleKind | None,
    parallel: Collection[str] = (),
) -> str:
    if ex.kind == "creator":
        check = f"history.{field}[0].by != actor.person"
    elif ex.kind == "editors":
        window = ex.window or ((open,) if open else ())
        edits = " + ".join(f"edits.{field}.{s}" for s in window) or "[]"
        if len(window) > 1:
            edits = f"({edits})"
        if ex.fields:
            names = json.dumps(list(ex.fields))
            check = f"{edits}.all(e, e.by != actor.person || !e.fields.exists(f, f in {names}))"
        else:
            check = f"{edits}.all(e, e.by != actor.person)"
    elif ex.kind == "signers":
        named = [s for s in ex.states if s in labels]
        if not named:
            return ""
        # A parallel stage was signed by several people: each of them is excluded, not
        # only the last, who set it.
        check = " && ".join(
            f"(last.{field}.{s} == null || (last.{field}.{s}.by != actor.person && "
            f"!(actor.person in last.{field}.{s}.signers)))"
            if s in parallel
            else f"(last.{field}.{s} == null || last.{field}.{s}.by != actor.person)"
            for s in named
        )
    elif ex.kind == "people":
        check = " && ".join(_person_check(p, people) for p in ex.people)
    else:  # pragma: no cover - the schema allows only EXCLUSIONS
        raise ValueError(f"unknown exclusion {ex.kind!r}; one of {EXCLUSIONS}")
    if ex.when is not None:
        return f"(!({ex.when}) || ({check}))"
    return check


def _person_check(path: str, people: PeopleKind | None) -> str:
    many = people(path) if people is not None else False
    head, _, tail = path.partition(".")
    nulls = [f"record.{head} == null"]
    if tail:
        nulls.append(f"record.{path} == null")
    test = f"!(actor.person in record.{path})" if many else f"record.{path} != actor.person"
    return "(" + " || ".join([*nulls, test]) + ")"


def exclusion_words(
    exclusions: Sequence[Exclusion], *, open: str | None, labels: Mapping[str, str]
) -> str:
    """Whom a signer must not be, as a sentence: what the flow diagram and the refusal say."""
    who: list[str] = []
    for ex in exclusions:
        if ex.kind == "creator":
            words = "whoever created the record"
        elif ex.kind == "editors":
            window = ex.window or ((open,) if open else ())
            since = _or([labels.get(s, s) for s in window])
            changed = (
                f" its {_and([f.replace('_', ' ') for f in ex.fields])}" if ex.fields else " it"
            )
            words = f"whoever changed{changed} since it was {since}" if since else "its editors"
        elif ex.kind == "signers":
            named = [labels[s] for s in ex.states if s in labels]
            if not named:
                continue
            words = f"whoever signed it {_and(named)}"
        else:
            words = _and(
                [f"the person its {p.replace('.', ' ').replace('_', ' ')} names" for p in ex.people]
            )
        if ex.when is not None:
            words += " (where it applies)"
        if words not in who:
            who.append(words)
    return f"It must be signed by someone other than {_and(who)}."


def _and(words: Sequence[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def _or(words: Sequence[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " or " + words[-1]


# --- Who setup asks for ----------------------------------------------------------------------


def seat(state: str, index: int) -> str:
    """Where one of a state's signatures sits in a flow: the state itself for its first,
    ``state.N`` for its Nth after that, as a parallel stage's (ADR 0370)."""
    return state if index == 0 else f"{state}.{index}"


def seats(procedure: ReviewProcedure, state: str) -> list[tuple[str, tuple[str, ...], str]]:
    """The places someone signs ``state``: each with its key (:func:`seat`), the slots
    whose holders may sign there and its label. One for a state set by one person, one
    per signature for a parallel stage."""
    st = procedure.states[state]
    if len(st.signatures) < 2:
        return [(state, st.set_by, st.label)]
    return [
        (seat(state, i), (sig.by,), f"{st.label}: {sig.label}")
        for i, sig in enumerate(st.signatures)
    ]


@dataclass(frozen=True)
class Staffing:
    """Who a flow needs (ADR 0303): for each place a record must be signed or set to
    complete it, the slots one of whose holders does it; and the pairs of those places
    whose people must be different, read from ``independent_of`` and from a parallel
    stage's signatures, which are each given by someone else (ADR 0370)."""

    #: Each place after the first state on the route (:func:`seats`), with the slots
    #: that may fill it.
    steps: dict[str, tuple[str, ...]]
    #: Pairs of places whose people must differ.
    apart: frozenset[frozenset[str]]
    #: Each place's state, where it differs from its key: a parallel stage's.
    states: dict[str, str] = dataclass_field(default_factory=dict)
    #: Each place's label.
    labels: dict[str, str] = dataclass_field(default_factory=dict)
    #: Steps that must be performed by someone other than the record's creator.
    apart_from_creator: frozenset[str] = frozenset()
    #: Signatures given by the creator or an editor of the record.
    makers: frozenset[str] = frozenset()

    def state_of(self, step: str) -> str:
        return self.states.get(step, step)

    @property
    def slots(self) -> tuple[str, ...]:
        out: list[str] = []
        for group in self.steps.values():
            for slot in group:
                if slot not in out:
                    out.append(slot)
        return tuple(out)

    @property
    def distinct_slots(self) -> tuple[str, ...]:
        """The slots of the steps that must be different people, in order."""
        out: list[str] = []
        for pair in self.apart:
            for step in sorted(pair, key=list(self.steps).index):
                for slot in self.steps[step]:
                    if slot not in out:
                        out.append(slot)
        return tuple(sorted(out, key=list(self.slots).index))


def staffing(
    procedure: ReviewProcedure, flow_name: str, review: ReviewSpec | None = None
) -> Staffing:
    flow = procedure.flows[flow_name]
    route = _route(flow, review)
    steps: dict[str, tuple[str, ...]] = {}
    states: dict[str, str] = {}
    labels: dict[str, str] = {}
    of: dict[str, list[str]] = {}
    for s in route[1:]:
        for key, slots, label in seats(procedure, s):
            steps[key] = slots
            labels[key] = label
            of.setdefault(s, []).append(key)
            if key != s:
                states[key] = s
    apart: set[frozenset[str]] = set()
    for keys in of.values():
        apart.update(frozenset((a, b)) for a in keys for b in keys if a != b)
    apart_from_creator: set[str] = set()
    makers: set[str] = set()
    if review is None or not review.derived:
        makers = {key for s, keys in of.items() if procedure.states[s].maker for key in keys}
        for s, keys in of.items():
            exclusions = procedure.states[s].independent_of
            if exclusions and review is not None:
                exclusions = (*exclusions, *review.independent_of)
            unconditional = [ex for ex in exclusions if ex.when is None]
            kinds = {ex.kind for ex in unconditional}
            if "creator" in kinds:
                apart_from_creator.update(keys)
                # Only excluding both leaves no way for a reviewer to be a maker.
                if any(ex.kind == "editors" and not ex.fields for ex in unconditional):
                    apart.update(frozenset((a, b)) for a in keys for b in makers)
            for ex in unconditional:
                for t in ex.states:
                    if t in of and t != s:
                        apart.update(frozenset((a, b)) for a in keys for b in of[t])
    return Staffing(
        steps=steps,
        apart=frozenset(apart),
        states=states,
        labels=labels,
        apart_from_creator=frozenset(apart_from_creator),
        makers=frozenset(makers),
    )


def can_staff(
    plan: Staffing,
    people: Mapping[str, Collection[object]],
    *,
    authors: Collection[object] | None = None,
) -> bool:
    """Whether the people chosen for each slot can sign every step, with each pair of steps
    that must be apart signed by different people. When authors are supplied, a maker must
    be able to write the record and there must be a possible creator outside the steps that
    exclude them. Brute force: a flow has a handful of steps."""
    order = list(plan.steps)
    chosen: dict[str, object] = {}

    def candidates(step: str) -> list[object]:
        seen: list[object] = []
        for slot in plan.steps[step]:
            for person in people.get(slot, ()):
                if person not in seen:
                    seen.append(person)
        if authors is not None and step in plan.makers:
            return [person for person in seen if person in authors]
        return seen

    def place(index: int) -> bool:
        if index == len(order):
            if authors is None or not plan.apart_from_creator:
                return True
            independent = [chosen[step] for step in plan.apart_from_creator]
            return any(person not in independent for person in authors)
        step = order[index]
        for person in candidates(step):
            if any(
                chosen.get(other) == person
                for other in order[:index]
                if frozenset((step, other)) in plan.apart
            ):
                continue
            chosen[step] = person
            if place(index + 1):
                return True
            del chosen[step]
        return False

    return place(0)
