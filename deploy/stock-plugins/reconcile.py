"""Record the verified empty lock for the exact build already serving a stock database."""

import hashlib
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import CommandError
from django.db import transaction

from iki_server import __version__
from iki_server.audit.models import AuditEvent
from iki_server.core import recovery
from iki_server.entities import registry
from iki_server.plugins import baseline, deploy
from iki_server.plugins.models import PluginBaseline, PluginState
from iki_spec.model import plugin_to_dict


def _check_history(legacy: dict[str, str | None]) -> None:
    last = AuditEvent.objects.filter(action=recovery.FINISHED).first()
    if last is None or last.data.get("candidate") != legacy:
        raise CommandError("The recorded stock deployment does not match the exact serving build.")
    if AuditEvent.objects.filter(
        action__in=(recovery.STARTED, recovery.BYPASSED), occurred_at__gt=last.occurred_at
    ).exists():
        raise CommandError("A later deployment began. Resolve its outcome before reconciling.")

    executor, applied, installed, archive, purges, reversals = deploy.deployment_plan()
    if last.data.get("migration_revision") != recovery.migration_revision(applied):
        raise CommandError("The applied migrations differ from the last successful deployment.")
    if purges or reversals or executor.migration_plan(executor.loader.graph.leaf_nodes()):
        raise CommandError("The serving build has a pending change to the database schema.")
    if set(archive) - installed or PluginState.objects.exclude(name="iki/core").exists():
        raise CommandError("The database has a history of additional plugins.")

    manifests = {name: plugin_to_dict(plugin) for name, plugin in registry.plugins().items()}
    encoded = json.dumps(manifests, sort_keys=True, separators=(",", ":")).encode()
    revision = hashlib.sha256(encoded).hexdigest()
    if not PluginBaseline.objects.filter(pk=1, revision=revision, manifests=manifests).exists():
        raise CommandError("The saved plugin baseline does not match the serving stock build.")


def reconcile(evidence_file: str) -> None:
    """Use the deployment lock and standard recovery and audit records for this one change."""
    image = settings.IKI_DEPLOYMENT_IMAGE
    try:
        legacy = {
            "image_digest": recovery.image_digest(image),
            "build_revision": settings.IKI_BUILD_REVISION,
            "version": __version__,
            "plugin_lockfile": None,
            "plugin_lockfile_sha256": None,
        }
        with recovery.deploy_lock():
            # Importing the overlay has already checked its bytes and the image identity.
            from iki_installed_plugins import __file__ as package_file  # type: ignore[import-not-found]

            if Path(package_file).parent != Path("/etc/iki/stock-plugins/iki_installed_plugins"):
                raise CommandError("Load the verified stock plugin ConfigMap before reconciling.")
            if set(registry.plugins()) != {"iki/core"}:
                raise CommandError("Reconciliation requires only the built-in plugins.")

            _check_history(legacy)
            evidence = recovery.read_evidence(evidence_file)
            marker = AuditEvent.objects.filter(pk=evidence.marker, action=recovery.MARKER).first()
            if marker is None or marker.data.get("source") != legacy:
                raise CommandError(
                    "Verify the recovery point using the serving build before adding the lock."
                )
            attempt = recovery.authorize(
                filename=evidence_file, image=image, override_reason="", operator=""
            )
            with transaction.atomic():
                baseline.keep()
                recovery.finish(attempt, image)
    except (deploy.DeployError, recovery.RecoveryError) as error:
        raise CommandError(str(error)) from error
    print(f"Recorded the stock plugin baseline for {image}.")  # noqa: T201 - operator output
