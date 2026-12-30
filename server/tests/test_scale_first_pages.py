"""Load test: the first pages people open, in a deployment with a 100,000-record project.

The shared performance seed with its archive project at ``IKI_SCALE_FIRST_PAGE_ROWS``
records (100,000 by default), beside the quiet ten-record pilot project, and the protein
every tube holds, which as many records refer to. Each first page is held to its budget in
the database (``performance_first_pages.BUDGETS``). ``make check-performance`` runs the
same reads on the seed's 12,000-record archive with every pull request.
"""

import os
import sys
from pathlib import Path

import pytest
from test_performance_seed import deployment
from test_plugin_migrations import database, django

__all__ = ["database"]

pytestmark = [pytest.mark.scale, pytest.mark.timing]

ROWS = int(os.environ.get("IKI_SCALE_FIRST_PAGE_ROWS", "100000"))


def test_first_pages_in_a_large_deployment(database: str, tmp_path: Path) -> None:
    result = django(
        deployment(database, tmp_path),
        database,
        "-c",
        "import django; django.setup(); "
        f"from performance_first_pages import check_first_pages; check_first_pages({ROWS})",
    )
    sys.stdout.write(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr
