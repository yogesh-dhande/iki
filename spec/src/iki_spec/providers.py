"""The releases a plugin can use and the promises those releases make (ADR 0385)."""

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace

from iki_spec import releases
from iki_spec.contracts import field_contract
from iki_spec.model import Action, Component, Plugin


def range_issue(
    consumer: str, name: str, requirement: str, provider: Plugin | None
) -> tuple[str, str] | None:
    """Check a schema-validated range against the one selected provider."""
    if releases.lowest(requirement) is None:
        return (
            f"{consumer}'s range `{requirement}` for {name} allows no release.",
            "Choose bounds that include a tested release, such as `>=1.2,<2`.",
        )
    needs = f"{consumer} requires {name} {requirement}"
    if provider is None:
        return f"{needs}, but it is missing.", f"Include a compatible release of {name}."
    # Iki development builds count as their release. A provider prerelease never does.
    version = provider.version.partition("+")[0]
    if "-" in version:
        return (
            f"{needs}, but {provider.version} is a prerelease.",
            f"Pin a matching stable release of {name}.",
        )
    if not releases.fits(requirement, version):
        return (
            f"{needs}, but the selected version is {provider.version}.",
            f"Pin a matching stable release of {name} or test {consumer} with "
            f"{provider.version} before changing the range.",
        )
    return None


def problems(current: Mapping[str, Plugin], proposed: Mapping[str, Plugin]) -> Iterator[str]:
    """Check both directions of a promotion, including unchanged consumers."""
    consumers: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for consumer in proposed.values():
        for name, requirement in consumer.dependency_versions.items():
            issue = range_issue(consumer.name, name, requirement, proposed.get(name))
            if issue:
                yield " ".join(issue)
            else:
                consumers[name].append((consumer.name, requirement))
    for name in sorted(consumers.keys() & current.keys()):
        before, after = current[name], proposed[name]
        if before is after:
            continue
        # Rolling back undoes additions. Check the promise from older to newer
        # in either direction, with the target consumers' ranges checked above.
        if releases.release(after.version) < releases.release(before.version):
            before, after = after, before
        yield from upgrade_problems(before, after, consumers[name])


def upgrade_problems(
    before: Plugin, after: Plugin, consumers: Iterable[tuple[str, str]] = ()
) -> Iterator[str]:
    """A provider's own upgrade test checks its promises even without any consumers."""
    for key, original in before.procedures.items():
        procedure = after.procedures.get(key)
        if procedure is not None and replace(original, file=procedure.file) != procedure:
            yield (
                f"Published review procedure {key} changed. Restore it and add a new "
                "procedure version alongside it."
            )

    changes = list(_breaks(before, after))
    if not changes:
        return
    detail = f"{after.name} {before.version} to {after.version} breaks compatibility: " + ", ".join(
        changes
    )
    major, minor, _ = releases.release(before.version)
    boundary = (major + 1, 0, 0) if major else (0, minor + 1, 0)
    newer = releases.release(after.version)
    if newer < boundary:
        next_version = ".".join(map(str, boundary))
        yield (
            f"{detail}. Restore the earlier contract or release {next_version} or later "
            "and check dependent plugins' ranges."
        )
        return

    # A range must choose a side of the new release line. Check the whole
    # range, even if it excludes the particular patch the deployment ran.
    line = str(newer[0]) if newer[0] else f"0.{newer[1]}"
    for consumer, requirement in consumers:
        if (
            releases.lowest(f"{requirement},<{line}") is not None
            and releases.lowest(f"{requirement},>={line}") is not None
        ):
            yield (
                f"{detail}. {consumer}'s range `{requirement}` spans this breaking change. "
                f"Cap the range with `<{line}` to keep the earlier contract, or test "
                f"{consumer} with the new contract and require `>={line}`."
            )


def _breaks(before: Plugin, after: Plugin) -> Iterator[str]:
    for name, action in before.actions.items():
        current = after.actions.get(name)
        if current is None:
            yield f"removed action {action.qualified_name}"
        else:
            for change in _action_changes(action, current):
                yield f"action {action.qualified_name} {change}"
    for key, role in before.roles.items():
        if key not in after.roles:
            yield f"removed role {key}"
        elif role.distinct != after.roles[key].distinct:
            yield f"changed role distinction for {key}"
    for key in before.procedures:
        if key not in after.procedures:
            yield f"removed review procedure {key}"
    for name, component in before.components.items():
        candidate = after.components.get(name)
        if candidate is None:
            yield f"removed component {component.qualified_name}"
        elif not _keeps_component(component, candidate):
            yield f"changed the interface of component {component.qualified_name}"


def _action_changes(old: Action, new: Action) -> Iterator[str]:
    for name, prior in old.inputs.items():
        now = new.inputs.get(name)
        if now is None:
            yield f"removed input {name}"
        elif replace(prior, label=now.label, description=now.description) != now:
            yield f"changed input {name}"
    for name, added in new.inputs.items():
        if name not in old.inputs and not added.optional:
            yield f"added required input {name}"
    for name, param in old.params.items():
        if name not in new.params:
            yield f"removed parameter {name}"
        elif field_contract(param) != field_contract(new.params[name]):
            yield f"changed parameter {name}"
    for name, extra in new.params.items():
        if name not in old.params and extra.required:
            yield f"added required parameter {name}"
    for name in sorted(old.metrics.keys() - new.metrics.keys()):
        yield f"removed metric {name}"
    for key in (
        "creates",
        "updates",
        "holds",
        "keeps",
        "checks",
        "requires_settings",
        "project_calendar",
        "artifacts",
        "apis",
        "deterministic",
    ):
        if getattr(old, key) != getattr(new, key):
            yield f"changed {key}"


def _keeps_component(old: Component, new: Component) -> bool:
    slots = [replace(slot, label="") for slot in new.slots]
    return (
        old.element == new.element
        and old.entities == new.entities
        and old.selects == new.selects
        and set(old.runs) <= set(new.runs)
        and all(replace(slot, label="") in slots for slot in old.slots)
    )
