"""Run the Automate Iki programs, including their command-line parsing (ADR 0429)."""

import json
import runpy
import sys
import time
from io import BytesIO, TextIOWrapper
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx2
import pytest
from org_world import World
from real_server import Server
from test_run_batches import weights
from test_run_results import done, output
from test_sdk import sdk, server, world
from test_workers import worker

from iki_server.accounts import service_accounts
from iki_server.oauth import services
from iki_server.org.models import ProjectMembership, ProjectRole
from iki_server.webhooks import signing

__all__ = ["sdk", "server", "world"]
ROOT = Path(__file__).resolve().parents[2]


def program(name: str, *args: str) -> None:
    path = ROOT / "examples/automate_iki" / f"{name}.py"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "argv", [str(path), *args])
        runpy.run_path(str(path), run_name="__main__")


@pytest.mark.django_db(transaction=True)
def test_service_job(
    world: World,
    server: Server,
    sdk: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    admin = world.users["org_admin"]
    account = service_accounts.create("Assay reader", "", by=admin)
    ProjectMembership.objects.create(project=world.project, user=account, role=ProjectRole.EDITOR)
    grant = services.create_credential(account, "Assay", ["read", "write", "run"], by=admin)
    monkeypatch.setenv("IKI_ISSUER", server.url)
    monkeypatch.setenv("IKI_CLIENT_ID", grant.client.client_id)
    monkeypatch.setenv("IKI_CLIENT_SECRET", grant.secret)
    send = httpx2.Client.send
    keys: list[str] = []
    scopes: list[str] = []
    revisions: list[str] = []
    cursors: list[str | None] = []
    batch_pages = []
    pod = worker(world)
    runs: list[str] = []

    def observe(client: httpx2.Client, request: httpx2.Request, **options: Any) -> httpx2.Response:
        path = request.url.path
        if path == "/oauth/token/":
            scopes.append(parse_qs(request.content.decode())["scope"][0])
        if path == "/api/v1/entities" and request.method == "POST":
            keys.append(request.headers["Idempotency-Key"])
            if len(keys) == 1:
                return httpx2.Response(429, headers={"Retry-After": "0"})
            if len(keys) == 2:
                return httpx2.Response(409, json={"code": "in_progress", "detail": "In progress"})
        if request.method == "PATCH":
            revisions.append(request.headers["If-Match"])
            if len(revisions) == 1:
                # Another writer advances the revision on an unrelated field.
                change = client.build_request(
                    "PATCH",
                    path,
                    headers={
                        "Authorization": request.headers["Authorization"],
                        "If-Match": revisions[0],
                    },
                    json={"values": {"description": "Control"}, "reason": "Classify"},
                )
                send(client, change).raise_for_status()
        if path == "/api/v1/entities/search":
            cursors.append(json.loads(request.content).get("cursor"))
        if path == "/api/v1/runs" and "batch" in request.url.params:
            batch_pages.append(request.url.params["batch"])
        response = send(client, request, **options)
        if path.endswith("/runs/batch"):
            assert response.status_code == 201, response.text
            runs.extend(item["hrid"] for item in response.json()["runs"])
            # The backend packs these two protein calculations into one worker job.
            job = pod.lease().json()
            result = done(pod, job, output(updates=weights(job, 1234.5, 1002.4)))
            assert result["run_status"] == "succeeded"
        return response

    monkeypatch.setattr(httpx2.Client, "send", observe)
    args = (
        str(world.project.pk),
        "plate-7",
        "MKVLEICLK",
        "ABL1 kinase",
        "--type",
        "acme/protein.Protein",
    )
    program("register", *args)
    first = capsys.readouterr().out.strip()
    assert first.startswith("PRT-")
    assert revisions == ['"1"', '"2"']
    program("register", *args)
    assert capsys.readouterr().out.strip() == first
    assert keys == ["plate-7"] * 4
    program("register", args[0], "plate-8", "MKWVTFISL", "ABL2 kinase", *args[4:])
    second = capsys.readouterr().out.strip()
    program("proteins", world.project.slug, "kinase", "--limit", "1", *args[4:])
    assert {row.split()[0] for row in capsys.readouterr().out.splitlines()} == {first, second}
    assert len(cursors) == 2 and cursors[0] is None and cursors[1]
    program(
        "batch", world.project.slug, first, second, "--action", "acme/protein.compute_properties"
    )
    assert len(runs) == 2 and len(batch_pages) == 1
    assert capsys.readouterr().out.splitlines() == [f"{ref} succeeded" for ref in runs]
    program("stream", runs[0])
    assert scopes == ["read write"] * 3 + ["read", "read write run", "read"]
    assert capsys.readouterr().out.strip() == f"{runs[0]} succeeded"


@pytest.mark.parametrize("cause", ["disconnect", "signed_out", "401", "expires"])
def test_stream_reads_after_ready_reconnect_and_resync(
    monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    from examples.automate_iki.stream import follow

    states = iter(["queued", "running", "succeeded"])
    calls = []
    grants = 0
    now = 1000.0

    def serve(request: httpx2.Request) -> httpx2.Response:
        nonlocal now, grants
        if request.url.path == "/oauth/token/":
            assert request.headers["Authorization"].startswith("Basic ")
            assert parse_qs(request.content.decode())["scope"] == ["read"]
            grants += 1
            return httpx2.Response(200, json={"access_token": f"token-{grants}", "expires_in": 60})
        calls.append(request.url.path)
        assert request.headers["Authorization"] == f"Bearer token-{grants}"
        if request.url.path.endswith("/events"):
            events = "event: ready\ndata: {}\n\n"
            if len(calls) == 1:
                if cause == "signed_out":
                    events += "event: signed_out\ndata: {}\n\n"
                if cause == "expires":
                    now += 59
            elif cause == "401" and len(calls) == 3:
                return httpx2.Response(401)
            else:
                events += "event: resync\ndata: {}\n\n"
            return httpx2.Response(200, headers={"Content-Type": "text/event-stream"}, text=events)
        if cause == "expires":
            assert grants == 2
        return httpx2.Response(200, json={"hrid": "RUN-1", "status": next(states)})

    monkeypatch.setattr(time, "monotonic", lambda: now)
    monkeypatch.setattr(time, "sleep", lambda _delay: None)
    with httpx2.Client(
        base_url="https://example.test", transport=httpx2.MockTransport(serve)
    ) as client:
        follow(client, "RUN-1", httpx2.BasicAuth("pipeline", "secret"))
    path = "/api/v1/runs/RUN-1"
    streams = [path + "/events"] * (2 if cause == "401" else 1)
    assert calls == [path + "/events", path, *streams, path, path]
    assert grants == (1 if cause == "disconnect" else 2)


def test_receive_signed_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old, new = signing.new_secret(), signing.new_secret()
    monkeypatch.setenv("IKI_WEBHOOK_SECRET", old)
    body = b'{"type": "run.ended"}\n'
    path = tmp_path / "headers.json"

    def deliver(payload: bytes, age: int = 0) -> None:
        headers = signing.headers([new, old], "message-7", int(time.time()) - age, body)
        path.write_text(json.dumps(headers))
        monkeypatch.setattr(sys, "stdin", TextIOWrapper(BytesIO(payload)))
        program("webhook", str(path))

    deliver(body)
    assert capsys.readouterr().out.strip() == "message-7 run.ended"
    with pytest.raises(ValueError, match="signature"):
        deliver(body.strip())
    with pytest.raises(ValueError, match="timestamp"):
        deliver(body, age=301)
