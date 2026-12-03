"""Durable demand for the chart's managed backend worker pool."""

from typing import Any

from iki_server.core import read_only, recovery_mode
from iki_server.runs import queue
from iki_server.runs.models import Worker

PATH = "/worker-demand/v1/backend"


def backend_demand(capacity: dict[str, Any], plugins: list[dict[str, Any]]) -> int:
    """Count eligible attempts using the same queue selection as a backend lease."""
    if read_only.reason() or recovery_mode.reason():
        return 0
    pool = Worker(tier="backend", capacity=capacity, plugins=plugins)
    return queue.dispatchable(queue.worker_candidates(pool), pool.tier).count()
