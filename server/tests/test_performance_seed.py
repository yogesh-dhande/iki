"""The opt-in shared performance seed, in a deployment of first-party plugins."""

import sys
from pathlib import Path
from time import perf_counter
from typing import Any

import pytest
from first_party_dependencies import PLUGINS, build_order
from test_plugin_migrations import database, django, iki, migrate, sync

__all__ = ["database"]

pytestmark = [pytest.mark.performance, pytest.mark.timing]


def deployment(database: str, tmp_path: Path) -> Path:
    """The seed's first-party plugins, built, migrated and synced into ``database``."""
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
    return installed


def test_load_the_shared_performance_seed(database: str, tmp_path: Path) -> None:
    result = django(
        deployment(database, tmp_path),
        database,
        "-c",
        "import django; django.setup(); "
        "from performance_queries import check_idle_runners; check_idle_runners(); "
        "from test_performance_seed import check_seed; check_seed(); "
        "from performance_queries import check_queries; check_queries(); "
        "from performance_first_pages import check_first_pages; check_first_pages(); "
        "from test_performance_seed import check_word_index; check_word_index()",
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
    _check_writing(seed)
    plates = Entity.objects.filter(owner_project=seed.screen, type=performance.PLATE)
    assert any(
        len(values.get("assignments", [])) == 384
        for values in services.current_values_of(list(plates)).values()
    )


def _check_writing(seed: Any) -> None:
    from django.db import connection
    from notebook_order import assert_notebook_order

    from iki_server.entities import notebooks
    from iki_server.entities.models import Entity, NotebookEdit
    from iki_server.samples import notebook_writing

    entries = Entity.objects.filter(owner_project=seed.writing, type=notebooks.ENTRY)
    assert entries.count() == notebook_writing.ENTRIES
    assert_notebook_order()
    edits = NotebookEdit.objects.filter(entity__in=entries)
    # An editor's last save before an ordinary checkpoint holds what the checkpoint published.
    published = 0
    ordinary = edits.filter(kind="checkpoint", sequence__gt=1)
    for entity_id, sequence in ordinary.values_list("entity_id", "sequence"):
        before, after = (
            edits.filter(entity_id=entity_id, sequence__in=[sequence - 1, sequence])
            .order_by("sequence")
            .values_list("kind", "body")
        )
        assert before[0] == "autosave" and before[1] == after[1], (entity_id, sequence)
        published += 1
    assert published >= notebook_writing.ENTRIES, published
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FILTER (WHERE e.revision IS NULL), count(*) FILTER (WHERE e.revision "
            "IS NOT NULL), sum(pg_column_size(e.body)), percentile_cont(0.5) WITHIN GROUP "
            "(ORDER BY octet_length(e.body::text)), max(octet_length(e.body::text)), "
            "pg_total_relation_size('iki_notebook_edit') FROM iki_notebook_edit e "
            "JOIN iki_entity n ON n.id = e.entity_id WHERE n.owner_project_id = %s",
            [seed.writing.pk],
        )
        saves, numbered, stored, middle, largest, table = cursor.fetchone()
    sys.stdout.write(
        f"Notebook writing: {notebook_writing.ENTRIES} entries, {saves:,} autosaves, "
        f"{numbered:,} numbered edits, {stored / 2**20:.1f} MiB stored bodies, median "
        f"document {middle / 1024:.1f} KiB, largest {largest / 1024:.1f} KiB; "
        f"iki_notebook_edit {table / 2**20:.1f} MiB in all.\n"
    )


def check_word_index() -> None:
    from django.db import connection, transaction
    from psycopg import sql

    from iki_server.entities import registry
    from iki_server.plugins import physical, sync
    from iki_server.samples import performance
    from iki_spec import conditions

    index = physical.WordIndex(registry.model(performance.REQUEST)._meta.db_table, "instructions")

    def locks() -> set[str]:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT mode FROM pg_locks WHERE pid = pg_backend_pid() AND granted "
                "AND relation = %s::regclass",
                [index.table],
            )
            return {mode for (mode,) in cursor.fetchall()}

    def build(action: str) -> None:
        (step,) = (step for step in sync.word_index_plan() if step.name == index.name)
        assert step.action == action and step.concurrent, step
        prepared = physical.prepare([step])
        with transaction.atomic():
            (activation,) = (
                item for item in sync.word_index_plan(online=False) if item.name == index.name
            )
            (build,) = physical.apply([activation], prepared)
            held = locks()
            assert held <= {"AccessShareLock"}, (
                f"{step.describe()}: expected no table locks blocking data access, held {held}"
            )
        budget_ms = 5_000
        sys.stdout.write(
            f"{step.describe()} on {rows:,} text rows: {build.elapsed_ms:.1f} ms "
            f"of {budget_ms:,} ms.\n"
        )
        assert build.elapsed_ms <= budget_ms, (
            f"{step.describe()}: budget {budget_ms} ms, measured {build.elapsed_ms:.1f} ms"
        )

    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("SELECT count({}) FROM {}").format(
                sql.Identifier(index.column), sql.Identifier(index.table)
            )
        )
        rows = cursor.fetchone()[0]
        assert rows >= 5_000, f"{index.name}: expected at least 5,000 text rows, found {rows}"
        cursor.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(index.name)))

    build("create")
    with pytest.MonkeyPatch.context() as recipe:
        recipe.setattr(conditions, "WORDS_SEARCHED", 99_999)
        build("replace")
