"""A postdoc moves their personal Iki's work to the institute's server from the command line
(ADR 0380): the same API calls the web app makes, printed for a terminal or as JSON."""

import json
import re
import shlex
from pathlib import Path
from typing import Any

import httpx2
import pytest

from iki import Client, Conflict, NotFound
from iki_cli import transfer
from iki_cli.main import build_parser, main

MOVE = "0193a3f2-7c1e-7d42-9a51-3c6f0b2d8e41"
KINASE = "0193a3f2-0000-7000-8000-000000000001"
ELISA = "0193a3f2-0000-7000-8000-000000000002"
SOURCE = "6f1c2b9e-4d0a-4e8b-9a77-2c5d1e3f4a10"
TEAM = "0193a3f2-0000-7000-8000-0000000000aa"
PLAN = "ab" * 32


@pytest.fixture(autouse=True)
def _signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IKI_URL", "https://iki.institute.example.org")
    monkeypatch.setenv("IKI_TOKEN", "test-api-sign-in")
    monkeypatch.setattr(transfer, "POLL", 0)


def export(project: str, name: str) -> dict[str, Any]:
    return {
        "id": f"{project[:-1]}e",
        "state": "ready",
        "file_name": f"{name}-20261211-0930.iki-bundle.tar.gz",
        "sha256": "0" * 64,
        "size": 48_213,
    }


OUTGOING = {
    "id": MOVE,
    "state": "ready",
    "reason": "Joining the Ramirez lab at the institute",
    "error": "",
    "projects": [
        {"id": KINASE, "name": "Plasmid preps", "export": export(KINASE, "plasmid-preps")},
        {"id": ELISA, "name": "IL-6 ELISA", "export": export(ELISA, "il-6-elisa")},
    ],
    "skipped": [{"id": "x", "name": "Sample project", "why": "sample"}],
    "finished_at": None,
}
MANIFEST = {
    "kind": "Move",
    "id": MOVE,
    "source": {
        "label": "Alex Rivera's personal Iki (localhost:8460)",
        "deployment_id": SOURCE,
        "key": "ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4",
    },
    "projects": [
        {"id": KINASE, "bundle": {"file": "plasmid-preps-20261211-0930.iki-bundle.tar.gz"}},
        {"id": ELISA, "bundle": {"file": "il-6-elisa-20261211-0930.iki-bundle.tar.gz"}},
    ],
}


def plan(arriving: int = 0) -> dict[str, Any]:
    return {
        "counts": {
            "entities": 4,
            "new": 4,
            "update": 0,
            "skip": 0,
            "conflict": 0,
            "renumbered": 0,
            "revisions": 9,
            "people": 1,
            "placeholders": 0,
            "files": 2,
            "runs": 0,
            "runs_here": 0,
        },
        "files": {"files": 2, "here": 0, "carried": 2, "registered": 0},
        "outside": {"count": arriving, "here": 0, "arriving": arriving, "first": []},
        "sections": {},
        "signing_keys": [],
        "warnings": [],
        "problems": [],
        "applicable": True,
    }


def incoming(state: str = "review") -> dict[str, Any]:
    def project(source: str, name: str, group: int, arriving: int) -> dict[str, Any]:
        return {
            "source_project": source,
            "regulated_source": source == KINASE,
            "name": name,
            "group": group,
            "project": {"id": source, "name": name, "slug": name.lower()},
            "state": "applied" if state == "complete" else "pending",
            "why": "",
            "bundle_import": {
                "id": f"{source[:-1]}f",
                "name": f"{name}.tar.gz",
                "state": "applied" if state == "complete" else "planned",
                "error": "",
                "source": {
                    "label": "Alex Rivera's personal Iki (localhost:8000)",
                    "deployment_id": SOURCE,
                    "project": {"name": name},
                    "exported_by": {"name": "Alex Rivera"},
                    "reason": "Joining the Ramirez lab at the institute",
                },
                "plan": plan(arriving),
            },
        }

    return {
        "id": MOVE,
        "state": state,
        "source": {
            "label": "Alex Rivera's personal Iki (localhost:8000)",
            "started_by": {"name": "Alex Rivera"},
            "reason": "Joining the Ramirez lab at the institute",
        },
        "people_mapping": {
            "name": "people.csv",
            "by": "0193a1c2-7e00-7000-8000-0000000000a1",
            "at": "2026-12-11T09:40:00+00:00",
            "entries": [
                {"line": 2, "source": "alex@home.example.org", "target": "arivera@example.org"}
            ],
        },
        "plan": PLAN if state == "review" else None,
        "projects": [project(KINASE, "Plasmid preps", 0, 0), project(ELISA, "IL-6 ELISA", 1, 1)],
    }


def test_move_start_keeps_one_key_through_a_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = []

    def send(client: httpx2.Client, request: httpx2.Request, **kwargs: Any) -> httpx2.Response:
        assert request.method == "POST" and request.url.path == "/api/v1/moves"
        keys.append(request.headers["Idempotency-Key"])
        if len(keys) == 1:
            return httpx2.Response(429, headers={"Retry-After": "0"})
        return httpx2.Response(409, json={"code": "refused", "detail": "A move is open."})

    monkeypatch.setattr(httpx2.Client, "send", send)
    assert main(["move", "start", "--reason", "Moving labs"]) == 1
    assert len(keys) == 2 and keys[0] == keys[1]


def test_starting_a_move_saves_its_manifest_and_bundles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[str, str]] = []

    def request(client: Client, method: str, path: str, **kwargs: Any) -> Any:
        calls.append((method, path))
        if (method, path) == ("POST", "/moves"):
            assert kwargs["json"] == {"reason": "Joining the Ramirez lab at the institute"}
            return {**OUTGOING, "state": "exporting"}
        if path == f"/moves/{MOVE}":
            return OUTGOING
        assert path == f"/moves/{MOVE}/manifest"
        return {"manifest": json.dumps(MANIFEST), "signature": "c2lnbmVk"}

    saved: list[tuple[str, str]] = []

    def download(api: Client, content: str, *, name: str, to: Path, **_: Any) -> Path:
        saved.append((content, name))
        (to / name).write_bytes(b"bundle")
        return to / name

    monkeypatch.setattr(Client, "request", request)
    monkeypatch.setattr(transfer, "download", download)
    folder = tmp_path / "alex-move"
    code = main(
        [
            "move",
            "start",
            "--reason",
            "Joining the Ramirez lab at the institute",
            "--to",
            str(folder),
        ]
    )
    assert code == 0
    assert json.loads((folder / "move.json").read_text())["id"] == MOVE
    assert (folder / "move.json.sig").read_text() == "c2lnbmVk\n"
    assert [name for _, name in saved] == [
        "plasmid-preps-20261211-0930.iki-bundle.tar.gz",
        "il-6-elisa-20261211-0930.iki-bundle.tar.gz",
    ]
    out = capsys.readouterr()
    assert "read-only until it ends" in out.err
    assert "Sample project stays here" in out.out
    assert f"iki move import {folder} --team TEAM" in out.out
    assert f"{SOURCE}=ed25519:riAtz4Nv0SFcXARze-_ieUqB027N1ie892Fk7U0Ao-4" in out.out


def test_a_move_whose_bundle_failed_says_to_abandon_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def request(client: Client, method: str, path: str, **kwargs: Any) -> Any:
        return {**OUTGOING, "state": "failed", "error": "IL-6 ELISA's bundle is too big."}

    monkeypatch.setattr(Client, "request", request)
    assert main(["move", "start", "--reason", "r"]) == 1
    assert f"iki move abandon {MOVE}" in capsys.readouterr().err


def folder_of(tmp_path: Path) -> Path:
    folder = tmp_path / "alex-move"
    folder.mkdir()
    (folder / "move.json").write_text(json.dumps(MANIFEST))
    (folder / "move.json.sig").write_text("c2lnbmVk\n")
    for project in MANIFEST["projects"]:
        (folder / project["bundle"]["file"]).write_bytes(b"bundle")  # type: ignore[index]
    return folder


def test_importing_a_move_sends_its_bundles_and_shows_each_plan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = folder_of(tmp_path)
    (tmp_path / "people.csv").write_text(
        "source,target\nalex@home.example.org,arivera@example.org\n"
    )
    # Each archive is checked against its upload's SHA-256 before it's sent.
    bundle_sha = transfer.sha256_of(folder / MANIFEST["projects"][0]["bundle"]["file"])  # type: ignore[index]

    def request(client: Client, method: str, path: str, **kwargs: Any) -> Any:
        if (method, path) == ("POST", "/move-imports"):
            body = kwargs["json"]
            assert body["team"] == TEAM
            assert body["signature"] == "c2lnbmVk"
            assert body["names"] == {"il-6-elisa": "IL-6 ELISA (Alex)"}
            assert body["people_mapping"]["name"] == "people.csv"
            uploads = [
                {
                    "bundle_import": f"{s[:-1]}f",
                    "source_project": s,
                    "sha256": bundle_sha,
                    "parts": [{"number": 1, "size": 6, "url": "https://store.example.org/p"}],
                }
                for s in (KINASE, ELISA)
            ]
            return {**incoming("importing"), "uploads": uploads}
        assert (method, path) == ("GET", f"/move-imports/{MOVE}")
        move = incoming()
        plan = move["projects"][0]["bundle_import"]["plan"]
        plan["problems"] = ["plate.zip exceeds the destination scan limit."]
        plan["applicable"] = False
        move["projects"][1]["bundle_import"]["plan"]["warnings"] = [
            "reads.bam has an existing scan decision."
        ]
        return move

    sent: list[str] = []
    monkeypatch.setattr(Client, "request", request)
    monkeypatch.setattr(transfer, "send_archive", lambda api, made, path: sent.append(path.name))
    code = main(
        [
            "move",
            "import",
            str(folder),
            "--team",
            TEAM,
            "--name",
            "il-6-elisa=IL-6 ELISA (Alex)",
            "--people-mapping",
            str(tmp_path / "people.csv"),
        ]
    )
    assert code == 0
    assert len(sent) == 2
    out = capsys.readouterr().out
    assert "Plasmid preps -> Plasmid preps: pending" in out
    assert out.count("This project will require reasons for corrections.") == 1
    assert "Problem: plate.zip exceeds the destination scan limit." in out
    assert "Note: reads.bam has an existing scan decision." in out
    assert "Outside references: 1 (0 here, 1 arriving with the move)" in out
    assert f"iki move apply {MOVE} --plan {PLAN}" in out


def test_a_moves_mapping_is_changed_for_all_its_projects_and_the_plans_shown_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "people.csv").write_text(
        "source,target\nalex@home.example.org,arivera@example.org\n"
    )
    calls: list[tuple[str, str]] = []

    def request(client: Client, method: str, path: str, **kwargs: Any) -> Any:
        calls.append((method, path))
        if method == "PUT":
            assert kwargs["json"]["name"] == "people.csv"
            assert kwargs["json"]["csv"].startswith("source,target\n")
        return incoming()

    monkeypatch.setattr(Client, "request", request)
    code = main(["move", "people", MOVE, "--mapping", str(tmp_path / "people.csv")])
    assert code == 0
    assert calls[0] == ("PUT", f"/move-imports/{MOVE}/people-mapping")
    out = capsys.readouterr().out
    assert "People mapped by people.csv (1 line)" in out
    assert f"iki move apply {MOVE} --plan {PLAN}" in out

    calls.clear()
    assert main(["move", "people", MOVE, "--remove"]) == 0
    assert calls[0] == ("DELETE", f"/move-imports/{MOVE}/people-mapping")


def test_a_changed_plan_applies_nothing_and_says_to_review_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def request(client: Client, method: str, path: str, **kwargs: Any) -> Any:
        raise Conflict(409, "A plan changed.", code="stale_plan")

    monkeypatch.setattr(Client, "request", request)
    assert main(["move", "apply", MOVE, "--plan", PLAN, "--reason", "Alex joins"]) == 1
    assert "nothing was applied" in capsys.readouterr().err


def test_applying_a_move_says_how_to_end_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def request(client: Client, method: str, path: str, **kwargs: Any) -> Any:
        if method == "POST":
            assert kwargs["json"] == {"plan": PLAN, "reason": "Alex joins"}
            return incoming("applying")
        return incoming("complete")

    monkeypatch.setattr(Client, "request", request)
    assert main(["move", "apply", MOVE, "--plan", PLAN, "--reason", "Alex joins"]) == 0
    assert f"iki move receipt {MOVE}" in capsys.readouterr().out


def test_the_receipt_ends_the_move_where_its_from(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    receipt = {"kind": "MoveReceipt", "move": MOVE, "complete": True, "projects": []}
    ended = {
        **OUTGOING,
        "state": "ended",
        "finished_at": "2026-12-11T17:00:00Z",
        "finished_by": {"name": "Alex Rivera"},
        "finish_reason": "Everything is on the institute's Iki",
    }

    def request(client: Client, method: str, path: str, **kwargs: Any) -> Any:
        if method == "GET":
            assert path == f"/move-imports/{MOVE}/receipt"
            return receipt
        assert path == f"/moves/{MOVE}/end"
        assert kwargs["json"]["receipt"] == receipt
        return ended

    monkeypatch.setattr(Client, "request", request)
    to = tmp_path / "receipt.json"
    assert main(["move", "receipt", MOVE, "--to", str(to)]) == 0
    assert f"iki move end {MOVE} --receipt receipt.json" in capsys.readouterr().out
    code = main(["move", "end", MOVE, "--receipt", str(to), "--reason", "All there"])
    assert code == 0
    out = capsys.readouterr().out
    assert "no longer read-only" in out and "Ended by Alex Rivera" in out


def test_status_finds_the_move_on_either_deployment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def request(client: Client, method: str, path: str, **kwargs: Any) -> Any:
        if path.startswith("/move-imports"):
            raise NotFound(404, "No such move.")
        return OUTGOING

    monkeypatch.setattr(Client, "request", request)
    assert main(["move", "status", MOVE]) == 0
    assert f"Move {MOVE} from here: ready" in capsys.readouterr().out
    assert main(["move", "status", MOVE, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "ready"


def test_importing_a_bundle_shows_its_plan_and_how_to_apply_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = tmp_path / "plasmid-preps.iki-bundle.tar.gz"
    bundle.write_bytes(b"bundle")
    planned = {
        **incoming()["projects"][0]["bundle_import"],
        "planned_at": "2026-12-11T17:02:03.123456+00:00",
        "plan": {**plan(), "warnings": ["plate.zip may be used without a scan."]},
    }

    def request(client: Client, method: str, path: str, **kwargs: Any) -> Any:
        if method == "POST":
            assert kwargs["json"]["sha256"] == transfer.sha256_of(bundle)
            return {**planned, "state": "uploading", "parts": []}
        return planned

    monkeypatch.setattr(Client, "request", request)
    monkeypatch.setattr(transfer, "send_archive", lambda api, made, path: None)
    assert main(["bundle", "import", str(bundle), "--project", KINASE]) == 0
    out = capsys.readouterr().out
    assert "Entities: 4 new, 0 updated, 0 here already, 0 in conflict; 9 revisions added" in out
    assert f"--planned-at {planned['planned_at']}" in out
    assert "Note: plate.zip may be used without a scan." in out


GUIDE = (
    Path(__file__).resolve().parents[2] / "docs/guides/move-a-personal-iki-to-your-labs-server.md"
)
FENCE = re.compile(r"^\s*```bash\n(.*?)^\s*```", re.S | re.M)


def test_each_iki_command_in_the_move_guide_parses() -> None:
    """The guide runs the command line as it is: each `iki` command parses with its options."""
    parser = build_parser()
    seen = set()
    for block in FENCE.findall(GUIDE.read_text(encoding="utf-8")):
        for line in re.sub(r"\\\n\s*", " ", block).splitlines():
            words = shlex.split(line.strip())
            if not words or words[0] != "iki":
                continue
            args = parser.parse_args(words[1:])
            assert args.handler is not None, words
            seen.add(" ".join(words[1:3]))
    assert {"move start", "move import", "move apply", "move receipt", "move end"} <= seen
    assert "move abandon" in seen and "move status" in seen
