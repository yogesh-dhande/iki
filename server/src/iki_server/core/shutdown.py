"""Interruptible waits for the main thread of a long-running command."""

import select
import signal
import socket
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from types import FrameType


class StopSignals:
    def __init__(self, reader: socket.socket) -> None:
        self._reader = reader
        self.requested = False

    def _request(self, signum: int, frame: FrameType | None) -> None:
        # A handler can interrupt the main thread while it holds any of its locks.
        self.requested = True

    def wait(self, timeout: float | None = None, *, readable: int | None = None) -> None:
        """Wait for shutdown, an optional deadline, or a database notification."""
        deadline = None if timeout is None else time.monotonic() + timeout
        readers = [self._reader.fileno()]
        if readable is not None:
            readers.append(readable)
        while not self.requested:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            ready, _, _ = select.select(readers, [], [], remaining)
            if not ready or readable in ready:
                return
            # Other signals also write to the wakeup fd. Drain them without
            # restarting the timeout or treating them as a shutdown request.
            self._reader.recv(4096)


@contextmanager
def stop_signals() -> Iterator[StopSignals]:
    """Keep a stop signal readable even if it arrives just before select sleeps."""
    reader, writer = socket.socketpair()
    with reader, writer, ExitStack() as restore:
        reader.setblocking(False)
        writer.setblocking(False)
        stop = StopSignals(reader)
        previous = signal.set_wakeup_fd(writer.fileno(), warn_on_full_buffer=False)
        restore.callback(signal.set_wakeup_fd, previous)
        for signum in (signal.SIGTERM, signal.SIGINT):
            handler = signal.signal(signum, stop._request)
            restore.callback(signal.signal, signum, handler)
        yield stop
