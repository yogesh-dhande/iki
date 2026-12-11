"""The guide to moving a personal Iki's work to a lab's server (ADR 0380) runs the tools as
they are: each `iki` command parses with the command line's own options, the installer's
`trust-bundle-key` with the installer's, and the API calls it lists are the API's."""

from __future__ import annotations

import importlib
import json
import re
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs" / "guides" / "move-a-personal-iki-to-your-labs-server.md"
FENCE = re.compile(r"^\s*```bash\n(.*?)^\s*```", re.S | re.M)


def commands() -> list[list[str]]:
    found = []
    for block in FENCE.findall(GUIDE.read_text(encoding="utf-8")):
        text = re.sub(r"\\\n\s*", " ", block)
        for line in text.splitlines():
            words = shlex.split(line.strip())
            if words:
                found.append(words)
    return found


def test_each_iki_command_parses() -> None:
    from iki_cli.main import build_parser

    parser = build_parser()
    seen = set()
    for words in commands():
        if words[0] != "iki":
            continue
        args = parser.parse_args(words[1:])
        assert args.handler is not None, words
        seen.add(" ".join(words[1:3]))
    assert {"move start", "move import", "move apply", "move receipt", "move end"} <= seen
    assert "move abandon" in seen and "move status" in seen


def test_the_installer_trusts_the_key_it_names() -> None:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    install = importlib.import_module("deploy.installer.install")
    (words,) = [w for w in commands() if "install.py" in w]
    args = install.parse_args(words[words.index("install.py") + 1 :])
    assert args.command == "trust-bundle-key"
    assert install.TRUST_BINDING.fullmatch(args.binding)


def test_the_api_calls_it_lists_are_the_apis() -> None:
    paths = json.loads((ROOT / "web/packages/sdk/openapi.json").read_text())["paths"]
    named = re.findall(r"`(GET|POST|DELETE) (/[^`]+)`", GUIDE.read_text(encoding="utf-8"))
    assert named
    for method, path in named:
        template = "/api/v1" + re.sub(r"\{id\}", "{move_id}", path)
        if path.startswith("/imports/"):
            template = "/api/v1" + path.replace("{id}", "{import_id}")
        assert method.lower() in paths.get(template, {}), (method, path)
