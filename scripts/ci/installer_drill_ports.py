"""Plan the loopback listeners together, including all parallel installer guests."""

import errno
import socket
import sys
from collections.abc import Iterable
from contextlib import ExitStack
from secrets import SystemRandom

# SeaweedFS opens a second listener 10,000 above each service's HTTP port.
GRPC = ("master", "volume", "filer", "http-first", "http-second")
LISTENERS = (
    *GRPC,
    "https-first",
    "https-second",
    "mail-tls",
    "mail-tls-api",
    "mail-plain",
    "mail-plain-api",
    "postgres-17",
    "postgres-18",
    "postgres-new",
    "exchange",
    "mirror",
    "mirror-server",
    "mirror-personal",
    "mirror-external-17",
    "mirror-external-18",
)


def allocate(candidates: Iterable[int]) -> dict[str, int]:
    """Hold every successful bind until the whole plan fits, including derived ports."""
    choices = iter(candidates)
    ports = {}
    with ExitStack() as held:
        for name in LISTENERS:
            for port in choices:
                numbers = (port, port + 10000) if name in GRPC else (port,)
                if numbers[-1] > 65535:
                    continue
                with ExitStack() as attempt:
                    try:
                        for number in numbers:
                            sock = attempt.enter_context(socket.socket())
                            sock.bind(("127.0.0.1", number))
                    except OSError as exc:
                        if exc.errno == errno.EADDRINUSE:
                            continue
                        raise
                    held.enter_context(attempt.pop_all())
                ports[name] = port
                break
            else:
                raise RuntimeError(f"No free installer drill port for {name}")
    return ports


if __name__ == "__main__":
    # Keep even the gRPC listeners below Linux's default ephemeral range.
    for service, number in allocate(SystemRandom().sample(range(10000, 22768), 512)).items():
        sys.stdout.write(f"{service} {number}\n")
