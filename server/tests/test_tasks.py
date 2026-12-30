"""The background task queue: Django's Tasks framework on Postgres, and its runner."""

import json
import signal
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import task_fixtures
from django.db import DatabaseError, connection, transaction
from django.tasks import TaskResultStatus, task_backends
from django.tasks.exceptions import InvalidTask, TaskResultDoesNotExist
from django.tasks.signals import task_started
from django.utils import timezone
from real_server import answer, app_role, run_tasks, server_env
from structlog.testing import capture_logs
from task_fixtures import (
    add,
    attempt_number,
    flaky,
    give_up,
    long_flaky,
    long_past_ten,
    long_wait,
    never_ending,
    ordinary,
    retry_in_an_hour,
    touch,
    urgent,
)

from iki_server.files import instrument_collection
from iki_server.runs import budgets as runs_budgets
from iki_server.runs import demand as worker_demand
from iki_server.runs import imports as runs_imports
from iki_server.runs import queue as runs_queue
from iki_server.runs import scan_waits as runs_scan_waits
from iki_server.runs import setups as runs_setups
from iki_server.runs import triggers as runs_triggers
from iki_server.runs import workflows as runs_workflows
from iki_server.runs.models import WorkerProof
from iki_server.spreadsheets import services as spreadsheets
from iki_server.tasks import housekeeping
from iki_server.tasks import runner as runner_module
from iki_server.tasks.backend import CHANNEL, IkiTask, PostgresBackend, load_task
from iki_server.tasks.models import TaskRecord
from iki_server.tasks.runner import Runner, backoff, listen_connection
from iki_server.usage import attempts as usage_attempts
from iki_server.usage import storage as usage_storage

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _calls() -> Iterator[list[Any]]:
    task_fixtures.CALLS.clear()
    task_fixtures.RELEASE.clear()
    yield task_fixtures.CALLS
    task_fixtures.RELEASE.set()
    task_fixtures.CALLS.clear()


def runner() -> Runner:
    return Runner(queues=["default"])


def due(result_id: str) -> None:
    """Makes a waiting retry due now."""
    TaskRecord.objects.filter(pk=result_id).update(run_after=timezone.now())


def test_the_default_backend_is_postgres() -> None:
    assert isinstance(task_backends["default"], PostgresBackend)
    assert isinstance(add, IkiTask)


def test_enqueued_tasks_are_stored_until_a_runner_takes_them() -> None:
    result = add.enqueue(2, 3)
    record = TaskRecord.objects.get(pk=result.id)
    assert record.task_path == "task_fixtures.add"
    assert (record.args, record.kwargs, record.status) == ([2, 3], {}, TaskResultStatus.READY)
    assert task_fixtures.CALLS == []

    assert runner().run_ready() == 1
    assert task_fixtures.CALLS == [("add", 2, 3)]
    result.refresh()
    assert result.status == TaskResultStatus.SUCCESSFUL
    assert result.return_value == 5
    assert result.attempts == 1
    assert result.finished_at is not None


def test_tasks_belong_to_the_transaction_that_enqueued_them() -> None:
    with pytest.raises(RuntimeError), transaction.atomic():
        add.enqueue(1, 1)
        raise RuntimeError("the change failed")
    assert not TaskRecord.objects.exists()


def test_arguments_must_be_json() -> None:
    with pytest.raises(TypeError):
        add.enqueue(object(), 1)  # type: ignore[arg-type]
    assert not TaskRecord.objects.exists()


def test_failing_tasks_are_retried_with_backoff_up_to_their_limit() -> None:
    result = flaky.enqueue(fail_times=5)
    run = runner()

    assert run.run_ready() == 1
    record = TaskRecord.objects.get(pk=result.id)
    assert record.status == TaskResultStatus.READY
    assert record.attempts == 1
    # The first retry waits about 30 seconds, so it isn't due yet.
    assert record.run_after > timezone.now() + timedelta(seconds=20)
    assert run.run_ready() == 0

    due(result.id)
    run.run_ready()
    due(result.id)
    run.run_ready()
    result.refresh()
    assert result.status == TaskResultStatus.FAILED
    assert result.attempts == 3
    assert [e.exception_class_path for e in result.errors] == ["builtins.ConnectionError"] * 3
    assert "the far end hung up" in result.errors[-1].traceback


def test_a_retry_that_succeeds_keeps_the_earlier_errors() -> None:
    result = flaky.enqueue(fail_times=1)
    run = runner()
    run.run_ready()
    due(result.id)
    run.run_ready()
    result.refresh()
    assert result.status == TaskResultStatus.SUCCESSFUL
    assert result.return_value == "done"
    assert len(result.errors) == 1


def test_tasks_can_choose_when_to_retry_or_give_up() -> None:
    later, never = retry_in_an_hour.enqueue(), give_up.enqueue()
    runner().run_ready()

    record = TaskRecord.objects.get(pk=later.id)
    assert record.status == TaskResultStatus.READY
    assert record.run_after > timezone.now() + timedelta(minutes=59)

    never.refresh()
    assert never.status == TaskResultStatus.FAILED
    assert never.attempts == 1
    assert never.errors[0].exception_class_path == "iki_server.tasks.backend.GiveUp"


def test_tasks_can_see_which_attempt_this_is() -> None:
    result = attempt_number.enqueue()
    runner().run_ready()
    result.refresh()
    assert result.return_value == 1


def test_backoff_doubles_up_to_an_hour() -> None:
    assert timedelta(seconds=24) <= backoff(1) <= timedelta(seconds=36)
    assert timedelta(seconds=48) <= backoff(2) <= timedelta(seconds=72)
    assert backoff(30) <= timedelta(hours=1.2)


def test_higher_priority_runs_first_and_deferred_tasks_wait() -> None:
    ordinary.enqueue("first in")
    urgent.enqueue("jumps the queue")
    ordinary.using(run_after=timezone.now() + timedelta(hours=1)).enqueue("tomorrow")
    runner().run_ready()
    assert task_fixtures.CALLS == [("urgent", "jumps the queue"), ("ordinary", "first in")]
    assert TaskRecord.objects.filter(status=TaskResultStatus.READY).count() == 1


def test_only_declared_tasks_run_never_arbitrary_functions() -> None:
    # A row naming any other function, written by whoever could write to the
    # table, mustn't run it.
    for path in ("task_fixtures.not_a_task", "os.system", "no.such.module"):
        TaskRecord.objects.create(task_path=path, queue_name="default", args=["id"])
        with pytest.raises(InvalidTask):
            load_task(path)
    runner().run_ready()
    assert task_fixtures.CALLS == []
    assert set(TaskRecord.objects.values_list("status", flat=True)) == {TaskResultStatus.FAILED}


def test_results_can_be_looked_up_by_id() -> None:
    result = add.enqueue(1, 2)
    found = task_backends["default"].get_result(result.id)
    assert found.task.func is add.func
    assert found.status == TaskResultStatus.READY
    for missing in (str(uuid.uuid4()), "not-an-id"):
        with pytest.raises(TaskResultDoesNotExist):
            task_backends["default"].get_result(missing)


def test_long_is_checked_when_tasks_are_declared() -> None:
    from iki_server.tasks import task

    with pytest.raises(InvalidTask):
        task(long="yes")(add.func)  # type: ignore[call-overload]


def test_attempt_limits_are_checked_when_tasks_are_declared() -> None:
    from iki_server.tasks import task

    for bad in (0, 21, 2.5):
        with pytest.raises(InvalidTask):
            task(max_attempts=bad)(add.func)  # type: ignore[arg-type]


# --- Leases -------------------------------------------------------------------


def test_running_attempts_keep_their_lease() -> None:
    result = add.enqueue(1, 1)
    run = runner()
    record = run.claim()
    assert record is not None
    TaskRecord.objects.filter(pk=record.pk).update(lease_expires_at=timezone.now())
    assert record.lease_token is not None
    run.running.add((record.pk, record.lease_token))
    run.renew_leases()
    renewed = TaskRecord.objects.get(pk=result.id).lease_expires_at
    assert renewed is not None
    assert renewed > timezone.now() + timedelta(seconds=50)


def test_attempts_whose_runner_died_go_back_to_the_queue() -> None:
    result = flaky.enqueue(fail_times=0)
    crashed = runner()
    assert crashed.claim() is not None
    TaskRecord.objects.filter(pk=result.id).update(lease_expires_at=timezone.now())
    assert Runner.recover_expired() == 1

    record = TaskRecord.objects.get(pk=result.id)
    assert record.status == TaskResultStatus.READY
    assert record.errors[0]["exception_class_path"] == "iki_server.tasks.backend.LeaseExpired"
    assert crashed.worker_id in record.errors[0]["traceback"]

    due(result.id)
    other = runner()
    other.run_ready()
    result.refresh()
    assert result.status == TaskResultStatus.SUCCESSFUL
    assert result.worker_ids == [crashed.worker_id, other.worker_id]


def test_a_dead_runner_at_the_attempt_limit_fails_the_task() -> None:
    result = add.enqueue(1, 1)
    assert runner().claim() is not None
    TaskRecord.objects.filter(pk=result.id).update(lease_expires_at=timezone.now())
    Runner.recover_expired()
    result.refresh()
    assert result.status == TaskResultStatus.FAILED


@pytest.mark.django_db(transaction=True)
def test_a_housekeeping_sweep_that_fails_doesnt_keep_the_others_from_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[str] = []

    def sweep(name: str, ended: int = 0) -> Any:
        def run() -> int:
            ran.append(name)
            if name == "jobs":
                raise RuntimeError("a bug in the jobs' sweep")
            return ended

        return run

    sweeps = {
        (runs_queue, "recover_expired"): "jobs",
        (runs_setups, "recover_expired"): "setups",
        (runs_scan_waits, "recover"): "scan_waits",
        (usage_attempts, "collect"): "usage_attempts",
        (usage_storage, "tick"): "usage_storage",
        (runs_workflows, "recover"): "workflows",
        (runs_triggers, "tick"): "tick",
        (runs_triggers, "recover"): "triggers",
        (instrument_collection, "quiet_rules"): "instrument_collection",
        (runs_imports, "recover"): "imports",
        (spreadsheets, "recover"): "spreadsheets",
        (runs_budgets, "send_alerts"): "budgets",
    }
    for (module, name), label in sweeps.items():
        monkeypatch.setattr(module, name, sweep(label, ended=2 if label == "setups" else 0))
    monkeypatch.setattr(housekeeping, "candidates", lambda sweeps: (False, sweeps))
    housekeeper = runner()
    housekeeper.last_workflows = housekeeper.last_budgets = float("-inf")
    with capture_logs() as logs:
        housekeeper.housekeep()
    assert ran == list(sweeps.values())
    (failed,) = [e for e in logs if e["log_level"] == "error"]
    assert (failed["event"], failed["sweep"]) == ("housekeeping_sweep_failed", "jobs_recovered")
    assert {"event": "setups_recovered", "count": 2, "log_level": "info"} in logs


@pytest.mark.django_db(transaction=True)
def test_housekeeping_rechecks_after_a_failed_guard_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failed(_sweeps: Any) -> None:
        raise DatabaseError("the connection was lost")

    monkeypatch.setattr(housekeeping, "candidates", failed)
    WorkerProof.objects.create(pk="spent", expires_at=timezone.now())
    run = runner()
    run.last_workflows = float("-inf")
    with capture_logs() as logs:
        run.housekeep()
    assert any(e["event"] == "housekeeping_candidates_failed" for e in logs)
    assert not WorkerProof.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_staggered_runners_each_check_for_new_work() -> None:
    first, second = runner(), runner()
    first.last_workflows = second.last_workflows = float("-inf")
    result = flaky.enqueue(fail_times=0)
    assert first.claim() is not None
    WorkerProof.objects.create(pk="first", expires_at=timezone.now())
    first.housekeep()
    assert not WorkerProof.objects.exists()
    assert TaskRecord.objects.get(pk=result.id).status == TaskResultStatus.RUNNING
    TaskRecord.objects.filter(pk=result.id).update(lease_expires_at=timezone.now())
    WorkerProof.objects.create(pk="later", expires_at=timezone.now())
    second.housekeep()
    assert not WorkerProof.objects.exists()
    assert TaskRecord.objects.get(pk=result.id).status == TaskResultStatus.READY


def test_a_runner_that_lost_its_lease_cant_record_an_outcome() -> None:
    result = add.enqueue(1, 1)
    slow = runner()
    stale = slow.claim()
    assert stale is not None
    # Its lease runs out, and another runner takes the task over...
    TaskRecord.objects.filter(pk=result.id).update(
        status=TaskResultStatus.READY, lease_token=None, attempts=0
    )
    current = runner().claim()
    assert current is not None
    # ...then the first runner finishes. Its outcome is ignored (fencing).
    slow.run(stale)
    record = TaskRecord.objects.get(pk=result.id)
    assert record.status == TaskResultStatus.RUNNING
    assert record.lease_token == current.lease_token


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("finish_old_first", [True, False])
def test_each_attempt_releases_only_its_own_renewal(
    finish_old_first: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = runner()
    result = attempt_number.enqueue()
    entered = [threading.Event(), threading.Event()]
    finish = [threading.Event(), threading.Event()]

    def started(sender: Any, *, task_result: Any) -> None:
        index = task_result.attempts - 1
        entered[index].set()
        assert finish[index].wait(20)

    def execute(record: TaskRecord) -> None:
        try:
            run.run(record)
        finally:
            connection.close()

    monkeypatch.setattr(task_started, "send", started)
    row = TaskRecord.objects.filter(pk=result.id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            original = run.claim()
            assert original is not None
            old = pool.submit(execute, original)
            assert entered[0].wait(5)
            row.update(lease_expires_at=timezone.now() - timedelta(seconds=1))
            assert run.recover_expired() == 1
            due(result.id)
            replacement = run.claim()
            assert replacement is not None and replacement.lease_token != original.lease_token
            current = pool.submit(execute, replacement)
            assert entered[1].wait(5)
            if finish_old_first:
                finish[0].set()
                old.result(timeout=5)
            before = timezone.now() + timedelta(seconds=1)
            row.update(lease_expires_at=before)
            run.renew_leases()
            renewed = row.get()
            assert renewed.lease_token == replacement.lease_token
            assert renewed.lease_expires_at is not None and renewed.lease_expires_at > before
            finish[1].set()
            current.result(timeout=5)
            if not finish_old_first:
                run.renew_leases()
                assert row.get().lease_expires_at is None
                finish[0].set()
                old.result(timeout=5)
        finally:
            for event in finish:
                event.set()
    assert not run.running
    result.refresh()
    assert (result.status, result.return_value) == (TaskResultStatus.SUCCESSFUL, 2)


@pytest.mark.django_db(transaction=True)
def test_renewals_continue_during_a_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    run = Runner(queues=["default"], concurrency=1)
    sweeping = threading.Event()
    renewed = threading.Event()
    release = threading.Event()

    def sweep() -> None:
        sweeping.set()
        release.wait(10)

    def renew() -> None:
        if sweeping.is_set():
            renewed.set()

    monkeypatch.setattr(runner_module, "HOUSEKEEPING_EVERY", 0.05)
    monkeypatch.setattr(run, "housekeep", sweep)
    monkeypatch.setattr(run, "renew_leases", renew)
    with running(run):
        try:
            assert sweeping.wait(5)
            assert renewed.wait(5)
        finally:
            release.set()


@pytest.mark.parametrize("stopping", [False, True])
def test_two_idle_threads_remember_a_wake_during_their_claim(
    monkeypatch: pytest.MonkeyPatch, stopping: bool
) -> None:
    run = runner()
    checked = threading.Barrier(3, timeout=5)
    release = threading.Event()
    rechecked = threading.Barrier(3, timeout=5)
    local = threading.local()

    def empty(*, long: bool) -> None:
        if not hasattr(local, "looked"):
            local.looked = True
            checked.wait()
            release.wait(10)
        else:
            rechecked.wait()

    monkeypatch.setattr(runner_module, "POLL_EVERY", 60.0)
    monkeypatch.setattr(run, "claim", empty)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(run._work, long=False) for _ in range(2)]
        try:
            checked.wait()
            if stopping:
                run.stop(grace=0)
            else:
                run.wake()
            release.set()
            if stopping:
                for thread in pending:
                    thread.result(timeout=5)
            else:
                rechecked.wait()
        finally:
            release.set()
            run.stop(grace=0)
        for thread in pending:
            thread.result(timeout=5)


# --- Long tasks leave room for short ones -------------------------------------


def eventually(true: Callable[[], bool], within: float = 10) -> None:
    deadline = time.monotonic() + within
    while not true():
        assert time.monotonic() < deadline, "it never happened"
        time.sleep(0.02)


def states(task: Any) -> list[str]:
    found = TaskRecord.objects.filter(task_path=task.module_path).order_by("run_after")
    return list(found.values_list("status", flat=True))


@contextmanager
def running(*runners: Runner) -> Iterator[None]:
    """The runners, claiming until the block ends. What they still hold is let go."""
    for each in runners:
        each.start()
    try:
        yield
    finally:
        task_fixtures.RELEASE.set()
        assert [each.stop(grace=10) for each in runners] == [[]] * len(runners)


@pytest.mark.parametrize(("threads", "long"), [(1, 1), (2, 1), (3, 1), (4, 2), (5, 2), (64, 32)])
def test_half_of_a_runners_threads_but_at_least_one_take_long_tasks(
    threads: int, long: int
) -> None:
    assert Runner(queues=[], concurrency=threads).long_threads == long


def test_a_thread_that_leaves_long_tasks_takes_the_best_of_the_rest() -> None:
    now = timezone.now()
    long_wait.using(priority=20, run_after=now - timedelta(hours=1)).enqueue("best of all")
    ordinary.using(run_after=now - timedelta(minutes=2)).enqueue("third")
    ordinary.using(run_after=now - timedelta(minutes=3)).enqueue("second")
    urgent.enqueue("first")
    run = runner()
    taken = []
    while (record := run.claim(long=False)) is not None:
        taken.append(record.args[0])
    assert taken == ["first", "second", "third"]
    # What it left has no lease and no attempt, and is the next that any thread takes.
    left = TaskRecord.objects.get(task_path=long_wait.module_path)
    assert (left.status, left.attempts, left.lease_token) == (TaskResultStatus.READY, 0, None)
    assert run.claim() == left


@pytest.mark.django_db(transaction=True)
def test_short_tasks_start_at_once_while_long_ones_wait_for_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only a notification can explain a quick start, not a poll.
    monkeypatch.setattr(runner_module, "POLL_EVERY", 60.0)
    run = Runner(queues=["default"], concurrency=4)
    for n in range(6):
        long_wait.enqueue(str(n))
    with running(run):
        eventually(lambda: len(run.running) == 2)
        for n in range(5):
            result = ordinary.enqueue(str(n))
            eventually(lambda: TaskRecord.objects.get(pk=result.id).finished_at is not None, 5)  # noqa: B023
        # The oldest two have the two threads long tasks may take. The rest hold nothing.
        assert states(long_wait) == ["RUNNING"] * 2 + ["READY"] * 4
        assert not TaskRecord.objects.filter(status="READY", lease_token__isnull=False).exists()
        task_fixtures.RELEASE.set()
        eventually(lambda: set(states(long_wait)) == {"SUCCESSFUL"})


@pytest.mark.django_db(transaction=True)
def test_a_long_task_starts_however_much_short_work_keeps_coming() -> None:
    # Always more short work waiting than there are threads.
    for _ in range(12):
        never_ending.enqueue()
    run = Runner(queues=["default"], concurrency=4)
    with running(run):
        eventually(lambda: states(never_ending).count("SUCCESSFUL") > 20)
        long_wait.enqueue("its turn")
        eventually(lambda: states(long_wait) == ["RUNNING"])
        assert "READY" in states(never_ending)


@pytest.mark.django_db(transaction=True)
def test_a_runner_with_one_thread_runs_everything_in_order() -> None:
    task_fixtures.RELEASE.set()
    ordinary.enqueue("1")
    long_wait.enqueue("2")
    ordinary.enqueue("3")
    long_wait.enqueue("4")
    urgent.enqueue("0")
    with running(Runner(queues=["default"], concurrency=1)):
        eventually(lambda: len(task_fixtures.CALLS) == 5)
    assert [label for _, label in task_fixtures.CALLS] == ["0", "1", "2", "3", "4"]


@pytest.mark.django_db(transaction=True)
def test_every_runner_keeps_threads_for_short_tasks() -> None:
    runners = [Runner(queues=["default"], concurrency=2) for _ in range(2)]
    for n in range(5):
        long_wait.enqueue(str(n))
    with running(*runners):
        eventually(lambda: [len(each.running) for each in runners] == [1, 1])
        result = add.enqueue(1, 2)
        eventually(lambda: TaskRecord.objects.get(pk=result.id).finished_at is not None)
        assert states(long_wait) == ["RUNNING"] * 2 + ["READY"] * 3


def test_a_long_task_that_comes_back_is_still_long() -> None:
    failed, lost = long_flaky.enqueue(), long_wait.enqueue("its runner died")
    run = runner()
    first, second = run.claim(), run.claim()
    assert first is not None
    assert second is not None
    run.run(first)
    TaskRecord.objects.filter(pk=lost.id).update(lease_expires_at=timezone.now())
    assert Runner.recover_expired() == 1
    due(failed.id)
    due(lost.id)

    assert run.claim(long=False) is None
    task_fixtures.RELEASE.set()
    assert run.run_ready() == 2
    for result in (failed, lost):
        result.refresh()
        assert (result.status, result.attempts) == (TaskResultStatus.SUCCESSFUL, 2)


@pytest.mark.django_db(transaction=True)
def test_a_thread_with_only_long_tasks_waiting_sleeps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_module, "POLL_EVERY", 60.0)
    looked: list[bool] = []
    claim = Runner.claim

    def counted(self: Runner, *, long: bool = True) -> TaskRecord | None:
        looked.append(long)
        return claim(self, long=long)

    monkeypatch.setattr(Runner, "claim", counted)
    for n in range(3):
        long_wait.enqueue(str(n))
    run = Runner(queues=["default"], concurrency=2)
    with running(run):
        eventually(lambda: len(run.running) == 1)
        time.sleep(1.5)
        # As it starts, and as the listener does: never again until something is enqueued.
        assert looked.count(False) <= 2


@pytest.mark.parametrize("long", [True, False])
@pytest.mark.parametrize("mostly", [long_wait, ordinary])
def test_claims_read_a_deep_queue_in_its_indexs_order(mostly: Any, long: bool) -> None:
    few = ordinary if mostly is long_wait else long_wait
    TaskRecord.objects.bulk_create(
        [
            TaskRecord(
                task_path=task.module_path,
                queue_name="default",
                args=["deep"],
                long_running=task is long_wait,
            )
            for task, count in ((mostly, 100_000), (few, 10))
            for _ in range(count)
        ],
        batch_size=5_000,
    )
    claims: list[tuple[str, Any]] = []

    def keep(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if "SKIP LOCKED" in sql:
            claims.append((sql, params))
        return execute(sql, params, many, context)

    with connection.cursor() as cursor:
        cursor.execute("ANALYZE iki_task")
    with connection.execute_wrapper(keep):
        record = runner().claim(long=long)
    assert record is not None
    assert record.task_path == (mostly if long else ordinary).module_path
    ((sql, params),) = claims
    with connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN {sql}", params)
        plan = "\n".join(line for (line,) in cursor.fetchall())
    index = "iki_task_ready" if long else "iki_task_ready_short"
    assert f"Index Scan using {index} on iki_task" in plan, plan
    assert "Sort" not in plan, plan


@pytest.mark.django_db(transaction=True)
def test_only_ready_tasks_stay_in_the_queues_indexes() -> None:
    add.enqueue(1, 2)
    task_fixtures.RELEASE.set()
    long_wait.enqueue("done soon")
    ordinary.using(run_after=timezone.now() + timedelta(hours=1)).enqueue("later")
    long_wait.using(run_after=timezone.now() + timedelta(hours=1)).enqueue("later")
    assert runner().run_ready() == 2
    with connection.cursor() as cursor:
        cursor.execute("VACUUM ANALYZE iki_task")
        cursor.execute(
            "SELECT relname, reltuples FROM pg_class WHERE relname LIKE 'iki_task_ready%%'"
        )
        assert dict(cursor.fetchall()) == {"iki_task_ready": 2, "iki_task_ready_short": 1}


def test_a_task_is_long_when_its_declaration_or_its_rule_says_so() -> None:
    ordinary.enqueue("never")
    long_wait.enqueue("always")
    long_past_ten.enqueue(size=9)
    long_past_ten.using(priority=5).enqueue(10)
    found = TaskRecord.objects.order_by("enqueued_at").values_list("long_running", flat=True)
    assert list(found) == [False, True, False, True]


def test_a_rule_that_fails_enqueues_nothing() -> None:
    with pytest.raises(TypeError):
        long_past_ten.enqueue("not a size")  # type: ignore[arg-type]
    assert not TaskRecord.objects.exists()


# --- The runner, running ----------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_enqueueing_wakes_idle_runners_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    # Polling is slowed right down, so only the notification can explain a quick start.
    monkeypatch.setattr(runner_module, "POLL_EVERY", 30.0)
    run = Runner(queues=["default"], concurrency=2)
    run.start()
    try:
        # Wait until the runner listens before enqueueing.
        deadline = time.monotonic() + 10
        with listen_connection() as probe:
            while time.monotonic() < deadline:
                row = probe.execute(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() "
                    "AND application_name = 'iki-server-listen' AND query LIKE 'LISTEN%%'"
                ).fetchone()
                if row and row[0] >= 1:
                    break
                time.sleep(0.05)
        time.sleep(0.2)  # Let the idle threads start waiting.
        started = time.monotonic()
        result = add.enqueue(4, 5)
        while time.monotonic() - started < 10:
            result.refresh()
            if result.is_finished:
                break
            time.sleep(0.05)
        assert result.status == TaskResultStatus.SUCCESSFUL
        assert time.monotonic() - started < 5
        assert run.alive()
    finally:
        assert run.stop(grace=5) == []


@pytest.mark.django_db(transaction=True)
def test_a_lost_wake_still_reaches_a_slot_that_can_run_the_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Both listeners are disconnected. Only the shared poll can find the work.
    monkeypatch.setattr(Runner, "_listen", lambda self: self.stopping.wait(20))
    monkeypatch.setattr(runner_module, "POLL_EVERY", 0.1)
    first, second = runner(), runner()
    idle = {r.worker_id: threading.Barrier(r.concurrency + 1, timeout=10) for r in (first, second)}
    wait = Runner._wait
    local = threading.local()

    def waiting(self: Runner, seen: int) -> None:
        if not hasattr(local, "idle"):
            local.idle = True
            idle[self.worker_id].wait()
        wait(self, seen)

    monkeypatch.setattr(Runner, "_wait", waiting)
    with running(first):
        idle[first.worker_id].wait()
        with running(second):
            idle[second.worker_id].wait()
            result = long_wait.enqueue("missed")
            eventually(lambda: states(long_wait) == ["RUNNING"], 5)
            assert TaskRecord.objects.get(pk=result.id).attempts == 1


@pytest.mark.django_db(transaction=True)
def test_enqueueing_notifies_when_the_transaction_commits() -> None:
    with listen_connection() as conn:
        conn.execute(f"LISTEN {CHANNEL}")
        with transaction.atomic():
            add.enqueue(1, 1)
            assert list(conn.notifies(timeout=0.3)) == []
        notified = list(conn.notifies(timeout=2, stop_after=1))
    assert [n.payload for n in notified] == ["default"]


def _get(port: int, path: str) -> tuple[int, dict[str, Any]]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=2) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        with error:
            return error.code, json.loads(error.read())


@pytest.mark.django_db(transaction=True)
def test_the_runner_process_runs_tasks_answers_probes_and_stops_on_sigterm(tmp_path: Path) -> None:
    with app_role() as role:
        env = server_env(role, tmp_path, IKI_TASKS_CONCURRENCY="2")
        with run_tasks(env) as runner:
            status, body = answer(f"{runner.url}/healthz/ready")
            assert status == 200, body
            assert json.loads(body)["checks"]["database_role"] == "ok"
            status, body = answer(f"{runner.url}/healthz/live")
            assert (status, json.loads(body)) == (200, {"status": "ok"})
            assert answer(f"{runner.url}/elsewhere")[0] == 404

            proof = tmp_path / "ran"
            touch.enqueue(str(proof))
            ran_by = time.monotonic() + 30
            while not proof.exists():
                assert time.monotonic() < ran_by, "the task never ran"
                time.sleep(0.1)

            stopped = time.monotonic()
            runner.process.send_signal(signal.SIGTERM)
            assert runner.process.wait(timeout=15) == 0
            assert time.monotonic() - stopped < 10
    lines = [json.loads(line) for line in runner.output if line.startswith("{")]
    events = [line["event"] for line in lines]
    assert "task_runner_started" in events
    assert "task_succeeded" in events
    assert "task_runner_stopped" in events


def test_worker_demand_is_private_and_a_database_failure_is_not_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = Runner(queues=["default"])
    path = "/worker-demand/v1/backend"

    def unavailable(*args: Any) -> int:
        raise DatabaseError("database unavailable")

    with runner_module.HealthServer.start(runner, 0) as server:
        try:
            assert _get(server.server_port, path) == (404, {"status": "not_found"})
            runner.backend_pool = ({}, [])
            monkeypatch.setattr(worker_demand, "backend_demand", unavailable)
            assert _get(server.server_port, path) == (503, {"status": "unavailable"})
        finally:
            server.shutdown()


@pytest.mark.parametrize("last_tick", ["last_renewal", "last_housekeeping"])
def test_runner_liveness_requires_both_periodic_threads(last_tick: str) -> None:
    run = runner()
    assert run.alive()
    setattr(run, last_tick, time.monotonic() - 5 * runner_module.HOUSEKEEPING_EVERY)
    assert not run.alive()


def test_health_answers_unavailable_when_the_runner_is_stuck() -> None:
    run = Runner(queues=["default"])
    run._threads.append(threading.Thread(target=lambda: None))  # never started: not alive
    assert run.alive() is False


def test_maintenance_deletes_finished_tasks_after_their_keep_time() -> None:
    from io import StringIO

    from django.core.management import call_command

    now = timezone.now()

    def finished(status: str, days_ago: int) -> TaskRecord:
        return TaskRecord.objects.create(
            task_path="task_fixtures.add",
            queue_name="default",
            status=status,
            finished_at=now - timedelta(days=days_ago),
        )

    kept = [
        finished(TaskResultStatus.SUCCESSFUL, 6),
        finished(TaskResultStatus.FAILED, 29),
        TaskRecord.objects.create(task_path="task_fixtures.add", queue_name="default"),
    ]
    finished(TaskResultStatus.SUCCESSFUL, 8)
    finished(TaskResultStatus.FAILED, 31)
    out = StringIO()
    call_command("maintain", stdout=out)
    assert ", 2 finished task(s) and 0 old webhook deliveries," in out.getvalue()
    assert set(TaskRecord.objects.values_list("pk", flat=True)) == {r.pk for r in kept}


def test_a_database_error_in_a_task_is_safe_on_retry_and_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from django.db import IntegrityError

    marker = "LAB-PRIVATE-TASK"
    result = flaky.enqueue(fail_times=0)

    def fail(*args: Any, **kwargs: Any) -> None:
        try:
            raise IntegrityError(marker)
        except IntegrityError as error:
            raise RuntimeError(f"Saving failed: {error}") from error

    monkeypatch.setattr(type(flaky), "call", fail)
    with capture_logs() as logs:
        for _ in range(3):
            due(result.id)
            runner().run_ready()
    result.refresh()
    assert result.status == TaskResultStatus.FAILED
    assert len(result.errors) == 3
    assert all("database" in item.traceback for item in result.errors)
    assert marker not in str((logs, TaskRecord.objects.get(pk=result.id).errors))
    assert {"task_failed", "task_will_retry"} <= {event["event"] for event in logs}
