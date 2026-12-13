from dataclasses import replace

import pytest

from iki_spec import providers
from iki_spec.model import (
    Action,
    Component,
    ComponentSlot,
    Field,
    Input,
    LabRole,
    Plugin,
    ReviewProcedure,
    Updates,
)

NAME = "acme/lab"
WEIGH = Action(
    NAME,
    "weigh",
    "backend",
    "tools",
    ("weigh",),
    inputs={"sample": Input("sample", "acme/lab.Sample")},
    params={"round": Field("round", "bool", has_default=True, default=True)},
    updates=(Updates("sample", ("mass",)),),
)
ROLE = LabRole(NAME, "qa", "QA")
REVIEW = ReviewProcedure(NAME, "review", 1, "Review")
TAB = Component(
    NAME,
    "tab",
    element="lab-tab",
    slots=(ComponentSlot("entity.tab", "acme/lab.Sample"),),
    runs=(WEIGH.qualified_name,),
)
LAB = Plugin(
    NAME,
    "1.2.0",
    actions={"weigh": WEIGH},
    roles={ROLE.qualified_name: ROLE},
    procedures={REVIEW.qualified_name: REVIEW},
    components={"tab": TAB},
)
CONSUMER = Plugin(
    "acme/shop",
    "5.0.0",
    dependencies={NAME: {}},
    dependency_versions={NAME: ">=1.2,<2"},
)


@pytest.mark.parametrize(
    ("version", "accepted"),
    [
        ("1.1.9", False),
        ("1.2.0+build-1", True),
        ("1.10.0", True),
        ("1.3.0-rc.1", False),
        ("2.0.0", False),
    ],
)
def test_release_boundaries(version: str, accepted: bool) -> None:
    selected = {NAME: replace(LAB, version=version), CONSUMER.name: CONSUMER}
    assert (not list(providers.problems({}, selected))) == accepted


def test_no_range_preserves_the_previous_behavior() -> None:
    previous = replace(CONSUMER, dependency_versions={})
    selected = {NAME: replace(LAB, version="2.0.0"), previous.name: previous}
    assert not list(providers.problems({NAME: LAB}, selected))


def test_compatible_minor_release() -> None:
    action = replace(
        WEIGH,
        command=("weigh2",),
        label="New name",
        inputs={**WEIGH.inputs, "control": Input("control", "acme/lab.Sample", optional=True)},
        params={**WEIGH.params, "notes": Field("notes", "text")},
    )
    review = replace(REVIEW, version=2)
    candidate = replace(
        LAB,
        version="1.3.0",
        actions={"weigh": action},
        roles={ROLE.qualified_name: replace(ROLE, label="Quality")},
        procedures={**LAB.procedures, review.qualified_name: review},
        components={"tab": replace(TAB, module="./new.js", sha256="a" * 64)},
    )
    earlier = {NAME: LAB, CONSUMER.name: CONSUMER}
    later = {NAME: candidate, CONSUMER.name: CONSUMER}
    assert not list(providers.problems(earlier, later))
    assert not list(providers.problems(later, earlier))


@pytest.mark.parametrize(
    ("candidate", "change"),
    [
        (replace(LAB, actions={}), "removed action acme/lab.weigh"),
        (replace(LAB, actions={"weigh": replace(WEIGH, inputs={})}), "removed input sample"),
        (replace(LAB, actions={"weigh": replace(WEIGH, updates=())}), "changed updates"),
        (
            replace(
                LAB,
                actions={
                    "weigh": replace(
                        WEIGH, params={"round": replace(WEIGH.params["round"], default=False)}
                    )
                },
            ),
            "changed parameter round",
        ),
        (replace(LAB, roles={}), "removed role acme/lab.qa"),
        (replace(LAB, procedures={}), "removed review procedure acme/lab.review@1"),
        (replace(LAB, components={}), "removed component acme/lab.tab"),
        (
            replace(LAB, components={"tab": replace(TAB, runs=())}),
            "interface of component acme/lab.tab",
        ),
        (
            replace(LAB, components={"tab": replace(TAB, slots=())}),
            "interface of component acme/lab.tab",
        ),
    ],
)
def test_break_requires_a_new_release_line(candidate: Plugin, change: str) -> None:
    for version in ("1.2.0", "1.2.1", "1.3.0"):
        (problem,) = providers.upgrade_problems(LAB, replace(candidate, version=version))
        assert change in problem and "release 2.0.0" in problem
    major = replace(candidate, version="2.0.0")
    assert not list(providers.upgrade_problems(LAB, major))
    (problem,) = providers.problems({NAME: LAB}, {NAME: major, CONSUMER.name: CONSUMER})
    assert "acme/shop requires acme/lab >=1.2,<2" in problem


def test_published_procedure_cannot_change_even_in_a_new_major() -> None:
    changed = replace(
        LAB, version="2.0.0", procedures={REVIEW.qualified_name: replace(REVIEW, label="Other")}
    )
    (problem,) = providers.upgrade_problems(LAB, changed)
    assert "acme/lab.review@1" in problem and "new procedure version" in problem


def test_a_pre_one_provider_keeps_its_contract_until_the_next_minor() -> None:
    before = replace(LAB, version="0.1.2")
    patch = replace(before, roles={}, version="0.1.3")
    (problem,) = providers.upgrade_problems(before, patch)
    assert "release 0.2.0" in problem
    assert not list(providers.upgrade_problems(before, replace(patch, version="0.2.0")))


def test_every_consumer_checks_the_same_provider() -> None:
    second = replace(CONSUMER, name="acme/other", dependency_versions={NAME: ">=1.3"})
    selected = {p.name: p for p in (CONSUMER, LAB, second)}
    (problem,) = providers.problems({}, selected)
    assert "acme/other requires acme/lab >=1.3" in problem


def test_nested_parameter_presentation_is_independent_of_its_constraints() -> None:
    def with_cell(cell: Field) -> Plugin:
        row = Field("options", "object", fields={cell.name: cell})
        action = replace(WEIGH, params={"options": row})
        return replace(LAB, actions={"weigh": action})

    cell = Field("unit", "enum", values=("g", "kg"))
    before = with_cell(cell)
    relabeled = replace(cell, label="Mass unit", value_labels={"g": "Gram"})
    assert not list(providers.upgrade_problems(before, with_cell(relabeled)))
    narrowed = replace(relabeled, values=("g",))
    (problem,) = providers.upgrade_problems(before, with_cell(narrowed))
    assert "changed parameter options" in problem


@pytest.mark.parametrize(
    ("old", "new", "requirement", "line"),
    [
        ("1.2.0", "2.0.0", ">=1.2", "2"),
        ("1.2.0", "2.1.0", ">=1.2,!=1.2.0", "2"),
        ("0.1.2", "0.2.1", ">=0.1,<1", "0.2"),
    ],
)
def test_a_range_cannot_span_a_breaking_change(
    old: str, new: str, requirement: str, line: str
) -> None:
    before = replace(LAB, version=old)
    after = replace(LAB, version=new, roles={})
    consumer = replace(CONSUMER, dependency_versions={NAME: requirement})
    (problem,) = providers.problems({NAME: before}, {NAME: after, consumer.name: consumer})
    assert "removed role acme/lab.qa" in problem
    assert "acme/shop" in problem and requirement in problem
    assert f"Cap the range with `<{line}`" in problem
    assert f"require `>={line}`" in problem
    tested = replace(consumer, dependency_versions={NAME: f">={line}"})
    assert not list(providers.problems({NAME: before}, {NAME: after, tested.name: tested}))
    compatible = replace(before, version=new)
    assert not list(providers.problems({NAME: before}, {NAME: compatible, consumer.name: consumer}))


def test_rollback_uses_the_target_consumers_range() -> None:
    current = {NAME: replace(LAB, version="2.0.0", roles={})}
    broad = replace(CONSUMER, dependency_versions={NAME: ">=1.2"})
    (problem,) = providers.problems(current, {NAME: LAB, broad.name: broad})
    assert "Cap the range with `<2`" in problem
    assert not list(providers.problems(current, {NAME: LAB, CONSUMER.name: CONSUMER}))
