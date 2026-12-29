"""The containers tests start, on this machine's own network, with no interface of their own.

Chromium watches the machine's network interfaces. When one appears or goes, it fails the
requests it has in flight, even ones to 127.0.0.1 (net::ERR_NETWORK_CHANGED), and a browser
test's page is left without its scripts. A container on a Docker bridge brings an interface
(its veth) when it starts and takes it away when it stops, so one that a test starts while
other workers run browser tests breaks their pages. Every test container shares the host's
network instead, so nothing comes or goes. Its program listens on 127.0.0.1, on ports picked
free on this machine (``free_ports``), which the caller passes to it.

testcontainers' reaper (Ryuk), which removes a process's containers once the process has gone
however it ended, always runs on a bridge, so this module starts its own on the host's network.
``test_test_services`` checks that every container in the tests is started here.
"""

from __future__ import annotations

import atexit
import socket
import time
from contextlib import ExitStack
from typing import Self

from docker.errors import ImageNotFound  # type: ignore[import-untyped]
from testcontainers.core.config import testcontainers_config
from testcontainers.core.container import DockerContainer
from testcontainers.core.labels import LABEL_SESSION_ID, SESSION_ID

# The reaper below replaces testcontainers' own.
testcontainers_config.ryuk_disabled = True

#: This process's connection to its reaper, open until the process exits.
_REAPER: list[socket.socket] = []


def free_ports(count: int) -> list[int]:
    """Distinct TCP ports that nothing on 127.0.0.1 listens on now."""
    with ExitStack() as held:
        sockets = [held.enter_context(socket.socket()) for _ in range(count)]
        for each in sockets:
            each.bind(("127.0.0.1", 0))
        return [int(each.getsockname()[1]) for each in sockets]


def _attestation_rename_failed(error: str) -> bool:
    # Docker 29.1.3 hit this containerd commit error on a single cold PgBouncer pull
    # with one process and one caller. Limit retries to this missing ingest file.
    return (
        'failed commit on ref "attestation-sha256:' in error
        and "commit failed: rename " in error
        and "/ingest/" in error
        and "/blobs/" in error
        and error.endswith(": no such file or directory")
    )


class HostContainer(DockerContainer):
    """A container on the host's network, removed when it stops or once this process ends."""

    def _prepare_image(self) -> None:
        """Use the same immutable reference for inspection, pull and container creation."""
        tagged, separator, digest = self.image.partition("@")
        if not separator:
            return
        # Keep a registry's port when dropping the human-readable tag.
        registry, slash, name = tagged.rpartition("/")
        repository = registry + slash + name.partition(":")[0]
        self.image = f"{repository}@{digest}"
        client = self.get_docker_client().client
        try:
            client.images.get(self.image)
        except ImageNotFound:
            pass
        else:
            return

        # Docker can report a registry error in the progress stream after HTTP 200.
        # Read it here so the failure names the cause at the point of the pull.
        for attempt in range(3):
            events = client.api.pull(repository, tag=digest, stream=True, decode=True)
            error = next((event["error"] for event in events if event.get("error")), None)
            if not error:
                return
            if attempt == 2 or not _attestation_rename_failed(error):
                raise RuntimeError(f"Could not pull {self.image}: {error}")
            time.sleep(attempt + 1)

    def start(self) -> Self:
        if self.ports or self._network is not None:
            raise ValueError(
                f"{self.image} would need a network of its own: have its program listen "
                "on 127.0.0.1 on free_ports() instead"
            )
        self._prepare_image()
        _start_reaper()
        self._kwargs = {**self._kwargs, "network": "host"}
        return super().start()


def _start_reaper() -> None:
    """Starts this process's reaper, the first time it starts a container.

    Ryuk removes the containers labelled with this process's session once its connection
    has been closed for ``ryuk_reconnection_timeout`` (10 seconds): when the process ends."""
    if _REAPER:
        return
    (port,) = free_ports(1)
    config = testcontainers_config
    (
        DockerContainer(config.ryuk_image)
        .with_name(f"iki-test-reaper-{SESSION_ID}")
        .with_env("RYUK_PORT", str(port))
        .with_env("RYUK_RECONNECTION_TIMEOUT", config.ryuk_reconnection_timeout)
        .with_volume_mapping(config.ryuk_docker_socket, "/var/run/docker.sock", "rw")
        .with_kwargs(network="host", privileged=config.ryuk_privileged, auto_remove=True)
        .start()
    )
    deadline = time.monotonic() + 30
    while True:
        try:
            connection = socket.create_connection(("127.0.0.1", port), timeout=5)
            break
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)
    _REAPER.append(connection)
    atexit.register(connection.close)
    connection.sendall(f"label={LABEL_SESSION_ID}={SESSION_ID}\n".encode())
    answer = connection.recv(4)
    if answer != b"ACK\n":
        raise RuntimeError(f"The test containers' reaper answered {answer!r}")
