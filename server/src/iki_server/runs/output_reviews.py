"""Project review choices that must be in place to create a run's declared outputs."""

from collections.abc import Iterable
from typing import TypedDict

from iki_server.entities import registry
from iki_server.org.models import Project
from iki_server.org.services import Refused
from iki_server.reviews import pins
from iki_spec.model import Creates


class Blocker(TypedDict):
    type: str
    detail: str


def blockers(project: Project, creates: Iterable[Creates]) -> list[Blocker]:
    """One problem for each declared output type whose new records need a review choice."""
    found: list[Blocker] = []
    for type_name in dict.fromkeys(effect.type for effect in creates):
        try:
            pins.check_creation_choice(project, type_name)
        except (pins.ProcedureNotChosen, pins.ProcedureUnfit) as error:
            detail = str(error)
            label = registry.types()[type_name].label
            if not detail.startswith(f"{label} "):
                detail = f"{label}: {detail}"
            found.append({"type": type_name, "detail": detail})
    return found


class Unready(Refused):
    code = "output_review_unready"

    def __init__(self, problems: list[Blocker]) -> None:
        super().__init__(" ".join(problem["detail"] for problem in problems))
        self.extensions = {"output_review_blockers": problems}


def check(project: Project, creates: Iterable[Creates]) -> None:
    problems = blockers(project, creates)
    if problems:
        raise Unready(problems)
