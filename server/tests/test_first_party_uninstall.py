"""Every shipped plugin's applied migrations can be fully reversed on PostgreSQL."""

import pytest
from deployment_setups import ProductDeployment, deployment_setup
from first_party_dependencies import PRODUCT_PLUGINS
from test_plugin_migrations import database, django, orm, query

from iki_spec import first_party, naming

__all__ = ["database", "deployment_setup"]


@pytest.mark.parametrize("deployment_setup", ["product-only"], indirect=True)
def test_all_first_party_migrations_reverse_after_sync(deployment_setup: ProductDeployment) -> None:
    out, database = deployment_setup.build, deployment_setup.database
    # The retired provider and LIMS connector keep their mirror history, while a
    # product build installs neither the old apps nor the lab examples that replaced them.
    for old, example in (
        ("iki/example_models", "acme/hosted_models"),
        ("iki/lims_connector_example", "acme/lims_connector"),
    ):
        assert first_party.trees(old)
        for name in (old, example):
            assert not (out / naming.package(name)).exists()
    assert first_party.trees("iki/experiments")
    assert not (out / naming.package("iki/experiments")).exists()
    assert orm(
        out,
        database,
        """
        from api_client import Api
        from org_world import build_world
        from test_state_wording import assert_state_catalog
        from test_first_party_uninstall import PRODUCT_PLUGINS
        from iki_server.entities import registry

        world = build_world()
        editor = Api(world.browser("editor"))
        assert set(registry.plugins()) == {"iki/core", *PRODUCT_PLUGINS}
        assert_state_catalog(editor)
        actions = editor.every("/actions")
        assert actions and all(a["plugin"] in PRODUCT_PLUGINS for a in actions)
        assert editor.get("/actions/acme/protein.compute_properties").status_code == 404
        record = editor.post("/entities", {
            "type": "iki/core.Collection",
            "project": str(world.project.pk),
            "values": {"name": "Core records"},
        })
        assert record.status_code == 201, record.content
        result = True
        """,
    )
    # This rule names the FK that the initial cell-lines migration removes
    # before it drops the culture table. Reverse the migration with that rule live.
    assert query(
        database,
        "SELECT tgname FROM pg_trigger WHERE tgrelid = %s::regclass "
        "AND tgname = %s AND NOT tgisinternal",
        "iki__cell_lines_cellculture",
        "iki_rule__thaw_once",
    ) == [("iki_rule__thaw_once",)]

    labels = sorted(
        naming.app_label(name)
        for name, path in PRODUCT_PLUGINS.items()
        if (path / "migrations").is_dir()
    )
    migration_apps = "SELECT DISTINCT app FROM django_migrations WHERE app = ANY(%s) ORDER BY app"
    assert [app for (app,) in query(database, migration_apps, labels)] == labels

    # The migrate command sends pre_migrate to remove analysts' views. Django
    # reverses dependent migrations as each app returns to zero.
    rollback = django(
        out,
        database,
        "-c",
        """
import sys
import django
django.setup()
from django.core.management import call_command

for app in sys.argv[1:]:
    call_command("migrate", app, "zero", interactive=False)
""",
        *labels,
    )
    assert rollback.returncode == 0, rollback.stdout + rollback.stderr
    assert query(database, migration_apps, labels) == []
    remaining = query(database, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    prefixes = tuple(f"{label}_" for label in labels)
    assert [table for (table,) in remaining if table.startswith(prefixes)] == []
    assert ("iki_entity",) in remaining
