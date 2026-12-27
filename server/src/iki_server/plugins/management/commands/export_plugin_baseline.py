"""Export the deployed record contracts for an offline deployment build."""

import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from iki_server.plugins import baseline
from iki_spec.model import plugin_to_dict


class Command(BaseCommand):
    help = "Print the currently deployed plugin baseline for iki deploy build --baseline."

    def handle(self, *args: Any, **options: Any) -> str:  # noqa: ANN401 - Django's signature
        saved = baseline.current()
        if saved is None:
            raise CommandError("This database has no deployed plugin baseline yet.")
        revision, plugins = saved
        return json.dumps(
            {
                "format_version": baseline.FORMAT_VERSION,
                "revision": revision,
                "manifests": {name: plugin_to_dict(plugin) for name, plugin in plugins.items()},
            },
            indent=2,
        )
