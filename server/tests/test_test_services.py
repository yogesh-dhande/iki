"""The test services and their external alternatives."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any
from unittest.mock import patch

import pytest
from conftest import POSTGRES_IMAGE, SEAWEEDFS_IMAGE, _postgres_server, _seaweedfs_server


@pytest.mark.parametrize(
    ("server", "constructor", "image", "external"),
    [
        (
            _postgres_server,
            "testcontainers.community.postgres.PostgresContainer",
            POSTGRES_IMAGE,
            "IKI_TEST_DATABASE_URL",
        ),
        (
            lambda _: _seaweedfs_server(),
            "testcontainers.core.container.DockerContainer",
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
        patch("testcontainers.community.postgres.PostgresContainer") as postgres,
        _postgres_server(pytestconfig),
    ):
        command = postgres.return_value.with_command.call_args.args[0]
    assert ("fsync=off" in command) == (run == "ordinary")
    assert ("full_page_writes=off" in command) == (run == "ordinary")
    assert "synchronous_commit" not in command


@pytest.mark.django_db
def test_a_flush_leaves_the_rows_every_deployment_has() -> None:
    """A transactional test's flush empties every table, then sends post_migrate: the rows
    data migrations made are made again for the tests after it on the worker. Without the
    usage journal's, this deployment's ID is new at each read, and a bundle exported in a
    transaction that rolls back isn't from here (ADR 0380). This test's own rolls back."""
    from django.core.management.sql import emit_post_migrate_signal

    from iki_server.core.models import UsageJournal
    from iki_server.oauth.models import Client

    UsageJournal.objects.all().delete()
    Client.objects.filter(client_id="iki-cli").delete()
    emit_post_migrate_signal(verbosity=0, interactive=False, db="default")
    assert UsageJournal.objects.filter(pk=1).exists()
    assert Client.objects.filter(client_id="iki-cli", first_party=True).exists()
