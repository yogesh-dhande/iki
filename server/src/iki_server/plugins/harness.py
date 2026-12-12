"""The deployment path shared by plugin author tests."""

import io
import os
import re
from urllib.parse import urlsplit


class HarnessError(Exception):
    """The scratch deployment could not be prepared."""


def deploy(log: io.StringIO) -> None:
    """Migrates and syncs, as a deploy does: one database role, so no grants."""
    from django.db import connection

    from iki_server.entities import constraints, narrowings
    from iki_server.plugins import sync
    from iki_server.plugins.deploy import DeployError, migrate_deployment

    expected = urlsplit(os.environ["IKI_HARNESS_DATABASE_URL"]).path.removeprefix("/")
    if re.fullmatch(r"iki_(?:records|upgrade)_[0-9a-f]{8}", expected) is None:
        raise HarnessError("The test server needs the name of its scratch database.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        actual = cursor.fetchone()
    if actual != (expected,):
        raise HarnessError("The test server did not connect to the scratch database.")
    try:
        report = migrate_deployment(log)
    except (DeployError, constraints.Clash, narrowings.Unfit) as error:
        raise HarnessError(f"The deploy refused it: {error}") from None
    except Exception as error:
        raise HarnessError(f"A migration failed: {type(error).__name__}: {error}") from None
    log.write("".join(f"{line}\n" for line in sync.describe(report.synced)))
