"""The manifests that describe the database as of its last successful sync (ADR 0181)."""

import hashlib
import json

from iki_server.entities import registry
from iki_server.plugins.models import PluginBaseline
from iki_spec.model import Plugin, plugin_from_dict, plugin_to_dict

#: How the baseline's manifests are written: as ``plugin_to_dict`` writes a plugin. The
#: database keeps it beside them, and ``export_plugin_baseline`` writes it into its file.
FORMAT_VERSION = 1


def keep() -> None:
    """Save the baseline in the same transaction as the schema and its guards."""
    manifests = {name: plugin_to_dict(plugin) for name, plugin in registry.plugins().items()}
    revision = (registry.installed() or {}).get("lockfile_sha256")
    if not revision:
        # A build made with 'iki plugin build' has no deployment lockfile.
        encoded = json.dumps(manifests, sort_keys=True, separators=(",", ":")).encode()
        revision = hashlib.sha256(encoded).hexdigest()
    PluginBaseline.objects.update_or_create(
        pk=1,
        defaults={"revision": revision, "manifests": manifests, "format_version": FORMAT_VERSION},
    )


def current() -> tuple[str, dict[str, Plugin]] | None:
    # A candidate reads this before its migrations run. Project the payload so this
    # also works against the older table without a format_version column.
    saved = PluginBaseline.objects.filter(pk=1).values_list("revision", "manifests").first()
    if saved is None:
        return None
    revision, declarations = saved
    return revision, {name: plugin_from_dict(data) for name, data in declarations.items()}
