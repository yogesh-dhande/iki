"""Two production web pods and their task runner on one node, driven by Chromium."""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from browser_performance import deployment
from mixed_load import THINK, Reader, Tab, Visit, p95, requests_per_minute


def test_active_rate_includes_thinking_and_action_time() -> None:
    visits = [Visit("records", 500, 11, 1), Visit("notebook entry", 750, 12, 3)]
    assert requests_per_minute(visits) == 60 * 23 / (2 * THINK + 4)


def test_page_p95_uses_nearest_rank_even_in_a_small_window() -> None:
    assert p95([900, 200, 100]) == 900
    assert p95([2000, 940, *([300] * 18)]) == 940


def test_throughput_counts_completed_api_calls_and_conditional_reads() -> None:
    tab = Tab(Mock(), Mock(spec=Reader))
    for path, kind, status in [
        ("/api/v1/entities", "fetch", 200),
        ("/api/v1/entity-types", "fetch", 304),
        ("/assets/app.js", "script", 200),
        ("/api/v1/events", "eventsource", 200),
        ("/api/v1/entities/search", "fetch", 405),
    ]:
        response = Mock(url=path, status=status, ok=status == 200)
        response.request.resource_type = kind
        response.request.method = "GET"
        before = tab.calls
        tab.received(response)
        assert tab.calls == before
        tab.finished(response.request)
    assert tab.calls == 2
    assert tab.errors == ["GET /api/v1/entities/search 405"]


@pytest.mark.scale
@pytest.mark.built_web_app
@pytest.mark.timing
def test_mixed_browser_load(
    browser_app_assets: None,
    _postgres_url: str,
    tmp_path: Path,
    _s3_endpoint: str,
    _s3_bucket: str,
) -> None:
    with deployment(_postgres_url, tmp_path, _s3_endpoint, _s3_bucket) as (env, _, pages):
        # The load driver uses the same installed plugin models and app role as the pods.
        env["PYTHONPATH"] += os.pathsep + str(Path("scripts/ci").resolve())
        subprocess.run(  # noqa: S603 - this checkout's driver
            [
                sys.executable,
                "-u",
                "-m",
                "mixed_load",
                json.dumps(pages),
                os.environ.get("IKI_SCALE_WEB_CPUS", "2,4"),
                os.environ.get("IKI_SCALE_WEB_USERS", "1,2,3"),
                os.environ.get("IKI_SCALE_WEB_SECONDS", "90"),
            ],
            env=env,
            check=True,
        )
