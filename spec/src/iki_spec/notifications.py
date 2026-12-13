"""Notifications a type declares (ADR 0129): the rules beyond their schema.

A type's ``notifications`` say, each by name, when its records tell someone and whom:

- **on**: what sends it, selected as a trigger's events are (:mod:`iki_spec.selectors`,
  ADR 0312): a record made (``created``), or changed (``changed``), narrowed to a ``field``
  (one of the record's own, or ``ref.field``, a field of the record one of its references
  names, a booking's instrument's ``service``), ``to`` some of its values or ``from`` them,
  and to records ``where`` finds. A request (ADR 0132) can also tell its service it's
  arrived (``received``), by the lab roles held there, and the project asking that one of
  its results was released (``released``) (ADR 0142);
- **notify**: the people its fields name, holders of lab roles in its project, whoever made
  it, whoever watches it, and whoever made the change, who isn't told otherwise;
- **message**: its ``title`` and ``body`` in Iki, written as a display title is, over the
  record's fields. Emails never carry them, only what it is and a link (ADR 0129).

Each field, state, value and lab role named must be one the type has, with a hint when
it's close to one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from iki_spec import schemas, selectors
from iki_spec.model import EntityType, Extension, Field, TypeNotification, names_people
from iki_spec.problems import Path, Severity

if TYPE_CHECKING:
    from iki_spec.checker_context import CheckerContext
    from iki_spec.yamlsource import Document

__all__ = ["MESSAGE_TYPES", "check", "check_extension"]

#: The kinds of field a message can show: a display title's, and a state's label, a
#: person's name, and the HRID of the record a reference names.
MESSAGE_TYPES = frozenset(
    {
        "string",
        "text",
        "int",
        "float",
        "enum",
        "date",
        "datetime",
        "quantity",
        "bool",
        "state",
        "person",
        "ref",
    }
)


def check(s: CheckerContext, entity_type: EntityType, source: Document) -> None:
    """Checks a type's notifications against its fields, its references' types, and the
    lab roles the plugin can name."""
    if not entity_type.notifications:
        return
    fields = s.all_fields(entity_type)
    inherited = {
        name: ancestor for ancestor in s.ancestors(entity_type) for name in ancestor.notifications
    }
    for name, notification in entity_type.notifications.items():
        at: Path = ("notifications", name)
        if name in inherited:
            s.add(
                "notification-shadows-parent",
                f"`{inherited[name].qualified_name}`, which this type extends, has a "
                f"notification `{name}` already, which its records send too.",
                source,
                at,
                key=True,
                hint="Name it differently.",
            )
        _Notification(s, entity_type, notification, source, at, fields).run()


def check_extension(
    s: CheckerContext, target: EntityType, extension: Extension, source: Document
) -> None:
    if not extension.notifications:
        return
    if target.is_lab_list:
        s.add(
            "list-extension-notifications",
            "A lab list has entries shared by projects, with no records that send notifications.",
            source,
            ("notifications",),
        )
        return
    fields = selectors.fields_in_scope(s, target)
    for name, notification in extension.notifications.items():
        _Notification(s, target, notification, source, ("notifications", name), fields).run()


class _Notification:
    def __init__(
        self,
        s: CheckerContext,
        entity_type: EntityType,
        n: TypeNotification,
        source: Document,
        at: Path,
        fields: Mapping[str, tuple[Field, EntityType]],
    ) -> None:
        self.s = s
        self.entity_type = entity_type
        self.n = n
        self.source = source
        self.at = at
        self.every = {name: f for name, (f, _) in fields.items() if not f.removed}
        self.owners = {name: owner for name, (_, owner) in fields.items()}

    def add(
        self,
        code: str,
        message: str,
        path: Path,
        *,
        hint: str | None = None,
        severity: Severity = Severity.ERROR,
    ) -> None:
        self.s.add(code, message, self.source, (*self.at, *path), hint=hint, severity=severity)

    def run(self) -> None:
        changed = selectors.check(
            self.s, self.entity_type, self.n.when, self.source, self.at, noun="notification"
        )
        self.notify()
        if "received" in self.n.when.on:
            self.received()
        for part in ("title", "body"):
            template = getattr(self.n, part)
            if template is not None:
                self.message(part, template)
        if changed is not None:
            self.repeats_ready(changed)

    def own_field(self, name: str, path: Path) -> Field | None:
        """A field of the record's own, which can name people to tell."""
        f = self.every.get(name)
        if f is None:
            self.add(
                "unknown-field",
                f"`{name}` isn't a field of `{self.entity_type.name}`.",
                path,
                hint=schemas._did_you_mean(name, sorted(self.every)),
            )
            return None
        if f.registry is not None or name in self.owners[name].identity:
            self.add(
                "notification-recipients",
                f"`{name}` is its registry entry's, every project's: a notification tells "
                "whom a project's record names.",
                path,
            )
            return None
        return f

    def received(self) -> None:
        """A request's arrival tells its service (ADR 0132, 0142), by the lab roles its
        people hold there, and nobody of the project asking."""
        n = self.n
        others = [
            k
            for k, given in (
                ("fields", n.notify_fields),
                ("creator", n.notify_creator),
                ("watchers", n.notify_watchers),
                ("actor", n.notify_actor),
            )
            if given
        ]
        if others or not n.notify_roles:
            self.add(
                "notification-recipients",
                "A request arriving tells its service, by the lab roles its people hold "
                "there: name them in `roles`"
                + (f", not {', '.join(f'`{k}`' for k in others)}." if others else "."),
                ("notify",),
                hint="The project asking knows it sent it: its people hear of it when its "
                "results are released (`on: released`).",
            )

    # Tell -----------------------------------------------------------------------------------

    def notify(self) -> None:
        n = self.n
        path: Path = ("notify",)
        if not (
            n.notify_fields
            or n.notify_roles
            or n.notify_creator
            or n.notify_watchers
            or n.notify_actor
        ):
            self.add(
                "notification-recipients",
                "It tells nobody: name `fields`, `roles`, `creator`, `watchers` or `actor`.",
                path,
            )
        for index, name in enumerate(n.notify_fields):
            at: Path = (*path, "fields", index)
            f = self.own_field(name, at)
            if f is not None and not names_people(f):
                people = sorted(k for k, g in self.every.items() if names_people(g))
                self.add(
                    "notification-recipients",
                    f"`{name}` is a {f.type} field: it names nobody to tell.",
                    at,
                    hint=schemas._did_you_mean(name, people)
                    or (
                        "Name a field of `type: person`, or a list of them."
                        if not people
                        else f"Fields naming people: {', '.join(f'`{p}`' for p in people)}."
                    ),
                )
        for index, role in enumerate(n.notify_roles):
            self.s.lab_role(role, self.source, (*self.at, *path, "roles", index))

    def repeats_ready(self, changed: Field) -> None:
        """A field the record assigns, told as its state field enters the states it counts
        in, is told "it's ready for you" already (ADR 0122)."""
        n, w = self.n, self.n.when
        if w.referenced or changed.type != "state" or not w.to_values:
            return
        for name in n.notify_fields:
            f = self.every.get(name)
            if (
                f is not None
                and f.assignment
                and f.assignment_field == w.fields[0]
                and set(w.to_values) <= set(f.assignment_states)
            ):
                self.add(
                    "notification-repeats-ready",
                    f"`{name}` is assigned the record in those states, so whoever it names is "
                    "told it's ready for them already.",
                    ("notify", "fields", n.notify_fields.index(name)),
                    severity=Severity.WARNING,
                    hint="Leave it out, or tell them something else.",
                )

    # Message --------------------------------------------------------------------------------

    def message(self, part: str, template: str) -> None:
        from iki_spec.validate import _title_problems

        path: Path = ("message", part)
        for problem, hint in _title_problems(
            template,
            self.every,
            noun=f"The message's {part}",
            kinds=MESSAGE_TYPES,
            constant=True,
            explicit=(*self.at, *path) in self.source.source_aliases,
        ):
            self.add("notification-message", problem, path, hint=hint)
