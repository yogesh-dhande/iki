"""Calculations: an action that ``keeps`` a record says what it reads of it and of what its
input includes, and the build checks that it can run on anyone's edit and that the
calculations together settle (ADR 0310)."""

import shutil
from pathlib import Path

import pytest

from iki_spec.model import Keeps, plugin_from_dict, plugin_to_dict
from iki_spec.validate import Result, load_plugin

PLUGIN = """\
apiVersion: iki/v1
kind: Plugin
name: acme/lab
version: 1.0.0
iki: ">=0.1"
roles:
  analyst: { label: Analyst }
"""

#: A dose worked out from what its references name: a method, an option of the lab's list
#: whose calculation is fixed once it's added; a reagent, whose potency can be corrected;
#: and a standard, whose every value is fixed once it's registered.
TYPES = """\
apiVersion: iki/v1
kind: Vocabulary
name: Method
schema_version: 1
fields:
  calculation: { type: enum, values: [a280], immutable: true }
options:
  - { code: a280, label: A280, calculation: a280 }
  - { code: bca, label: BCA assay }
---
apiVersion: iki/v1
kind: EntityType
name: Reagent
schema_version: 1
hrid: { prefix: RGT }
fields:
  code: { type: string, required: true, immutable: true }
  potency: { type: float }
  standard_potency: { type: float, set_by_runs: true }
  calibrated_by: { type: ref, to: Dose }
  lot_state:
    type: state
    initial: open
    states: { open: {}, closed: { set_by: [analyst] } }
---
apiVersion: iki/v1
kind: EntityType
name: Standard
schema_version: 1
hrid: { prefix: STD }
fields:
  code: { type: string, required: true, immutable: true }
---
apiVersion: iki/v1
kind: EntityType
name: Dose
schema_version: 1
hrid: { prefix: DOS }
fields:
  method: { type: ref, to: Method }
  reagent: { type: ref, to: Reagent }
  standard: { type: ref, to: Standard, required: true, immutable: true }
  amount: { type: float }
  note: { type: string }
  result: { type: float, set_by_runs: true }
  verdict: { type: text, set_by_runs: true }
  review:
    type: state
    initial: draft
    states: { draft: {}, approved: { set_by: [analyst] } }
"""

DOSE = """\
apiVersion: iki/v1
kind: Action
name: dose
inputs:
  dose: { type: Dose, include: [method, reagent, standard] }
effects:
  updates: { dose: { fields: [result] } }
keeps:
  dose:
    reads: [amount, method.calculation, reagent.potency, standard]
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
deterministic: true
"""

ENVIRONMENT = """\
apiVersion: iki/v1
kind: Environment
name: tools
tiers: [backend, self_hosted]
python: { version: "3.12", requirements: requirements.txt }
"""


def write(root: Path, files: dict[str, str]) -> None:
    shutil.rmtree(root, ignore_errors=True)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def make(tmp_path: Path, action: str = DOSE, *, more: str = "") -> Result:
    root = tmp_path / "acme"
    write(
        root,
        {
            "plugin.yaml": PLUGIN,
            "types/types.yaml": TYPES,
            "actions/actions.yaml": action + more,
            "environments/env.yaml": ENVIRONMENT,
            "requirements.txt": "numpy==2.1.0 --hash=sha256:" + "a" * 64 + "\n",
            "run.py": "",
        },
    )
    return load_plugin(root)


def codes(result: Result) -> list[str]:
    return sorted(p.code for p in result.problems)


def only(result: Result, code: str) -> str:
    assert codes(result) == [code], [(p.code, p.message) for p in result.problems]
    return result.problems[0].message


def test_a_calculation_says_once_what_it_reads(tmp_path: Path) -> None:
    """Its own fields, fields of what it includes, and a reference alone for which record it
    names: a standard, all of it fixed, is read only for which one it is."""
    result = make(tmp_path)
    assert result.problems == [], [(p.code, p.message) for p in result.problems]
    assert result.plugin is not None
    action = result.plugin.actions["dose"]
    assert action.keeps == Keeps(
        input="dose", reads=("amount", "method.calculation", "reagent.potency", "standard")
    )
    own, through = action.keeps.split(action.inputs["dose"].include)
    assert own == {"amount", "method", "reagent", "standard"}
    assert through == {
        "method": {"calculation"},
        "reagent": {"potency"},
        "standard": frozenset(),
    }
    assert plugin_from_dict(plugin_to_dict(result.plugin)) == result.plugin


@pytest.mark.parametrize(
    ("change", "code", "said"),
    [
        (("keeps:\n  dose:", "keeps:\n  dosage:"), "keeps-unknown-input", "no input `dosage`"),
        (
            (
                "  updates: { dose: { fields: [result] } }\n",
                "  {}\nartifacts: { keep: [out.csv] }\n",
            ),
            "keeps-not-updated",
            "doesn't write `dose`",
        ),
        (
            ("deterministic: true\n", ""),
            "keeps-not-deterministic",
            "so it's `deterministic`",
        ),
        (
            ("tier: backend", "tier: self_hosted"),
            "keeps-not-backend",
            "runs on `self_hosted`",
        ),
        (
            ("deterministic: true\n", "deterministic: true\nsecrets: [LAB_TOKEN]\n"),
            "keeps-reaches-out",
            "this one has `secrets`",
        ),
        (
            ("reads: [amount,", "reads: [amont,"),
            "unknown-field",
            "`acme/lab.Dose` has no field `amont`",
        ),
        (
            ("reagent.potency", "reagent.potencey"),
            "unknown-field",
            "what `reagent` names has no field `potencey`",
        ),
        (
            ("reads: [amount,", "reads: [review, amount,"),
            "keeps-read-state",
            "`review` is a state field",
        ),
        (
            ("reagent.potency", "reagent.lot_state"),
            "keeps-read-state",
            "`lot_state` is a state field",
        ),
        (
            ("reads: [amount,", "reads: [result, amount,"),
            "keeps-read-written",
            "writes `result`, so it can't read it too",
        ),
        (
            ("include: [method, reagent, standard]", "include: [method, standard]"),
            "keeps-read-not-included",
            "`reagent.potency` reads through `reagent`, which `dose` doesn't include",
        ),
        (
            ("reagent.potency, ", ""),
            "keeps-reference-unread",
            "`dose` includes `reagent`, and `keeps` doesn't say what the calculation reads",
        ),
        (
            ("reagent.potency, standard]", "reagent.potency]"),
            "keeps-reference-unread",
            "`dose` includes `standard`",
        ),
        (
            ("  dose: { type: Dose,", "  reagent: { type: Reagent }\n  dose: { type: Dose,"),
            "keeps-input-missing",
            "needs `reagent` too",
        ),
        (
            ("effects:", "params:\n  scale: { type: float, required: true }\neffects:"),
            "keeps-param-missing",
            "`scale` has none",
        ),
        (
            ("reads: [amount,", "recheck: note\n    reads: [amount,"),
            "keeps-recheck",
            "`note` isn't one it writes",
        ),
    ],
)
def test_a_calculation_is_checked(
    tmp_path: Path, change: tuple[str, str], code: str, said: str
) -> None:
    old, new = change
    assert old in DOSE
    message = only(make(tmp_path, DOSE.replace(old, new, 1)), code)
    assert said in message, message


def test_a_calculation_creates_nothing_and_updates_only_what_it_keeps(tmp_path: Path) -> None:
    action = DOSE.replace(
        "  dose: { type: Dose, include: [method, reagent, standard] }\n",
        "  dose: { type: Dose, include: [method, reagent, standard] }\n"
        "  reagent: { type: Reagent, optional: true }\n",
    ).replace(
        "  updates: { dose: { fields: [result] } }\n",
        "  creates: [{ type: Standard }]\n"
        "  updates: { dose: { fields: [result] }, reagent: { fields: [standard_potency] } }\n",
    )
    assert codes(make(tmp_path, action)) == ["keeps-creates", "keeps-updates-other"]


def test_a_calculation_is_sent_what_it_reads(tmp_path: Path) -> None:
    """An input that reads only some of its fields (ADR 0284) is sent those and its
    references: a calculation reading another of the record's own fields isn't given it."""
    narrowed = DOSE.replace(
        "include: [method, reagent, standard] }",
        "include: [method, reagent, standard], reads: [note] }",
    )
    message = only(make(tmp_path, narrowed), "keeps-read-not-sent")
    assert "not `amount`" in message, message
    # Sent it, it's fine; what it reads through its references comes with them.
    assert codes(make(tmp_path, narrowed.replace("reads: [note]", "reads: [amount]"))) == []


def test_a_recheck_clears_only_what_it_can(tmp_path: Path) -> None:
    """An edit of what it reads clears what it wrote, and notes why in a text field it
    writes: an assay's verdict, cleared with its result."""
    action = DOSE.replace("fields: [result]", "fields: [result, verdict]").replace(
        "reads: [amount,", "recheck: verdict\n    reads: [amount,"
    )
    result = make(tmp_path, action)
    assert result.problems == [], [(p.code, p.message) for p in result.problems]
    assert result.plugin is not None
    keeps = result.plugin.actions["dose"].keeps
    assert keeps is not None and keeps.recheck == "verdict"
    # Its note is text...
    noted = action.replace("recheck: verdict", "recheck: result")
    assert "isn't text" in only(make(tmp_path, noted), "keeps-recheck")


#: A reagent's potency, worked out from the dose it was calibrated by, whose result is
#: worked out from the reagent's potency: neither would ever settle.
CALIBRATE = """\
---
apiVersion: iki/v1
kind: Action
name: calibrate
inputs:
  reagent: { type: Reagent, include: [calibrated_by] }
effects:
  updates: { reagent: { fields: [standard_potency] } }
keeps:
  reagent: { reads: [code, calibrated_by.result] }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
deterministic: true
"""


def test_calculations_that_feed_each_other_are_refused(tmp_path: Path) -> None:
    """The build draws each type's fields as a graph, from what each calculation reads to
    what it writes, through references, and refuses a circle, naming it."""
    circle = DOSE.replace("reagent.potency", "reagent.standard_potency")
    message = only(make(tmp_path, circle, more=CALIBRATE), "calculation-cycle")
    assert message == (
        "These calculations work each other's values out in a circle, so a change would "
        "never settle: `Dose.result` → `Reagent.standard_potency` (calibrate) → "
        "`Dose.result` (dose), each worked out by the calculation named after it."
    )


def test_calculations_may_chain(tmp_path: Path) -> None:
    """What one writes, another reads: a reagent's standard potency, worked out from its
    calibrating dose, isn't what that dose reads."""
    result = make(tmp_path, more=CALIBRATE)
    assert result.problems == [], [(p.code, p.message) for p in result.problems]


#: A lab's plugin, depending on the one above: its own record of a dose's reagent, whose
#: potency it works out from that dose's result.
LAB = """\
apiVersion: iki/v1
kind: Plugin
name: acme/screens
version: 1.0.0
iki: ">=0.1"
dependencies:
  acme/lab:
    types: { Dose: ">=1", Reagent: ">=1" }
"""

LAB_TYPES = """\
apiVersion: iki/v1
kind: EntityType
name: Batch
label_plural: Batches
schema_version: 1
extends: acme/lab.Reagent
hrid: { prefix: SCB }
fields:
  from_dose: { type: ref, to: acme/lab.Dose }
"""

LAB_ACTION = """\
apiVersion: iki/v1
kind: Action
name: rescale
inputs:
  batch: { type: Batch, include: [from_dose] }
effects:
  updates: { batch: { fields: [potency] } }
keeps:
  batch: { reads: [from_dose.result] }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
deterministic: true
"""


def test_a_circle_through_a_dependencys_calculation_is_refused(tmp_path: Path) -> None:
    """The dependency's dose reads a reagent's potency, which the lab's batch, a reagent,
    works out from a dose's result: each plugin is fine alone, and together they'd loop."""
    make(tmp_path)
    lab = tmp_path / "screens"
    write(
        lab,
        {
            "plugin.yaml": LAB,
            "types/types.yaml": LAB_TYPES,
            "actions/actions.yaml": LAB_ACTION,
            "environments/env.yaml": ENVIRONMENT,
            "requirements.txt": "numpy==2.1.0 --hash=sha256:" + "a" * 64 + "\n",
            "run.py": "",
        },
    )
    result = load_plugin(lab, dependencies=(tmp_path / "acme",))
    message = only(result, "calculation-cycle")
    assert "`Dose.result` → `Batch.potency` (rescale) → `Dose.result` (acme/lab.dose)" in message


#: A kit of kits: its count of reagents worked out from its parts', each a kit of its own,
#: or the reagents its parts list names.
KITS = """\
---
apiVersion: iki/v1
kind: EntityType
name: Kit
schema_version: 1
hrid: { prefix: KIT }
fields:
  parts: { type: list, items: { type: ref, to: Kit }, immutable: true }
  label: { type: string }
  reagents: { type: int, set_by_runs: true }
"""

COUNT = """\
---
apiVersion: iki/v1
kind: Action
name: count
inputs:
  kit: { type: Kit, include: [parts] }
effects:
  updates: { kit: { fields: [reagents] } }
keeps:
  kit: { reads: [parts.reagents] }
runs_on: { tier: backend, environment: tools }
command: [python, ./run.py]
deterministic: true
"""


def test_a_circle_only_through_references_fixed_as_a_record_is_made_settles(
    tmp_path: Path,
) -> None:
    """A kit's parts were made before it and can't change, so working out a kit from its
    parts reaches only older kits and ends; a kit whose parts can change could be its own
    part's part."""
    root = tmp_path / "acme"

    def built(types: str) -> Result:
        make(tmp_path, more=COUNT)
        (root / "types" / "kits.yaml").write_text(types)
        return load_plugin(root)

    fixed = built(KITS)
    assert fixed.problems == [], [(p.code, p.message) for p in fixed.problems]
    changing = built(KITS.replace(", immutable: true", ""))
    assert "`Kit.reagents` → `Kit.reagents` (count)" in only(changing, "calculation-cycle")


def test_a_circle_within_one_record_is_refused(tmp_path: Path) -> None:
    """Two calculations of a kit, each working out what the other reads."""
    label = COUNT.replace("name: count", "name: name_kit").replace(
        "fields: [reagents]", "fields: [label]"
    )
    more = COUNT.replace(
        "reads: [parts.reagents]", "reads: [label, parts.reagents]"
    ) + label.replace("reads: [parts.reagents]", "reads: [reagents, parts]")
    root = tmp_path / "acme"
    make(tmp_path, more=more)
    (root / "types" / "kits.yaml").write_text(
        KITS.replace("  label: { type: string }", "  label: { type: string, set_by_runs: true }")
    )
    message = only(load_plugin(root), "calculation-cycle")
    assert "`Kit.label` → `Kit.reagents` (count) → `Kit.label` (name_kit)" in message
