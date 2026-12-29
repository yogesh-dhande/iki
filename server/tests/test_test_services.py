"""The test services and their external alternatives, and the containers tests start."""

import ast
import subprocess
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import host_containers
import pytest
from conftest import POSTGRES_IMAGE, SEAWEEDFS_IMAGE, _postgres_server, _seaweedfs_server
from host_containers import HostContainer

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("server", "constructor", "image", "external"),
    [
        (
            _postgres_server,
            "host_containers.HostContainer",
            POSTGRES_IMAGE,
            "IKI_TEST_DATABASE_URL",
        ),
        (
            lambda _: _seaweedfs_server(),
            "host_containers.HostContainer",
            SEAWEEDFS_IMAGE,
            "IKI_TEST_S3_URL",
        ),
    ],
)
def test_container_start_failure(
    server: Callable[[pytest.Config], AbstractContextManager[str]],
    pytestconfig: pytest.Config,
    constructor: str,
    image: str,
    external: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("daemon unavailable")

    monkeypatch.setattr(constructor, unavailable)
    monkeypatch.setenv(external, "http://provided.example")
    with server(pytestconfig) as url:
        assert url == "http://provided.example"
    monkeypatch.delenv(external)
    with pytest.raises(RuntimeError, match="daemon unavailable") as failed, server(pytestconfig):
        pytest.fail("an unavailable test container was reported as ready")
    notes = " ".join(getattr(failed.value, "__notes__", []))
    assert f"docker pull {image}" in notes and external in notes


@pytest.mark.parametrize("run", ["ordinary", "--scale", "--performance", "recovery"])
def test_only_ordinary_tests_skip_syncing_their_throwaway_database(
    run: str, pytestconfig: pytest.Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("IKI_TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("IKI_TEST_RECOVERY_DATABASE_URL", raising=False)
    if run == "recovery":
        monkeypatch.setenv("IKI_TEST_RECOVERY_DATABASE_URL", "postgres://standby")
    for option in ("scale", "performance"):
        monkeypatch.setattr(pytestconfig.option, option, run == f"--{option}")
    with (
        patch("host_containers.HostContainer") as postgres,
        _postgres_server(pytestconfig),
    ):
        command = postgres.call_args.kwargs["command"]
    assert ("fsync=off" in command) == (run == "ordinary")
    assert ("full_page_writes=off" in command) == (run == "ordinary")
    assert "synchronous_commit" not in command


@pytest.mark.django_db
def test_a_flush_leaves_the_rows_every_deployment_has() -> None:
    """A transactional test's flush empties every table, then sends post_migrate: the rows
    data migrations made are made again for the tests after it on the worker. Without the
    usage journal's, the deployment has no ID (ADR 0380). This test's own rolls back."""
    from django.core.management.sql import emit_post_migrate_signal

    from iki_server.core.models import UsageJournal
    from iki_server.oauth.models import Client

    UsageJournal.objects.all().delete()
    Client.objects.filter(client_id="iki-cli").delete()
    emit_post_migrate_signal(verbosity=0, interactive=False, db="default")
    assert UsageJournal.objects.filter(pk=1).exists()
    assert Client.objects.filter(client_id="iki-cli", first_party=True).exists()


#: The one file that starts a container another way, and why. The Slurm cluster's
#: configuration, which the dev cluster's copy shares, names its node by its hostname and its
#: daemons by their fixed ports, so it keeps Docker's bridge. ``make check-slurm`` runs that
#: file alone, in one process (``-p no:xdist``), with no browser beside it.
OWN_NETWORK = {"server/tests/test_slurm_e2e.py"}


def test_every_container_the_tests_start_is_on_the_hosts_network() -> None:
    """A container on a bridge brings an interface when it starts and takes it away when it
    stops, and the browser tests on other workers then lose the requests they have in flight
    (net::ERR_NETWORK_CHANGED). The tests start containers through host_containers only."""
    helper = Path(host_containers.__file__).resolve().relative_to(ROOT).as_posix()
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "*.py"],  # noqa: S607
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split("\0")  # fmt: skip
    found = []
    for name in filter(None, tracked):
        path = ROOT / name
        if "tests" not in path.parts or name in {helper, *OWN_NETWORK} or not path.is_file():
            continue
        text = path.read_text()
        if "testcontainers" not in text and "docker" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            elif isinstance(node, ast.List | ast.Tuple):
                words = [e.value for e in node.elts[:2] if isinstance(e, ast.Constant)]
                if (
                    words[:1] == ["docker"]
                    and words[1:]
                    and words[1] in {"run", "create", "compose"}
                ):
                    found.append(f"{name}:{node.lineno}")
                continue
            else:
                continue
            # Waiting for a container's logs is all the tests may take from it.
            if any(
                module.split(".")[0] == "testcontainers"
                and module != "testcontainers.core.wait_strategies"
                for module in modules
            ):
                found.append(f"{name}:{node.lineno}")
    assert not found, f"Start test containers with host_containers.HostContainer: {found}"


def test_pinned_images_use_the_digest_for_lookup_pull_and_start() -> None:
    repository = "registry.example:5000/iki/service"
    digest = POSTGRES_IMAGE.split("@")[1]
    pinned = f"{repository}@{digest}"
    with (
        patch("testcontainers.core.container.DockerClient") as docker,
        patch("host_containers._start_reaper"),
        patch("host_containers.DockerContainer.start") as start,
        patch("host_containers.ImageNotFound", LookupError),
    ):
        client = docker.return_value.client
        client.images.get.side_effect = LookupError("cold cache")
        client.api.pull.return_value = [{"status": "complete"}]
        container = HostContainer(f"{repository}:release@{digest}")
        container.start()
        client.images.get.assert_called_once_with(pinned)
        client.api.pull.assert_called_once_with(repository, tag=digest, stream=True, decode=True)
        assert container.image == pinned
        start.assert_called_once()

        client.images.get.side_effect = None
        client.api.pull.reset_mock()
        container.start()
        client.api.pull.assert_not_called()


def test_only_a_missing_attestation_during_commit_gets_two_more_pulls() -> None:
    missing = (
        'failed commit on ref "attestation-sha256:05a86a1c": commit failed: rename '
        "content/ingest/5e44959b/data content/blobs/sha256/05a86a1c: no such file or directory"
    )
    with (
        patch("testcontainers.core.container.DockerClient") as docker,
        patch("host_containers.ImageNotFound", LookupError),
        patch("host_containers.time.sleep") as wait,
    ):
        client = docker.return_value.client
        client.images.get.side_effect = LookupError("cold cache")
        pull = client.api.pull
        container = HostContainer(POSTGRES_IMAGE)
        pull.return_value = [{"error": "registry unavailable"}]
        with pytest.raises(RuntimeError, match="registry unavailable"):
            container._prepare_image()
        pull.assert_called_once()
        wait.assert_not_called()

        pull.reset_mock()
        pull.return_value = [{"error": missing}]
        with pytest.raises(RuntimeError, match="failed commit"):
            container._prepare_image()
        assert pull.call_count == 3 and wait.call_count == 2

        pull.reset_mock()
        pull.side_effect = [[{"error": missing}], [{"status": "complete"}]]
        container._prepare_image()
        assert pull.call_count == 2


def test_a_test_container_shares_the_hosts_network() -> None:
    (port,) = host_containers.free_ports(1)
    container = HostContainer(
        POSTGRES_IMAGE,
        command=f"-c listen_addresses=127.0.0.1 -c port={port}",
        env={"POSTGRES_PASSWORD": "iki"},
    )
    with container:
        settings = container.get_wrapped_container().attrs["HostConfig"]
        assert settings["NetworkMode"] == "host"
    with pytest.raises(ValueError, match="free_ports"):
        HostContainer(POSTGRES_IMAGE).with_exposed_ports(5432).start()
