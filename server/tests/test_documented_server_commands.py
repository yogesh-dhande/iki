"""The ``iki-server`` commands the installer guides give run as written: each parses with
the management command's own options, and each that changes Iki names the person
responsible. The guides' commands for a new first invitation and for changing the sign-in
do what the guides say, and so does the command ``setup_link`` itself suggests."""

from __future__ import annotations

import io
import json
import re
import shlex
import sys
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from browser import Browser, complete_setup
from django.core.management import CommandError, call_command, get_commands, load_command_class
from fake_idp import FakeIdP

from iki_server.audit.commands import OperatorCommand
from iki_server.audit.models import AuditEvent
from iki_server.setup.models import BootstrapInvitation

pytestmark = pytest.mark.django_db

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".agents" / "skills" / "iki-install" / "SKILL.md"
INSTALLER = ROOT / "docs" / "installer.md"
GUIDES = (SKILL, INSTALLER, ROOT / "docs" / "operator-bootstrap.md")
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.S | re.M)
#: Where a command's own words end and the shell's redirection or chaining starts.
SHELL = re.compile(r"^(?:\d?>|>|\||&&|;|<)")
ADMIN = {"sub": "priya-raman-at-kinase-lab", "email": "priya.raman@example.org", "name": "Priya"}


def lines(path: Path) -> list[str]:
    """Each line of the guide's shell blocks, continuations joined, and each inline code span
    that runs ``iki-server``."""
    text = path.read_text()
    found = [
        line
        for language, body in FENCE.findall(text)
        if language in {"bash", "sh"}
        for line in body.replace("\\\n", " ").splitlines()
    ]
    return found + re.findall(r"`([^`\n]*iki-server [^`\n]*)`", FENCE.sub("", text))


def server_words(words: list[str]) -> list[str] | None:
    """The words after ``iki-server``, also inside ``sh -c '...'``, without the shell's."""
    for number, word in enumerate(words):
        if word == "iki-server":
            command = []
            for after in words[number + 1 :]:
                if SHELL.match(after):
                    break
                command.append(after)
            return command
        if "iki-server " in word:
            return server_words(shlex.split(word))
    return None


def documented(path: Path) -> list[tuple[str, list[str], str]]:
    """(command, arguments, line) for each ``iki-server`` command the guide gives."""
    return [
        (words[0], words[1:], line)
        for line in lines(path)
        if "iki-server " in line and (words := server_words(shlex.split(line)))
    ]


def parsed(name: str, arguments: list[str]) -> tuple[Any, dict[str, Any]]:
    command = load_command_class(get_commands()[name], name)
    options = command.create_parser("iki-server", name).parse_args(arguments)
    return command, vars(options)


def test_the_guides_give_iki_server_commands() -> None:
    names = {name for guide in GUIDES for name, _, _ in documented(guide)}
    assert {"operator_bootstrap", "setup_link"} <= names


@pytest.mark.parametrize("guide", GUIDES, ids=lambda p: p.name)
def test_every_iki_server_command_parses_and_names_who_is_responsible(guide: Path) -> None:
    for name, arguments, line in documented(guide):
        assert name in get_commands(), f"iki-server has no {name} command: {line}"
        try:
            command, options = parsed(name, arguments)
        except CommandError as refused:
            pytest.fail(f"iki-server refuses this command ({refused}): {line}")
        if isinstance(command, OperatorCommand) and command.changes_data(options):
            assert (options.get("operator") or "").strip(), f"Name the --operator: {line}"


def one(path: Path, name: str, *flags: str) -> list[str]:
    """The arguments of the guide's one ``name`` command with exactly these flags."""
    (found,) = [
        arguments
        for command, arguments, _ in documented(path)
        if command == name and {a for a in arguments if a.startswith("--")} == set(flags)
    ]
    return found


def run(name: str, arguments: list[str], stdin: bytes = b"") -> str:
    out = StringIO()
    previous = sys.stdin
    sys.stdin = io.TextIOWrapper(io.BytesIO(stdin))
    try:
        call_command(name, *arguments, stdout=out)
    finally:
        sys.stdin = previous
    return out.getvalue()


def bootstrap_file(fake_idp: FakeIdP) -> dict[str, str]:
    """The skill's organization file, at this test's provider."""
    text = SKILL.read_text()
    (body,) = [body for language, body in FENCE.findall(text) if language == "text"]
    config: dict[str, str] = json.loads(body)
    return config | {
        "issuer": fake_idp.issuer,
        "client_id": fake_idp.client_id,
        "client_secret": fake_idp.client_secret,
        "admin_subject": ADMIN["sub"],
    }


@pytest.mark.parametrize("guide", (SKILL, INSTALLER), ids=lambda p: p.name)
def test_a_new_first_invitation_replaces_the_one_that_ran_out(
    guide: Path, fake_idp: FakeIdP
) -> None:
    config = bootstrap_file(fake_idp)
    staged = json.dumps(config).encode()
    run("operator_bootstrap", ["--operator", "Iki installer", "--config", "-"], staged)
    first = BootstrapInvitation.objects.get()

    renew = one(guide, "operator_bootstrap", "--operator", "--config")
    assert renew[renew.index("--config") + 1] == "-"
    # A file the installer took without time_zone needs the zone the install named.
    without = json.dumps({k: v for k, v in config.items() if k != "time_zone"}).encode()
    with pytest.raises(CommandError, match="time_zone"):
        run("operator_bootstrap", renew, without)
    assert "time_zone" in guide.read_text()

    assert "First administrator invited until" in run("operator_bootstrap", renew, staged)
    renewed = BootstrapInvitation.objects.get()
    assert renewed.pk != first.pk
    event = AuditEvent.objects.filter(action="setup.bootstrap_invited").latest("id")
    assert event.actor_label == renew[renew.index("--operator") + 1] == "Priya Raman"


def test_the_sign_in_changes_through_the_guides_recovery_link(
    client: Browser, fake_idp: FakeIdP, settings: Any
) -> None:
    complete_setup(client, fake_idp, ADMIN)
    settings.IKI_PUBLIC_URL = "https://iki.lab.example.org"
    recover = one(INSTALLER, "setup_link", "--recover", "--operator")
    assert "https://iki.lab.example.org/setup/#" in run("setup_link", recover)
    event = AuditEvent.objects.filter(action="setup.link_created").latest("id")
    assert event.data["recovery"] is True and event.actor_label == "Priya Raman"


def test_setup_link_suggests_a_recovery_command_that_runs(
    client: Browser, fake_idp: FakeIdP, settings: Any
) -> None:
    complete_setup(client, fake_idp, ADMIN)
    settings.IKI_PUBLIC_URL = "https://iki.lab.example.org"
    with pytest.raises(CommandError) as refused:
        run("setup_link", ["--operator", "Priya Raman"])
    suggested = re.search(r"`iki-server ([^`]+)`", str(refused.value))
    assert suggested, refused.value
    name, *arguments = shlex.split(suggested.group(1).replace("$USER", "priya"))
    assert "Setup link" in run(name, arguments)
    event = AuditEvent.objects.filter(action="setup.link_created").latest("id")
    assert event.data["recovery"] is True and event.actor_label == "priya"
