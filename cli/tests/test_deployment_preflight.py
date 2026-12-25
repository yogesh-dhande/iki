"""The operator CLI preserves the report and its stable verdicts."""

import json
from pathlib import Path
from typing import Any

import pytest

from iki import Client
from iki_cli.main import main


@pytest.mark.parametrize(
    ("verdict", "status"),
    [("approved", 0), ("intermediates_required", 1), ("refused", 1), ("incomplete", 2)],
)
def test_operator_preflight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    verdict: str,
    status: int,
) -> None:
    request = tmp_path / "request.json"
    proposal = {"candidate_image_digest": "sha256:" + "f" * 64}
    request.write_text(json.dumps(proposal))
    monkeypatch.setenv("IKI_TOKEN", "operator-token")
    report = {"schema_version": "iki.deployment-preflight/v1", "verdict": verdict}

    def send(client: Client, method: str, path: str, **options: Any) -> dict[str, str]:
        assert client.url == "https://candidate.example"
        assert client._token == "operator-token"
        assert (method, path, options["json"]) == ("POST", "/deployment/preflight", proposal)
        return report

    monkeypatch.setattr(Client, "request", send)
    assert (
        main(["deploy", "preflight", str(request), "--url", "https://candidate.example"]) == status
    )
    assert json.loads(capsys.readouterr().out) == report


@pytest.mark.parametrize(
    ("version_path", "verdict", "status"),
    [
        ({"status": "direct", "intermediates": [], "lts_lines": ["1.0", "2.0"]}, "approved", 0),
        (
            {
                "status": "intermediates_required",
                "intermediates": ["2.0.0"],
                "lts_lines": ["1.0", "2.0", "3.0"],
            },
            "intermediates_required",
            1,
        ),
    ],
)
def test_operator_preflight_prints_the_candidates_lts_path_as_it_decided_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    version_path: dict[str, Any],
    verdict: str,
    status: int,
) -> None:
    """The candidate decides the hop from its own LTS lines; the CLI adds no rule of its own."""
    request = tmp_path / "request.json"
    request.write_text("{}")
    monkeypatch.setenv("IKI_TOKEN", "operator-token")
    report = {
        "schema_version": "iki.deployment-preflight/v1",
        "verdict": verdict,
        "version_path": version_path,
    }
    monkeypatch.setattr(Client, "request", lambda *_, **__: report)
    assert (
        main(["deploy", "preflight", str(request), "--url", "https://candidate.example"]) == status
    )
    assert json.loads(capsys.readouterr().out) == report
