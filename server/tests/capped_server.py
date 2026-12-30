"""Run an Iki server process with a hard memory limit and swap disabled."""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from conftest import POSTGRES_IMAGE
from host_containers import HostContainer


@contextmanager
def capped_server(
    env: dict[str, str],
    command: list[str],
    *,
    limit: int,
    cpus: str | None = None,
    shares: int | None = None,
    deployment: Path | None = None,
) -> Iterator[HostContainer]:
    """Use the pinned test image as a Linux filesystem for this checkout's interpreter."""
    checkout = Path.cwd()
    python = Path(sys.base_prefix)
    runner = HostContainer(POSTGRES_IMAGE).with_kwargs(
        cpuset_cpus=cpus,
        cpu_shares=shares,
        mem_limit=limit,
        memswap_limit=limit,
        working_dir=str(checkout),
        user=f"{os.getuid()}:{os.getgid()}",
        entrypoint=sys.executable,
    )
    runner.with_command(["-B", "-m", "iki_server.manage", *command])
    # uv can link .venv/bin/python through a minor-version alias.
    mounts = {checkout, python}
    if deployment is not None:
        mounts.add(deployment)
    executable = Path(sys.executable)
    if executable.is_symlink() and (target := executable.readlink()).is_absolute():
        mounts.add(target.parent.parent)
    for path in mounts:
        runner.with_volume_mapping(path, str(path))
    if "IKI_COMPUTE_FILE" in env:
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
            f"{command[0]} container peak {peak / 1024**2:.1f} MiB, "
            f"{(limit - peak) / 1024**2:.1f} MiB free at peak"
        )
        assert 0 < peak <= limit
