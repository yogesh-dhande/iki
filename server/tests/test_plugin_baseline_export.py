"""A build baseline describes the database's last sync, even in a candidate image."""

import json
from io import StringIO

import pytest
from django.core.management import call_command
from org_world import build_world

from iki_server.entities import registry
from iki_server.plugins import baseline
from iki_spec.model import plugin_from_dict


@pytest.mark.django_db
def test_exports_the_deployed_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    build_world()
    deployed = registry.plugins()
    monkeypatch.setattr(registry, "installed", lambda: {"lockfile_sha256": "a" * 64})
    baseline.keep()
    monkeypatch.setattr(registry, "plugins", dict)

    stdout = StringIO()
    call_command("export_plugin_baseline", stdout=stdout)
    exported = json.loads(stdout.getvalue())
    assert exported["format_version"] == baseline.FORMAT_VERSION == 1
    assert exported["revision"] == "a" * 64
    assert {
        name: plugin_from_dict(data) for name, data in exported["manifests"].items()
    } == deployed
