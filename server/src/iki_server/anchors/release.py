"""Report the release anchor from the server's installed migration graph (ADR 0296)."""

import hashlib
import json
import sys
from inspect import getfile
from pathlib import Path

import django
from django.apps import apps
from django.db.migrations.loader import MigrationLoader

from iki_server import __version__
from iki_spec import migration_api, releases


def inspect_anchor() -> dict[str, object]:
    """Load the graph without a database and verify the anchor for this server version."""
    version = __version__
    anchor = migration_api.anchor_of(version)
    if anchor is None or anchor != migration_api.anchors()[-1]:
        raise ValueError(f"Iki {version} needs its own latest anchor in migration_api.json.")

    loader = MigrationLoader(None, ignore_no_migrations=True)
    if loader.graph.leaf_nodes(anchor.key[0]) != [anchor.key]:
        raise ValueError(f"{anchor.key} is not the only tip of the installed anchor graph.")
    migration = loader.disk_migrations[anchor.key]
    parents = {parent.key for parent in loader.graph.node_map[anchor.key].parents}
    if migration.operations or parents != set(migration_api.anchor_dependencies(version)):
        raise ValueError(
            f"{anchor.key} must be a no-op with the dependencies in migration_api.json."
        )

    if releases.release(version)[2] == 0:
        # Patch migrations may follow the frozen anchor. For X.Y.0 (including
        # development and prereleases), every Iki app tip must precede it.
        iki_apps = {
            config.label
            for config in apps.get_app_configs()
            if config.name.startswith("iki_server.") or config.name == "iki_plugin_iki__core"
        } - {anchor.key[0]}
        tips = {key for key in loader.graph.leaf_nodes() if key[0] in iki_apps}
        if tips != set(anchor.after.items()):
            raise ValueError(
                f"Iki {version}'s migration anchor is stale. "
                f"Add {sorted(tips - parents)}, remove "
                f"{sorted(set(anchor.after.items()) - tips)} in migration_api.json."
            )

    return {
        "version": version,
        "app_label": anchor.key[0],
        "migration_name": anchor.migration,
        "sha256": hashlib.sha256(Path(getfile(type(migration))).read_bytes()).hexdigest(),
        "after": dict(sorted(key for key in parents if key[0] != anchor.key[0])),
        # The LTS lines this build's preflight decides upgrade paths with (ADR 0394).
        "lts_lines": migration_api.lts_lines(migration_api.anchors()),
    }


if __name__ == "__main__":
    django.setup()
    sys.stdout.write(json.dumps(inspect_anchor(), sort_keys=True) + "\n")
