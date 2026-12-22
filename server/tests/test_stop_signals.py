"""Exercise shutdown in a child so a stuck handler can never hang pytest."""

import faulthandler
import select
import signal
import socket
import subprocess
import sys
import threading
from unittest.mock import patch

import django
import psycopg
import pytest


@pytest.mark.parametrize("command", ["tasks", "provision"])
def test_stop_at_the_start_of_a_wait(command: str) -> None:
    result = subprocess.run(  # noqa: S603 - this test in its own interpreter
        [sys.executable, __file__, command],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _interrupt(command: str, signum: signal.Signals, *, twice: bool) -> None:
    from iki_server.runs.management.commands import provision
    from iki_server.tasks import runner

    real_select = select.select
    real_wait = threading.Condition.wait
    sent = False

    def send() -> None:
        nonlocal sent
        assert not sent
        sent = True
        signal.raise_signal(signum)
        if twice:
            signal.raise_signal(signum)

    def before_sleep(
        readers: list[int], writes: list[int], errors: list[int], timeout: float | None
    ) -> tuple[list[int], list[int], list[int]]:
        # The last check of the stop flag has passed. Only a readable socket
        # can wake this call, even though the handler has already returned.
        if twice:
            # Interrupt a wait with its condition locked, then immediately
            # enter select. A second signal must also be harmless.
            threading.Event().wait(0)
        else:
            send()
        ready = real_select(readers, writes, errors, timeout)
        assert ready[0]
        return ready

    def under_lock(condition: threading.Condition, timeout: float | None = None) -> bool:
        # If a command waits on an Event, interrupt it on entry to Condition.wait,
        # while Event.wait still owns the lock that Event.set would need.
        send()
        return real_wait(condition, timeout)

    faulthandler.dump_traceback_later(3, exit=True)
    try:
        with (
            patch.object(select, "select", before_sleep),
            patch.object(threading.Condition, "wait", under_lock),
        ):
            if command == "tasks":
                tasks = runner.Runner(queues=[])
                with patch.object(tasks, "start"), patch.object(tasks, "stop") as stop:
                    tasks.serve(grace=17, health_port=None)
                    stop.assert_called_once_with(17)
            else:
                with patch.object(
                    provision, "listen_connection", side_effect=psycopg.OperationalError
                ):
                    provision.Loop([]).serve()
        assert sent
    finally:
        faulthandler.cancel_dump_traceback_later()


def test_shutdown_wait_restores_the_process_and_closes_both_sockets() -> None:
    from iki_server.core.shutdown import stop_signals

    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    old_reader, old_writer = socket.socketpair()
    with old_reader, old_writer:
        old_writer.setblocking(False)
        previous = signal.set_wakeup_fd(old_writer.fileno())
        try:
            reader, writer = socket.socketpair()
            with (
                pytest.raises(RuntimeError, match="startup"),
                patch.object(socket, "socketpair", return_value=(reader, writer)),
                stop_signals() as stop,
            ):
                for sock in (reader, writer):
                    assert not sock.get_inheritable()
                    assert not sock.getblocking()
                writer.send(b"x")  # A wakeup for an unrelated signal.
                stop.wait(0)
                assert not stop.requested
                with pytest.raises(BlockingIOError):
                    reader.recv(1)
                raise RuntimeError("startup")
            assert reader.fileno() == writer.fileno() == -1
            assert signal.set_wakeup_fd(-1) == old_writer.fileno()
            assert all(signal.getsignal(sig) == old for sig, old in handlers.items())
        finally:
            signal.set_wakeup_fd(previous)


@pytest.mark.django_db(transaction=True)
def test_the_provisioner_waits_for_its_tier_or_shutdown() -> None:
    from iki_server.core.shutdown import stop_signals
    from iki_server.runs import queue
    from iki_server.runs.management.commands.provision import Loop
    from iki_server.tasks.runner import listen_connection

    loop = Loop([])
    loop.tiers = {"container"}
    with listen_connection() as conn, stop_signals() as stop:
        real_wait = stop.wait
        pending = iter(["vm", "container"])

        def notify(timeout: float, *, readable: int) -> None:
            assert readable == conn.fileno()
            queue.notify(next(pending))
            real_wait(timeout, readable=readable)

        def run_round() -> None:
            if rounds.call_count == 2:
                stop.requested = True

        with (
            patch.object(stop, "wait", side_effect=notify) as waits,
            patch.object(loop, "_round", side_effect=run_round) as rounds,
        ):
            loop._lead(conn, stop)
        assert waits.call_count == rounds.call_count == 2


if __name__ == "__main__":
    django.setup()
    for sig in (signal.SIGTERM, signal.SIGINT):
        _interrupt(sys.argv[1], sig, twice=False)
        _interrupt(sys.argv[1], sig, twice=True)
