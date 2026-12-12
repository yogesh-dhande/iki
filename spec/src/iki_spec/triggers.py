"""Triggers: reading their manifests, and the rules beyond them (ADR 0080).

A plugin's triggers live under `triggers/`. The schema checks each document's shape, which
follows its ``on:`` (ADR 0311): a record's events (``created``, ``registered``, ``changed``,
or a list of them), a request's arrival (``received``), or a schedule. The rules here check
it against the plugin's types and actions: its events as a notification's are
(:mod:`iki_spec.selectors`, ADR 0312), that the action it runs takes an entity of that type
and needs nothing else, and that its params fit. The action is the plugin's own, or, named
`namespace/plugin.action`, a declared dependency's (ADR 0298), checked the same way. A
scheduled trigger's schedule must read, come round, and run at most every five minutes, and
its action must need no inputs.

A trigger may give other inputs the entities related to the one that fired it (ADR 0123):
``related: {aliquots: {direction: downstream}}`` gives ``aliquots`` every Aliquot in the
project derived from it. Each such input takes many, and isn't the one the entity goes to.
An input ``from_project`` (ADR 0232) is filled by the run itself, so a trigger never gives
it the entity, nor needs to give it anything.

``received`` fires in a service's project as a request of its type is sent there (ADR
0232): its type must be a request type.

A trigger is automation, which a project's Admin turns on (ADR 0080). A calculation, an
action that ``keeps`` a record, runs by itself whenever what it reads changes (ADR 0310), so
no trigger runs one.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from iki_spec import cron, effective, schemas, selectors
from iki_spec.model import Action, EventSelector, Related, Trigger, qualify
from iki_spec.problems import Path
from iki_spec.values import literal, value_problems

if TYPE_CHECKING:
    from iki_spec.checker_context import CheckerContext
    from iki_spec.yamlsource import Document

__all__ = ["check", "read_trigger"]

#: From when a schedule is checked to come round.
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


def read_trigger(plugin: str, body: dict[str, Any], document: Document) -> Trigger:
    name = body["name"]
    return Trigger(
        plugin=plugin,
        name=name,
        annotations=dict(body.get("annotations") or {}),
        label=body.get("label") or name.replace("_", " ").capitalize(),
        description=body.get("description"),
        when=EventSelector.read(body),
        type=qualify(body["type"], plugin) if body.get("type") else "",
        schedule=body.get("schedule") or "",
        timezone=body.get("timezone") or "",
        format=qualify(body["format"], plugin) if body.get("format") else "",
        file_param=body.get("file_param") or "",
        # Qualified: a bare name is the plugin's own, `namespace/plugin.action` a
        # dependency's (ADR 0298).
        action=qualify(body["action"], plugin),
        # Filled in by `check` when it's left out and one input takes the type.
        input=body.get("input") or "",
        params=dict(body.get("params") or {}),
        file=document.file,
        related={
            name: Related(
                direction=r["direction"],
                depth=int(r.get("depth", 10)),
                edges=tuple(r.get("edges") or ()),
            )
            for name, r in (body.get("related") or {}).items()
        },
    )


def taking(trigger: Trigger, action: Action, is_a: Any) -> list[str]:  # noqa: ANN401 - a predicate
    """The action's inputs that can take an entity of the trigger's type, besides those it
    gives related entities."""
    return [
        n
        for n, put in action.inputs.items()
        if n not in trigger.related and not put.from_project and is_a(trigger.type, put.type)
    ]


def check(semantics: CheckerContext) -> dict[str, Trigger]:
    """Check the plugin's triggers against its types and actions. Returns them with the
    input each gives its entity to filled in, where it was left out and one input fits."""
    return _Rules(semantics).run()


class _Rules:
    def __init__(self, semantics: CheckerContext) -> None:
        self.s = semantics
        self.add = semantics.add
        self.plugin = semantics.plugin
        self.loaded = semantics.loaded

    def run(self) -> dict[str, Trigger]:
        out: dict[str, Trigger] = {}
        for name, trigger in self.plugin.triggers.items():
            out[name] = self.trigger(trigger, self.loaded.trigger_sources[name])
        return out

    def is_a(self, child: str, parent: str) -> bool:
        return child == parent or effective.is_a(self.s.types, child, parent)

    def trigger(self, trigger: Trigger, source: Document) -> Trigger:
        scheduled = trigger.scheduled
        if scheduled:
            self.scheduled(trigger, source)
        elif trigger.file_added:
            pass
        elif not trigger.type:
            on = ", ".join(trigger.when.on)
            self.add(
                "trigger-type-missing",
                f"A trigger `on: {on}` says which entities it fires for, with `type`.",
                source,
                (),
                hint="Add `type:`, such as `type: Protein`.",
            )
        else:
            target = self.s.reference(trigger.type, source, ("type",))
            if target is not None:
                selectors.check(self.s, target, trigger.when, source, (), noun="trigger")
        action = self.s.action(trigger.action, "trigger-unknown-action", source, ("action",))
        if action is None:
            return trigger
        if trigger.file_added:
            self.added_file(trigger, action, source)
        if scheduled or trigger.file_added:
            what = "a scheduled trigger" if scheduled else "a file trigger"
            for name, put in action.inputs.items():
                if not put.optional and not put.from_project:
                    self.add(
                        "trigger-input-missing",
                        f"`{self.s.shown(trigger.action)}` needs `{name}`, and {what} "
                        "gives it no "
                        "entities.",
                        source,
                        ("action",),
                        hint="Run an action that needs no inputs, such as an import.",
                    )
            given = ""
        else:
            given = self.given(trigger, action, source)
        self.related(trigger, action, given, source)
        if action.keeps is not None:
            self.add(
                "trigger-runs-calculation",
                f"`{self.s.shown(trigger.action)}` is a calculation: it keeps "
                f"`{action.keeps.input}` current by itself, as its records are made and as "
                "what it reads changes (ADR 0310), so no trigger runs it.",
                source,
                ("action",),
                hint="Delete the trigger.",
            )
        if given:
            for name, put in action.inputs.items():
                if (
                    name != given
                    and name not in trigger.related
                    and not put.optional
                    and not put.from_project
                ):
                    self.add(
                        "trigger-input-missing",
                        f"`{self.s.shown(trigger.action)}` also needs `{name}`, and a trigger "
                        "gives it only the "
                        "entity that changed.",
                        source,
                        ("action",),
                        hint="Run an action that needs only that entity, or make the rest "
                        "optional.",
                    )
        for name, value in trigger.params.items():
            self.param(action, name, value, source, ("params", name))
        for name, param in action.params.items():
            if name != trigger.file_param and name not in trigger.params and param.required:
                self.add(
                    "trigger-param-missing",
                    f"`{self.s.shown(trigger.action)}` needs the param `{name}`, "
                    "and this trigger doesn't give it.",
                    source,
                    ("params",) if trigger.params else (),
                    hint=f"Add `{name}:` under `params`, with a value.",
                )
        if given and given != trigger.input:
            return Trigger(**{**trigger.__dict__, "input": given})
        return trigger

    def added_file(self, trigger: Trigger, action: Action, source: Document) -> None:
        name = trigger.file_param
        field = action.params.get(name)
        if field is not None and field.type == "list":
            field = field.items
        if field is None or field.type != "file" or name in trigger.params:
            self.add(
                "trigger-file-param",
                "Give the new file to an action file parameter left out of params.",
                source,
                ("file_param",),
            )
            return
        catalog = self.s.formats
        if catalog is None:
            return
        fmt = catalog.formats.get(trigger.format)
        owners = {*self.plugin.dependencies, "iki/core", self.plugin.name}
        if fmt is None or fmt.id.partition(".")[0] not in owners:
            self.add(
                "trigger-unknown-format",
                "Choose a format declared by this plugin or a dependency.",
                source,
                ("format",),
            )
        elif field.media_types:
            accepted = set(catalog.expand(field.media_types))
            if any(
                media not in accepted and f"{media.split('/')[0]}/*" not in accepted
                for media in fmt.media_types
            ):
                self.add(
                    "trigger-file-format",
                    "The action parameter must accept the trigger's file format.",
                    source,
                    ("file_param",),
                )

    def related(self, trigger: Trigger, action: Action, given: str, source: Document) -> None:
        """That each input given related entities is one, other than the entity's, that
        takes many."""
        for name in trigger.related:
            path = ("related", name)
            put = action.inputs.get(name)
            if put is None:
                self.add(
                    "trigger-unknown-input",
                    f"`{self.s.shown(trigger.action)}` has no input `{name}`.",
                    source,
                    path,
                    key=True,
                    hint=schemas._did_you_mean(name, list(action.inputs)),
                )
            elif put.from_project:
                self.add(
                    "trigger-input-from-project",
                    f"`{name}` is given every record of its type the project owns, so it "
                    "can't take related ones.",
                    source,
                    path,
                    key=True,
                    hint="Give related entities to another input.",
                )
            elif name == given:
                self.add(
                    "trigger-related-is-input",
                    f"`{name}` takes the entity that fired the trigger, so it can't take "
                    "related ones too.",
                    source,
                    path,
                    key=True,
                    hint="Give related entities to another input.",
                )
            elif put.cardinality != "many":
                self.add(
                    "trigger-related-one",
                    f"`{self.s.shown(trigger.action)}`'s `{name}` takes one entity, and related "
                    "ones can be any "
                    "number.",
                    source,
                    path,
                    key=True,
                    hint=f"Make `{name}` `cardinality: many`.",
                )

    def scheduled(self, trigger: Trigger, source: Document) -> None:
        if not trigger.schedule:
            self.add(
                "trigger-schedule-missing",
                "A trigger `on: schedule` says when it runs, with `schedule`.",
                source,
                (),
                hint="Add `schedule:` in cron's five fields, such as `0 6 * * 1-5`.",
            )
            return
        tz = None
        if trigger.timezone:
            try:
                tz = cron.zone(trigger.timezone)
            except cron.ScheduleError as error:
                self.add("trigger-timezone-unknown", str(error), source, ("timezone",))
                return
        try:
            schedule = cron.parse(trigger.schedule)
        except cron.ScheduleError as error:
            self.add("trigger-schedule-invalid", str(error), source, ("schedule",))
            return
        if schedule.next_after(_EPOCH, tz or cron.zone("UTC")) is None:
            self.add(
                "trigger-schedule-never",
                f"`{trigger.schedule}` names no day that comes round, so it never runs.",
                source,
                ("schedule",),
            )

    def given(self, trigger: Trigger, action: Action, source: Document) -> str:
        """The input the entity goes to, once checked; empty if none can take it."""
        if trigger.input:
            put = action.inputs.get(trigger.input)
            if put is None:
                self.add(
                    "trigger-unknown-input",
                    f"`{self.s.shown(trigger.action)}` has no input `{trigger.input}`.",
                    source,
                    ("input",),
                    hint=schemas._did_you_mean(trigger.input, list(action.inputs)),
                )
                return ""
            if put.from_project:
                self.add(
                    "trigger-input-from-project",
                    f"`{trigger.input}` is given every record of its type the project owns, so "
                    "it can't take the entity that fired the trigger.",
                    source,
                    ("input",),
                    hint="Give the entity to another input.",
                )
                return ""
            if not self.is_a(trigger.type, put.type):
                self.add(
                    "trigger-wrong-type",
                    f"The trigger fires for `{trigger.type}`, and "
                    f"`{self.s.shown(trigger.action)}`'s "
                    f"`{trigger.input}` takes `{put.type}`.",
                    source,
                    ("input",),
                )
                return ""
            return trigger.input
        fits = taking(trigger, action, self.is_a)
        if len(fits) == 1:
            return fits[0]
        if not fits:
            self.add(
                "trigger-wrong-type",
                f"None of `{self.s.shown(trigger.action)}`'s inputs takes `{trigger.type}`, which "
                "the trigger "
                "fires for.",
                source,
                ("action",),
            )
        else:
            self.add(
                "trigger-input-ambiguous",
                f"More than one of `{self.s.shown(trigger.action)}`'s inputs takes "
                f"`{trigger.type}`: " + ", ".join(f"`{n}`" for n in fits) + ".",
                source,
                ("action",),
                hint="Say which with `input:`.",
            )
        return ""

    def param(
        self,
        action: Action,
        name: str,
        value: Any,  # noqa: ANN401 - manifest data is JSON-shaped
        source: Document,
        path: Path,
    ) -> None:
        wanted = action.params.get(name)
        if wanted is None:
            self.add(
                "trigger-unknown-param",
                f"`{action.name}` has no param `{name}`.",
                source,
                path,
                key=True,
                hint=schemas._did_you_mean(name, list(action.params)),
            )
            return
        if isinstance(value, str) and value.startswith("$") and not value.startswith("$$"):
            self.add(
                "trigger-invalid-param",
                "In trigger `params`, write an initial dollar as `$$`.",
                source,
                path,
                hint="Use `literal_params` to write values without escaping dollars.",
            )
            return
        for message in value_problems(wanted, literal(value)):
            self.add("trigger-invalid-param", f"The value {message}", source, path)
