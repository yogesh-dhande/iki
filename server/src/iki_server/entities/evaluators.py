"""Which evaluator worked out a revision's computed values (ADR 0297, ADR 0419).

An evaluator is the iki-wasm module a server evaluates CEL with, by its SHA-256, and what
evaluating an expression means with it (:data:`iki_spec.rules.SEMANTICS`). The deploy
that migrates the database records its build's (:func:`record`, after ``migrate``), and
its ``deployment.migration_finished`` event names it (:func:`described`). Each revision
that sets a computed value names the evaluator of the server that wrote it
(:func:`for_change`): a web pod of the build before a rolling deploy names that build's,
which its own deploy recorded.

Only the semantics are in the digest of what a type's records were worked out and checked
by (:func:`iki_server.entities.computing.digest_of`): a module rebuilt for another reason,
a dependency's or another export's, answers every expression as before, so it works nothing
out again, and the revisions written with it name it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from django.apps import apps as global_apps
from django.db import connection

from iki_server.entities import computing
from iki_spec import rules as spec_rules
from iki_spec import wasm

__all__ = ["described", "for_change", "identity", "record", "recorded", "sets_computed"]


def identity() -> tuple[str, int] | None:
    """This server's evaluator: its module's SHA-256 and the semantics it evaluates with.
    None where the module isn't built, where nothing is evaluated."""
    if not wasm.WASM.is_file():
        return None
    return wasm.module_sha256(), spec_rules.SEMANTICS


def described() -> dict[str, Any] | None:
    """This server's evaluator, as a deploy's audit event names it."""
    found = identity()
    if found is None:
        return None
    return {"module_sha256": found[0], "semantics": found[1]}


def record(**kwargs: Any) -> None:  # noqa: ANN401 - Django's signal
    """After ``migrate`` (its ``post_migrate`` signal): records this build's evaluator,
    once. A flush, which empties every table, sends it too."""
    found = identity()
    if found is None:
        return
    # ``migrate`` passes the state it migrated to; ``flush`` sends no ``apps``, and its
    # tables are this build's.
    registry = kwargs.get("apps", global_apps)
    try:
        model = registry.get_model("iki_entities", "Evaluator")
    except LookupError:
        return  # migrated to before the table
    model._default_manager.using(kwargs.get("using", "default")).get_or_create(
        module_sha256=found[0], semantics=found[1]
    )


def recorded() -> int | None:
    """The ID of this server's evaluator, as its deploy recorded it."""
    from iki_server.entities.models import Evaluator

    found = identity()
    if found is None:
        return None
    return (
        Evaluator.objects.using(connection.alias)
        .filter(module_sha256=found[0], semantics=found[1])
        .values_list("pk", flat=True)
        .first()
    )


def sets_computed(type_name: str, changed: Iterable[str]) -> bool:
    """Whether a revision of ``type_name`` setting ``changed`` sets a computed value."""
    return not {f.name for f in computing.fields_of(type_name)}.isdisjoint(changed)


def for_change(type_name: str, changed: Iterable[str]) -> int | None:
    """What a revision of ``type_name`` setting ``changed`` names as its evaluator: this
    server's, if it sets a computed value."""
    return recorded() if sets_computed(type_name, changed) else None
