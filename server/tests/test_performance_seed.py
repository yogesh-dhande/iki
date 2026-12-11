"""The opt-in shared performance seed, in a deployment of first-party plugins."""

import sys
from pathlib import Path
from time import perf_counter

import pytest
from first_party_dependencies import PLUGINS, build_order
from test_plugin_migrations import database, django, iki, migrate, sync

__all__ = ["database"]

pytestmark = pytest.mark.performance


def test_load_the_shared_performance_seed(database: str, tmp_path: Path) -> None:
    installed = tmp_path / "plugins"
    built = iki(
        "plugin",
        "build",
        *build_order(*(PLUGINS / key for key in ("plate_assays", "protein"))),
        "--output",
        installed,
        cwd=PLUGINS,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    migrate(installed, database)
    sync(installed, database)
    result = django(
        installed,
        database,
        "-c",
        "import django; django.setup(); "
        "from test_performance_seed import check_seed; check_seed(); "
        "from performance_queries import check_queries; check_queries()",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    sys.stdout.write(result.stdout)


def check_seed() -> None:
    from django.core.management import call_command

    from iki_server.accounts.models import User
    from iki_server.entities import notebooks, services
    from iki_server.entities.models import Entity, RequestLine, Revision
    from iki_server.runs.models import ActionRun
    from iki_server.samples import performance

    person = User.objects.create_user("performance@example.invalid", "Performance test")
    began = perf_counter()
    call_command("load_performance_seed", "--for", person.email)
    sys.stdout.write(f"Loaded the shared performance seed in {perf_counter() - began:.1f}s.\n")
    seed = performance.load(person)
    assert not seed.created
    for project, cohort in zip(
        (seed.pilot, seed.screen, seed.archive),
        (performance.PILOT, performance.SCREEN, performance.ARCHIVE),
        strict=True,
    ):
        records = Entity.objects.filter(owner_project=project)
        assert records.filter(type=performance.TUBE).count() == cohort.rows
        request_count = min(cohort.rows, 4_000)
        assert records.filter(type=performance.REQUEST).count() == request_count
        assert ActionRun.objects.filter(project=project).count() == cohort.rows
        assert RequestLine.objects.filter(request__entity__owner_project=project).count() == min(
            cohort.rows, 1_000
        ) + 3 * (request_count - 1)
    archive = Entity.objects.filter(owner_project=seed.archive, type=notebooks.ENTRY)
    deep = archive.order_by("-revision").first()
    assert deep is not None
    assert Revision.objects.filter(entity=deep).count() == 121
    assert len(notebooks.draft(deep)[1]) == 200
    plates = Entity.objects.filter(owner_project=seed.screen, type=performance.PLATE)
    assert any(
        len(values.get("assignments", [])) == 384
        for values in services.current_values_of(list(plates)).values()
    )
