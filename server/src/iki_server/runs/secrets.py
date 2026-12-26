"""The secrets actions declare, as the deployment keeps them (ADR 0054).

Each is a file in ``IKI_RUN_SECRETS_DIR`` named ``<label>.<NAME>``, such as
``iki__dna.NCBI_API_KEY`` for the ``iki/dna`` plugin's ``NCBI_API_KEY``: one plugin's
secrets are never another's, even under the same name. The plugin is named by its label
(ADR 0113) because a Kubernetes Secret's keys, which become the files, can't hold a ``/``.
They're read each time a job is leased, so a rotated secret reaches the next run without a
restart. Only their names are ever kept or shown.

An outside API's key and webhook secret are the egress proxy's alone (ADR 0130): a run's
command never gets them, whatever its action declares.
"""

import re
from pathlib import Path
from typing import Any

from django.conf import settings

from iki_server.entities import registry
from iki_spec import naming

#: Larger files aren't secrets a command takes as an environment variable.
MAX_BYTES = 64 * 1024
#: An outside API's key as a header carries it: visible ASCII, with spaces inside.
API_KEY = re.compile(r"[\x21-\x7e](?:[\x20-\x7e]*[\x21-\x7e])?")


def _file(plugin: str, name: str) -> Path | None:
    if not settings.IKI_RUN_SECRETS_DIR:
        return None
    return Path(settings.IKI_RUN_SECRETS_DIR) / key(plugin, name)


def key(plugin: str, name: str) -> str:
    """Where an administrator puts it: its key in the run secrets, such as
    ``iki__dna.NCBI_API_KEY``."""
    return f"{naming.app_label(plugin)}.{name}"


def value(plugin: str, name: str) -> str | None:
    """The secret's value, or None when the deployment hasn't set it."""
    file = _file(plugin, name)
    if file is None:
        return None
    try:
        data = file.read_bytes()[: MAX_BYTES + 1]
    except (FileNotFoundError, IsADirectoryError, PermissionError):
        return None
    if len(data) > MAX_BYTES:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    # Secret managers and editors often end a file with a newline the secret doesn't have.
    text = text.rstrip("\r\n")
    return text or None


def is_set(plugin: str, name: str) -> bool:
    return value(plugin, name) is not None


def api_key(plugin: str, name: str) -> str | None:
    """An outside API's key, as the egress proxy sends it in a header: the secret without
    the whitespace pasting often adds around it. One that holds a control character, or
    anything else a header can't carry, counts as not set."""
    found = value(plugin, name)
    if found is None:
        return None
    found = found.strip()
    return found if API_KEY.fullmatch(found) else None


def api_key_is_set(plugin: str, name: str) -> bool:
    return api_key(plugin, name) is not None


def withheld(plugin: str) -> set[str]:
    """The secrets only the egress proxy reads: the plugin's outside APIs' keys and webhook
    secrets."""
    installed = registry.plugins().get(plugin)
    if installed is None:
        return set()
    found: set[str] = set()
    for api in installed.apis.values():
        if api.credential is not None:
            found.add(api.credential.secret)
        if api.jobs is not None and api.jobs.webhook is not None:
            found.add(api.jobs.webhook.secret)
    return found


def names(declared: list[Any]) -> list[str]:
    """The names a run's action declared: runs from before secrets could be optional kept
    plain names."""
    return [d if isinstance(d, str) else d["name"] for d in declared]


def for_run(plugin: str, declared: list[Any]) -> dict[str, str]:
    """The secrets a run's action declares that the deployment has set, by name, but never
    one the egress proxy keeps."""
    kept = withheld(plugin)
    found = {name: value(plugin, name) for name in names(declared) if name not in kept}
    return {name: v for name, v in found.items() if v is not None}
