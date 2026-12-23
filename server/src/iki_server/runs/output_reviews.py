"""Project review choices that must be in place to create a run's declared outputs."""

from collections.abc import Iterable
from typing import TypedDict

from iki_server.entities import registry
from iki_server.entities.models import Entity
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.reviews import pins
from iki_spec.model import Creates

Choices = dict[str, pins.Pin]


class Blocker(TypedDict):
    type: str
    detail: str


def blockers(project: Project, creates: Iterable[Creates]) -> list[Blocker]:
    """One problem for each declared output type whose new records need a review choice."""
    return _resolve(project, (effect.type for effect in creates))[1]


def _resolve(project: Project, types: Iterable[str]) -> tuple[Choices, list[Blocker]]:
    choices: Choices = {}
    found: list[Blocker] = []
    for type_name in dict.fromkeys(types):
        try:
            pin = pins.creation_choice(project, type_name)
            if pin is not None:
                choices[type_name] = pin
        except (pins.ProcedureNotChosen, pins.ProcedureUnfit) as error:
            detail = str(error)
            label = registry.types()[type_name].label
            if not detail.startswith(f"{label} "):
                detail = f"{label}: {detail}"
            found.append({"type": type_name, "detail": detail})
    return choices, found


class Unready(Refused):
    code = "output_review_unready"

    def __init__(self, problems: list[Blocker]) -> None:
        super().__init__(" ".join(problem["detail"] for problem in problems))
        self.extensions = {"output_review_blockers": problems}


def check(project: Project, creates: Iterable[Creates]) -> Choices:
    """Return the choices checked at launch, once for the whole batch."""
    choices, problems = _resolve(project, (effect.type for effect in creates))
    if problems:
        raise Unready(problems)
    return choices


def match(project: Project, records: list[Entity], choices: Choices) -> bool:
    """Do the actual output pins match what this project would stamp now?

    A choice can change between launch and creation. An action can also create a
    subtype with its own choice, known only once we see the records.
    """
    other, problems = _resolve(project, {record.type for record in records} - choices.keys())
    if problems:
        return False
    expected = choices | other
    checked = [record for record in records if record.type in expected]
    actual = pins.pins_of(checked)
    return all(actual[record.pk] == expected[record.type] for record in checked)
