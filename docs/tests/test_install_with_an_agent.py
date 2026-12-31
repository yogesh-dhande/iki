"""The coding agents' setup guide (the iki-install skill and its docs page) runs the
installer as it is: each command in it and in the installer guide parses with the
installer's own options, each preflight check has its remedy, and each message the guide
quotes is one the installer says. The iki-personal commands are checked by its own parser
(worker/crates/iki-personal/src/cli.rs), and the iki-server commands by Iki's own
(server/tests/test_documented_server_commands.py)."""

from __future__ import annotations

import argparse
import ast
import importlib
import json
import re
import shlex
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "deploy" / "installer"
SKILL = ROOT / ".agents" / "skills" / "iki-install" / "SKILL.md"
PAGE = ROOT / "docs" / "guides" / "install-iki-with-a-coding-agent.md"
GUIDES = (SKILL, PAGE)
#: The guide the skill follows, whose commands are the installer's too.
INSTALLER_GUIDE = ROOT / "docs" / "installer.md"
MAIN_LINK = re.compile(r"https://github\.com/yogesh-dhande/iki/(?:blob|tree)/main/([^\s)#]+)")
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.S | re.M)
#: Where a command's own words end and the shell's redirection or chaining starts.
SHELL = re.compile(r"^(?:\d?>|>|\||&&|;|<)")


def installer(name: str) -> ModuleType:
    """An installer module, imported as the package the extracted installer is. The docs
    job runs pytest without the project's settings, so the repository root goes on the
    path here."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    return importlib.import_module(f"deploy.installer.{name}")


@pytest.fixture(scope="module")
def install() -> ModuleType:
    return installer("install")


@pytest.fixture(scope="module")
def preflight() -> ModuleType:
    return installer("preflight")


def blocks(path: Path, *languages: str) -> list[str]:
    return [body for language, body in FENCE.findall(path.read_text()) if language in languages]


def shell_lines(path: Path) -> list[str]:
    """Each command in the guide's shell blocks, continuation lines joined and heredoc
    bodies left out, then each inline code span that runs a command."""
    lines: list[str] = []
    for body in blocks(path, "bash"):
        heredoc = None
        for line in body.replace("\\\n", " ").splitlines():
            if heredoc is not None:
                if line.strip() == heredoc:
                    heredoc = None
                continue
            if found := re.search(r"<<'(\w+)'", line):
                heredoc = found.group(1)
            lines.append(line)
    text = FENCE.sub("", path.read_text())
    lines += re.findall(r"`((?:sudo )?(?:python3 |\./iki-personal |curl ).*?)`", text)
    return lines


def installer_commands(path: Path) -> list[tuple[str, list[str], str]]:
    """(script, arguments, line) for each run of install.py or preflight.py."""
    found = []
    for line in shell_lines(path):
        words = shlex.split(line, comments=True)
        if words[:1] == ["sudo"]:
            words = words[1:]
        if words[:2] != ["python3", "-IB"] or len(words) < 3:
            continue
        script = Path(words[2]).name
        assert script in {"install.py", "preflight.py"}, line
        arguments = []
        for word in words[3:]:
            if SHELL.match(word):
                break
            arguments.append(word)
        found.append((script, arguments, line))
    return found


@pytest.mark.parametrize("guide", (*GUIDES, INSTALLER_GUIDE), ids=lambda p: p.name)
def test_every_installer_command_parses_with_the_installers_options(
    guide: Path, install: ModuleType, preflight: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exactly the installer's options: argparse would take a prefix of one, such as --no-sample.
    exact = argparse.ArgumentParser.__init__

    def unabbreviated(self: argparse.ArgumentParser, *args: object, **kwargs: object) -> None:
        exact(self, *args, **{**kwargs, "allow_abbrev": False})  # type: ignore[arg-type]

    monkeypatch.setattr(argparse.ArgumentParser, "__init__", unabbreviated)
    # The mail server's URL is in the person's own private file, which the parser reads.
    relay = install.mail_server("smtp+tls://smtp.lab.example.org:587")
    monkeypatch.setattr(install, "read_mail_server", lambda _: (b"", relay))
    for script, arguments, line in installer_commands(guide):
        parse = install.parse_args if script == "install.py" else preflight.parse_args
        try:
            parse(arguments)
        except SystemExit as refused:
            pytest.fail(f"The installer refuses this command ({refused.code}): {line}")


def test_private_provider_options_fit_the_organization_install(install: ModuleType) -> None:
    guide = ROOT / "docs" / "installer.md"
    options = re.findall(r"`(--identity-provider-(?:network|ca-file) [^`]+)`", guide.read_text())
    assert len(options) == 2
    command = next(
        args
        for script, args, _ in installer_commands(guide)
        if script == "install.py" and args[:1] == ["install"] and "organization" in args
    )
    parsed = install.parse_args([*command, *shlex.split(" ".join(options))])
    assert parsed.identity_provider_network and parsed.identity_provider_ca_file


def test_the_skill_walks_through_every_step(install: ModuleType) -> None:
    ran = {
        (script, " ".join(a for a in arguments[:2] if not a.startswith("-")))
        for script, arguments, _ in installer_commands(SKILL)
    }
    for step in [
        ("preflight.py", "preflight"),
        ("install.py", "install"),
        ("install.py", "status"),
        ("install.py", "backup configure"),
        ("install.py", "backup status"),
        ("install.py", "restore-test"),
        ("install.py", "upgrade"),
        ("install.py", "owner-reset"),
    ]:
        assert step in ran, f"The skill never runs {' '.join(step)}"
    text = SKILL.read_text()
    # The installer's preflight is read as JSON, and every command an agent runs that way.
    assert all("--json" in a for s, a, _ in installer_commands(SKILL) if s == "preflight.py")
    for personal in ("./iki-personal preflight --json", "./iki-personal install"):
        assert personal in text


def section(text: str, heading: str) -> str:
    return text.split(f"\n{heading}\n", 1)[1].split("\n#", 1)[0]


def first_column(table: str) -> list[str]:
    rows = [line for line in table.splitlines() if line.startswith("|")]
    return [row.split("|")[1].strip() for row in rows[2:]]


def test_every_preflight_check_has_its_remedy(preflight: ModuleType) -> None:
    source = (INSTALLER / "preflight.py").read_text()
    checks = set(re.findall(r'Check\(\s*"(\w+)"', source))
    assert {"platform", "cpu", "memory", "disk", "ports", "dns", "tls", "backup"} <= checks
    listed = {
        cell.strip("`") for cell in first_column(section(SKILL.read_text(), "### Preflight checks"))
    }
    assert listed == checks

    laptop = (ROOT / "worker/crates/iki-personal/src/plan.rs").read_text()
    laptop_checks = set(re.findall(r'check\(\s*"(\w+)"', laptop))
    assert {"os", "wsl", "guest"} <= laptop_checks
    named = section(SKILL.read_text(), "### Preflight checks").split("On a laptop", 1)[1]
    assert {c for c in laptop_checks if f"`{c}`" not in named} == set()


def strings(path: Path) -> list[str]:
    """Every message a module could say: its string literals, with an f-string's values
    as a gap no quoted fragment can span."""
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.append(node.value)
        elif isinstance(node, ast.JoinedStr):
            found.append(
                "".join(
                    part.value if isinstance(part, ast.Constant) else "\0" for part in node.values
                )
            )
    return found


def test_each_quoted_message_is_one_the_installer_says() -> None:
    said = [s for path in sorted(INSTALLER.glob("*.py")) for s in strings(path)]
    text = SKILL.read_text().split("\n## When something fails\n", 1)[1]
    quoted = []
    for heading in ("### Install", "### Backups", "### Upgrade"):
        quoted += [cell.strip("`") for cell in first_column(section(text, heading))]
    assert len(quoted) > 20
    unknown = [fragment for fragment in quoted if not any(fragment in s for s in said)]
    assert unknown == [], "The installer doesn't say these"


def test_the_skill_is_where_agents_find_it() -> None:
    text = SKILL.read_text()
    start, frontmatter, _ = text.split("---\n", 2)
    assert start == ""
    fields = dict(line.split(": ", 1) for line in frontmatter.strip().splitlines())
    assert fields["name"] == "iki-install"
    assert fields["description"].strip()
    assert (ROOT / ".claude/skills/iki-install").resolve() == SKILL.parent
    page = PAGE.read_text()
    assert "](../../.agents/skills/iki-install/SKILL.md)" in page
    assert "/.agents/skills/iki-install/SKILL.md" in "".join(blocks(PAGE, "bash"))
    installer_guide = (ROOT / "docs/installer.md").read_text()
    assert "](guides/install-iki-with-a-coding-agent.md)" in installer_guide
    for guide in GUIDES:
        for path in MAIN_LINK.findall(guide.read_text()):
            assert (ROOT / path).exists(), f"{guide.name} links to a missing path on main: {path}"


def test_the_paths_and_addresses_it_names_are_the_installers(install: ModuleType) -> None:
    text = SKILL.read_text()
    paths = install.Paths()
    assert f"{paths.iki_etc / 'ca.pem'}" in text
    assert f"{paths.state_dir / 'upgrades'}/<upgrade>/upgrade.log" in text
    assert f"deploy/{install.RELEASE}-web" in text
    assert f"-n {install.NAMESPACE} " in text
    health = (ROOT / "server/src/iki_server/health.py").read_text()
    ready = re.search(r'READY_PATH = "([^"]+)"', health)
    assert ready is not None
    checked = re.findall(r"curl -fsS (?:--cacert \S+ )?(\S+)", "\n".join(shell_lines(SKILL)))
    assert checked
    assert all(url.endswith(ready.group(1)) for url in checked), checked
    origin = f"http://localhost:{install.preflight.LOOPBACK_PORT}"
    assert f"{origin}{ready.group(1)}" in checked


def test_the_first_persons_settings_are_what_the_install_reads() -> None:
    text = SKILL.read_text()
    personal = json.loads(re.search(r"<<'JSON'\n(.*?)\nJSON\n", text, re.S).group(1))  # type: ignore[union-attr]
    assert personal["profile"] == "personal"
    assert {"organization_name", "admin_name", "admin_email"} <= personal.keys()
    [organization] = [json.loads(body) for body in blocks(SKILL, "text")]
    assert organization["protocol"] in {"oidc", "saml"}
    assert {"issuer", "provider_id", "client_id", "client_secret", "admin_subject"} <= set(
        organization
    )
    callback = f"/accounts/oidc/{organization['provider_id']}/login/callback/"
    assert callback.replace(organization["provider_id"], "<provider_id>") in text
