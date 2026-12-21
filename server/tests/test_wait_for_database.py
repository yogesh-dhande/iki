from unittest import mock

import pytest
from django.core.management import CommandError, call_command
from django.db import connections

# The command closes and reopens its connection, which needs real transactions.
pytestmark = pytest.mark.django_db(transaction=True)


def test_returns_once_the_database_answers() -> None:
    call_command("wait_for_database", "--timeout", "5")


def test_retries_until_the_database_comes_up() -> None:
    real_cursor = type(connections["default"]).cursor
    calls = {"n": 0}

    def flaky_cursor(self: object) -> object:
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("starting up")
        return real_cursor(self)  # type: ignore[arg-type]

    with mock.patch.object(type(connections["default"]), "cursor", flaky_cursor):
        call_command("wait_for_database", "--timeout", "60", "--interval", "0.01")
    assert calls["n"] == 3


def test_gives_up_after_the_timeout() -> None:
    with (
        mock.patch.object(
            type(connections["default"]), "cursor", side_effect=RuntimeError("password=x")
        ),
        pytest.raises(CommandError, match="not reachable after 0s") as excinfo,
    ):
        call_command("wait_for_database", "--timeout", "0", "--interval", "0.01")
    assert "password" not in str(excinfo.value)


def test_unsupported_major_is_refused_without_retry() -> None:
    with (
        mock.patch.object(type(connections["default"]), "cursor") as cursor,
        pytest.raises(CommandError, match=r"PostgreSQL 16.*17 and 18"),
    ):
        cursor.return_value.__enter__.return_value.fetchone.return_value = (160012,)
        call_command("wait_for_database", "--timeout", "0")


def test_migration_refuses_an_unsupported_major_before_waiting_for_the_app_role() -> None:
    from iki_server.plugins.management.commands import migrate_deployment

    with (
        mock.patch.object(type(connections["default"]), "cursor") as cursor,
        mock.patch.object(migrate_deployment, "wait_for") as wait_for,
        pytest.raises(CommandError, match=r"PostgreSQL 16.*17 and 18"),
    ):
        cursor.return_value.__enter__.return_value.fetchone.return_value = (160012,)
        call_command("migrate_deployment", "--operator", "Ada", "--role", "iki_app")
    wait_for.assert_not_called()
