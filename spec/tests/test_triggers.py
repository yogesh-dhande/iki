"""Triggers: their schema, and the rules that check them against the plugin's types and
actions (ADR 0080)."""

import shutil
from pathlib import Path

import pytest

from iki_spec.model import EventSelector, Related, Trigger, plugin_from_dict, plugin_to_dict
from iki_spec.validate import Result, load_plugin
from iki_spec.values import literal

PLUGIN = """\
apiVersion: iki/v1
kind: Plugin
name: acme/lab
version: 1.0.0
iki: ">=0.1"
roles:
  analyst: { label: Analyst }
"""

TYPES = """\
apiVersion: iki/v1
kind: EntityType
name: Base
schema_version: 1
abstract: true
fields:
  note: { type: string }
---
apiVersion: iki/v1
kind: EntityType
name: Assay
schema_version: 1
extends: Base
hrid: { prefix: ASY }
fields:
  score: { type: float, set_by_runs: true }
  plate: { type: string }
  stage:
    type: state
    initial: queued
    states: { queued: {}, read: { set_by: [analyst] }, failed: { set_by: [analyst] } }
---
apiVersion: iki/v1
kind: EntityType
name: Readout
schema_version: 1
hrid: { prefix: RDO }
fields:
  total: { type: float, set_by_runs: true }
"""

ENVIRONMENT = """\
apiVersion: iki/v1
kind: Environment
name: tools
tiers: [backend, self_hosted]
python: { version: "3.12", requirements: requirements.txt }
"""

ACTIONS = """\
apiVersion: iki/v1
kind: Action
name: measure
inputs:
  assay: { type: Assay }
params:
  mode: { type: enum, values: [fast, slow], required: true }
  tag: { type: string, default: x }
effects:
  updates: { assay: { fields: [score] } }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
---
apiVersion: iki/v1
kind: Action
name: describe
inputs:
  thing: { type: Base }
  note: { type: Readout, optional: true }
effects:
  creates: [{ type: Readout, derived_from: [thing] }]
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
---
apiVersion: iki/v1
kind: Action
name: compare
inputs:
  left: { type: Assay }
  right: { type: Assay }
effects:
  updates: { left: { fields: [score] } }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
---
apiVersion: iki/v1
kind: Action
name: pair
inputs:
  assay: { type: Assay }
  readout: { type: Readout }
effects:
  updates: { readout: { fields: [total] } }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
---
apiVersion: iki/v1
kind: Action
name: review
inputs:
  assay: { type: Assay }
  readouts: { type: Readout, cardinality: many }
  other: { type: Readout, optional: true }
effects:
  updates: { readouts: { fields: [total] } }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
---
apiVersion: iki/v1
kind: Action
name: view
inputs:
  assay: { type: Assay }
effects:
  updates: { assay: { fields: [score] } }
runs_on: { tier: self_hosted, environment: tools }
command: [python, ./run.py]
"""

HEAD = """\
apiVersion: iki/v1
kind: Trigger
name: on_assay
"""


def make(tmp_path: Path, *triggers: str, more: dict[str, str] | None = None) -> Result:
    root = tmp_path / "acme"
    shutil.rmtree(root, ignore_errors=True)
    every = {
        **(more or {}),
        "plugin.yaml": PLUGIN,
        "types/types.yaml": TYPES,
        "actions/actions.yaml": ACTIONS,
        "environments/env.yaml": ENVIRONMENT,
        "requirements.txt": "numpy==2.1.0 --hash=sha256:" + "a" * 64 + "\n",
        "run.py": "",
        **{f"triggers/t{i}.yaml": text for i, text in enumerate(triggers)},
    }
    every["types/types.yaml"] += (more or {}).get("types", "")
    every["actions/actions.yaml"] += (more or {}).get("actions", "")
    every.pop("types", None)
    every.pop("actions", None)
    for name, text in every.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return load_plugin(root)


def trigger(body: str, head: str = HEAD) -> str:
    return head + body


def codes(result: Result) -> list[str]:
    return sorted(p.code for p in result.problems)


def only(result: Result, code: str) -> str:
    assert codes(result) == [code], [(p.code, p.message) for p in result.problems]
    return result.problems[0].message


GOOD = trigger("""\
label: Measure new assays
event: created
type: Assay
action: measure
literal_params: { mode: fast }
""")


def test_a_trigger_requires_event(tmp_path: Path) -> None:
    result = make(tmp_path, GOOD.replace("event: created", "on: created"))
    (error,) = result.errors
    assert error.path == ("on",)
    assert error.hint == 'Write `event: "created"`.'


def test_a_good_trigger(tmp_path: Path) -> None:
    result = make(tmp_path, GOOD)
    assert result.problems == []
    assert result.plugin is not None
    found = result.plugin.triggers["on_assay"]
    assert found == Trigger(
        plugin="acme/lab",
        name="on_assay",
        label="Measure new assays",
        when=EventSelector(on=("created",)),
        type="acme/lab.Assay",
        action="acme/lab.measure",
        # Left out, and the only input that takes an Assay.
        input="assay",
        params={"mode": "fast"},
        file=found.file,
    )
    assert found.qualified_name == "acme/lab.on_assay"
    assert found.file is not None and found.file.endswith("t0.yaml")


@pytest.mark.parametrize("dollars", ["$", "$$"])
def test_trigger_literal_params_preserve_leading_dollars(tmp_path: Path, dollars: str) -> None:
    result = make(tmp_path, GOOD.replace("mode: fast", f'mode: fast, tag: "{dollars}20"'))
    assert result.ok and result.plugin is not None
    assert literal(result.plugin.triggers["on_assay"].params["tag"]) == f"{dollars}20"


def test_trigger_params_error_unescapes_one_dollar(tmp_path: Path) -> None:
    source = GOOD.replace("literal_params:", "params:").replace(
        "mode: fast", "mode: fast, tag: $$20"
    )
    (error,) = make(tmp_path, source).errors
    assert error.path == ("params",)
    assert error.hint == 'Write `literal_params: {"mode": "fast", "tag": "$20"}`.'


def test_it_survives_the_json_the_server_reads(tmp_path: Path) -> None:
    result = make(tmp_path, GOOD)
    assert result.plugin is not None
    assert plugin_from_dict(plugin_to_dict(result.plugin)) == result.plugin


def test_plugins_built_before_triggers_have_none(tmp_path: Path) -> None:
    result = make(tmp_path)
    assert result.plugin is not None
    data = plugin_to_dict(result.plugin)
    data.pop("triggers", None)
    assert plugin_from_dict(data).triggers == {}


def test_a_label_defaults_to_the_name(tmp_path: Path) -> None:
    result = make(tmp_path, trigger("event: created\ntype: Assay\naction: describe\n"))
    assert result.plugin is not None
    assert result.plugin.triggers["on_assay"].label == "On assay"


def test_subtypes_fire_a_parents_input(tmp_path: Path) -> None:
    # describe takes any Base, and an Assay is one.
    result = make(tmp_path, trigger("event: created\ntype: Assay\naction: describe\n"))
    assert result.problems == []
    assert result.plugin is not None
    assert result.plugin.triggers["on_assay"].input == "thing"


def test_a_change_can_be_narrowed_to_fields_of_the_type_and_its_parents(tmp_path: Path) -> None:
    body = "event: changed\ntype: Assay\nfield: [plate, note]\naction: describe\n"
    result = make(tmp_path, trigger(body))
    assert result.problems == []
    assert result.plugin is not None
    assert result.plugin.triggers["on_assay"].when.fields == ("plate", "note")


def test_one_trigger_fires_on_several_events(tmp_path: Path) -> None:
    """Create-or-change automation is one trigger (ADR 0311): `field` narrows `changed`
    only, so every new assay fires it, and a change only of its plate."""
    body = "event: [created, changed]\ntype: Assay\nfield: plate\naction: describe\n"
    result = make(tmp_path, trigger(body))
    assert result.problems == []
    assert result.plugin is not None
    found = result.plugin.triggers["on_assay"]
    assert found.when == EventSelector(on=("created", "changed"), fields=("plate",))
    assert plugin_from_dict(plugin_to_dict(result.plugin)) == result.plugin


def test_the_fields_must_be_the_types(tmp_path: Path) -> None:
    body = "event: changed\ntype: Assay\nfield: [plate, plat]\naction: describe\n"
    message = only(make(tmp_path, trigger(body)), "unknown-field")
    assert message == "`plat` isn't a field of `acme/lab.Assay`."


def test_a_new_entity_has_no_changed_fields(tmp_path: Path) -> None:
    body = "event: created\ntype: Assay\nfield: plate\naction: describe\n"
    message = only(make(tmp_path, trigger(body)), "event-field")
    assert message == (
        "Only a change has fields that changed: `field` narrows `changed`, and this trigger "
        "is `event: created`."
    )


def test_the_event_is_one_it_knows(tmp_path: Path) -> None:
    result = make(tmp_path, trigger("event: entity.deleted\ntype: Assay\naction: describe\n"))
    assert codes(result) == ["schema"]


def test_the_type_must_exist(tmp_path: Path) -> None:
    result = make(tmp_path, trigger("event: created\ntype: Asay\naction: describe\n"))
    assert "unknown-type" in codes(result)


def test_the_action_must_be_the_plugins(tmp_path: Path) -> None:
    message = only(
        make(tmp_path, trigger("event: created\ntype: Assay\naction: measur\n")),
        "trigger-unknown-action",
    )
    assert message == "This plugin has no action `measur`."


def test_it_can_run_on_a_self_hosted_machine(tmp_path: Path) -> None:
    # A team's machine is there when the trigger fires, as a person's laptop may not be.
    assert make(tmp_path, trigger("event: created\ntype: Assay\naction: view\n")).problems == []


def test_some_input_must_take_the_type(tmp_path: Path) -> None:
    message = only(
        make(
            tmp_path,
            trigger(
                "event: created\ntype: Readout\naction: measure\nliteral_params: { mode: fast }\n"
            ),
        ),
        "trigger-wrong-type",
    )
    assert message == (
        "None of `measure`'s inputs takes `acme/lab.Readout`, which the trigger fires for."
    )


def test_a_named_input_must_take_the_type(tmp_path: Path) -> None:
    body = "event: created\ntype: Readout\naction: describe\ninput: thing\n"
    message = only(make(tmp_path, trigger(body)), "trigger-wrong-type")
    assert message == (
        "The trigger fires for `acme/lab.Readout`, and `describe`'s `thing` takes `acme/lab.Base`."
    )


def test_a_named_input_must_exist(tmp_path: Path) -> None:
    body = "event: created\ntype: Assay\naction: describe\ninput: thng\n"
    message = only(make(tmp_path, trigger(body)), "trigger-unknown-input")
    assert message == "`describe` has no input `thng`."


def test_two_inputs_that_fit_need_one_named(tmp_path: Path) -> None:
    result = make(tmp_path, trigger("event: created\ntype: Assay\naction: compare\n"))
    assert codes(result) == ["trigger-input-ambiguous"]
    # Naming one leaves the other, which a trigger can't give.
    named = make(tmp_path, trigger("event: created\ntype: Assay\naction: compare\ninput: left\n"))
    message = only(named, "trigger-input-missing")
    assert message.startswith("`compare` also needs `right`")


def test_it_gives_only_the_entity(tmp_path: Path) -> None:
    message = only(
        make(tmp_path, trigger("event: created\ntype: Assay\naction: pair\n")),
        "trigger-input-missing",
    )
    assert "a trigger gives it only the entity that changed" in message


def test_optional_inputs_can_be_left(tmp_path: Path) -> None:
    # describe's note is optional.
    result = make(tmp_path, trigger("event: created\ntype: Assay\naction: describe\n"))
    assert result.problems == []


# --- Related entities (ADR 0123) ----------------------------------------------------------------

REVIEW = """\
event: changed
type: Assay
field: plate
action: review
related:
  readouts: { direction: downstream, depth: 3, edges: [reference, run] }
  other: { direction: upstream }
"""


def test_inputs_can_be_given_what_is_related(tmp_path: Path) -> None:
    # `other` takes one, so it's in the next test; here, it's left out.
    body = REVIEW.replace("  other: { direction: upstream }\n", "")
    body = body.replace("action: review\n", "action: review\ninput: assay\n")
    result = make(tmp_path, trigger(body))
    assert result.problems == []
    assert result.plugin is not None
    found = result.plugin.triggers["on_assay"]
    assert found.input == "assay"
    assert found.related == {"readouts": Related("downstream", 3, ("reference", "run"))}
    assert plugin_from_dict(plugin_to_dict(result.plugin)) == result.plugin
    # A walk's defaults: downstream, ten edges, along every kind.
    plain = make(tmp_path, trigger(body.replace(", depth: 3, edges: [reference, run]", "")))
    assert plain.plugin is not None
    assert plain.plugin.triggers["on_assay"].related["readouts"] == Related("downstream", 10, ())


def test_an_input_given_what_is_related_is_not_the_entitys(tmp_path: Path) -> None:
    # Two take an Assay; one is given those upstream, so the entity goes to the other.
    body = """\
event: created
type: Assay
action: compare_many
related:
  earlier: { direction: upstream }
"""
    global ACTIONS
    saved = ACTIONS
    ACTIONS = (
        saved
        + """\
---
apiVersion: iki/v1
kind: Action
name: compare_many
inputs:
  assay: { type: Assay }
  earlier: { type: Assay, cardinality: many }
effects:
  updates: { assay: { fields: [score] } }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
"""
    )
    try:
        result = make(tmp_path, trigger(body))
    finally:
        ACTIONS = saved
    assert result.problems == []
    assert result.plugin is not None
    assert result.plugin.triggers["on_assay"].input == "assay"


def test_what_takes_one_is_not_given_what_is_related(tmp_path: Path) -> None:
    message = only(make(tmp_path, trigger(REVIEW)), "trigger-related-one")
    assert message == "`review`'s `other` takes one entity, and related ones can be any number."


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (("readouts:", "notes:"), "trigger-unknown-input"),
        (("related:\n  readouts:", "input: assay\nrelated:\n  assay:"), "trigger-related-is-input"),
        (("depth: 3", "depth: 31"), "schema"),
        (("depth: 3", "depth: 0"), "schema"),
        (("downstream", "sideways"), "schema"),
        (("[reference, run]", "[record]"), "schema"),
    ],
)
def test_related_inputs_are_checked(tmp_path: Path, change: tuple[str, str], code: str) -> None:
    body = REVIEW.replace("  other: { direction: upstream }\n", "").replace(*change)
    assert code in codes(make(tmp_path, trigger(body)))


def test_a_schedule_has_nothing_related(tmp_path: Path) -> None:
    body = (
        "event: schedule\nschedule: 0 6 * * *\naction: sync\n"
        "related: { x: { direction: upstream } }\n"
    )
    assert [p.message for p in scheduled(tmp_path, body).problems] == [
        "`related` isn't a key of a trigger `event: schedule`: it's for a trigger on a record's "
        "events."
    ]


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ("{ mode: fast, colour: red }", "trigger-unknown-param"),
        ("{ mode: quick }", "trigger-invalid-param"),
        ("{ mode: $params.mode }", "trigger-invalid-param"),
        ("{ tag: y }", "trigger-param-missing"),
    ],
)
def test_params_fit_the_action(tmp_path: Path, params: str, code: str) -> None:
    body = f"event: created\ntype: Assay\naction: measure\nliteral_params: {params}\n"
    assert codes(make(tmp_path, trigger(body))) == [code]


def test_names_are_unique(tmp_path: Path) -> None:
    result = make(tmp_path, GOOD, GOOD)
    assert codes(result) == ["duplicate-trigger"]


def test_a_state_change_is_a_change_of_its_field(tmp_path: Path) -> None:
    """A state is a field (ADR 0125): a trigger on one says `changed`, the field, and the
    states it enters (`to`) or leaves (`from`), as a notification does (ADR 0312)."""
    body = "event: changed\ntype: Assay\nfield: stage\nfrom: queued\nto: [read, failed]\n"
    result = make(tmp_path, trigger(body + "action: describe\n"))
    assert result.problems == []
    assert result.plugin is not None
    found = result.plugin.triggers["on_assay"]
    assert found.when == EventSelector(
        on=("changed",), fields=("stage",), to_values=("read", "failed"), from_values=("queued",)
    )
    assert plugin_from_dict(plugin_to_dict(result.plugin)) == result.plugin


def test_a_trigger_can_select_records_by_their_values(tmp_path: Path) -> None:
    body = (
        "event: [created, changed]\ntype: Assay\naction: describe\n"
        "where: { all: [{ field: stage, op: eq, value: read }, { field: note, op: is_set, "
        "value: true }] }\n"
    )
    result = make(tmp_path, trigger(body))
    assert result.problems == []
    assert result.plugin is not None
    assert result.plugin.triggers["on_assay"].when.where == {
        "all": [
            {"field": "stage", "op": "eq", "value": "read"},
            {"field": "note", "op": "is_set", "value": True},
        ]
    }


#: A plate a readout names: a field of it is one the readout's trigger can fire on.
PLATED = """\
---
apiVersion: iki/v1
kind: EntityType
name: Plated
schema_version: 1
hrid: { prefix: PLD }
fields:
  assay: { type: ref, to: Assay }
  either: { type: ref, to: [Assay, Readout] }
  total: { type: float }
"""

TALLY = """\
---
apiVersion: iki/v1
kind: Action
name: tally
inputs:
  plated: { type: Plated }
effects:
  updates: { plated: { fields: [total] } }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
"""


def test_a_trigger_fires_on_a_field_of_what_a_reference_names(tmp_path: Path) -> None:
    """`ref.field`, as a notification says it (ADR 0312): for each of the project's records
    naming the assay whose stage changed."""
    body = "event: changed\ntype: Plated\nfield: assay.stage\nto: failed\naction: tally\n"
    result = make(tmp_path, trigger(body), more={"types": PLATED, "actions": TALLY})
    assert result.problems == []
    assert result.plugin is not None
    when = result.plugin.triggers["on_assay"].when
    assert (when.fields, when.referenced, when.to_values) == (
        ("assay.stage",),
        (("assay", "stage"),),
        ("failed",),
    )


@pytest.mark.parametrize(
    ("field", "code", "message"),
    [
        ("assay.stag", "unknown-field", "`stag` isn't a field of `acme/lab.Assay`"),
        ("total.stage", "event-field", "`total` is a float field"),
        ("either.stage", "event-field", "one of several types"),
    ],
)
def test_a_referenced_field_is_checked(tmp_path: Path, field: str, code: str, message: str) -> None:
    body = f"event: changed\ntype: Plated\nfield: {field}\naction: tally\n"
    assert message in only(
        make(tmp_path, trigger(body), more={"types": PLATED, "actions": TALLY}), code
    )


@pytest.mark.parametrize(
    ("body", "code", "message"),
    [
        ("event: changed\ntype: Assay\nfield: stage\nto: [done]\n", "unknown-state", "`done`"),
        ("event: changed\ntype: Assay\nto: read\n", "event-field", "name it with `field`"),
        ("event: changed\ntype: Assay\nfield: [stage, plate]\nfrom: read\n", "event-field", "2"),
        ("event: changed\ntype: Assay\nfield: plate\nto: x\n", "event-values", "string field"),
        ("event: created\ntype: Assay\nto: read\n", "event-field", "`to` narrows `changed`"),
        (
            "event: changed\ntype: Assay\nwhere: { field: stage, op: eq, value: done }\n",
            "event-where",
            "no state `done`",
        ),
        (
            "event: changed\ntype: Assay\nwhere: { field: stage, op: eq, value_from: now }\n",
            "event-where",
            "only if it's a date or a time",
        ),
        ("event: registered\ntype: Assay\n", "event-no-identity", "no identity"),
    ],
)
def test_the_selector_is_checked(tmp_path: Path, body: str, code: str, message: str) -> None:
    assert message in only(make(tmp_path, trigger(body + "action: describe\n")), code)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            "event: changed\ntype: Assay\nschedule: 0 6 * * *\n",
            "`schedule` isn't a key of a trigger on a record's events: it's for a trigger "
            "`event: schedule`.",
        ),
        (
            "event: received\ntype: Assay\nfield: plate\n",
            "`field` isn't a key of a trigger `event: received`: it's for a trigger on a "
            "record's events.",
        ),
        (
            "event: schedule\nschedule: 0 6 * * *\ntype: Assay\n",
            "`type` isn't a key of a trigger `event: schedule`: it's for a trigger "
            "`event: received` or a trigger on a record's events.",
        ),
        ("event: changed\ntype: Assay\nfields: [plate]\n", "`fields` isn't allowed here."),
        (
            "event: [created, received]\ntype: Assay\n",
            "`event[1]` can't be `received`. Choose one of: `created`, `registered`, `changed`.",
        ),
    ],
)
def test_a_key_outside_its_events_branch_is_refused(
    tmp_path: Path, body: str, message: str
) -> None:
    """Its schema is a union on `event:` (ADR 0311): each event takes only its own keys, and
    an editor completes only those."""
    result = make(tmp_path, trigger(body + "action: describe\n"))
    assert [(p.code, p.message) for p in result.problems] == [("schema", message)]


def test_triggers_live_under_triggers(tmp_path: Path) -> None:
    root = tmp_path / "acme"
    make(tmp_path)
    (root / "actions" / "stray.yaml").write_text(GOOD)
    result = load_plugin(root)
    assert "wrong-file" in codes(result)


# --- Scheduled ---------------------------------------------------------------------------------

IMPORT = """\
---
apiVersion: iki/v1
kind: Action
name: sync
params:
  since: { type: string }
effects:
  creates: [{ type: Readout, cardinality: many }]
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
"""


def scheduled(tmp_path: Path, body: str) -> Result:
    global ACTIONS
    saved = ACTIONS
    ACTIONS = saved + IMPORT
    try:
        return make(tmp_path, trigger(body))
    finally:
        ACTIONS = saved


def test_a_schedule_needs_event(tmp_path: Path) -> None:
    result = scheduled(tmp_path, "on: schedule\nschedule: 0 6 * * *\naction: sync\n")
    (error,) = result.errors
    assert error.code == "legacy-source-spelling"
    assert error.hint == 'Write `event: "schedule"`.'


def test_a_scheduled_trigger(tmp_path: Path) -> None:
    body = "event: schedule\nschedule: 0 6 * * MON-FRI\ntimezone: Europe/Zurich\naction: sync\n"
    result = scheduled(tmp_path, body)
    assert result.problems == []
    assert result.plugin is not None
    found = result.plugin.triggers["on_assay"]
    assert (found.when.on, found.schedule, found.timezone, found.type, found.input) == (
        ("schedule",),
        "0 6 * * MON-FRI",
        "Europe/Zurich",
        "",
        "",
    )
    assert plugin_from_dict(plugin_to_dict(result.plugin)) == result.plugin


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("event: schedule\naction: sync\n", "trigger-schedule-missing"),
        ("event: schedule\nschedule: '* * * * *'\naction: sync\n", "trigger-schedule-invalid"),
        ("event: schedule\nschedule: 0 6 * * * *\naction: sync\n", "trigger-schedule-invalid"),
        ("event: schedule\nschedule: 0 6 31 2 *\naction: sync\n", "trigger-schedule-never"),
        (
            "event: schedule\nschedule: 0 6 * * *\ntimezone: Mars/Olympus\naction: sync\n",
            "trigger-timezone-unknown",
        ),
        ("event: schedule\nschedule: 0 6 * * *\naction: describe\n", "trigger-input-missing"),
        ("event: created\naction: describe\n", "trigger-type-missing"),
    ],
)
def test_schedules_are_checked(tmp_path: Path, body: str, code: str) -> None:
    assert code in codes(scheduled(tmp_path, body)), scheduled(tmp_path, body).problems


def test_a_schedules_problem_says_why(tmp_path: Path) -> None:
    result = scheduled(tmp_path, "event: schedule\nschedule: '*/2 * * * *'\naction: sync\n")
    assert only(result, "trigger-schedule-invalid") == (
        "It runs 2 minutes apart, and a schedule runs at most every 5 minutes."
    )


# --- A request's arrival (ADR 0232) ------------------------------------------------------------

ASK = """\
---
apiVersion: iki/v1
kind: EntityType
name: Ask
schema_version: 1
hrid: { prefix: ASK }
service:
  request:
    service_fields: [rank]
fields:
  title: { type: string }
  rank: { type: int }
"""

RANK = """\
---
apiVersion: iki/v1
kind: Action
name: rank
inputs:
  asks: { type: Ask, cardinality: many }
  ranking: { type: Readout, cardinality: many, from_project: true }
effects:
  updates: { asks: { fields: [rank] } }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
"""


def received(tmp_path: Path, body: str) -> Result:
    global ACTIONS, TYPES
    saved = ACTIONS, TYPES
    ACTIONS, TYPES = saved[0] + RANK, saved[1] + ASK
    try:
        return make(tmp_path, trigger(body))
    finally:
        ACTIONS, TYPES = saved


def test_a_request_arriving_fires_its_services_trigger(tmp_path: Path) -> None:
    result = received(tmp_path, "event: received\ntype: Ask\naction: rank\n")
    assert result.problems == []
    assert result.plugin is not None
    found = result.plugin.triggers["on_assay"]
    # The input from the project takes nothing from the trigger, so `asks` is the one.
    assert (found.when.on, found.type, found.input) == (("received",), "acme/lab.Ask", "asks")
    assert result.plugin.actions["rank"].inputs["ranking"].from_project
    assert plugin_from_dict(plugin_to_dict(result.plugin)) == result.plugin


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (
            "event: received\ntype: Assay\naction: measure\nliteral_params: { mode: fast }\n",
            "event-not-a-request",
        ),
        (
            "event: received\ntype: Ask\naction: rank\ninput: ranking\n",
            "trigger-input-from-project",
        ),
    ],
)
def test_arrival_triggers_are_checked(tmp_path: Path, body: str, code: str) -> None:
    result = received(tmp_path, body)
    assert code in codes(result), result.problems


def test_an_arrival_can_be_narrowed_by_the_requests_values(tmp_path: Path) -> None:
    body = "event: received\ntype: Ask\naction: rank\nwhere: { field: rank, op: gt, value: 2 }\n"
    result = received(tmp_path, body)
    assert result.problems == []
    assert result.plugin is not None
    assert result.plugin.triggers["on_assay"].when.where == {
        "field": "rank",
        "op": "gt",
        "value": 2,
    }


def test_an_input_from_the_project_takes_many(tmp_path: Path) -> None:
    global RANK
    saved = RANK
    RANK = saved.replace("cardinality: many, from_project", "from_project")
    try:
        result = received(tmp_path, "event: received\ntype: Ask\naction: rank\n")
    finally:
        RANK = saved
    assert "from-project-one" in codes(result), result.problems


#: A calculation of an assay's score from its plate (ADR 0310): it runs by itself.
SCORE = """\
---
apiVersion: iki/v1
kind: Action
name: score
inputs:
  assay: { type: Assay }
effects:
  updates: { assay: { fields: [score] } }
keeps:
  assay: { reads: [plate] }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
deterministic: true
"""


@pytest.mark.parametrize("on", ["created", "changed"])
def test_a_trigger_cant_run_a_calculation(tmp_path: Path, on: str) -> None:
    """It already runs by itself, as its records are made and as what it reads changes, in
    every project: a trigger would run it twice, and as an Admin, not the editor."""
    body = f"event: {on}\ntype: Assay\naction: score\n"
    message = only(
        make(tmp_path, trigger(body), more={"actions": SCORE}), "trigger-runs-calculation"
    )
    assert message.startswith("`score` is a calculation: it keeps `assay` current by itself")


def test_recheck_and_watched_references_arent_a_triggers(tmp_path: Path) -> None:
    """What a calculation reads, and whether an edit clears it, is said on its action."""
    body = "event: changed\ntype: Assay\naction: measure\nliteral_params: { mode: fast }\n"
    for key in ("recheck", "watch_included"):
        result = make(tmp_path, trigger(f"{body}{key}: {{ plate: [code] }}\n"))
        assert [(p.code, p.message) for p in result.problems] == [
            ("schema", f"`{key}` isn't allowed here.")
        ]


def test_new_file_trigger_requires_a_matching_file_parameter(tmp_path: Path) -> None:
    importer = """\
---
apiVersion: iki/v1
kind: Action
name: import_file
params:
  source: { type: file, media_types: [iki/core.pdb], required: true }
effects:
  creates: [{ type: Readout }]
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
"""
    manifest = trigger("""\
event: file_added
format: iki/core.pdb
file_param: source
action: import_file
""")
    good = make(tmp_path, manifest, more={"actions": importer})
    assert good.problems == []
    assert good.plugin is not None
    compiled = plugin_from_dict(plugin_to_dict(good.plugin)).triggers["on_assay"]
    assert compiled.file_added and compiled.format == "iki/core.pdb"
    assert compiled.file_param == "source"
    wrong = make(tmp_path, manifest, more={"actions": importer.replace("iki/core.pdb", "text/csv")})
    only(wrong, "trigger-file-format")
    overridden = make(
        tmp_path, manifest + "literal_params: { source: something }\n", more={"actions": importer}
    )
    assert "trigger-file-param" in codes(overridden)
