import sys

import pytest

from iki_cli.main import main


@pytest.mark.parametrize(
    "args",
    [
        ["bundle", "verify", "bundle.tar.gz"],
        ["bundle", "reconcile", "bundle.tar.gz", "audit.ndjson"],
        ["deploy", "build", ".", "-o", "output"],
        ["plugin", "makemigrations"],
        ["plugin", "test", "--upgrade-from", "HEAD"],
    ],
)
def test_commands_that_use_the_server_explain_the_python_requirement(
    args: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "version_info", (3, 12))
    assert main(args) == 1
    assert "Python 3.14 or newer" in capsys.readouterr().err
