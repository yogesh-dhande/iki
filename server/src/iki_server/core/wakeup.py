"""A wake-up shared by threads or by tasks on one event loop."""

import asyncio
import threading
from collections.abc import Callable


class Wakeup[E: threading.Event | asyncio.Event]:
    """Sample before checking the database, then sleep on that generation's event.

    A wake advances the generation and releases everyone who already went to sleep.
    Those still checking see the change when asking for the event. Each waiter keeps
    its own sample. Only the short bookkeeping steps hold the lock.
    """

    def __init__(self, make_event: Callable[[], E]) -> None:
        self._make_event = make_event
        self._lock = threading.Lock()
        self._generation = 0
        self._event: E | None = None

    def sample(self) -> int:
        with self._lock:
            return self._generation

    def event(self, seen: int) -> E | None:
        """The event to wait for, or None to check again immediately."""
        with self._lock:
            if seen != self._generation:
                return None
            if self._event is None:
                self._event = self._make_event()
            return self._event

    def wake(self) -> None:
        with self._lock:
            self._generation += 1
            if self._event is not None:
                self._event.set()
                self._event = None
