"""Record scenarios for the server-backed part of `iki plugin test` (ADR 0391)."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from iki_spec import schemas
from iki_spec.problems import Problem, Severity
from iki_spec.yamlsource import Document

KIND = "RecordTest"


@dataclass(frozen=True)
class RecordTest:
    name: str
    file: str
    body: dict[str, Any]


def read(file: str, document: Document, default: str) -> tuple[RecordTest | None, list[Problem]]:
    problems = [
        Problem(
            code="schema",
            message=issue.message,
            severity=Severity.ERROR,
            file=file,
            location=document.locate(issue.path),
            path=issue.path,
            hint=issue.hint,
        )
        for issue in schemas.check("record-test", document.data)
    ]
    if problems:
        return None, problems
    body = dict(document.data)
    return RecordTest(body.get("name", default), file, body), []


def references(body: dict[str, Any]) -> Iterator[str]:
    """Qualified types, lab roles and procedures named before the fixture is resolved."""
    steps = body.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict) and isinstance(type_name := step.get("type"), str):
                yield type_name
    people = body.get("people")
    if isinstance(people, dict):
        for person in people.values():
            if isinstance(person, dict) and isinstance(roles := person.get("roles"), list):
                yield from (role for role in roles if isinstance(role, str))
    review = body.get("review")
    if isinstance(review, dict):
        for type_name, choice in review.items():
            if isinstance(type_name, str):
                yield type_name
            if not isinstance(choice, dict):
                continue
            if isinstance(procedure := choice.get("procedure"), str):
                yield procedure
            if isinstance(binding := choice.get("binding"), dict):
                yield from (role for role in binding.values() if isinstance(role, str))
