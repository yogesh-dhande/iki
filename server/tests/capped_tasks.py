"""Run the actual task process under a hard memory limit in Scale."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from capped_server import capped_server
from django.conf import settings
from host_containers import HostContainer
from iki_test_plugins import ensure_built
from real_server import app_role, server_env

# Keep the tighter import budget even on installations that need room for a
# second Django process when issuing invitations.
LIMIT = 512 * 1024**2


@contextmanager
def capped_tasks(root: Path, *, limit: int = LIMIT) -> Iterator[HostContainer]:
    """Run the task runner with the test deployment's plugins and storage.

    The test services listen on the runner's loopback. Mount the environment read-only,
    leave the interpreter's bytecode cache off, and give the runner only the test role.
    """
    with app_role() as role:
        env = server_env(
            role,
            root,
            PYTHONPATH=str(ensure_built()),
            IKI_COMPUTE_FILE=os.environ["IKI_COMPUTE_FILE"],
            IKI_SECRET_KEY=settings.SECRET_KEY,
            IKI_FILES_BUCKET=settings.IKI_FILES_BUCKET,
            IKI_FILES_PREFIX=settings.IKI_FILES_PREFIX,
            IKI_FILES_ENDPOINT_URL=settings.IKI_FILES_ENDPOINT_URL,
        )
        env["IKI_PUBLIC_URL"] = f"http://127.0.0.1:{env['IKI_PORT']}"
        with capped_server(env, ["tasks", "--health-port", "0"], limit=limit) as runner:
            yield runner
