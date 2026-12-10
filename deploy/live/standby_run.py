"""Checkpoint and resume a managed-standby proof without rebuilding healthy stages."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from subprocess import CalledProcessError, CompletedProcess, TimeoutExpired
from tempfile import NamedTemporaryFile
from typing import Protocol


class RunCommand(Protocol):
    def __call__(self, *args: str, timeout: float) -> CompletedProcess[str]: ...


@dataclass(frozen=True)
class Stage:
    name: str
    commands: tuple[tuple[str, ...], ...]
    needs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.commands or any(not args for args in self.commands):
            raise ValueError("Every standby proof stage needs commands.")

    @property
    def revision(self) -> str:
        return self.prefix(len(self.commands))

    def prefix(self, completed: int) -> str:
        return hashlib.sha256(
            json.dumps([self.commands[:completed], self.needs]).encode()
        ).hexdigest()


@dataclass(frozen=True)
class Outcome:
    result: str
    revision: str
    completed: int
    prefix: str
    failed_at: int | None = None


PROOF_STAGES = (
    ("preflight", ()),
    ("probe", ("preflight",)),
    ("steady", ("preflight",)),
    ("promotion-before-fence", ("preflight",)),
    ("promotion-fence-detach-resize", ("promotion-before-fence",)),
    ("promotion-attached", ("promotion-fence-detach-resize",)),
    ("release", ("preflight",)),
    ("history", ("preflight",)),
)


def proof_stages(commands: Mapping[str, tuple[tuple[str, ...], ...]]) -> tuple[Stage, ...]:
    """The phases shared by both clouds, with independent steady, release and history setups."""
    expected = {name for name, _ in PROOF_STAGES}
    if set(commands) != expected:
        raise ValueError("Supply the common standby proof phases.")
    return tuple(Stage(name, commands[name], needs) for name, needs in PROOF_STAGES)


def teardown(
    run: RunCommand,
    commands: tuple[tuple[str, ...], ...],
    account: Callable[[str], None],
) -> list[str]:
    """Visit every owning API even when an earlier deletion or inventory read fails."""
    failures = []
    for args in commands:
        try:
            run(*args, timeout=1200).check_returncode()
        except (AssertionError, CalledProcessError, OSError, RuntimeError, TimeoutExpired):
            failures.append(" ".join(args[:3]))
    account("teardown")
    return failures


def _replace(path: Path, data: dict[str, Outcome]) -> None:
    with NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as stream:
        temporary = Path(stream.name)
        json.dump({name: vars(outcome) for name, outcome in data.items()}, stream)
    try:
        temporary.replace(path)
    finally:
        with suppress(FileNotFoundError):
            temporary.unlink()


def _load(path: Path) -> dict[str, Outcome]:
    if not path.exists():
        return {}
    return {name: Outcome(**value) for name, value in json.loads(path.read_text()).items()}


def execute(
    stages: tuple[Stage, ...],
    *,
    receipt: Path,
    run: RunCommand,
    account: Callable[[str], None],
    timeout: float,
) -> Mapping[str, Outcome]:
    """Run outstanding stages and checkpoint each completed command.

    A provider operation that times out after creation must inspect the API on
    retry before it attempts creation again. Cloud resource IDs and tracebacks
    belong in the provider logs. The receipt stores only phases and progress.
    """
    known: set[str] = set()
    for stage in stages:
        if stage.name in known or not set(stage.needs) <= known:
            raise ValueError("List each standby stage once and put its dependencies first.")
        known.add(stage.name)
    end = time.monotonic() + timeout
    stored = _load(receipt)
    for stage in stages:
        previous = stored.get(stage.name)
        complete = previous.completed if previous else 0
        if previous and (
            complete > len(stage.commands) or previous.prefix != stage.prefix(complete)
        ):
            raise ValueError(
                f"Completed steps changed for {stage.name}. Verify its existing state."
            )
        if any(stored[need].result != "passed" for need in stage.needs):
            stored[stage.name] = Outcome(
                "knock-on", stage.revision, complete, stage.prefix(complete)
            )
            _replace(receipt, stored)
            continue
        if previous and previous.result == "passed" and previous.revision == stage.revision:
            continue
        outcome = Outcome("passed", stage.revision, complete, stage.prefix(complete))
        try:
            for index in range(complete, len(stage.commands)):
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError("Standby proof reached its time limit.")
                result = run(*stage.commands[index], timeout=left)
                result.check_returncode()
                outcome = Outcome("running", stage.revision, index + 1, stage.prefix(index + 1))
                stored[stage.name] = outcome
                _replace(receipt, stored)
        except (AssertionError, CalledProcessError, OSError, RuntimeError, TimeoutExpired) as error:
            # The provider wrapper retains the diagnostic, keeping this receipt free of IDs.
            outcome = Outcome(
                type(error).__name__,
                stage.revision,
                outcome.completed,
                outcome.prefix,
                outcome.completed,
            )
        else:
            outcome = Outcome("passed", stage.revision, len(stage.commands), stage.revision)
        finally:
            stored[stage.name] = outcome
            _replace(receipt, stored)
            account(stage.name)
    return stored
