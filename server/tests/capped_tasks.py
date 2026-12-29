"""Run the actual task process under a hard memory limit in Scale."""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from conftest import POSTGRES_IMAGE
from django.conf import settings
from host_containers import HostContainer
from iki_test_plugins import ensure_built
from real_server import app_role, server_env

# Keep the tighter import budget even on installations that need room for a
# second Django process when issuing invitations.
LIMIT = 512 * 1024**2


@contextmanager
def capped_tasks(root: Path, *, limit: int = LIMIT) -> Iterator[HostContainer]:
    """Use the pinned test image as a Linux filesystem for this checkout's interpreter.

    The test services listen on the runner's loopback. Mount the environment read-only,
    leave the interpreter's bytecode cache off, and give the runner only the test role.
    """
    checkout = Path.cwd()
    python = Path(sys.base_prefix)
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
        runner = HostContainer(POSTGRES_IMAGE).with_kwargs(
            mem_limit=limit,
            memswap_limit=limit,
            working_dir=str(checkout),
            user=f"{os.getuid()}:{os.getgid()}",
            entrypoint=sys.executable,
        )
        runner.with_command(["-B", "-m", "iki_server.manage", "tasks", "--health-port", "0"])
        # uv can link .venv/bin/python through a minor-version alias.
        mounts = {checkout, python}
        executable = Path(sys.executable)
        if executable.is_symlink() and (target := executable.readlink()).is_absolute():
            mounts.add(target.parent.parent)
        for path in mounts:
            runner.with_volume_mapping(path, str(path))
        compute = Path(env["IKI_COMPUTE_FILE"]).absolute()
        if not compute.is_relative_to(checkout):
            runner.with_volume_mapping(compute, str(compute))
        for key, value in env.items():
            if key.startswith(("IKI_", "DJANGO_", "OTEL_")) or key in {
                "PYTHONPATH",
                "AWS_ACCESS_KEY_ID",
                "AWS_SECRET_ACCESS_KEY",
            }:
                runner.with_env(key, value)
        runner.with_env("HOME", "/tmp")  # noqa: S108 - private to this container.
        with runner:
            container = runner.get_wrapped_container()
            container.reload()
            config = container.attrs["HostConfig"]
            assert config["Memory"] == config["MemorySwap"] == limit
            rc, limits = runner.exec(
                ["cat", "/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.swap.max"]
            )
            assert rc == 0 and limits.splitlines() == [str(limit).encode(), b"0"], limits
            yield runner
            rc, value = runner.exec(["cat", "/sys/fs/cgroup/memory.peak"])
            assert rc == 0, value
            peak = int(value)
            print(  # noqa: T201 - report measured headroom in the Scale job
                f"Task container peak {peak / 1024**2:.1f} MiB, "
                f"{(limit - peak) / 1024**2:.1f} MiB free at peak"
            )
            assert 0 < peak <= limit
